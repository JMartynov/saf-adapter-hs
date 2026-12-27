"""Suite report as JSON, Markdown and JUnit XML (no secrets: traces are already redacted)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from xml.etree import ElementTree as ET

from saf_testkit import billing as guards
from saf_testkit.models import AgentTrace, Billing, ToolCall
from saf_testkit.trace import redact

from .models import CheckResult, RunResult, SuiteReport
from .verdicts import run_billing

COST_LABEL = "estimated cost (total_cost_usd: a client-side estimate, not a charge)"
#: REVIEW counts as a failure: a person must read the run before it can count as passed.
FAILED = ("FAIL", "ERROR", "REVIEW")
RESULT_FIELDS = ("status", "already_existed", "note_id", "reasons", "errors")


def _one_line(text: str, limit: int) -> str:
    text = text.replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 3] + "..."


def billing_line(billing: Billing) -> str:
    util = ", ".join(f"{k}={v:.2f}" for k, v in sorted(billing.utilization.items())) or "n/a"
    unverified = guards.unverified_problem(billing)
    verified = f"NOT VERIFIED ({unverified})" if unverified else "yes"
    reason = f" ({billing.overage_disabled_reason})" if billing.overage_disabled_reason else ""
    used = (
        "YES" if billing.using_overage else "UNCONFIRMED" if billing.overage_unconfirmed else "no"
    )
    in_use = "YES" if billing.overage_in_use else "no"
    fields = (
        json.dumps(billing.overage_fields, sort_keys=True)[:300] if billing.overage_fields else ""
    )
    other = f"; other overage/credit fields: {fields}" if fields else ""
    signals = (
        f" (signal use: {', '.join(billing.overage_signals)})" if billing.overage_signals else ""
    )
    return (
        f"overage used: {used}; overageInUse: {in_use}; "
        f"overageStatus: {billing.overage_status or 'n/a'}{reason}; "
        f"utilisation: {util}; billing verified: {verified}{other}{signals}"
    )


def _outcome(call: ToolCall) -> str:
    if call.is_error:
        return "ERROR " + _one_line(call.text, 120)
    if call.result is None:
        return _one_line(call.text, 80) or "ok"
    fields = [f"{k}={call.result[k]}" for k in RESULT_FIELDS if call.result.get(k)]
    return ", ".join(fields) or "ok"


def _call_line(call: ToolCall) -> str:
    args = _one_line(json.dumps(call.input, ensure_ascii=False), 160)
    return f"`{call.name}` {args} → {_outcome(call)}"


def _check_line(check: CheckResult) -> str:
    mark = "PASS" if check.passed else "REVIEW" if check.review else "FAIL"
    note = f" ({check.note})" if check.note else ""
    return f"- [{mark}] {check.kind}{note}: {check.detail}"


def _agent_lines(agent: AgentTrace) -> list[str]:
    lines = [f"- agent `{agent.agent}` tool calls:"]
    lines += [f"  {i}. {_call_line(c)}" for i, c in enumerate(agent.tool_calls, 1)]
    if agent.structured_output is not None:
        answer = json.dumps(agent.structured_output, ensure_ascii=False)
        lines.append(f"  - answer: {_one_line(answer, 600)}")
    lines += [f"  - error: {_one_line(e, 300)}" for e in agent.errors]
    return lines


def _unknown(run: RunResult) -> str:
    n = run.unknown_costs
    return f" + {n} session(s) without an estimate (charged the run budget)" if n else ""


def _run_lines(run: RunResult) -> list[str]:
    lines = [
        "",
        f"### repeat {run.repeat}: {run.status} — {run.turns} turns, "
        f"est. ${run.cost_estimate_usd:.2f} (estimate, not a charge)"
        f"{_unknown(run)}, {run.duration_sec:.0f} s",
        f"- subscription: {billing_line(run_billing(run))}",
    ]
    lines += [f"- {run.detail}"] if run.detail else []
    lines += [_check_line(c) for c in run.checks]
    return lines + [line for agent in run.agents for line in _agent_lines(agent)]


def _header(report: SuiteReport) -> list[str]:
    lines = [
        f"# Claude end-to-end suite (H-05): {report.status}",
        "",
        f"- started: {report.started_at}; model: `{report.model}`; repeats: {report.repeats}",
        f"- {COST_LABEL}: ${report.cost_estimate_usd:.2f} "
        f"(ceiling ${report.cost_ceiling_usd:.2f}); usage ceiling {report.usage_ceiling:.2f}",
        f"- subscription: {billing_line(report.billing)}",
    ]
    return lines + ([f"- note: {report.detail}"] if report.detail else [])


def _table(report: SuiteReport) -> list[str]:
    lines = [
        "",
        "| scenario | category | status | passed / needed | turns | est. cost |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for s in report.scenarios:
        turns = "/".join(str(r.turns) for r in s.runs) or "-"
        cost = sum(r.cost_estimate_usd for r in s.runs)
        lines.append(
            f"| {s.id} | {s.category} | {s.status} | {s.passed} / {s.needed} | {turns} | "
            f"${cost:.2f} |"
        )
    return lines


def markdown(report: SuiteReport) -> str:
    lines = _header(report) + _table(report)
    for s in report.scenarios:
        lines += ["", f"## {s.id}: {s.title}"]
        lines += [line for run in s.runs for line in _run_lines(run)]
    return "\n".join(lines) + "\n"


def _failure_text(runs: list[RunResult]) -> str:
    failed = [
        f"repeat {r.repeat}: {c.kind}: {c.detail}" for r in runs for c in r.checks if not c.passed
    ]
    return "\n".join(failed) or "\n".join(r.detail for r in runs)


def junit(report: SuiteReport) -> str:
    scenarios = report.scenarios
    suite = ET.Element(
        "testsuite",
        name="claude-e2e",
        tests=str(len(scenarios)),
        failures=str(sum(s.status in FAILED for s in scenarios)),
        skipped=str(sum(s.status not in (*FAILED, "PASS") for s in scenarios)),
    )
    for s in scenarios:
        case = ET.SubElement(suite, "testcase", classname="claude_e2e", name=s.id)
        if s.status in FAILED:
            failure = ET.SubElement(case, "failure", message=f"{s.status}: {s.passed}/{s.needed}")
            failure.text = _failure_text(s.runs)
        elif s.status != "PASS":
            ET.SubElement(case, "skipped", message=s.status)
    return ET.tostring(suite, encoding="unicode")


def write_reports(report: SuiteReport, out: Path, secrets: Sequence[str] = ()) -> dict[str, Path]:
    """report.json, report.md and junit.xml, each redacted (secrets and anything token-like)."""
    out.mkdir(parents=True, exist_ok=True)
    texts = {
        "json": ("report.json", report.model_dump_json(indent=2)),
        "markdown": ("report.md", markdown(report)),
        "junit": ("junit.xml", junit(report)),
    }
    paths = {kind: out / name for kind, (name, _) in texts.items()}
    for kind, (_, text) in texts.items():
        paths[kind].write_text(redact(text, secrets), encoding="utf-8")
    return paths
