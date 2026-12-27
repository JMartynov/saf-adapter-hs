"""What the MCP server was asked to write, from its own database.

``workflow_runs`` gets a row for every write tool call once its ticket is open, before anything is
sent, and ``execution_ledger`` one for every note marker before the note is sent. Both are complete
when the server has ended, also for calls that the agent's output does not show. The ledger also
has a row for every customer reply; the audit trail names its ticket.

A call that the server refuses before it opens the ticket has no such row: the ticket is hidden or
missing, or it is not in ``mcp.test_ticket_allowlist``. The audit trail has it (``ticket_access``).
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Collection
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .manifest import Run
from .ownership import SERVER_SUFFIX
from .report import SmokeError

#: The server's code for a ticket that is not in ``mcp.test_ticket_allowlist`` (core #66).
NOT_IN_ALLOWLIST = "TICKET_NOT_IN_TEST_ALLOWLIST"
UNKNOWN = "unknown ticket"  # a note without its call: it may be on any ticket
#: The core's id of a customer reply (``ReplyDesk``); every other marker counts as a note.
REPLY_ID = re.compile(r"reply_[0-9a-f]{32}")


@dataclass(frozen=True)
class SentNote:
    """A note that was sent or may have been sent."""

    marker: str
    ticket_id: str
    note_id: str | None  # None: the server does not know its outcome


@dataclass(frozen=True)
class Writes:
    #: Every ticket that a write tool has opened, also when the server refused the write after that,
    #: and every ticket with a customer reply.
    tickets: frozenset[str] = frozenset()
    notes: tuple[SentNote, ...] = ()
    #: The ticket of each reply that was sent or may have been sent.
    replies: tuple[str, ...] = ()
    #: Tickets outside the test's list that a tool asked for, for reading too, with the tool.
    refused: tuple[str, ...] = ()

    def on(self, tickets: Collection[str]) -> list[SentNote]:
        return [n for n in self.notes if n.ticket_id in tickets]

    def elsewhere(self, tickets: Collection[str]) -> str:
        """The tickets outside ``tickets`` with what was sent, as text; empty when none."""
        return ", ".join(self._ticket(t) for t in sorted(self.tickets - set(tickets)))

    def _ticket(self, ticket_id: str) -> str:
        notes = [f"note {n.note_id or 'with unknown outcome'}" for n in self.on([ticket_id])]
        replies = ["a customer reply" for t in self.replies if t == ticket_id]
        return f"{ticket_id} ({', '.join(notes + replies) or 'no note was sent'})"


def read_writes(database: Path | None) -> Writes:
    """Call it only after the server has ended. No file: the server never started."""
    if database is None or not database.exists():
        return Writes()
    calls, rows, reply_tickets, refused = _rows(database)
    replies = tuple(reply_tickets.get(marker, UNKNOWN) for marker, _ in rows if _is_reply(marker))
    notes = _notes(calls, [row for row in rows if not _is_reply(row[0])])
    called = {str(ticket) for ticket, _ in calls}
    return Writes(
        frozenset(called | {n.ticket_id for n in notes} | set(replies)),
        tuple(notes),
        replies,
        refused,
    )


def _is_reply(marker: str) -> bool:
    return REPLY_ID.fullmatch(marker) is not None


def _notes(calls: list[tuple[str, str]], sent: list[tuple[str, str | None]]) -> list[SentNote]:
    # the trigger is mcp:<tool>:<marker>; a warning gets its suffix only later
    ticket_of = {_base(str(trigger).rsplit(":", 1)[-1]): str(ticket) for ticket, trigger in calls}
    return [SentNote(m, ticket_of.get(_base(m), UNKNOWN), ref) for m, ref in sent]


def _base(marker: str) -> str:
    return SERVER_SUFFIX.sub("", marker)


def _rows(
    database: Path,
) -> tuple[list[tuple[str, str]], list[tuple[str, str | None]], dict[str, str], tuple[str, ...]]:
    """(ticket, trigger) of every write call, (marker, result id) of everything that was sent, the
    ticket of every customer reply, and the tickets that the list of the test has refused."""
    try:
        with closing(sqlite3.connect(database)) as db:
            calls = db.execute("SELECT ticket_id, trigger_event_id FROM workflow_runs").fetchall()
            sent = db.execute(
                "SELECT correlation_id, external_result_ref FROM execution_ledger"
            ).fetchall()
            reply_tickets = _reply_tickets(db)
            refused = _refused_tickets(db)
    except (sqlite3.Error, ValueError, KeyError, TypeError):  # also a damaged audit record
        raise SmokeError(
            "the MCP server's database cannot be read, so it is not known where the agent wrote"
        ) from None
    return calls, [(str(marker), ref) for marker, ref in sent], reply_tickets, refused


def _reply_tickets(db: sqlite3.Connection) -> dict[str, str]:
    """From the audit trail. Without that table nothing is known, so a reply is on ``UNKNOWN``."""
    records = _audited(db, "customer_reply")
    return {str(r["correlation_id"]): str(r["ticket_id"]) for r in records if "correlation_id" in r}


def _refused_tickets(db: sqlite3.Connection) -> tuple[str, ...]:
    records = [r for r in _audited(db, "ticket_access") if r.get("error_code") == NOT_IN_ALLOWLIST]
    return tuple(sorted({f"{r['ticket_id']} ({r.get('tool', 'unknown tool')})" for r in records}))


def _audited(db: sqlite3.Connection, decision_type: str) -> list[dict[str, Any]]:
    table = "SELECT 1 FROM sqlite_master WHERE name = 'audit_trail_decisions'"
    if not db.execute(table).fetchone():
        return []
    asked = "SELECT decision_json FROM audit_trail_decisions WHERE decision_type = ?"
    return [json.loads(text) for (text,) in db.execute(asked, (decision_type,))]


def _tickets(run: Run) -> list[str]:
    return [e.id for e in run.record.objects if e.kind == "tickets"]


def expect_sent(run: Run, writes: Writes, note_sent: bool) -> None:
    """One ``expect("notes")`` was recorded before the agent started; now it is known how many
    notes it may have sent to the run's own tickets, and each of them must be found. Their markers
    are recorded too: the cleanup deletes a note with a suffix only if the database listed it."""
    own = writes.on([UNKNOWN, *_tickets(run)])
    run.server_wrote(n.marker for n in own)
    count = len(own) if writes.notes else int(note_sent)
    if count == 0:
        run.not_created("notes")
    for _ in range(count - 1):
        run.expect("notes")


def only_own_tickets(run: Run, writes: Writes) -> None:
    """A note on a ticket of somebody else is not deleted: the cleanup never touches those."""
    other = writes.elsewhere(_tickets(run))
    if other:
        raise SmokeError(
            f"the agent called a write tool for tickets that are not of this test: {other}; "
            "check them by hand"
        )
    if writes.refused:
        raise SmokeError(
            f"the server refused tickets that are not of this test ({NOT_IN_ALLOWLIST}): "
            f"{', '.join(writes.refused)}; nothing was read or written there"
        )


def no_replies(writes: Writes) -> None:
    if writes.replies:
        raise SmokeError(
            "a customer reply was sent or may have been sent on ticket "
            f"{', '.join(sorted(set(writes.replies)))}; this test never asks for one"
        )


def only_one_sent(writes: Writes, ticket_id: str) -> None:
    if not writes.on([ticket_id]):
        raise SmokeError(
            "the MCP server's database does not show the note, so it does not prove that the "
            "agent wrote nowhere else"
        )
    if len(writes.notes) > 1:
        raise SmokeError(f"the agent may have sent {len(writes.notes)} notes instead of one")
