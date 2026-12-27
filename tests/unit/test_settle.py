"""The version after our own note on the real HubSpot (live run of 2026-12-24)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from saf_adapter_sdk import StaleContextError, TransientNetworkError

from saf_adapter_hs import mapper, settle
from saf_adapter_hs.adapter import HubSpotAdapter
from saf_adapter_hs.client import HubSpotClient
from saf_adapter_hs.config import parse_settings

T0, T1, T2 = (f"2026-12-24T17:{t}Z" for t in ("12:22.618", "19:53.523", "19:54.100"))
NOTE = "563945432302"


def ticket(version: str, activity: str = "0-49-1", **changed: str) -> dict[str, Any]:
    props = {"hs_lastmodifieddate": version, settle.LAST_ACTIVITY: activity}
    return {"id": "7", "properties": {**props, "hs_pipeline_stage": "1", **changed}}


OURS = f"0-46-{NOTE}"
BEFORE = ticket(T0)


def settled(*reads: dict[str, Any] | Exception) -> tuple[str, int]:
    """The version for these answers (the last one repeats) and the number of pauses."""
    queue, pauses = list(reads), []

    async def read() -> dict[str, Any]:
        found = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(found, Exception):
            raise found
        return found

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)

    version = asyncio.run(settle.settled_version(settle.Portal(read, sleep), BEFORE, NOTE))
    return version, len(pauses)


def v(text: str) -> str:
    return mapper.version_of(ticket(text))


def test_the_late_recalculation_of_our_note_is_ours() -> None:
    assert settled(BEFORE, BEFORE, ticket(T1, OURS)) == (v(T1), 3)


def test_a_recalculation_in_two_steps_is_waited_for() -> None:
    assert settled(ticket(T0, OURS), ticket(T1, OURS), ticket(T2, OURS))[0] == v(T2)


@pytest.mark.parametrize(
    "changed",
    [
        {"hs_pipeline_stage": "3"},
        {"hubspot_owner_id": "9"},
        {"hs_ticket_priority": "HIGH"},
        {"subject": "other"},
    ],
)
def test_a_persons_change_is_never_ours(changed: dict[str, str]) -> None:
    assert settled(BEFORE, ticket(T1, OURS, **changed))[0] == v(T0)


def test_another_last_activity_is_not_ours() -> None:
    assert settled(ticket(T1, "0-46-999")) == (v(T0), settle.READS)


def test_no_change_and_errors_keep_the_old_version() -> None:
    assert settled(BEFORE) == (v(T0), settle.READS)
    assert settled(TransientNetworkError("x"))[0] == v(T0)


def test_without_the_activity_property_nothing_is_waited_for() -> None:
    async def never(*_: object) -> dict[str, Any]:
        raise AssertionError("no request and no pause")

    before = {"properties": {"hs_lastmodifieddate": T0}}
    found = settle.settled_version(settle.Portal(never, never), before, NOTE)  # type: ignore[arg-type]
    assert asyncio.run(found) == v(T0)


class Portal:
    """Answers like the test portal: the note is there at once, the ticket changes later."""

    def __init__(self, moved_before_note: bool = False) -> None:
        self.reads_after_note, self.body, self.posts = 0, "", 0
        self.moved = moved_before_note

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path.endswith("/objects/notes"):
            self.posts += 1
            self.body = json.loads(request.content)["properties"]["hs_note_body"]
            return httpx.Response(201, json={"id": NOTE})
        if path.endswith("/associations/notes"):
            found = [{"toObjectId": NOTE}] if self.posts else []
            return httpx.Response(200, json={"results": found})
        if path.endswith("/notes/batch/read"):
            props = {"hs_note_body": self.body, "hs_timestamp": T1, "hs_createdate": T1}
            return httpx.Response(200, json={"results": [{"id": NOTE, "properties": props}]})
        if self.posts:
            self.reads_after_note += 1
            return httpx.Response(
                200, json=ticket(T1, OURS) if self.reads_after_note > 2 else BEFORE
            )
        full = settle.LAST_ACTIVITY in str(request.url)
        return httpx.Response(200, json=ticket(T1) if self.moved and full else BEFORE)


def live_adapter(portal: Portal, monkeypatch: pytest.MonkeyPatch) -> HubSpotAdapter:
    async def sleep(_: float) -> None:
        return None

    http = httpx.AsyncClient(transport=httpx.MockTransport(portal), base_url="https://x.test")
    adapter = HubSpotAdapter(parse_settings({"mode": "emulator"}), HubSpotClient(http, sleep=sleep))
    adapter.settings = adapter.settings.model_copy(update={"mode": "live"})
    monkeypatch.setattr(adapter, "_type_id", lambda name: 228)
    return adapter


def test_a_live_note_returns_the_version_after_the_recalculation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = live_adapter(Portal(), monkeypatch)
    result = asyncio.run(adapter.add_internal_note("7", "text", "saf-" + "a" * 32, v(T0)))
    assert result.ok and result.new_version == v(T1)


def test_a_change_between_check_and_note_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    portal = Portal(moved_before_note=True)
    adapter = live_adapter(portal, monkeypatch)
    with pytest.raises(StaleContextError):
        asyncio.run(adapter.add_internal_note("7", "text", "saf-" + "a" * 32, v(T0)))
    assert portal.posts == 0


def test_the_whole_wait_has_an_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settle, "LIMIT_SEC", 0.05)

    async def slow() -> dict[str, Any]:
        await asyncio.sleep(60)
        return ticket(T1, OURS)

    portal = settle.Portal(slow, asyncio.sleep)
    assert asyncio.run(settle.settled_version(portal, BEFORE, NOTE)) == v(T0)
