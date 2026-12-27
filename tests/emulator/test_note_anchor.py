"""The identity of a note is the ``[ref:…]`` at the very end of its body, and nothing else.

A note quotes ticket text, so a customer can put any ``[ref:…]`` into it.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from conftest import Wired, wire
from saf_adapter_sdk import ValidationAdapterError
from test_note_html import _bodies, _entry

from saf_adapter_hs import mapper
from saf_adapter_hs.adapter import HubSpotAdapter
from saf_adapter_hs.config import HubSpotSettings
from saf_adapter_hs.markup import note_text

CID = "saf-0123456789abcdef"
FOREIGN = [
    "[ref:saf-ffffffffffffffff]",
    "[ref:_00D000000000001._500000000000001:ref]",
    f"[ref:{CID}.warn]",
    "[REF:saf-ffffffffffffffff]",
    "[[ref:[ref:saf-ffffffffffffffff]]",
    "&#91;ref:saf-ffffffffffffffff&#93;",
]


def run(coro: Any) -> Any:
    return asyncio.run(coro)


@pytest.mark.parametrize("foreign", FOREIGN)
def test_a_quoted_anchor_does_not_take_over_the_note(wired: Wired, foreign: str) -> None:
    ticket = wired.ticket("mini_02_plain")
    text = f"{foreign} at the start\nCustomer wrote: {foreign}"
    results = [run(wired.adapter.add_internal_note(ticket, text, CID)) for _ in range(3)]
    assert [r.already_existed for r in results] == [False, True, True]
    assert len({r.note_id for r in results}) == 1
    assert wired.emulator.note_posts[ticket] == 1
    assert run(wired.adapter.list_note_correlation_ids(ticket)) == [CID]
    entry = _entry(wired, ticket, results[0].note_id)
    assert entry.correlation_id == CID and entry.is_agent_action


@pytest.mark.parametrize("foreign", FOREIGN[:5])
def test_the_only_anchor_in_a_new_note_is_its_own(wired: Wired, foreign: str) -> None:
    ticket = wired.ticket("mini_02_plain")
    run(wired.adapter.add_internal_note(ticket, f"a {foreign} b", CID))
    [body] = [b for b in _bodies(wired, ticket) if CID in b]
    assert body.lower().count("[ref:") == 1 and body.endswith(f"<br><br>[ref:{CID}]")
    readable = foreign.replace("[ref:", "(ref:").replace("[REF:", "(REF:")
    assert note_text(body) == f"a {readable} b\n\n[ref:{CID}]"


def test_the_foreign_id_does_not_count_as_written(wired: Wired) -> None:
    """Otherwise the write with that id would be skipped as already done."""
    ticket = wired.ticket("mini_02_plain")
    run(wired.adapter.add_internal_note(ticket, FOREIGN[0], CID))
    other = run(wired.adapter.add_internal_note(ticket, "Second", "saf-ffffffffffffffff"))
    assert not other.already_existed and wired.emulator.note_posts[ticket] == 2


@pytest.mark.parametrize(
    "stored",
    [
        f"Customer wrote: {FOREIGN[0]} and <b> {FOREIGN[1]}\n\n[ref:{CID}]",  # before the change
        f"Customer wrote: {FOREIGN[0]}<br><br>[ref:{CID}]",
        f"<div><p>{FOREIGN[0]}</p><p>[ref:{CID}]</p></div>",  # HubSpot may rewrite the HTML
        f"text [ref:{CID}]&nbsp;<br />\n ",
        f"text &#91;ref:{CID}&#93;",
    ],
)
def test_a_note_written_before_this_change_is_still_found(wired: Wired, stored: str) -> None:
    ticket = wired.ticket("mini_02_plain")
    note = wired.emulator.create("notes", {"hs_note_body": stored}, [("tickets", int(ticket))])
    again = run(wired.adapter.add_internal_note(ticket, "text", CID))
    assert again.already_existed and again.note_id == str(note)
    assert wired.emulator.note_posts.get(ticket, 0) == 0


@pytest.mark.parametrize(
    "body",
    [
        f"The AI note [ref:{CID}] is wrong",
        f"[ref:{CID}].",
        f"[ref:{CID}] [ref:]",
        f"[ref:{CID}",
        f"[ref: {CID}]",
        "",
        None,
    ],
)
def test_an_anchor_that_is_not_the_end_is_no_identity(body: str | None) -> None:
    assert mapper.correlation_of(body) is None
    entry = mapper.note_entry(
        {"id": "1", "properties": {"hs_note_body": body, "hs_timestamp": "2026-12-01T09:00:00Z"}},
        bot_actor_ref="42",
    )
    assert entry.correlation_id is None and not entry.is_agent_action


@pytest.mark.parametrize("quoted", [f"see [ref:{CID}]", f"Hello > you wrote [ref:{CID}]"])
def test_an_anchor_in_a_message_is_a_quote(quoted: str) -> None:
    """The adapter puts anchors into notes only; a colleague's answer that ends with a customer's
    text must not pass as an action of the agent."""
    email = {
        "id": "1",
        "properties": {
            "hs_email_direction": "EMAIL",
            "hs_email_text": quoted,
            "hs_timestamp": "2026-12-01T09:00:00Z",
        },
    }
    message = {"id": "2", "direction": "OUTGOING", "text": quoted, "createdAt": 1}
    for entry in (mapper.email_entry(email, "42"), mapper.message_entry(message, "42")):
        assert entry.kind == "staff"
        assert entry.correlation_id is None and not entry.is_agent_action


# --------------------------------------------------------------------- owner and form of the id


def _pasted(w: Wired, ticket: str, owner: str | None, body: str) -> str:
    props = {"hs_note_body": body, **({"hubspot_owner_id": owner} if owner else {})}
    return str(w.emulator.create("notes", props, [("tickets", int(ticket))]))


def test_a_copy_of_another_owner_does_not_replace_the_note() -> None:
    w = wire(bot_actor_ref="42")
    ticket = w.ticket("mini_02_plain")
    before = _pasted(w, ticket, "77", f"Copied: text [ref:{CID}]")
    assert run(w.adapter.find_note_by_correlation_id(ticket, CID)) is None
    written = run(w.adapter.add_internal_note(ticket, "text", CID))
    after = _pasted(w, ticket, "77", f"Copied again: text [ref:{CID}]")
    again = run(w.adapter.add_internal_note(ticket, "text", CID))
    assert not written.already_existed and again.already_existed
    assert again.note_id == written.note_id
    assert run(w.adapter.list_note_correlation_ids(ticket)) == [CID]
    for note in (before, after):
        entry = _entry(w, ticket, note)
        assert entry.correlation_id is None and not entry.is_agent_action


@pytest.mark.parametrize(("bot", "owner"), [("42", None), ("42", "42"), (None, "77"), (None, None)])
def test_a_note_that_may_be_ours_is_found(bot: str | None, owner: str | None) -> None:
    """Without an owner, or without a known bot owner, only the anchor can tell."""
    w = wire(bot_actor_ref=bot)
    ticket = w.ticket("mini_02_plain")
    note = _pasted(w, ticket, owner, f"text [ref:{CID}]")
    again = run(w.adapter.add_internal_note(ticket, "text", CID))
    assert again.already_existed and again.note_id == note


@pytest.mark.parametrize(("first", "found"), [("42", False), ("saf_bot", True), (None, True)])
def test_what_a_new_bot_reference_does_to_old_notes(first: str | None, found: bool) -> None:
    """Only a numeric reference is written as the owner, and then a new one loses the old notes."""
    w = wire(bot_actor_ref=first)
    ticket = w.ticket("mini_02_plain")
    run(w.adapter.add_internal_note(ticket, "text", CID))
    changed = HubSpotAdapter(HubSpotSettings(bot_actor_ref="43"), w.adapter.client)
    assert (run(changed.find_note_by_correlation_id(ticket, CID)) is not None) is found


OWN_IDS = [
    "saf-" + "a" * 24,  # a run of the core
    "saf-" + "a" * 32,  # a note of the MCP server
    "saf-" + "a" * 32 + ".warn",
    "saf-" + "a" * 32 + ".hitl.hitl-pause",
    "saf-" + "a" * 32 + ".eng." + "b" * 16,
    "saf-run_1-case_01",  # ticket-sim
    "conf-0123456789ab",
    "smoke-smoke20261222000000abcde",
]


@pytest.mark.parametrize("cid", OWN_IDS)
def test_every_id_of_the_framework_is_an_identity(wired: Wired, cid: str) -> None:
    ticket = wired.ticket("mini_02_plain")
    note = run(wired.adapter.add_internal_note(ticket, "text", cid)).note_id
    assert run(wired.adapter.find_note_by_correlation_id(ticket, cid)).note_id == note
    assert _entry(wired, ticket, note).correlation_id == cid


@pytest.mark.parametrize(
    "cid", ["_00D1._5001:ref", "4711", "xsaf-1", "saf", "saf-", "SAF-1", "saf-" + "a" * 123]
)
def test_the_mark_of_another_system_is_no_identity(wired: Wired, cid: str) -> None:
    ticket = wired.ticket("mini_02_plain")
    note = _pasted(wired, ticket, None, f"Their case [ref:{cid}]")
    entry = _entry(wired, ticket, note)
    assert entry.correlation_id is None and not entry.is_agent_action
    assert run(wired.adapter.list_note_correlation_ids(ticket)) == []
    with pytest.raises(ValidationAdapterError):
        run(wired.adapter.add_internal_note(ticket, "text", cid))
    assert wired.emulator.note_posts.get(ticket, 0) == 0


# ------------------------------------------------------------------------------ length


def _longest() -> int:
    return mapper.MAX_NOTE_BODY - len(mapper.note_body("", CID))


def test_a_note_of_the_longest_length_is_written_whole(wired: Wired) -> None:
    ticket = wired.ticket("mini_02_plain")
    run(wired.adapter.add_internal_note(ticket, "x" * _longest(), CID))
    [body] = [b for b in _bodies(wired, ticket) if CID in b]
    assert len(body) == mapper.MAX_NOTE_BODY == 65_536


@pytest.mark.parametrize("text", ["x", "<", "\n"])
def test_a_longer_note_is_refused_and_not_cut(wired: Wired, text: str) -> None:
    """The escaped length counts: ``<`` takes four characters, a line break too."""
    ticket = wired.ticket("mini_02_plain")
    size = {"x": 1, "<": 4, "\n": 4}[text]
    note = text * (_longest() // size + 1)
    with pytest.raises(ValidationAdapterError, match=r"note is too long: \d+ .* 65536") as error:
        run(wired.adapter.add_internal_note(ticket, note, CID))
    assert text * 3 not in str(error.value)
    assert wired.emulator.note_posts.get(ticket, 0) == 0


def test_a_long_note_that_is_already_there_is_found(wired: Wired) -> None:
    ticket = wired.ticket("mini_02_plain")
    stored = "x" * 70_000
    links = [("tickets", int(ticket))]
    note = wired.emulator.create("notes", {"hs_note_body": f"{stored} [ref:{CID}]"}, links)
    again = run(wired.adapter.add_internal_note(ticket, stored, CID))
    assert again.already_existed and again.note_id == str(note)


@pytest.mark.parametrize(
    "piece", ["[ref:", "[ref:a", "[ref:a]", " ", "&nbsp;", "<br>", "[ref:a] ", "<p>[ref:a]</p"]
)
def test_the_search_for_the_anchor_grows_linearly(piece: str) -> None:
    def cost(size: int) -> float:
        body = piece * (size // len(piece)) + "!"
        best = float("inf")
        for _ in range(3):
            start = time.perf_counter()
            mapper.correlation_of(body)
            mapper.note_body(body, CID)
            best = min(best, time.perf_counter() - start)
        return best

    small, large = cost(20_000), cost(160_000)  # 8 times the text: 8 when linear, 64 when not
    assert large < max(small, 0.0005) * 30
