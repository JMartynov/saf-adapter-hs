"""HubSpot's limit of 100 requests in ten seconds: a list of tickets stays below it, and a 429
waits until the window is over. Found in a live run with twelve tickets."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import httpx
import pytest
from saf_adapter_sdk import RateLimitError

from saf_adapter_hs.client import HubSpotClient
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
