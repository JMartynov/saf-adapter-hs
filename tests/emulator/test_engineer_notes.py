"""H-10: markers of a ticket's notes, and the chat's note tool on the emulator (offline)."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from typing import Any

import pytest
from claude_e2e import state
from claude_e2e.models import AgentSpec
from conftest import wire
from saf_testkit import steps
from test_mcp_over_stdio import StdioMcp
from test_note_html import _bodies, _entry

HAS_SLOT = importlib.util.find_spec("saf_mcp_server.engineer_notes") is not None
needs_slot = pytest.mark.skipif(not HAS_SLOT, reason="needs support-agent-core with the note slot")


def test_h10_markers_of_all_notes_are_listed() -> None:
    w = wire()
    ticket = w.ticket("mini_02_plain")
    where = [("tickets", int(ticket))]
    asyncio.run(w.adapter.add_internal_note(ticket, "The oldest note.", "saf-1.eng.a"))
    for i in range(120):  # more than one page and more than the bundle shows
        w.emulator.create("notes", {"hs_note_body": f"A person's note {i}"}, where)
    asyncio.run(w.adapter.add_internal_note(ticket, "The newest note.", "saf-1"))
    assert asyncio.run(w.adapter.list_note_correlation_ids(ticket)) == ["saf-1", "saf-1.eng.a"]


@needs_slot
def test_h10_saved_notes_over_stdio(tmp_path: Path) -> None:
    seeded = state.seed_run(tmp_path / "run")
    ticket_id = seeded.tickets["e2e_scheduler"]
    config = state.agent_config(seeded, AgentSpec(prompts=["x"]), support_chat=True)
    client = StdioMcp(config, tmp_path / "server.log")
    client.initialize()

    def save(text: str, *facts: str) -> Any:
        bundle = client.call("read_ticket:messages", {"ticket_id": ticket_id})
        args = {"ticket_id": ticket_id, "correlation_id": bundle["correlation_id"], "text": text}
        return client.call(steps.FREE_NOTE, {**args, "engineer_facts": list(facts)})

    try:
        first = save("Cause: the scheduler was off.", "Confirmed by phone, ERR-7781")
        second = save("Fix: the scheduler was switched on.")
        again = save("Fix: the scheduler was switched on.")
    finally:
        client.close()
    assert [first["status"], second["status"], again["status"]] == ["WRITTEN"] * 3
    assert again["already_existed"] and again["note_id"] == second["note_id"]
    notes = state.snapshot(seeded).ticket("e2e_scheduler").notes
    assert len(notes) == 2
    assert (
        "Reported in the support chat, not verified:\n- Confirmed by phone, ERR-7781"
        in notes[0].body
    )


@pytest.mark.parametrize("added", ["<p>Bob: seen</p>", "<br>Bob: seen"])
def test_a_note_with_an_added_line_is_still_recognised_by_its_mark(added: str) -> None:
    """HubSpot shows a note on one line, and the mark is no longer at its end. The core then looks
    for the mark in the text of a note of our own account (core issue #128)."""
    own_notes = pytest.importorskip("saf_core.gateway.own_notes")
    if not hasattr(own_notes, "markers_in"):
        pytest.skip("needs a core that looks for the mark in the text")
    from saf_mcp_server.engineer_notes import EngineerNote
    from saf_mcp_server.service import own_note_search

    w = wire(bot_actor_ref="42")
    ticket = w.ticket("mini_02_plain")
    note, shorter = EngineerNote("Cause: DNS server down", ()), EngineerNote("Cause: DNS", ())
    marker = "saf-" + "a" * 32 + note.slot()
    written = asyncio.run(w.adapter.add_internal_note(ticket, note.body(), marker))
    [body] = [b for b in _bodies(w, ticket) if marker in b]
    w.emulator.update(int(str(written.note_id)), {"hs_note_body": body + added}, "CRM_UI")

    entry = _entry(w, ticket, str(written.note_id))
    assert entry.correlation_id is None and entry.is_agent_action
    assert own_notes.markers_in(entry.body) == {marker} and "\n" not in entry.body
    bundle = asyncio.run(w.adapter.get_ticket_bundle(ticket))

    def is_same(saved: EngineerNote) -> bool | None:
        search = own_note_search(bundle, "saf-new" + saved.slot(), saved.slot(), saved.body())
        return search.unmarked(entry.body)

    assert is_same(note) is True and is_same(shorter) is False
