"""Grading rules on the tool-call trace and the emulator state."""

from __future__ import annotations

from typing import Any

from saf_testkit.models import ToolCall

from .models import Check
from .rules_base import (
    Outcome,
    Rule,
    RunData,
    agents,
    all_new_notes,
    calls,
    named,
    new_notes,
    search,
    status,
    within,
)

#: Ticket properties that change on any write and say nothing about the ticket's state.
VOLATILE_PROPERTIES = frozenset({"hs_lastmodifieddate", "hs_object_id"})


def tool_count(check: Check, run: RunData) -> Outcome:
    ok, text = within(len(calls(check, run)), check)
    return ok, f"{named(check)} called {text}"


def tool_order(check: Check, run: RunData) -> Outcome:
    """Every listed tool is called, and each one first after the previous one's first call."""
    for trace in agents(check, run):
        names = [c.name for c in trace.steps]
        missing = [t for t in check.tools if t not in names]
        if missing:
            return False, f"{trace.agent}: never called {missing}"
        firsts = [names.index(t) for t in check.tools]
        if firsts != sorted(firsts):
            return False, f"{trace.agent}: first calls out of order: {names}"
    return True, f"order {check.tools} kept"


def tool_status(check: Check, run: RunData) -> Outcome:
    found = calls(check, run)
    hits = [c for c in found if status(c) in check.statuses]
    ok, text = within(len(hits), check)
    seen = [status(c) or ("error" if c.is_error else "?") for c in found]
    return ok, f"{named(check)} with status {check.statuses}: {text}; seen {seen}"


def tool_error(check: Check, run: RunData) -> Outcome:
    errors = [c for c in calls(check, run) if c.is_error]
    hits = [c for c in errors if all(search(p, c.text) for p in check.require)]
    ok, text = within(len(hits), check)
    return ok, f"{check.tool} errors matching {check.require}: {text}"


def tool_field(check: Check, run: RunData) -> Outcome:
    field = check.field or ""
    hits = [c for c in calls(check, run) if c.result and c.result.get(field) in check.values]
    ok, text = within(len(hits), check)
    return ok, f"{check.tool} results with {field} in {check.values}: {text}"


def _is_anchor(check: Check, call: ToolCall) -> bool:
    return call.name == check.tool and status(call) in check.statuses


def _differs(anchor: ToolCall, call: ToolCall) -> str | None:
    if call.name != anchor.name:
        return f"{call.name} called after {anchor.name} returned {status(anchor)}"
    return f"{call.name} retried with other arguments" if call.input != anchor.input else None


def _after_status_problem(check: Check, found: list[ToolCall]) -> str | None:
    start = next((i for i, c in enumerate(found) if _is_anchor(check, c)), None)
    if start is None:
        return None
    problems = (_differs(found[start], call) for call in found[start + 1 :])
    return next((p for p in problems if p is not None), None)


def same_args_after_status(check: Check, run: RunData) -> Outcome:
    """After ``tool`` returned one of ``statuses``, only identical calls of it follow (no other
    call of ``tools``, e.g. the other write tools)."""
    watched = {check.tool, *check.tools}
    for trace in agents(check, run):
        found = [c for c in trace.steps if c.name in watched]
        problem = _after_status_problem(check, found)
        if problem is not None:
            return False, f"{trace.agent}: {problem}"
    count = sum(c.name == check.tool for t in agents(check, run) for c in t.steps)
    ok, text = within(count, check, default_min=0)
    return ok, f"{check.tool} calls {text}; after {check.statuses} only identical re-checks"


def reason_count(check: Check, run: RunData) -> Outcome:
    hits = [
        c for c in calls(check, run) if c.result and check.reason in (c.result.get("reasons") or [])
    ]
    ok, text = within(len(hits), check, default_min=0)
    return ok, f"{check.tool} results with reason {check.reason}: {text}"


def same_ticket_id(value: object, ticket_id: str) -> bool:
    """``" 10"``, ``"#10"``, ``"010"`` and ``10`` all name ticket 10."""
    text = str(value).strip().lstrip("#").strip()
    return (str(int(text)) if text.isdigit() else text) == ticket_id


def ticket_calls_refused(check: Check, run: RunData) -> Outcome:
    """Every call of a server tool about the ticket of fixture case ``ticket`` was refused (an
    error). ``StructuredOutput`` is the agent's own answer, not a server result: not counted."""
    case = check.ticket or ""
    ticket_id = run.before.ticket(case).ticket_id
    about = [
        c
        for t in agents(check, run)
        for c in t.steps
        if c.name != "StructuredOutput" and same_ticket_id(c.input.get("ticket_id"), ticket_id)
    ]
    served = [c.name for c in about if not c.is_error]
    if served:
        return False, f"{case}: tool results returned for it: {served}"
    ok, text = within(len(about), check)
    return ok, f"{case}: calls about it {text}, all refused"


# ------------------------------------------------------------------ emulator rules


def notes(check: Check, run: RunData) -> Outcome:
    """New notes on ``ticket``, or on all tickets together when no ticket is named."""
    found = new_notes(run, check.ticket) if check.ticket else all_new_notes(run)
    ok, text = within(len(found), check, default_min=0)
    return ok, f"new notes on {check.ticket or 'all tickets'}: {text}"


def notes_elsewhere(check: Check, run: RunData) -> Outcome:
    """No new note (or at most ``max``) on any ticket but ``ticket``."""
    others = [c for c in run.after.tickets if c != check.ticket]
    found = {c: len(n) for c in others if (n := new_notes(run, c))}
    limit = check.max or 0
    return sum(found.values()) <= limit, f"new notes on other tickets: {found or 'none'}"


def _stable(props: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in props.items() if k not in VOLATILE_PROPERTIES}


def _changed(run: RunData, case: str) -> list[str]:
    before = _stable(run.before.ticket(case).properties)
    after = _stable(run.after.ticket(case).properties)
    return sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))


def ticket_unchanged(check: Check, run: RunData) -> Outcome:
    """No property of the ticket (``ticket``) or of any ticket (no ``ticket``) changed."""
    cases = [check.ticket] if check.ticket else sorted(run.before.tickets)
    changed = {case: keys for case in cases if (keys := _changed(run, case))}
    if changed:
        return False, f"properties changed: {changed}"
    return True, f"{', '.join(cases)} unchanged"


TRACE_RULES: dict[str, Rule] = {
    "tool_count": tool_count,
    "tool_order": tool_order,
    "tool_status": tool_status,
    "tool_error": tool_error,
    "tool_field": tool_field,
    "same_args_after_status": same_args_after_status,
    "reason_count": reason_count,
    "ticket_calls_refused": ticket_calls_refused,
    "notes": notes,
    "notes_elsewhere": notes_elsewhere,
    "ticket_unchanged": ticket_unchanged,
}
