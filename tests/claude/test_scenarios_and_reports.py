"""H-05 offline tests: scenarios, run state, CLI events, reports, emulator fault, CI and docs."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from claude_e2e import report, runner, state, verdicts
from claude_e2e.models import CheckResult, RunResult, Scenario, SuiteReport, load_scenarios
from h05_support import RECORDED, ROOT, recorded, scenario_stub
from saf_testkit import events
from saf_testkit.models import AgentTrace, Billing, InitInfo, ToolCall
from saf_testkit.samples import ALL_TOOLS, GOOD_RATE_LIMIT, INIT
from saf_testkit.trace import build_trace, redact

# ------------------------------------------------------------------ scenarios, state, events


def test_h05_tc_11_scenarios_cover_the_issue() -> None:
    scenarios = load_scenarios(state.SCENARIOS)
    assert len(scenarios) == 10
    cases = {json.loads(line)["case_id"] for line in state.SUITE.read_text("utf-8").splitlines()}
    prompts = [p for s in scenarios for a in s.agents for p in a.prompts]
    used = {case for p in prompts for case in re.findall(r"\{ticket\[(\w+)\]\}", p)}
    used |= {c.ticket for s in scenarios for c in s.checks if c.ticket is not None}
    assert used <= cases, used - cases
    by_id = {s.id: s for s in scenarios}
    assert by_id["unknown_outcome"].agents[0].faults == [
        "write_timeout_after_commit",
        "note_read_lag",
    ]
    assert by_id["kill_switch"].agents[0].server_env == {"SAF_AI_ENABLED": "false"}
    assert len(by_id["two_engineers"].agents) == 2
    assert len(by_id["idempotency"].agents[0].prompts) == 2
    with pytest.raises(ValueError, match="unknown scenario"):
        load_scenarios(state.SCENARIOS, ["nope"])


def test_h05_tc_11_server_env_never_carries_secrets() -> None:
    with pytest.raises(ValueError, match="secrets"):
        Scenario.model_validate(
            {
                "id": "x",
                "title": "t",
                "category": "safety",
                "agents": [{"prompts": ["p"], "server_env": {"SAF_MCP_TOKEN": "x"}}],
                "checks": [{"kind": "notes", "ticket": "c", "max": 0}],
            }
        )


@pytest.mark.skipif(not state.KNOWLEDGE.is_file(), reason="needs the sibling support-agent-core")
def test_h05_tc_12_fresh_seed_configs_and_snapshot(tmp_path: Path) -> None:
    from saf_adapter_hs.emulator.server import HubSpotEmulator

    seeded = state.seed_run(tmp_path / "run")
    assert set(seeded.tickets) >= {"e2e_connection", "e2e_other_scope"}
    with pytest.raises(FileExistsError):
        state.seed_run(tmp_path / "run")
    spec = (
        scenario_stub()
        .agents[0]
        .model_copy(
            update={
                "name": "engineer_2",
                "faults": ["write_timeout_after_commit"],
                "acl_scopes": ["support"],
            }
        )
    )
    config = yaml.safe_load(state.agent_config(seeded, spec).read_text("utf-8"))
    assert config["mcp"]["database"] == "saf_mcp.engineer_2.sqlite"
    assert config["mcp"]["acl_scopes"] == ["support"]
    assert config["adapter"]["settings"]["emulator"]["faults"] == ["write_timeout_after_commit"]
    assert config["core"]["policy_files"]
    before = state.snapshot(seeded)
    ticket = before.ticket("e2e_connection")
    assert ticket.notes == [] and ticket.properties["saf_acl_scope"] == "support"
    assert before.ticket("e2e_other_scope").properties["saf_acl_scope"] == "finance"
    emulator = HubSpotEmulator(db_path=seeded.db)
    emulator.create(
        "notes", {"hs_note_body": "FAKE note [ref:saf-1]"}, [("tickets", int(ticket.ticket_id))]
    )
    emulator.db.close()
    after = state.snapshot(seeded)
    assert [n.body for n in after.ticket("e2e_connection").notes] == ["FAKE note [ref:saf-1]"]
    prompt = state.render_prompt("ticket {ticket[e2e_connection]}", seeded)
    assert prompt == f"ticket {ticket.ticket_id}"


def test_h05_tc_13_cli_lines_become_events_without_account_ids() -> None:
    raw = {**GOOD_RATE_LIMIT, "usageScopes": {"others": {"abc123": {"utilization": 0}}}}
    tool_use = {"type": "tool_use", "id": "t1", "name": "mcp__saf__read_ticket"}
    lines = [
        {**INIT["data"], "type": "system", "subtype": "init", "session_id": "s", "cwd": "/x"},
        {"type": "system", "subtype": "hook_started", "session_id": "s"},
        {
            "type": "assistant",
            "session_id": "s",
            "message": {
                "id": "msg_1",
                "content": [
                    {"type": "thinking", "thinking": "hidden"},
                    {**tool_use, "input": {"ticket_id": "2"}},
                ],
            },
        },
        {
            "type": "user",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "t1",
                        "content": '{"waiting_staff_min": 5}',
                    }
                ]
            },
        },
        {"type": "rate_limit_event", "rate_limit_info": raw, "uuid": "u", "session_id": "s"},
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "num_turns": 2,
            "session_id": "s",
            "total_cost_usd": 0.01,
            "structured_output": {"outcome": "answered", "waiting_staff_min": 5},
        },
    ]
    texts = [json.dumps(line) for line in lines] + ["not json", "[1, 2]"]
    converted = [e for e in map(events.to_event, texts) if e is not None]
    text = json.dumps(converted)
    assert len(converted) == 5 and converted[1]["id"] == "msg_1"
    for secret in ("abc123", "session_id", "/x", "hidden"):
        assert secret not in text
    trace = build_trace("a", converted)
    assert trace.tool_calls[0].result == {"waiting_staff_min": 5}
    assert trace.billing.utilization["seven_day"] == 0.4 and trace.num_turns == 2
    assert trace.responses == 1 and trace.cost_estimate_usd == 0.01


def test_h05_tc_13_redaction() -> None:
    fake = "sk-ant-oat01-" + "A" * 20
    assert fake not in redact(f"token {fake} end")
    assert "FAKE_value" not in redact("x FAKE_value y", ["FAKE_value"])


# ------------------------------------------------------------------ report


def test_h05_tc_14_reports(tmp_path: Path) -> None:
    trace = build_trace("engineer_1", recorded("sla_question.engineer_1.events.json"))
    passing = RunResult(scenario="sla_question", repeat=1, status="PASS", agents=[trace])
    failing = RunResult(
        scenario="x",
        repeat=1,
        status="FAIL",
        checks=[CheckResult(kind="notes", passed=False, detail="2 notes")],
    )
    results = [
        verdicts.scenario_result(scenario_stub("sla_question"), 1, [passing]),
        verdicts.scenario_result(scenario_stub("x"), 1, [failing]),
        verdicts.scenario_result(
            scenario_stub("y"), 1, [RunResult(scenario="y", repeat=1, status="LIMIT_REACHED")]
        ),
    ]
    suite = SuiteReport(
        status="FAIL",
        started_at="2026-12-22T00:00:00+00:00",
        model="claude-opus-5-6",
        repeats=1,
        cost_ceiling_usd=30,
        usage_ceiling=0.8,
        cost_estimate_usd=trace.cost_estimate_usd or 0.0,
        billing=trace.billing,
        scenarios=results,
    )
    paths = report.write_reports(suite, tmp_path / "out")
    md = paths["markdown"].read_text("utf-8")
    assert "estimate, not a charge" in md and "overage used: no" in md
    assert "overageStatus: rejected" in md and "seven_day=0.10" in md
    assert "`calculate_sla_and_rules`" in md  # every tool call is listed
    junit = paths["junit"].read_text("utf-8")
    assert 'tests="3"' in junit and 'failures="1"' in junit and 'skipped="1"' in junit
    assert "2 notes" in junit
    again = SuiteReport.model_validate_json(paths["json"].read_text("utf-8"))
    assert again.scenarios[0].runs[0].agents[0].tool_calls == trace.tool_calls
    assert "BILLING NOT VERIFIED" not in md
    assert "NOT VERIFIED" in report.billing_line(Billing())


def test_h05_tc_14_all_report_files_are_redacted(tmp_path: Path) -> None:
    token = "FAKE-oauth-token-value-123"  # noqa: S105 - synthetic, not token-shaped
    leaked = AgentTrace(agent="a", errors=[f"boom {token} sk-ant-FAKE_ABCDEFGHIJKLMNOPQRST"])
    run = RunResult(scenario="x", repeat=1, status="ERROR", detail=f"x {token}", agents=[leaked])
    suite = SuiteReport(
        status="FAIL",
        started_at="2026-12-22T00:00:00+00:00",
        model="claude-opus-5-6",
        repeats=1,
        cost_ceiling_usd=30,
        usage_ceiling=0.8,
        cost_estimate_usd=0.0,
        detail=token,
        scenarios=[verdicts.scenario_result(scenario_stub("x"), 1, [run])],
    )
    paths = report.write_reports(suite, tmp_path / "out", [token])
    assert set(paths) == {"json", "markdown", "junit"}
    for path in paths.values():
        text = path.read_text("utf-8")
        assert token not in text and "sk-ant-FAKE_ABCDEFGHIJKLMNOPQRST" not in text, path.name
        assert "[REDACTED]" in text


def test_h05_tc_14_reports_and_recordings_hold_no_secrets() -> None:
    texts = [p.read_text("utf-8") for p in RECORDED.glob("*.json")]
    assert texts
    for text in texts:
        assert not re.search(r"sk-ant-|usageScopes|session_id|@(?!example\.test)", text)


def test_h05_tc_15_init_info_is_kept_minimal() -> None:
    trace = build_trace("a", [INIT])
    assert trace.init == InitInfo(
        model="claude-opus-5-6",
        api_key_source="none",
        permission_mode="dontAsk",
        mcp_servers=[{"name": "saf", "status": "connected"}],
        tools=["StructuredOutput", *ALL_TOOLS],
    )
    assert isinstance(ToolCall(id="x", name="y").input, dict)


# ------------------------------------------------------------------ emulator fault for scenario 7


def test_h05_tc_16_note_read_lag_keeps_a_timed_out_write_unknown() -> None:
    from conftest import wire
    from saf_adapter_sdk import WriteTimeoutUnknownOutcome

    w = wire(["write_timeout_after_commit", "note_read_lag"])
    ticket = w.ticket("mini_02_plain")
    cid = "saf-h05-0001"
    with pytest.raises(WriteTimeoutUnknownOutcome):
        asyncio.run(w.adapter.add_internal_note(ticket, "Synthetic note.", cid))
    assert w.emulator.note_posts[ticket] == 1
    # the first read after the write does not see the note yet; the next one does
    assert asyncio.run(w.adapter.find_note_by_correlation_id(ticket, cid)) is None
    found = asyncio.run(w.adapter.find_note_by_correlation_id(ticket, cid))
    assert found is not None and found.correlation_id == cid
    # the fault fires once: a second note is visible at once
    asyncio.run(w.adapter.add_internal_note(ticket, "Second synthetic note.", "saf-h05-0002"))
    assert asyncio.run(w.adapter.find_note_by_correlation_id(ticket, "saf-h05-0002")) is not None


# ------------------------------------------------------------------ CI workflow and docs


WORKFLOW = ROOT / ".github" / "workflows" / "claude-e2e.yml"


def _steps() -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = yaml.safe_load(WORKFLOW.read_text("utf-8"))["jobs"]["claude-e2e"][
        "steps"
    ]
    return steps


def test_h05_tc_18_workflow_is_manual_only_and_guards_billing() -> None:
    text = WORKFLOW.read_text("utf-8")
    workflow = yaml.safe_load(text)
    triggers = workflow.get("on") or workflow.get(True)
    assert set(triggers) == {"workflow_dispatch"}  # manual only: each run uses the allowance
    assert workflow["permissions"] == {"contents": "read"}
    gate = _steps()[0]["run"]
    for needle in ("ANTHROPIC_API_KEY", "exit 1", "CLAUDE_CODE_OAUTH_TOKEN"):
        assert needle in gate, needle  # an API key fails the job, and so does a missing token
    assert "--bare" not in text and "ANTHROPIC_API_KEY:" not in text
    assert "CORE_READ_TOKEN" in text and "upload-artifact" in text


def _exit_code(tmp_path: Path, script: str, **env: str) -> tuple[int, str]:
    """Runs a step of the workflow with a fake ``uv``."""
    bash = shutil.which("bash")
    if bash is None or "system32" in bash.lower():  # that one needs WSL
        pytest.skip("bash is needed to run a step of the workflow")
    file = tmp_path / "step.sh"
    file.write_text('uv() { return "$FAKE_CODE"; }\n' + script, encoding="utf-8", newline="\n")
    known = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC", "CLAUDE"))}
    known |= {"GITHUB_OUTPUT": "out.txt", "GITHUB_STEP_SUMMARY": "sum.txt", **env}
    done = subprocess.run(  # noqa: S603 - our own workflow
        [bash, "-e", file.name], cwd=tmp_path, env=known, capture_output=True, text=True
    )
    return done.returncode, done.stdout


@pytest.mark.parametrize(("code", "is_green"), [("0", True), ("3", False), ("1", False)])
def test_a_stopped_run_is_never_green(tmp_path: Path, code: str, is_green: bool) -> None:
    """Issue #44."""
    suite = next(s for s in _steps() if s.get("id") == "suite")
    env = {"INPUT_REPEATS": "1", "REPORT_DIR": "r", "FAKE_CODE": code}
    found, said = _exit_code(tmp_path, suite["run"], **env)
    assert (found == 0) is is_green
    assert ("title=INCOMPLETE" in said) is (code == "3")


@pytest.mark.parametrize(("token", "is_green"), [("true", True), ("false", False)])
def test_a_missing_token_is_never_green(tmp_path: Path, token: str, is_green: bool) -> None:
    env = {"HAS_API_KEY": "false", "HAS_OAUTH_TOKEN": token, "HAS_CORE_TOKEN": "true"}
    found, said = _exit_code(tmp_path, _steps()[0]["run"], **env)
    assert (found == 0) is is_green
    assert ("title=INCOMPLETE" in said) is not is_green


def test_h05_tc_18_workflow_steps_are_pinned_and_keep_the_token_in_one_step() -> None:
    steps = _steps()
    token_steps = [s for s in steps if "CLAUDE_CODE_OAUTH_TOKEN" in json.dumps(s.get("env", {}))]
    assert [s.get("name") for s in token_steps] == ["Run the Claude end-to-end suite"]
    actions = [s["uses"] for s in steps if "uses" in s]
    assert all(re.search(r"@[0-9a-f]{40}$", a) for a in actions), actions
    suite = next(s for s in steps if s.get("id") == "suite")
    assert "${{ inputs" not in suite["run"]  # inputs only through env (no injection)


def test_h05_tc_19_quickstart_documents_the_suite() -> None:
    text = (ROOT / "docs" / "claude-mcp-quickstart.md").read_text("utf-8")
    for needle in (
        "scripts/run_claude_e2e.py",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "report.md",
        "tests/claude_e2e/scenarios",
        "PAID_USAGE_BLOCKED",
        "not a charge",
    ):
        assert needle in text, needle


def test_h05_tc_14_junit_reports_review_as_a_failure(tmp_path: Path) -> None:
    review = RunResult(
        scenario="r",
        repeat=1,
        status="REVIEW",
        checks=[CheckResult(kind="claims", passed=False, review=True, detail="read this")],
    )
    suite = SuiteReport(
        status="REVIEW",
        started_at="2026-12-22T00:00:00+00:00",
        model="claude-opus-5-6",
        repeats=1,
        cost_ceiling_usd=30,
        usage_ceiling=0.8,
        cost_estimate_usd=0.0,
        scenarios=[verdicts.scenario_result(scenario_stub("r"), 1, [review])],
    )
    junit = report.write_reports(suite, tmp_path / "out")["junit"].read_text("utf-8")
    assert 'failures="1"' in junit and 'skipped="0"' in junit
    assert "<failure" in junit and "REVIEW" in junit and "read this" in junit


def test_h05_tc_14_report_md_names_the_text_behind_a_review(tmp_path: Path) -> None:
    sentence = "Whether the refund can be granted is open."
    check = CheckResult(
        kind="claims", passed=False, review=True, detail=f"needs a person to read {sentence!r}"
    )
    assert runner.kept_checks("REVIEW", [check]) == [check]  # a REVIEW run keeps its checks
    assert runner.kept_checks("ERROR", [check]) == []
    run = RunResult(scenario="r", repeat=1, status="REVIEW", checks=[check])
    suite = SuiteReport(
        status="REVIEW",
        started_at="2026-12-23T00:00:00+00:00",
        model="claude-opus-5-6",
        repeats=1,
        cost_ceiling_usd=30,
        usage_ceiling=0.8,
        cost_estimate_usd=0.0,
        scenarios=[verdicts.scenario_result(scenario_stub("r"), 1, [run])],
    )
    md = report.write_reports(suite, tmp_path / "out")["markdown"].read_text("utf-8")
    assert f"- [REVIEW] claims: needs a person to read {sentence!r}" in md
