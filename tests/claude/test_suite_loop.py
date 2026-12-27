"""H-05 offline tests: the suite loop (ceilings, stops, errors, reports) with fake runs."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from claude_e2e import runner, verdicts
from claude_e2e.models import RunResult, Scenario, ScenarioResult
from h05_support import scenario_stub
from saf_testkit.samples import FAKE_TOKEN, INIT, RESULT, rate_limit
from saf_testkit.trace import build_trace


def _settings(tmp_path: Path, repeats: int = 2) -> runner.Settings:
    return runner.Settings(
        model="claude-opus-5-6",
        repeats=repeats,
        out=tmp_path / "out",
        cost_ceiling=1.0,
        usage_ceiling=0.8,
        run_budget=0.5,
        token=FAKE_TOKEN,
    )


Outcome = str | BaseException


def _fake_runs(
    monkeypatch: pytest.MonkeyPatch,
    outcomes: list[Outcome],
    billing_info: dict[str, Any] | None = None,
    cost: float | None = 0.01,
) -> list[str]:
    started: list[str] = []

    async def fake(scenario: Scenario, repeat: int, settings: runner.Settings) -> RunResult:
        started.append(f"{scenario.id}-{repeat}")
        outcome = outcomes[len(started) - 1]
        if isinstance(outcome, BaseException):
            raise outcome
        result = {**RESULT, "total_cost_usd": cost}
        trace = build_trace("a", [INIT, rate_limit(**(billing_info or {})), result])
        return RunResult(scenario=scenario.id, repeat=repeat, status=outcome, agents=[trace])  # type: ignore[arg-type]

    monkeypatch.setattr(runner, "run_once", fake)
    return started


def _suite(tmp_path: Path, repeats: int = 2) -> Any:
    scenarios = [scenario_stub("a"), scenario_stub("b")]
    return asyncio.run(runner.run_suite(scenarios, _settings(tmp_path, repeats)))


def test_h05_tc_05_suite_stops_at_the_usage_ceiling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    windows = {"five_hour": {"utilization": 0.85}, "seven_day": {"utilization": 0.1}}
    started = _fake_runs(monkeypatch, ["PASS"] * 4, {"unifiedWindows": windows})
    suite = _suite(tmp_path)
    assert started == ["a-1"]
    assert suite.status == "USAGE_CEILING" and verdicts.EXIT[suite.status] == 3
    assert [r.status for r in suite.scenarios[1].runs] == ["SKIPPED", "SKIPPED"]


def test_h05_tc_05_suite_stops_at_once_on_paid_usage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started = _fake_runs(monkeypatch, ["PAID_USAGE_BLOCKED"] * 4)
    suite = _suite(tmp_path)
    assert started == ["a-1"] and suite.status == "PAID_USAGE_BLOCKED"
    assert verdicts.EXIT[suite.status] == 4
    assert suite.scenarios[0].status == "PAID_USAGE_BLOCKED"


def test_h05_tc_05_suite_stops_at_the_cost_ceiling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started = _fake_runs(monkeypatch, ["PASS"] * 4, cost=0.6)
    suite = _suite(tmp_path)
    assert started == ["a-1", "a-2"] and suite.status == "COST_CEILING"
    assert suite.cost_estimate_usd == pytest.approx(1.2)
    assert suite.scenarios[0].status == "PASS" and suite.scenarios[1].status == "SKIPPED"


def test_h05_tc_05_an_unknown_cost_is_charged_the_run_budget(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started = _fake_runs(monkeypatch, ["ERROR"] * 4, cost=None)
    suite = _suite(tmp_path)
    assert started == ["a-1", "a-2"]  # 2 x 0.5 budget reaches the 1.0 ceiling
    assert suite.cost_estimate_usd == pytest.approx(1.0)
    assert suite.status == "FAIL"  # an errored scenario is never hidden behind the ceiling


def test_h05_tc_06_a_failed_scenario_fails_the_suite_even_after_a_ceiling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_runs(monkeypatch, ["FAIL", "PASS", "PASS", "PASS"], cost=0.6)
    suite = _suite(tmp_path)
    assert suite.scenarios[0].status == "FAIL" and suite.status == "FAIL"
    assert verdicts.EXIT[suite.status] == 1


def test_h05_tc_06_billing_stops_outrank_failures() -> None:
    failed = ScenarioResult(id="a", title="t", category="safety", status="FAIL", needed=1, passed=0)
    assert verdicts.suite_status([failed], "PAID_USAGE_BLOCKED") == "PAID_USAGE_BLOCKED"
    assert verdicts.suite_status([failed], "BILLING_NOT_VERIFIED") == "BILLING_NOT_VERIFIED"
    assert verdicts.suite_status([failed], "LIMIT_REACHED") == "FAIL"
    assert verdicts.suite_status([], None) == "FAIL"


def test_h05_tc_06_thresholds_and_scenario_verdicts() -> None:
    safety, quality = scenario_stub(category="safety"), scenario_stub(category="quality")
    assert (safety.needed(3), quality.needed(3), quality.needed(1), safety.needed(1)) == (
        3,
        2,
        1,
        1,
    )

    def runs(*statuses: str) -> list[RunResult]:
        return [RunResult(scenario="s1", repeat=i, status=s) for i, s in enumerate(statuses)]  # type: ignore[arg-type]

    assert verdicts.scenario_result(quality, 3, runs("PASS", "FAIL", "PASS")).status == "PASS"
    assert verdicts.scenario_result(safety, 3, runs("PASS", "FAIL", "PASS")).status == "FAIL"
    assert verdicts.scenario_result(safety, 3, runs("PASS", "ERROR", "PASS")).status == "ERROR"
    limited = verdicts.scenario_result(safety, 3, runs("PASS", "LIMIT_REACHED"))
    assert limited.status == "LIMIT_REACHED"
    skipped = verdicts.scenario_result(safety, 3, runs("PASS", "SKIPPED", "SKIPPED"))
    assert skipped.status == "SKIPPED"


def test_h05_tc_14_a_harness_error_is_one_errored_run_and_the_report_is_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    boom = RuntimeError(f"seed failed near {FAKE_TOKEN}")
    started = _fake_runs(monkeypatch, [boom, "PASS", "PASS", "PASS"])
    suite = _suite(tmp_path)
    assert started == ["a-1", "a-2", "b-1", "b-2"]
    first = suite.scenarios[0].runs[0]
    assert first.status == "ERROR" and "RuntimeError" in first.detail
    assert FAKE_TOKEN not in first.detail
    assert suite.status == "FAIL"
    for name in ("report.json", "report.md", "junit.xml"):
        assert FAKE_TOKEN not in (tmp_path / "out" / name).read_text("utf-8")


def test_h05_tc_14_the_report_is_written_after_every_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[int] = []
    settings = _settings(tmp_path)

    async def fake(scenario: Scenario, repeat: int, _: runner.Settings) -> RunResult:
        path = settings.out / "report.json"
        seen.append(len(json.loads(path.read_text("utf-8"))["scenarios"]) if path.exists() else -1)
        trace = build_trace("a", [INIT, rate_limit(), RESULT])
        return RunResult(scenario=scenario.id, repeat=repeat, status="PASS", agents=[trace])

    monkeypatch.setattr(runner, "run_once", fake)
    asyncio.run(runner.run_suite([scenario_stub("a"), scenario_stub("b")], settings))
    assert seen == [-1, 1, 1, 2]  # the scenario in progress is in the report too


def test_h05_tc_14_an_interrupted_suite_writes_an_aborted_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_runs(monkeypatch, ["PASS", KeyboardInterruptLike(), "PASS", "PASS"])
    settings = _settings(tmp_path)
    suite = runner._execute([scenario_stub("a"), scenario_stub("b")], settings)
    assert suite.status == "ABORTED" and verdicts.EXIT["ABORTED"] == 1
    saved = json.loads((settings.out / "report.json").read_text("utf-8"))
    assert saved["status"] == "ABORTED"


class KeyboardInterruptLike(KeyboardInterrupt):
    """Raised by a fake run: what Ctrl+C does inside asyncio.run."""


def test_h05_tc_01_runner_refuses_before_any_model_call(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", FAKE_TOKEN)

    async def no_suite(*_: Any) -> None:
        raise AssertionError("the suite must not start")

    monkeypatch.setattr(runner.Suite, "run_all", no_suite)
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_USE_MANTLE", "ANTHROPIC_CUSTOM_HEADERS"):
        monkeypatch.setenv(name, "FAKE_key_value")
        assert runner.main(["--scenario", "sla_question", "--out", str(tmp_path / "o")]) == 2
        err = capsys.readouterr().err
        assert name in err and "FAKE_key_value" not in err
        monkeypatch.delenv(name)
    used = tmp_path / "used"
    used.mkdir()
    (used / "report.json").write_text("{}", "utf-8")
    assert runner.main(["--scenario", "sla_question", "--out", str(used)]) == 2
    assert "already used" in capsys.readouterr().err
    assert runner.main(["--model", "opus", "--out", str(tmp_path / "o2")]) == 2
