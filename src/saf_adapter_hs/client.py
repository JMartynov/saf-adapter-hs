"""HTTP client for HubSpot (ADR-005).

* GET (and read-only POST searches/batch reads) retry 429/502/503/504 with ``Retry-After`` and
  bounded backoff with jitter.
* Writes are sent exactly once. Without a connection it is ``WriteNotSentError``; every later error
  of the connection is ``WriteTimeoutUnknownOutcome``; 5xx raises ``TransientNetworkError``.
* A whole request has a time limit; a request that reaches it counts as one without an answer.
* Logs carry only method, path template, status and latency; never tokens or bodies.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import Any

import httpx
from saf_adapter_sdk import (
    AuthError,
    ConnectionFacts,
    NotFoundError,
    RateLimitError,
    RateLimitProfile,
    TransientNetworkError,
    ValidationAdapterError,
    WriteNotSentError,
    WriteTimeoutUnknownOutcome,
)

from . import pace
from .connection import connection_of
from .downloads import MAX_REDIRECTS, REDIRECTS, is_same_origin, next_url
from .pace import Pace, RequestPace, SearchPace
from .refusals import refusal_names

log = logging.getLogger("saf_adapter_hs.http")


def silence_http_library() -> None:
    """``httpx`` logs the full address of every request, and ``httpcore`` the headers of every
    answer. Both can hold a signed link to a customer's file, or a search text. This client writes
    its own line without them."""
    for name in ("httpx", "httpcore"):
        logger = logging.getLogger(name)
        logger.setLevel(max(logger.level, logging.WARNING))


CHUNK_BYTES = 64 * 1024
#: The limit of ``httpx`` counts for each piece of an answer: a slow answer could take for ever.
#: The whole request gets this in addition [proposed, as in the osTicket connector].
TRANSFER_SEC = 40.0
RETRY_STATUS = frozenset({429, 502, 503, 504})
#: Before the first byte of a request: no connection was opened, or none was free. Everything else
#: may have left in part, also an error while sending.
NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
_ID_RE = re.compile(r"/\d+(?=/|$)")

Sleep = Callable[[float], Awaitable[None]]
Preflight = Callable[["HubSpotClient"], Awaitable[None]]


@contextmanager
def before_the_write() -> Iterator[None]:
    """For the reads and checks before a write: if one gets no answer, the write was not sent."""
    try:
        yield
    except (TransientNetworkError, httpx.HTTPError) as exc:
        raise WriteNotSentError("no answer before the write, nothing was sent") from exc


@dataclass(frozen=True)
class _Request:
    method: str
    path: str
    params: Mapping[str, Any] | None = None
    json: Any = None


def _wait_for(response: httpx.Response, attempt: int) -> str | None:
    """What HubSpot asks for. Its 429 often names no time, only the window that is used up: then a
    part of that window first, all of it before the last attempt."""
    asked: str | None = response.headers.get("Retry-After")
    window = response.headers.get("X-HubSpot-RateLimit-Interval-Milliseconds", "")
    if asked is not None:
        return asked
    if response.status_code != 429 or not window.isdecimal():
        return None
    return str(int(window) / 1000 / (3 if attempt == 1 else 1))


def _retry_after(response: httpx.Response) -> float:
    try:  # without a time, the whole window
        return max(float(_wait_for(response, attempt=2) or 1), 0.001)
    except ValueError:
        return 1.0


def _path_template(path: str) -> str:
    return _ID_RE.sub("/{id}", path)


class HubSpotClient:
    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        get_max_attempts: int = 3,
        max_retry_wait_sec: float = 10.0,
        sleep: Sleep = asyncio.sleep,
        preflight: Preflight | None = None,
        total_sec: float = 15.0 + TRANSFER_SEC,
        rate_limit: RateLimitProfile | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``preflight`` runs once before the first request and must pass before any request
        (read or write) leaves this client; a failed preflight blocks every later request too.
        ``ticket-sim`` uses it for the portal guard. ``rate_limit`` replaces the usual pace."""
        silence_http_library()
        self._http = http
        self._preflight = preflight
        self._preflight_ok = preflight is None
        self._write_guard: Preflight | None = None
        self._attempts = get_max_attempts
        self._max_wait = max_retry_wait_sec
        self._sleep = sleep
        self._total_sec = total_sec
        # Nobody shares the emulator in this process, so it need not be slowed down.
        self._pace = SearchPace(1000) if self.connection.emulator else SearchPace()
        self._requests: Pace | None = None
        self._slots: asyncio.Semaphore | None = None
        if not self.connection.emulator:
            self._requests = RequestPace()
            if rate_limit is not None:
                count, window = rate_limit.requests_per_window, rate_limit.window_sec
                self._requests = Pace(count, window, clock)
                self._slots = asyncio.Semaphore(rate_limit.max_concurrent_requests)
        self.write_requests = 0  # every write that left this client (tests count POSTs)

    @property
    def connection(self) -> ConnectionFacts:
        return connection_of(self._http)

    def guard_writes(self, guard: Preflight) -> None:
        """``guard`` must pass before the first write leaves this client, on every write path."""
        self._write_guard = guard

    async def ensure_writable(self) -> None:
        """Run the write guard now, so that it adds no request right before a write."""
        if self._write_guard is not None:
            await self._write_guard(self)  # raises to block the write; asked again next time
            self._write_guard = None  # one credential belongs to one account

    async def aclose(self) -> None:
        await self._http.aclose()

    # ----------------------------------------------------------------------------- reads

    async def pause(self, seconds: float) -> None:
        """Waits with the client's own clock (replaced in tests)."""
        await self._sleep(seconds)

    async def read(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        guarded: bool = True,
    ) -> Any:
        """Idempotent request (GET, search, batch read) with bounded retries. ``guarded=False``:
        only for the check of the preflight itself."""
        for attempt in range(1, self._attempts + 1):
            try:
                response = await self._send(_Request(method, path, params, json), guarded=guarded)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt == self._attempts:
                    raise TransientNetworkError(f"{method} {_path_template(path)} failed") from exc
                await self._sleep(self._backoff(attempt, None))
                continue
            if response.status_code in RETRY_STATUS and attempt < self._attempts:
                await self._sleep(self._backoff(attempt, _wait_for(response, attempt)))
                continue
            return self._result(response)
        raise AssertionError("unreachable")  # pragma: no cover

    async def read_once(self, path: str) -> dict[str, Any]:
        """One GET without a retry, for a detail the caller can do without. Any problem, also an
        answer that is not a JSON object, is an ``AdapterError``."""
        try:
            data = self._result(await self._send(_Request("GET", path)))
        except (httpx.HTTPError, ValueError) as exc:  # ValueError: the body is not JSON
            raise TransientNetworkError(f"GET {_path_template(path)} failed") from exc
        if not isinstance(data, dict):
            raise ValidationAdapterError(f"GET {_path_template(path)}: not a JSON object")
        return data

    async def download(self, path: str) -> AsyncGenerator[bytes, None]:
        """The bytes of a file as they arrive, asked for once. Size and total time are limited by
        the caller, who may stop at any point."""
        await self._ensure_preflight()
        base = self._http.base_url
        request = self._http.build_request("GET", path, headers={"Accept-Encoding": "identity"})
        for _ in range(MAX_REDIRECTS + 1):
            async with self._answer(request) as response:
                if response.status_code not in REDIRECTS:
                    async for chunk in _file_bytes(response):
                        yield chunk
                    return
                url = next_url(request.url, response.headers.get("Location", ""), base)
            request = self._follow(request, url)
        raise ValidationAdapterError("the download was redirected too often")

    def _follow(self, request: httpx.Request, url: httpx.URL) -> httpx.Request:
        """The key stays with the API: once the download left it, no later request has the key."""
        following = self._http.build_request("GET", url, headers={"Accept-Encoding": "identity"})
        has_key = "Authorization" in request.headers
        if not (has_key and is_same_origin(url, self._http.base_url)):
            following.headers.pop("Authorization", None)
            following.headers.pop("Cookie", None)
        return following

    @asynccontextmanager
    async def _answer(self, request: httpx.Request) -> AsyncIterator[httpx.Response]:
        started = time.perf_counter()
        status = "error"
        try:
            response = await self._http.send(request, stream=True, follow_redirects=False)
            status = str(response.status_code)
            try:
                yield response
            finally:
                await response.aclose()
        except httpx.HTTPError:  # without its cause, which may quote the address
            raise TransientNetworkError("the file download failed") from None
        finally:  # no address: that of a file host holds a signature and a file name
            log.info(
                "hubspot file download status=%s latency_ms=%d",
                status,
                (time.perf_counter() - started) * 1000,
            )

    # ----------------------------------------------------------------------------- writes

    async def book_write(self) -> None:
        """Wait for the moment of the next write now, so that ``write_booked`` does not wait
        between the last look and the request."""
        await self._wait_for_turn("")

    async def write(
        self, method: str, path: str, *, json: Any = None, correlation_id: str = ""
    ) -> Any:
        """Non-idempotent request: sent once, never retried (ADR-005)."""
        with before_the_write():
            await self.ensure_writable()
        await self.book_write()
        return await self.write_booked(method, path, json=json, correlation_id=correlation_id)

    async def write_booked(
        self, method: str, path: str, *, json: Any = None, correlation_id: str = ""
    ) -> Any:
        """``write`` after ``book_write``."""
        with before_the_write():
            await self.ensure_writable()
            await self._ensure_preflight()
        self.write_requests += 1
        try:
            return self._result(await self._send(_Request(method, path, json=json), booked=True))
        except NOT_SENT as exc:
            raise WriteNotSentError(f"{method} {_path_template(path)} not sent") from exc
        except (httpx.HTTPError, ValueError) as exc:  # ValueError: the answer is not JSON
            raise WriteTimeoutUnknownOutcome(correlation_id or "-") from exc

    # ----------------------------------------------------------------------------- helpers

    async def unguarded_read(self, path: str) -> Any:
        """One GET that bypasses the preflight: only for the preflight's own check."""
        return self._result(await self._send(_Request("GET", path), guarded=False))

    async def _ensure_preflight(self) -> None:
        if not self._preflight_ok:
            assert self._preflight is not None
            await self._preflight(self)  # raises to block the request
            self._preflight_ok = True

    async def _wait_for_turn(self, path: str) -> None:
        wait = self._pace.reserve() if path.endswith("/search") else 0.0
        if self._requests is not None:
            wait = max(wait, self._requests.reserve())
        if wait > 0:
            await self._sleep(wait)

    async def _send(
        self, request: _Request, *, guarded: bool = True, booked: bool = False
    ) -> httpx.Response:
        if guarded:
            await self._ensure_preflight()
        if booked:  # no wait between the last look and the write, also not for other requests
            return await self._exchange(request)
        async with self._place():
            await self._wait_for_turn(request.path)
            return await self._exchange(request)

    @asynccontextmanager
    async def _place(self) -> AsyncIterator[None]:
        """One of the places for requests at the same time, and no endless wait for it."""
        if self._slots is None:
            yield
            return
        try:
            async with asyncio.timeout(pace.MAX_WAIT_SEC):
                await self._slots.acquire()
        except TimeoutError:
            raise RateLimitError(retry_after_sec=pace.MAX_WAIT_SEC) from None
        try:
            yield
        finally:
            self._slots.release()

    async def _exchange(self, request: _Request) -> httpx.Response:
        method, path = request.method, request.path
        started = time.perf_counter()
        status = "error"
        try:
            async with self._whole_request():
                response = await self._http.request(
                    method, path, params=request.params, json=request.json
                )
            status = str(response.status_code)
            return response
        finally:
            log.info(
                "hubspot %s %s status=%s latency_ms=%d",
                method,
                _path_template(path),
                status,
                (time.perf_counter() - started) * 1000,
            )

    @asynccontextmanager
    async def _whole_request(self) -> AsyncIterator[None]:
        """Too long is the same as a lost answer. Cancelling from outside stays what it is."""
        try:
            async with asyncio.timeout(self._total_sec):
                yield
        except TimeoutError:
            raise httpx.ReadTimeout("the whole answer took too long") from None

    def _backoff(self, attempt: int, retry_after: str | None) -> float:
        if retry_after is not None:
            try:
                wait = float(retry_after)
            except ValueError:
                wait = -1.0
            if wait >= 0:  # honour Retry-After, plus a little jitter
                jitter = random.uniform(0, min(0.25, wait / 4))  # noqa: S311 - not crypto
                return float(min(wait + jitter, self._max_wait))
        base: float = min(0.25 * (2 ** (attempt - 1)), self._max_wait)
        return float(base + random.uniform(0, base / 4))  # noqa: S311 - jitter, not crypto

    @staticmethod
    def _result(response: httpx.Response) -> Any:
        code = response.status_code
        if code == 204:
            return None
        if 200 <= code < 300:
            return response.json()
        HubSpotClient._raise_for(response)
        if code in (400, 409, 422):
            raise ValidationAdapterError(
                f"hubspot rejected the request ({code}){refusal_names(response)}"
            )
        raise TransientNetworkError(f"hubspot error {code}")

    @staticmethod
    def _raise_for(response: httpx.Response) -> None:
        """The errors that need no look at the body."""
        code = response.status_code
        if code == 429:
            raise RateLimitError(retry_after_sec=_retry_after(response))
        if code in (401, 403):
            raise AuthError(f"hubspot refused the request ({code})")
        if code == 404:
            raise NotFoundError("hubspot object not found")


async def _file_bytes(response: httpx.Response) -> AsyncIterator[bytes]:
    """The body unchanged. A compressed answer is refused: unpacking it could need any amount of
    memory before the caller's limit is asked."""
    HubSpotClient._raise_for(response)
    if response.status_code != 200:
        raise TransientNetworkError(f"hubspot error {response.status_code}")
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise ValidationAdapterError("the file arrived in a compressed answer")
    async for chunk in response.aiter_bytes(CHUNK_BYTES):
        yield chunk
