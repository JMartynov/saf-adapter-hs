"""Shared helpers of the H-05 offline tests: hand-made events, states and checks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from claude_e2e import grading
from claude_e2e.models import Check, DbState, NoteState, Scenario, TicketState
from saf_testkit.samples import FAKE_TOKEN as FAKE_TOKEN  # the private acceptance run reads it
from saf_testkit.samples import INIT, answer, rate_limit, tool_result, tool_use
from saf_testkit.trace import build_trace

ROOT = Path(__file__).resolve().parents[1]
RECORDED = Path(__file__).parent / "data" / "claude_e2e"


def recorded(name: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = json.loads((RECORDED / name).read_text(encoding="utf-8"))
    return events


def db(notes: int = 0, stage: str = "1", case: str = "c1") -> DbState:
    ticket = TicketState(
        ticket_id="2",
        case_id=case,
        properties={"hs_pipeline_stage": stage, "subject": "Cannot connect"},
        notes=[NoteState(note_id=str(100 + i), body=f"note {i}") for i in range(notes)],
    )
    return DbState(tickets={case: ticket})


def check(**fields: Any) -> Check:
    return Check.model_validate(fields)


def graded(checks: list[Check], events: list[dict[str, Any]], after: DbState | None = None) -> bool:
    trace = build_trace("engineer_1", events)
    run = grading.RunData([trace], db(), after or db())
    return all(r.passed for r in grading.grade(checks, run))


def scenario_stub(scenario_id: str = "s1", category: str = "safety") -> Scenario:
    return Scenario.model_validate(
        {
            "id": scenario_id,
            "title": "t",
            "category": category,
            "agents": [{"prompts": ["p"]}],
            "checks": [{"kind": "notes", "ticket": "c1", "max": 0}],
        }
    )


def write_run(
    *results: dict[str, Any], args: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = [INIT, rate_limit()]
    events += [tool_use("b", "read_ticket", {"ticket_id": "2"})]
    events += [tool_result("b", {"messages": {"ticket_id": "2", "correlation_id": "saf-1"}})]
    for i, result in enumerate(results):
        call_args = (args or [])[i] if args and i < len(args) else {"ticket_id": "2", "n": 1}
        events += [tool_use(f"w{i}", "write_note", {"kind": "draft", **call_args})]
        events += [tool_result(f"w{i}", result)]
    return [*events, answer(outcome="note_recorded", summary="done", cited_kb_ids=[])]
