"""Issue #25: a sent customer reply is not a note, and its ticket is known."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from smoke.manifest import Run
from smoke.report import SmokeError
from smoke.writes import (
    NOT_IN_ALLOWLIST,
    UNKNOWN,
    expect_sent,
    only_one_sent,
    only_own_tickets,
    read_writes,
)

OWN, OTHER = "5", "9"
MARKER = "saf-" + "0" * 32
REPLY = "reply_" + "a" * 32


@pytest.fixture
def run(tmp_path: Path) -> Run:
    run = Run.start(tmp_path, "emulator", "1")
    run.created("tickets", OWN)
    run.expect("notes")
    return run


def database(
    folder: Path,
    *,
    ledger: list[tuple[str, str | None]],
    calls: tuple[tuple[str, str], ...] = (),
    decisions: tuple[tuple[str, str], ...] | None = (),
) -> Path:
    """The tables of the MCP server that ``read_writes`` looks at; ``None``: no audit trail."""
    path = folder / "saf_mcp.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE workflow_runs (ticket_id, trigger_event_id)")
        db.execute("CREATE TABLE execution_ledger (correlation_id, external_result_ref)")
        db.executemany("INSERT INTO workflow_runs VALUES (?, ?)", calls)
        db.executemany("INSERT INTO execution_ledger VALUES (?, ?)", ledger)
        if decisions is not None:
            db.execute("CREATE TABLE audit_trail_decisions (decision_type, decision_json)")
            db.executemany("INSERT INTO audit_trail_decisions VALUES (?, ?)", _records(decisions))
        db.commit()
    return path


def _records(decisions: tuple[tuple[str, str], ...]) -> list[tuple[str, str]]:
    replies = [{"correlation_id": reply, "ticket_id": ticket} for reply, ticket in decisions]
    refused = {"action": "reply_refused", "ticket_id": OTHER}  # nothing was sent, so it has no id
    return [
        *(("customer_reply", json.dumps(record)) for record in (*replies, refused)),
        ("other", json.dumps({"correlation_id": REPLY, "ticket_id": "77"})),
    ]


def note_call(ticket: str, marker: str = MARKER) -> tuple[str, str]:
    return ticket, f"mcp:propose_and_record_internal_note:{marker}"


def test_a_reply_on_the_runs_ticket_is_no_note_and_no_other_ticket(
    tmp_path: Path, run: Run
) -> None:
    writes = read_writes(
        database(
            tmp_path,
            calls=(note_call(OWN),),
            ledger=[(MARKER, "71"), (REPLY, "message-1")],
            decisions=((REPLY, OWN),),
        )
    )
    assert [n.marker for n in writes.notes] == [MARKER]
    assert writes.tickets == {OWN}
    only_own_tickets(run, writes)
    only_one_sent(writes, OWN)
    expect_sent(run, writes, True)
    assert len(run.record.waits_for("notes")) == 1


def test_a_reply_on_another_ticket_is_still_reported(tmp_path: Path, run: Run) -> None:
    writes = read_writes(database(tmp_path, ledger=[(REPLY, "m")], decisions=((REPLY, OTHER),)))
    assert writes.notes == ()
    with pytest.raises(SmokeError, match=rf"not of this test: {OTHER} \(a customer reply\)"):
        only_own_tickets(run, writes)


@pytest.mark.parametrize("decisions", [(), None])
def test_a_reply_that_the_audit_trail_does_not_show_proves_nothing(
    tmp_path: Path, run: Run, decisions: tuple[tuple[str, str], ...] | None
) -> None:
    """Its ticket cannot be known, so it is not waved through."""
    writes = read_writes(database(tmp_path, ledger=[(REPLY, "m")], decisions=decisions))
    assert writes.notes == () and writes.tickets == {UNKNOWN}
    with pytest.raises(SmokeError, match="unknown ticket"):
        only_own_tickets(run, writes)


@pytest.mark.parametrize("record", [{"correlation_id": REPLY}, 7, "correlation_id", None])
def test_a_damaged_audit_record_is_an_unreadable_database(tmp_path: Path, record: object) -> None:
    path = database(tmp_path, ledger=[(REPLY, "m")])
    with closing(sqlite3.connect(path)) as db:
        row = ("customer_reply", None if record is None else json.dumps(record))
        db.execute("INSERT INTO audit_trail_decisions VALUES (?, ?)", row)
        db.commit()
    with pytest.raises(SmokeError, match="database cannot be read"):
        read_writes(path)


def _refused(folder: Path, **record: object) -> Path:
    """A database with one refused opening of a ticket and no write call."""
    path = database(folder, ledger=[])
    with closing(sqlite3.connect(path)) as db:
        row = ("ticket_access", json.dumps({"action": "ticket_refused", **record}))
        db.execute("INSERT INTO audit_trail_decisions VALUES (?, ?)", row)
        db.commit()
    return path


def test_a_refused_ticket_is_a_failure_although_nothing_was_written(
    tmp_path: Path, run: Run
) -> None:
    """Core #66: the server refuses before it has a row for the call, so only the audit shows it."""
    record = {"error_code": NOT_IN_ALLOWLIST, "ticket_id": OTHER, "tool": "read_ticket"}
    writes = read_writes(_refused(tmp_path, **record))
    assert writes.tickets == frozenset()
    with pytest.raises(SmokeError, match=rf"{NOT_IN_ALLOWLIST}.*{OTHER} \(read_ticket\)"):
        only_own_tickets(run, writes)


def test_a_ticket_that_is_hidden_for_another_reason_is_not_reported(
    tmp_path: Path, run: Run
) -> None:
    writes = read_writes(_refused(tmp_path, error_code="NOT_FOUND", ticket_id=OTHER))
    only_own_tickets(run, writes)


@pytest.mark.parametrize("marker", ["reply_1", REPLY + ".warn", "x" + REPLY, "saf-reply_1"])
def test_only_an_exact_reply_id_is_a_reply(tmp_path: Path, marker: str) -> None:
    writes = read_writes(database(tmp_path, ledger=[(marker, None)], decisions=((marker, OWN),)))
    assert [(n.marker, n.ticket_id) for n in writes.notes] == [(marker, UNKNOWN)]


@pytest.mark.parametrize("suffix", [".plan", ".plan.warn"])
def test_a_plan_note_belongs_to_the_ticket_of_its_call(tmp_path: Path, suffix: str) -> None:
    writes = read_writes(
        database(
            tmp_path, calls=(note_call(OWN, MARKER + ".plan"),), ledger=[(MARKER + suffix, "71")]
        )
    )
    assert [n.ticket_id for n in writes.notes] == [OWN] and writes.tickets == {OWN}
