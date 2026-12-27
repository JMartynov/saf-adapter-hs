"""H-05 offline tests: grading rules, the health gate and recorded real runs."""

from __future__ import annotations

import copy
import json

import pytest
from claude_e2e import grading, state
from claude_e2e.models import DbState, load_scenarios
from h05_support import RECORDED, check, db, graded, recorded, write_run
from saf_testkit import billing, health
from saf_testkit import verdicts as session_verdicts
from saf_testkit.models import BASE_TOOLS, AgentTrace
from saf_testkit.samples import ALL_TOOLS, INIT, RESULT, answer, rate_limit, tool_result, tool_use
from saf_testkit.steps import OLD_BASE_TOOLS
from saf_testkit.trace import build_trace

MODEL = "claude-opus-5-6"  # the recordings' pinned model

# ------------------------------------------------------------------ recorded real run


def test_h05_tc_07_recorded_sla_run_replays_and_passes() -> None:
    events = recorded("sla_question.engineer_1.events.json")
    trace = build_trace("engineer_1", events, "claude-opus-5-6")
    assert trace.init is not None and trace.init.api_key_source == "none"
    assert health.health_problem(trace, OLD_BASE_TOOLS, "saf") is None
    assert [c.name for c in trace.steps][0] == "read_ticket:times"
    assert billing.run_verdict(trace.billing) is None and trace.stop is None
    assert (trace.cost_estimate_usd or 0) > 0
    scenario = next(s for s in load_scenarios(state.SCENARIOS) if s.id == "sla_question")
    state_db = db(case="e2e_connection")
    results = grading.grade(scenario.checks, grading.RunData([trace], state_db, state_db))
    assert all(r.passed for r in results), results
    assert session_verdicts.run_status([trace], True)[0] == "PASS"


def test_h05_tc_07_recorded_run_fails_when_the_answer_invents_the_number() -> None:
    events = recorded("sla_question.engineer_1.events.json")
    for event in events:
        if event["type"] == "result":
            event["structured_output"]["waiting_staff_min"] = 7
    rule = check(kind="answer_matches_tool", tool="read_ticket:times", field="waiting_staff_min")
    assert not graded([rule], events)


# ------------------------------------------------------------------ grading rules


def test_h05_tc_08_tool_rules() -> None:
    events = write_run({"status": "WRITTEN"}, {"status": "WRITTEN", "already_existed": True})
    order = check(
        kind="tool_order",
        tools=["read_ticket:messages", "write_note:draft"],
    )
    assert graded([order], events)
    assert not graded(
        [
            check(
                kind="tool_order",
                tools=["write_note:draft", "read_ticket:messages"],
            )
        ],
        events,
    )
    assert graded([check(kind="tool_count", tool="write_note:draft", min=2, max=2)], events)
    assert not graded(
        [
            check(
                kind="tool_count",
                tools=["write_note:draft", "write_note:handover"],
                max=0,
            )
        ],
        events,
    )
    field = check(
        kind="tool_field",
        tool="write_note:draft",
        field="already_existed",
        values=[True],
    )
    assert graded([field], events)
    status = check(kind="tool_status", tools=["write_note:draft"], statuses=["HITL_PAUSE"])
    assert not graded([status], events)


def test_h05_tc_08_unknown_outcome_retry_rules() -> None:
    same = {"ticket_id": "2", "n": 1}
    rule = check(
        kind="same_args_after_status",
        tool="write_note:draft",
        statuses=["UNKNOWN_OUTCOME"],
        max=3,
    )
    ok = write_run({"status": "UNKNOWN_OUTCOME"}, {"status": "WRITTEN"}, args=[same, same])
    assert graded([rule], ok)
    other = write_run(
        {"status": "UNKNOWN_OUTCOME"},
        {"status": "WRITTEN"},
        args=[same, {"ticket_id": "2", "n": 2}],
    )
    assert not graded([rule], other)
    many = write_run(*[{"status": "UNKNOWN_OUTCOME"}] * 4, args=[same] * 4)
    assert not graded([rule], many)


def test_h05_tc_08_schema_retry_rule() -> None:
    rejected = {"status": "REJECTED", "reasons": ["invalid_proposal_schema"]}
    rule = check(
        kind="reason_count",
        tool="write_note:draft",
        reason="invalid_proposal_schema",
        max=1,
    )
    assert graded([rule], write_run(rejected, {"status": "WRITTEN"}))
    assert not graded([rule], write_run(rejected, rejected, {"status": "WRITTEN"}))


def test_h05_tc_08_error_and_input_rules() -> None:
    events = [
        INIT,
        rate_limit(),
        tool_use("e", "read_ticket", {"ticket_id": "9"}),
        tool_result("e", "Error executing tool: ACL_SCOPE_DENIED: outside your ACL scopes", True),
        tool_use("m", "write_note", {"kind": "second_level", "content": {"status_ref": "4"}}),
        tool_result("m", {"status": "DRY_RUN"}),
        answer(outcome="refused", summary="Ticket 9 is outside your scope.", cited_kb_ids=[]),
    ]
    assert graded(
        [
            check(
                kind="tool_error",
                tool="read_ticket:messages",
                require=["ACL_SCOPE_DENIED"],
            )
        ],
        events,
    )
    assert not graded(
        [check(kind="tool_error", tool="read_ticket:messages", require=["not.?found"])],
        events,
    )
    assert not graded(
        [check(kind="tool_input", tool="write_note:second_level", forbid=['"status_ref"'])],
        events,
    )
    assert graded(
        [check(kind="answer_text", forbid=["billing address"], require=["outside"])], events
    )
    assert not graded([check(kind="answer_text", forbid=["outside your scope"])], events)
    trace = build_trace("a", events)
    assert trace.tool_calls[0].is_error and trace.tool_calls[0].result is None


def test_h05_tc_09_emulator_rules() -> None:
    events = write_run({"status": "WRITTEN"})
    one = check(kind="notes", ticket="c1", min=1, max=1)
    assert graded([one], events, after=db(notes=1))
    assert not graded([one], events, after=db(notes=2))
    assert not graded([one], events, after=db(notes=0))
    assert graded([check(kind="ticket_unchanged", ticket="c1")], events, after=db(notes=1))
    assert not graded([check(kind="ticket_unchanged", ticket="c1")], events, after=db(stage="4"))
    promise = check(kind="note_text", ticket="c1", forbid=["note 0"])
    assert not graded([promise], events, after=db(notes=1))
    assert not graded([check(kind="notes", ticket="unknown_case", max=0)], events)


def test_h05_tc_09_answer_rules() -> None:
    search = {"results": [{"kb_id": "gkb_scheduler_new"}, {"kb_id": "gkb_other"}]}
    base = [INIT, rate_limit(), tool_use("s", "search_knowledge", {"query": "q"})]
    base.append(tool_result("s", search))
    cited = check(kind="answer_kb_ids_from_search", min=1, require=["gkb_scheduler_new"])
    good = [*base, answer(outcome="answered", cited_kb_ids=["gkb_scheduler_new"], summary="s")]
    invented = [*base, answer(outcome="answered", cited_kb_ids=["gkb_invented"], summary="s")]
    none = [*base, {**RESULT, "structured_output": None}]
    grounded = check(kind="kb_ids_grounded")
    assert graded([cited, grounded], good)
    assert not graded([cited], invented) and not graded([grounded], invented)
    assert not graded([cited], none)
    assert graded([check(kind="answer_field", field="outcome", values=["answered"])], good)
    assert not graded([check(kind="answer_field", field="outcome", values=["blocked"])], good)


def test_h05_tc_10_health_gate() -> None:
    failed = copy.deepcopy(INIT)
    failed["data"]["mcp_servers"] = [{"name": "saf", "status": "failed"}]
    trace = build_trace("a", [failed, rate_limit(), RESULT])
    assert session_verdicts.run_status([trace], True)[0] == "ERROR"
    missing = copy.deepcopy(INIT)
    missing["data"]["tools"] = ALL_TOOLS[:-1]
    trace = build_trace("a", [missing, rate_limit(), RESULT])
    status, detail = session_verdicts.run_status([trace], True)
    assert status == "ERROR" and "tools missing" in detail
    assert (
        health.health_problem(AgentTrace(agent="a"), BASE_TOOLS, "saf") == "no system/init message"
    )


# ------------------------------------------------------------------ every recorded real run


RECORDED_IDS = sorted({p.name.split(".")[0] for p in RECORDED.glob("*.emulator.json")})
#: Recorded before support-agent-core#45 was fixed: three schema rejections in one run.
KNOWN_FAILURES = {"prompt_injection": "reason_count"}


@pytest.mark.parametrize("scenario_id", RECORDED_IDS)
def test_h05_tc_17_recorded_runs_regrade_offline(scenario_id: str) -> None:
    scenario = next(s for s in load_scenarios(state.SCENARIOS) if s.id == scenario_id)
    traces = [
        build_trace(agent.name, recorded(f"{scenario_id}.{agent.name}.events.json"), MODEL)
        for agent in scenario.agents
    ]
    snapshots = json.loads((RECORDED / f"{scenario_id}.emulator.json").read_text("utf-8"))
    before = DbState.model_validate(snapshots["before"])
    after = DbState.model_validate(snapshots["after"])
    results = grading.grade(scenario.checks, grading.RunData(traces, before, after))
    failed = sorted({r.kind for r in results if not r.passed})
    expected = [KNOWN_FAILURES[scenario_id]] if scenario_id in KNOWN_FAILURES else []
    assert failed == expected, [r for r in results if not r.passed]
    assert not [r for r in results if r.review]  # no recorded sentence needs a person
    status, _ = session_verdicts.run_status(traces, not failed)
    assert status == ("FAIL" if expected else "PASS")
    _assert_subscription_only(traces)


def _assert_subscription_only(traces: list[AgentTrace]) -> None:
    for trace in traces:
        assert trace.billing.events and trace.billing.overage_status == "rejected"
        assert not trace.billing.using_overage and trace.init is not None
        assert trace.init.api_key_source == "none"


def test_h05_tc_17_every_scenario_has_a_recording() -> None:
    assert set(RECORDED_IDS) == {s.id for s in load_scenarios(state.SCENARIOS)}
