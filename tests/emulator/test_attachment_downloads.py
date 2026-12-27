"""H-13: downloading an attachment, and what a redirect may and may not do."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
from conftest import Wired, wire
from saf_adapter_sdk import (
    AdapterError,
    AuthError,
    NotFoundError,
    RateLimitError,
    TransientNetworkError,
    ValidationAdapterError,
)

from saf_adapter_hs.adapter import HubSpotAdapter
from saf_adapter_hs.client import HubSpotClient
from saf_adapter_hs.config import HubSpotSettings
from saf_adapter_hs.downloads import next_url

CONTENT = bytes(range(256)) * 1000
BASE = "https://api.hubapi.com"
KEY = "Bearer FAKE_KEY"
FILE_HOST = "https://12345.fs1.hubspotusercontent-na1.net"
Handler = Callable[[httpx.Request], httpx.Response]


async def content(adapter: HubSpotAdapter, file_id: str = "7") -> bytes:
    stream = await adapter.download_attachment_stream(file_id)
    assert stream is not None
    return b"".join([chunk async for chunk in stream])


def on(w: Wired) -> Wired:
    w.adapter.settings = w.adapter.settings.model_copy(
        update={"attachment_downloads_enabled": True}
    )
    return w


def live_like(handler: Handler) -> HubSpotAdapter:
    """The real client with a key, on a made-up server."""
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url=BASE, headers={"Authorization": KEY}
    )
    return HubSpotAdapter(HubSpotSettings(attachment_downloads_enabled=True), HubSpotClient(http))


class Server:
    """Answers with ``locations`` one after the other, then with the file."""

    def __init__(self, *locations: str) -> None:
        self.locations = list(locations)
        self.seen: list[tuple[str, bool]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append((str(request.url), "Authorization" in request.headers))
        if self.locations:
            return httpx.Response(302, headers={"Location": self.locations.pop(0)})
        return httpx.Response(200, content=CONTENT)


def test_off_by_default_no_request() -> None:
    w = wire()
    file_id = w.emulator.add_file("client.log", CONTENT)
    assert asyncio.run(w.adapter.download_attachment_stream(str(file_id))) is None
    assert not [p for _, p in w.emulator.requests if p.startswith("/files/")]


@pytest.mark.parametrize("location", [None, FILE_HOST + "/hubfs/{id}?Signature=abc"])
def test_a_file_arrives_complete_from_the_emulator(location: str | None) -> None:
    w = on(wire())
    w.emulator.download_location = location
    file_id = w.emulator.add_file("client.log", CONTENT)
    assert asyncio.run(content(w.adapter, str(file_id))) == CONTENT


def test_a_missing_or_deleted_file() -> None:
    w = on(wire())
    file_id = w.emulator.create("files", {"name": "x"})  # details without contents
    for missing in (str(file_id), "999999"):
        with pytest.raises(NotFoundError):
            asyncio.run(content(w.adapter, missing))


@pytest.mark.parametrize("odd", ["conf_missing", "7/../8", "7?x=1", "", "\u0667", "7\n"])
def test_only_a_number_becomes_part_of_an_address(odd: str) -> None:
    server = Server()
    with pytest.raises(NotFoundError):
        asyncio.run(content(live_like(server), odd))
    assert server.seen == []


def test_the_key_goes_to_the_api_only() -> None:
    server = Server(f"{FILE_HOST}/hubfs/7?Signature=abc", f"{FILE_HOST}/b", f"{BASE}/back")
    assert asyncio.run(content(live_like(server))) == CONTENT
    assert server.seen == [
        (f"{BASE}/files/v3/files/7/download", True),
        (f"{FILE_HOST}/hubfs/7?Signature=abc", False),
        (f"{FILE_HOST}/b", False),
        (f"{BASE}/back", False),  # it left the API once, so the key is gone
    ]


def test_a_redirect_within_the_api_keeps_the_key() -> None:
    server = Server("/files/v3/files/7/other")
    assert asyncio.run(content(live_like(server))) == CONTENT
    assert server.seen[1] == (f"{BASE}/files/v3/files/7/other", True)


@pytest.mark.parametrize(
    "location",
    [
        "https://files.example.com/x",
        "http://12345.fs1.hubspotusercontent-na1.net/x",
        "https://12345.fs1.hubspotusercontent-na1.net:8443/x",
        "https://user:pw@12345.fs1.hubspotusercontent-na1.net/x",
        "https://hubspotusercontent-na1.net.example.com/x",
        "https://xhubspotusercontent-na1.net/x",
        "https://hubspotusercontent-na1.net@example.com/x",
        "https://127.0.0.1/x",
        "https://[::1]/x",
        "https://169.254.169.254/latest/meta-data",
        "https://localhost/x",
        "//example.com/x",
        "http://api.hubapi.com/x",
        "https://api.hubapi.com:444/x",
        "https://user:pw@api.hubapi.com/x",
        "file:///etc/passwd",
        "https://[bad",
        "",
    ],
)
def test_a_redirect_elsewhere_is_refused(location: str) -> None:
    server = Server(location)
    with pytest.raises(ValidationAdapterError) as caught:
        asyncio.run(content(live_like(server)))
    assert len(server.seen) == 1
    assert not location or location not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None or caught.value.__suppress_context__


UNREADABLE = ["https://files.example.com:jane/x", "https://" + "a" * 70_000]


@pytest.mark.parametrize("location", UNREADABLE, ids=["port", "length"])
def test_a_redirect_to_an_unreadable_address_is_refused(location: str) -> None:
    """``httpx`` refuses it already; ``next_url`` would do so as well."""
    server = Server(location)
    with pytest.raises(TransientNetworkError) as early:
        asyncio.run(content(live_like(server)))
    base = httpx.URL(BASE)
    with pytest.raises(ValidationAdapterError) as late:
        next_url(base, location, base)
    assert len(server.seen) == 1
    for error in (early.value, late.value):
        assert "jane" not in str(error)
        assert error.__cause__ is None and error.__suppress_context__


def test_endless_redirects_stop() -> None:
    server = Server(*[f"{FILE_HOST}/{n}" for n in range(50)])
    with pytest.raises(ValidationAdapterError, match="too often"):
        asyncio.run(content(live_like(server)))
    assert len(server.seen) == 4


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, AuthError),
        (403, AuthError),
        (404, NotFoundError),
        (429, RateLimitError),
        (400, TransientNetworkError),
        (500, TransientNetworkError),
        (204, TransientNetworkError),
        (206, TransientNetworkError),
    ],
)
def test_errors_are_typed_and_never_retried(status: int, error: type[AdapterError]) -> None:
    calls = 0

    def refuse(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, text="jane.doe@example.com")

    with pytest.raises(error) as caught:
        asyncio.run(content(live_like(refuse)))
    assert calls == 1 and "jane" not in str(caught.value)


def test_a_compressed_answer_is_refused() -> None:
    def packed(request: httpx.Request) -> httpx.Response:
        assert request.headers["Accept-Encoding"] == "identity"
        return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=Endless())

    with pytest.raises(ValidationAdapterError, match="compressed"):
        asyncio.run(content(live_like(packed)))


class Endless(httpx.AsyncByteStream):
    sent = 0
    closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while True:
            self.sent += 1000
            yield b"x" * 1000

    async def aclose(self) -> None:
        self.closed = True


def test_the_caller_can_stop_an_endless_answer() -> None:
    body = Endless()

    async def some() -> int:
        adapter = live_like(lambda _r: httpx.Response(200, stream=body))
        stream: Any = await adapter.download_attachment_stream("7")
        first = await anext(stream)
        await stream.aclose()
        return len(first)

    assert asyncio.run(some()) == 64 * 1024
    assert body.closed and body.sent < 100_000


def test_a_connection_that_breaks_is_a_network_error() -> None:
    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"x"
            raise httpx.ReadError("jane.doe@example.com")

    with pytest.raises(TransientNetworkError) as caught:
        asyncio.run(content(live_like(lambda _r: httpx.Response(200, stream=Broken()))))
    assert str(caught.value) == "the file download failed"


def test_no_address_reaches_the_log(caplog: pytest.LogCaptureFixture) -> None:
    """Also when the program that uses the adapter logs everything."""
    caplog.set_level(logging.DEBUG)
    for library in ("httpx", "httpcore"):
        caplog.set_level(logging.NOTSET, logger=library)
    server = Server(f"{FILE_HOST}/hubfs/jane-doe.log?Signature=abc")
    asyncio.run(content(live_like(server)))
    assert "status=200" in caplog.text and "status=302" in caplog.text
    for hidden in ("jane", "Signature", "hubspotusercontent", "FAKE_KEY"):
        assert hidden not in caplog.text


def test_a_failed_portal_check_blocks_the_download() -> None:
    async def refuse(_client: HubSpotClient) -> None:
        raise ValidationAdapterError("wrong portal")

    server = Server()
    http = httpx.AsyncClient(transport=httpx.MockTransport(server), base_url=BASE)
    settings = HubSpotSettings(attachment_downloads_enabled=True)
    adapter = HubSpotAdapter(settings, HubSpotClient(http, preflight=refuse))
    with pytest.raises(ValidationAdapterError, match="wrong portal"):
        asyncio.run(content(adapter))
    assert server.seen == []
