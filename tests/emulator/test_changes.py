"""``pull_changes`` loses no ticket, whatever happens between two pages."""

from __future__ import annotations

import asyncio
import base64
import json
import random
from typing import Any

import httpx
import pytest
from conftest import Wired, wire
from saf_adapter_sdk import ValidationAdapterError

from saf_adapter_hs import changes

SEED = 20261230


@pytest.fixture
def helpdesk(monkeypatch: pytest.MonkeyPatch) -> Wired:
    monkeypatch.setattr(changes, "CHANGES_LIMIT", 2)
    return wire()


def _tickets(w: Wired) -> set[str]:
    rows = w.emulator.db.execute("SELECT id FROM objects WHERE type = 'tickets'")
    return {str(row[0]) for row in rows}


def _set_time(w: Wired, ticket: str, moment: int) -> None:
    w.emulator.db.execute("UPDATE objects SET updated_ms = ? WHERE id = ?", (moment, int(ticket)))


def _page(w: Wired, cursor: str | None) -> tuple[list[str], str, bool]:
    batch = asyncio.run(w.adapter.pull_changes(cursor))
    assert batch.next_cursor is not None
    return [item.ticket_id for item in batch.items], batch.next_cursor, batch.has_more


def _sweep(w: Wired, cursor: str | None = None) -> tuple[list[str], str]:
    seen: list[str] = []
    for _ in range(200):
        items, cursor, more = _page(w, cursor)
        seen += items
        if not more:
            return seen, cursor
    raise AssertionError("no end")


def _cursor(**data: Any) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode()


def test_a_quiet_list_holds_every_ticket_once(helpdesk: Wired) -> None:
    seen, _ = _sweep(helpdesk)
    assert len(seen) == len(set(seen)) and set(seen) == _tickets(helpdesk)


def test_many_tickets_of_one_moment(helpdesk: Wired) -> None:
    """More than a page, with numbers of different length, between two other moments."""
    for number in range(9):
        helpdesk.emulator.create("tickets", {"subject": f"Synthetic {number}"})
    order = sorted(_tickets(helpdesk), key=int)
    for ticket in order:
        _set_time(helpdesk, ticket, 5_000)
    _set_time(helpdesk, order[0], 4_999)
    _set_time(helpdesk, order[-1], 5_001)
    seen, _ = _sweep(helpdesk)
    assert seen == order


@pytest.mark.parametrize("round_number", range(25))
def test_random_changes_between_the_pages_lose_nothing(helpdesk: Wired, round_number: int) -> None:
    chance = random.Random(SEED + round_number)  # noqa: S311 - a test, repeatable
    tickets = sorted(_tickets(helpdesk), key=int)
    for ticket in tickets:
        _set_time(helpdesk, ticket, 5_000 + chance.randrange(3))
    seen: dict[str, str] = {}
    cursor, more, changed = None, True, 0
    while more:
        batch = asyncio.run(helpdesk.adapter.pull_changes(cursor))
        seen |= {item.ticket_id: item.version_token for item in batch.items}
        cursor, more = batch.next_cursor, batch.has_more
        if more and changed < 10:
            helpdesk.emulator.touch(int(chance.choice(tickets)))
            changed += 1
    now = {t: asyncio.run(helpdesk.adapter.get_ticket_version(t)) for t in tickets}
    assert changed and seen == now


def test_a_change_that_the_index_shows_late_comes_with_the_next_call(
    helpdesk: Wired, monkeypatch: pytest.MonkeyPatch
) -> None:
    late, other = sorted(_tickets(helpdesk), key=int)[:2]
    now = changes._now_ms()
    search = helpdesk.emulator._route_search
    hidden = True

    def without_late(request: httpx.Request, body: Any, **params: str) -> httpx.Response:
        answer: httpx.Response = search(request, body, **params)
        found = answer.json()
        if hidden:
            found["results"] = [r for r in found["results"] if r["id"] != late]
        return httpx.Response(200, json=found)

    monkeypatch.setattr(helpdesk.emulator, "_route_search", without_late)
    _set_time(helpdesk, late, now - 5_000)
    _set_time(helpdesk, other, now)
    first, cursor = _sweep(helpdesk)
    hidden = False
    then, _ = _sweep(helpdesk, cursor)
    assert late not in first and late in then


def test_waiting_calls_do_not_go_back_further_each_time(helpdesk: Wired) -> None:
    for ticket in _tickets(helpdesk):
        _set_time(helpdesk, ticket, 1_000_000)
    _, cursor = _sweep(helpdesk)
    _, second = _sweep(helpdesk, cursor)
    _, third = _sweep(helpdesk, second)
    assert cursor == second == third
    for ticket in _tickets(helpdesk):
        _set_time(helpdesk, ticket, 1)  # nothing is left after the cursor
    assert _sweep(helpdesk, cursor) == ([], cursor)


def test_a_cursor_of_an_older_version_starts_again_at_its_time(helpdesk: Wired) -> None:
    old = _cursor(since=0, after="4")
    assert set(_sweep(helpdesk, old)[0]) == _tickets(helpdesk)


@pytest.mark.parametrize(
    "cursor",
    [
        "%%%",
        _cursor(since="1"),
        _cursor(since=-1),
        _cursor(since=True),
        _cursor(since=1, ticket="x"),
    ]
    + [base64.urlsafe_b64encode(b"[]").decode(), base64.urlsafe_b64encode(b"\xff").decode()],
)
def test_a_broken_cursor_is_refused_without_a_request(helpdesk: Wired, cursor: str) -> None:
    helpdesk.emulator.requests.clear()
    with pytest.raises(ValidationAdapterError, match="invalid pull_changes cursor"):
        _page(helpdesk, cursor)
    assert not helpdesk.emulator.requests
