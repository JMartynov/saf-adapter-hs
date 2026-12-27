"""The note markers the smoke test knows are those the installed core really writes.

The core exports no rule for them. So the real MCP server writes every kind of note that ends in a
suffix here, on the emulator: hand-overs, plans and warnings. The smoke test reads the server's own
database. A new form of a marker fails here, not in a cleanup that leaves its note behind.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, get_args

import pytest
from claude_e2e import state
from claude_e2e.models import AgentSpec
from saf_mcp_server import tools_handover as handover
from smoke.manifest import Run
from smoke.ownership import Ownership
from smoke.portal import NoteView
from smoke.writes import Writes, expect_sent, only_own_tickets, read_writes
from test_mcp_over_stdio import StdioMcp

ORDINARY = "e2e_scheduler"
STOPPED = "e2e_refund_transfer"  # a stop topic: every note of the model becomes a warning
#: The second sentence names an error code that no tool returned, so the note leaves it out.
BUNDLES: tuple[dict[str, str], ...] = (
    {},
    {"summary": "The customer asks for a call."},
    {"summary": "The customer asks for a call. The log shows ERR-99871."},
)
PROPOSAL = {"draft": {"text": "We check it."}}


class Server:
    """Calls the write tools; each call must write its own note."""

    def __init__(self, client: StdioMcp) -> None:
        self.client = client

    def hand_over(self, ticket: str) -> None:
        first, *others = get_args(handover.HitlReason)
        for reason, bundle in [*((r, {}) for r in others), *((first, b) for b in BUNDLES)]:
            self._write(
                "write_note:handover", ticket_id=ticket, content={"reason": reason, **bundle}
            )

    def plan_and_propose(self, ticket: str) -> None:
        bundle = self.client.call("read_ticket:messages", {"ticket_id": ticket})
        where = {"ticket_id": ticket, "correlation_id": bundle["correlation_id"]}
        self._write("write_note:second_level", **where, content={"priority_ref": "HIGH"})
        self._write("write_note:draft", **where, content=PROPOSAL)

    def _write(self, tool: str, **args: Any) -> None:
        out = self.client.call(tool, args)
        assert out["note_id"] and not out["already_existed"], out


@pytest.fixture(scope="module")
def written(tmp_path_factory: pytest.TempPathFactory) -> tuple[dict[str, str], Writes]:
    """The two tickets, and what the server's database says after every kind of note."""
    folder = tmp_path_factory.mktemp("server")
    seeded = state.seed_run(folder / "run")
    tickets = {name: seeded.tickets[name] for name in (ORDINARY, STOPPED)}
    agent = AgentSpec(prompts=["x"])
    config = state.agent_config(seeded, agent)
    client = StdioMcp(config, folder / "server.log")
    client.initialize()
    try:
        Server(client).hand_over(tickets[ORDINARY])
        for ticket in tickets.values():
            Server(client).plan_and_propose(ticket)
    finally:
        client.close()
    return tickets, read_writes(config.parent / f"saf_mcp.{agent.name}.sqlite")


def test_every_kind_of_note_was_written(written: tuple[dict[str, str], Writes]) -> None:
    """Otherwise the other tests would prove less than they say."""
    tickets, writes = written
    suffixes = {t: [_suffix(n.marker) for n in writes.on([t])] for t in tickets.values()}
    others = len(get_args(handover.HitlReason)) - 1
    ordinary, stopped = suffixes[tickets[ORDINARY]], suffixes[tickets[STOPPED]]
    assert len([s for s in ordinary if s.startswith(handover.SLOT)]) == others + len(BUNDLES)
    assert len([s for s in ordinary if s.endswith(handover.PART)]) == 1
    assert len(ordinary) == others + len(BUNDLES) + 2 and "" in ordinary  # the plan, the proposal
    assert len(set(stopped)) == 2 and "" not in stopped  # two warnings


def test_the_ticket_of_every_note_is_known(written: tuple[dict[str, str], Writes]) -> None:
    tickets, writes = written
    assert writes.tickets == set(tickets.values())
    assert {note.ticket_id for note in writes.notes} == set(tickets.values())


def test_the_notes_belong_to_their_run_and_to_no_other(
    written: tuple[dict[str, str], Writes], tmp_path: Path
) -> None:
    tickets, writes = written
    run = Run.start(tmp_path, "emulator", "1")
    for ticket in tickets.values():
        run.created("tickets", ticket)
    only_own_tickets(run, writes)
    expect_sent(run, writes, True)
    owner = Ownership(None, run.record)  # type: ignore[arg-type] # no portal is needed to compare
    views = [NoteView("1", f"x [ref:{note.marker}]") for note in writes.notes]
    run.record.markers = sorted({_base(note.marker) for note in writes.notes})
    assert len(run.record.markers) == 2 and all(map(owner.wrote, views))
    run.record.markers = ["saf-" + "1" * 32]
    assert not any(map(owner.wrote, views))


def _base(marker: str) -> str:
    return marker.split(".")[0]


def _suffix(marker: str) -> str:
    return marker.removeprefix(_base(marker))
