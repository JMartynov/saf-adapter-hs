"""HubSpot's limit of 100 requests in ten seconds: a list of tickets stays below it, and a 429
waits until the window is over. Found in a live run with twelve tickets."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import yaml
from pydantic import ValidationError
from saf_adapter_sdk import RateLimitError, RateLimitProfile, ValidationAdapterError

from saf_adapter_hs.adapter import HubSpotAdapter, create_adapter
from saf_adapter_hs.client import HubSpotClient
from saf_adapter_hs.config import SandboxConfig
from saf_adapter_hs.pace import RequestPace

WINDOW = {"X-HubSpot-RateLimit-Interval-Milliseconds": "10000"}


class Clock:
    def __init__(self) -> None:
        self.now = 100.0
        self.slept: list[float] = []

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def _client(answer: Callable[[httpx.Request], httpx.Response], clock: Clock) -> HubSpotClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="https://x.test")
    return HubSpotClient(http, sleep=clock.sleep)


def test_no_ten_seconds_hold_more_than_eighty_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    monkeypatch.setattr("saf_adapter_hs.client.RequestPace", lambda: RequestPace(lambda: clock.now))
    sent: list[float] = []

    def answer(_: httpx.Request) -> httpx.Response:
        sent.append(clock.now)
        return httpx.Response(200, json={})

    async def run() -> None:
        client = _client(answer, clock)
        for _ in range(200):
            await client.read("GET", "/crm/v3/objects/tickets/1")

    asyncio.run(run())
    assert len(sent) == 200
    assert max(sum(1 for t in sent if s <= t < s + 10) for s in sent) == 80


def test_a_refusal_without_a_time_waits_until_the_window_is_over() -> None:
    clock = Clock()

    def answer(_: httpx.Request) -> httpx.Response:
        if clock.now < 110:
            return httpx.Response(429, headers=WINDOW, json={})
        return httpx.Response(200, json={"ok": True})

    assert asyncio.run(_client(answer, clock).read("GET", "/x")) == {"ok": True}
    assert len(clock.slept) == 2 and sum(clock.slept) < 15


def test_a_limit_that_stays_is_still_reported() -> None:
    clock = Clock()
    client = _client(lambda _: httpx.Response(429, headers=WINDOW, json={}), clock)
    with pytest.raises(RateLimitError) as refused:
        asyncio.run(client.read("GET", "/x"))
    assert refused.value.retry_after_sec == 10  # the whole window, for whoever tries again


def test_a_booked_write_does_not_wait_again(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    monkeypatch.setattr("saf_adapter_hs.client.RequestPace", lambda: RequestPace(lambda: clock.now))
    client = _client(lambda _: httpx.Response(200, json={}), clock)

    async def run() -> None:
        for _ in range(80):
            await client.read("GET", "/x")
        await client.book_write()
        assert clock.slept == [10.0]
        await client.write_booked("POST", "/x", json={})
        assert clock.slept == [10.0] and client.write_requests == 1

    asyncio.run(run())


def test_a_wait_of_more_than_thirty_seconds_is_an_error() -> None:
    pace = RequestPace(lambda: 100.0)
    waits = [pace.reserve() for _ in range(4 * 80)]
    assert max(waits) == 30.0
    for _ in range(2):  # nothing is booked by a refusal
        with pytest.raises(RateLimitError) as refused:
            pace.reserve()
        assert refused.value.retry_after_sec == 40.0


# ------------------------------------------------------------------ the setting ``rate_limit``


def _limited(count: int, window: int = 10, at_once: int = 5) -> RateLimitProfile:
    return RateLimitProfile(
        requests_per_window=count, window_sec=window, max_concurrent_requests=at_once
    )


def test_a_lower_setting_slows_the_client_down() -> None:
    clock, sent = Clock(), []

    def answer(_: httpx.Request) -> httpx.Response:
        sent.append(clock.now)
        return httpx.Response(200, json={})

    async def run() -> None:
        http = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="https://x.test")
        client = HubSpotClient(
            http, sleep=clock.sleep, rate_limit=_limited(7), clock=lambda: clock.now
        )
        for _ in range(10):
            await client.read("GET", "/x")
            await client.write("POST", "/x", json={})

    asyncio.run(run())
    assert len(sent) == 20
    assert max(sum(1 for t in sent if s <= t < s + 10) for s in sent) == 7


def test_nobody_waits_without_end_for_a_free_place(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("saf_adapter_hs.pace.MAX_WAIT_SEC", 0.05)

    async def slow(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.5)
        return httpx.Response(200, json={})

    async def run() -> None:
        http = httpx.AsyncClient(transport=httpx.MockTransport(slow), base_url="https://x.test")
        client = HubSpotClient(http, rate_limit=_limited(50, at_once=1))
        reads = [client.read("GET", "/x") for _ in range(3)]
        first, *others = await asyncio.gather(*reads, return_exceptions=True)
        assert first == {} and all(isinstance(e, RateLimitError) for e in others)
        assert await client.read("GET", "/x") == {}  # the place is free again

    asyncio.run(run())


def test_a_wrong_sandbox_file_gives_an_error_without_its_content(tmp_path: Path) -> None:
    file = tmp_path / "sandbox.yaml"
    data = {"rate_limit": _limited(150).model_dump(), "portal_guard": {"secret_part": "123"}}
    file.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ValidationAdapterError, match="invalid hubspot sandbox file") as error:
        SandboxConfig.load(file)
    assert "123" not in str(error.value) and error.value.__suppress_context__


def test_no_more_requests_than_configured_run_at_the_same_time() -> None:
    running, most = 0, 0

    async def answer(_: httpx.Request) -> httpx.Response:
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.01)
        running -= 1
        return httpx.Response(200, json={})

    async def run() -> None:
        http = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="https://x.test")
        client = HubSpotClient(http, rate_limit=_limited(100, at_once=2))
        await asyncio.gather(*(client.read("GET", "/x") for _ in range(8)))

    asyncio.run(run())
    assert most == 2


LIVE_CLIENTS: dict[str, object] = {
    "mode": "live",
    "customer_replies": {"sender_actor_id": "A-1", "hold_property": "hold"},
    "field_changes": {"fields": ["priority"]},
}


def _live(monkeypatch: pytest.MonkeyPatch, **settings: object) -> HubSpotAdapter:
    for name in ("HUBSPOT_SANDBOX_TOKEN", "HUBSPOT_REPLY_TOKEN", "HUBSPOT_CHANGE_TOKEN"):
        monkeypatch.setenv(name, "fake")
    return create_adapter({**LIVE_CLIENTS, **settings})


def _paces(adapter: HubSpotAdapter) -> set[tuple[int | None, float]]:
    clients = (adapter.client, adapter._sending_client(), adapter._changing_client())
    paces = [client._requests for client in clients]
    return {(pace._starts.maxlen, pace._window) for pace in paces if pace is not None}


@pytest.mark.parametrize("place", ["settings", "sandbox file"])
def test_the_setting_reaches_every_live_client_and_the_core(
    place: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    limit = _limited(7).model_dump()
    config = tmp_path / "sandbox.yaml"
    config.write_text(yaml.safe_dump({"rate_limit": limit}), encoding="utf-8")
    where = {"rate_limit": limit} if place == "settings" else {"sandbox_config": str(config)}
    adapter = _live(monkeypatch, **where)
    assert _paces(adapter) == {(7, 10)}
    assert asyncio.run(adapter.get_capabilities()).rate_limit_profile == _limited(7)


def test_without_the_setting_nothing_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("saf_adapter_hs.client.RequestPace", RequestPace)
    adapter = _live(monkeypatch)
    assert _paces(adapter) == {(80, 10.0)} and adapter.client._slots is None
    assert asyncio.run(adapter.get_capabilities()).rate_limit_profile == _limited(50)


@pytest.mark.parametrize(
    ("count", "window", "allowed"),
    [(100, 10, True), (101, 10, False), (10, 1, True), (11, 1, False), (100, 60, True)]
    + [(101, 60, False), (34, 4, False), (33, 4, True)],
)
def test_more_than_hubspot_allows_is_refused(
    count: int, window: int, allowed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    setting = {"rate_limit": _limited(count, window).model_dump()}
    if allowed:
        assert _live(monkeypatch, **setting)
        return
    with pytest.raises(ValidationAdapterError, match="rate_limit allows more than HubSpot"):
        _live(monkeypatch, **setting)
    with pytest.raises(ValidationError, match="rate_limit allows more than HubSpot"):
        SandboxConfig.model_validate(setting)
