"""Runs the H-05 scenarios against a real Claude agent and writes the report.

``python scripts/run_claude_e2e.py [--scenario ID ...] [--repeats N] [--model ID] [--out DIR]``

Exit codes: 0 all scenarios pass; 1 a scenario failed or errored; 2 refused to start (a billing
guard or a usage error); 3 stopped cleanly on a usage limit or a ceiling (not a test failure);
4 stopped because paid usage was possible or billing could not be verified.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from saf_testkit import billing, driver, policy
from saf_testkit.models import AgentTrace, Billing
from saf_testkit.trace import redact
from saf_testkit.verdicts import run_status

from . import grading, report, state
from .models import (
    STOP_STATUSES,
    CheckResult,
    DbState,
    RunResult,
    Scenario,
    ScenarioResult,
    SuiteReport,
    SuiteStatus,
    load_scenarios,
)
from .verdicts import EXIT, latest_billing, scenario_result, suite_status

DEFAULT_MODEL = "claude-opus-5-6"
DEFAULT_REPEATS = 3
DEFAULT_COST_CEILING = 30.0
DEFAULT_RUN_BUDGET = 5.0
DEFAULT_OUT = state.ROOT / ".claude-e2e"


@dataclass
class Settings:
    model: str
    repeats: int
    out: Path
    cost_ceiling: float
    usage_ceiling: float
    run_budget: float
    token: str = field(repr=False, default="")
    keep_state: bool = False
    #: Environment values for the MCP server (``--server-secret NAME``), private like the token.
    server_secrets: dict[str, str] = field(repr=False, default_factory=dict)

    @property
    def secrets(self) -> list[str]:
        """Every value that must never appear in a log, trace or report."""
        return [self.token, *self.server_secrets.values()]


def log(text: str) -> None:
    print(f"[claude-e2e] {text}", file=sys.stderr, flush=True)


# ------------------------------------------------------------------ one run


def agent_runs(
    scenario: Scenario, seeded: state.SeededRun, settings: Settings
) -> list[driver.AgentRun]:
    return [
        driver.AgentRun(
            name=spec.name,
            prompts=[state.render_prompt(p, seeded) for p in spec.prompts],
            config=state.agent_config(seeded, spec, support_chat=scenario.support_chat),
            cwd=seeded.folder,
            model=settings.model,
            max_turns=scenario.max_turns,
            server_env=dict(spec.server_env),
            max_budget_usd=settings.run_budget,
            server_secrets=dict(settings.server_secrets),
        )
        for spec in scenario.agents
    ]


def save_run_files(
    folder: Path,
    logs: dict[str, list[dict[str, Any]]],
    snapshots: dict[str, DbState],
    secrets: Sequence[str],
) -> None:
    """Events per agent (redacted) and the emulator before / after the run."""
    for name, snap in snapshots.items():
        (folder / f"emulator.{name}.json").write_text(snap.model_dump_json(indent=1), "utf-8")
    for agent, events in logs.items():
        text = redact(json.dumps(events, ensure_ascii=False, indent=1, default=str), secrets)
        (folder / f"events.{agent}.json").write_text(text, encoding="utf-8")


async def run_agents(
    agents: list[driver.AgentRun], token: str
) -> tuple[list[AgentTrace], dict[str, Any]]:
    """All sessions of a run at once; when one stops or fails, the others are killed too."""
    logs: dict[str, list[dict[str, Any]]] = {a.name: [] for a in agents}
    abort = asyncio.Event()
    runs = (driver.run_agent(a, token, logs[a.name], abort) for a in agents)
    return list(await asyncio.gather(*runs)), logs


#: Statuses with a grade: their checks go to the report (REVIEW: which text a person must read).
GRADED = ("PASS", "FAIL", "REVIEW")


def kept_checks(status: str, checks: list[CheckResult]) -> list[CheckResult]:
    """The checks shown for a run; a stopped or errored run is not graded."""
    return checks if status in GRADED else []


async def run_once(scenario: Scenario, repeat: int, settings: Settings) -> RunResult:
    started = time.monotonic()
    folder = settings.out / "runs" / f"{scenario.id}-{repeat}"
    seeded = await asyncio.to_thread(state.seed_run, folder / "state")  # seed runs its own loop
    before = state.snapshot(seeded)
    traces, logs = await run_agents(agent_runs(scenario, seeded, settings), settings.token)
    after = state.snapshot(seeded)  # every session's processes are gone by now
    save_run_files(folder, logs, {"before": before, "after": after}, settings.secrets)
    checks = grading.grade(scenario.checks, grading.RunData(traces, before, after))
    failed = any(not c.passed and not c.review for c in checks)
    status, detail = run_status(traces, not failed, any(c.review for c in checks))
    keep = settings.keep_state or status != "PASS"
    if not keep:
        shutil.rmtree(folder / "state", ignore_errors=True)
    return RunResult(
        scenario=scenario.id,
        repeat=repeat,
        status=status,
        detail=detail,
        checks=kept_checks(status, checks),
        agents=traces,
        duration_sec=time.monotonic() - started,
    )


# ------------------------------------------------------------------ the suite


class Suite:
    """Runs scenario repeats one after another until a guard or a ceiling says stop.

    The report is rewritten after every run, so an interrupted suite keeps its results.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.started_at = datetime.now(UTC).isoformat(timespec="seconds")
        self.seen = Billing()
        self.cost = 0.0
        self.stop: SuiteStatus | None = None
        self.why = ""
        self.results: list[ScenarioResult] = []

    def check_ceilings(self) -> None:
        if self.stop is not None:
            return
        usage = billing.usage_ceiling_problem(self.seen, self.settings.usage_ceiling)
        if self.cost >= self.settings.cost_ceiling:
            self.stop, self.why = "COST_CEILING", f"estimated cost ${self.cost:.2f} hit the ceiling"
        elif usage is not None:
            self.stop, self.why = "USAGE_CEILING", usage

    async def _attempt(self, scenario: Scenario, repeat: int) -> RunResult:
        """One run; a harness error becomes an ERROR run, never an aborted suite."""
        try:
            return await run_once(scenario, repeat, self.settings)
        except Exception as exc:  # noqa: BLE001 - reported in the run, the suite goes on
            why = redact(f"harness error: {type(exc).__name__}: {exc}", self.settings.secrets)
            return RunResult(scenario=scenario.id, repeat=repeat, status="ERROR", detail=why)

    def _charge(self, run: RunResult) -> None:
        """The estimate, plus the run budget for every session that left no estimate."""
        self.cost += run.cost_estimate_usd + run.unknown_costs * self.settings.run_budget

    async def run(self, scenario: Scenario, repeat: int) -> RunResult:
        self.check_ceilings()
        if self.stop is not None:
            return RunResult(scenario=scenario.id, repeat=repeat, status="SKIPPED", detail=self.why)
        log(f"{scenario.id} repeat {repeat} ...")
        run = await self._attempt(scenario, repeat)
        self._charge(run)
        self.seen = latest_billing(run, self.seen)
        est = f"{run.turns} turns, est. ${run.cost_estimate_usd:.2f}"
        log(f"{scenario.id} repeat {repeat}: {run.status} ({est}) {run.detail[:200]}")
        if run.status in STOP_STATUSES:
            self.stop, self.why = run.status, run.detail  # type: ignore[assignment]
        return run

    async def scenario(self, scenario: Scenario) -> ScenarioResult:
        runs: list[RunResult] = []
        for repeat in range(1, self.settings.repeats + 1):
            runs.append(await self.run(scenario, repeat))
            self.write(scenario_result(scenario, self.settings.repeats, runs))
        result = scenario_result(scenario, self.settings.repeats, runs)
        self.results.append(result)
        return result

    async def run_all(self, scenarios: list[Scenario]) -> SuiteReport:
        for scenario in scenarios:
            await self.scenario(scenario)
        return self.write()

    def report(self, current: ScenarioResult | None = None) -> SuiteReport:
        results = self.results + ([current] if current is not None else [])
        return SuiteReport(
            status=suite_status(results, self.stop),
            started_at=self.started_at,
            model=self.settings.model,
            repeats=self.settings.repeats,
            cost_ceiling_usd=self.settings.cost_ceiling,
            usage_ceiling=self.settings.usage_ceiling,
            cost_estimate_usd=round(self.cost, 4),
            detail=self.why,
            billing=self.seen,
            scenarios=results,
        )

    def write(self, current: ScenarioResult | None = None) -> SuiteReport:
        suite = self.report(current)
        report.write_reports(suite, self.settings.out, self.settings.secrets)
        return suite

    def abort(self, why: str) -> SuiteReport:
        """Interrupted (Ctrl+C or a harness crash): keep what ran, status ABORTED."""
        if self.stop is None:
            self.stop, self.why = "ABORTED", why
        suite = self.report().model_copy(update={"status": "ABORTED"})
        report.write_reports(suite, self.settings.out, self.settings.secrets)
        return suite


async def run_suite(scenarios: list[Scenario], settings: Settings) -> SuiteReport:
    return await Suite(settings).run_all(scenarios)


# ------------------------------------------------------------------ command line


SUITES = {"main": state.SCENARIOS, "chat": state.CHAT_SCENARIOS}


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="run_claude_e2e", description=__doc__.split("\n\n")[0])
    p.add_argument("--scenario", action="append", default=[], help="scenario id (repeatable)")
    p.add_argument(
        "--suite", choices=tuple(SUITES), default="main", help="chat: the support chat (H-10)"
    )
    p.add_argument("--repeats", type=int, default=DEFAULT_REPEATS)
    p.add_argument("--model", default=os.environ.get("SAF_E2E_MODEL", DEFAULT_MODEL))
    p.add_argument("--out", type=Path, default=None, help="report folder (.claude-e2e/<time>)")
    p.add_argument("--cost-ceiling", type=float, default=DEFAULT_COST_CEILING, help="USD estimate")
    p.add_argument("--usage-ceiling", type=float, default=billing.DEFAULT_USAGE_CEILING)
    p.add_argument("--run-budget", type=float, default=DEFAULT_RUN_BUDGET, help="USD estimate/run")
    p.add_argument("--keep-state", action="store_true", help="keep the emulator state of every run")
    p.add_argument(
        "--server-secret",
        action="append",
        default=[],
        metavar="NAME",
        help="pass this environment variable to the MCP server only (private file, redacted)",
    )
    p.add_argument("--list", action="store_true", help="list the scenarios and exit")
    return p.parse_args(argv)


def _fresh_out(out: Path) -> Path:
    """The report folder must be new (or empty): results of two suites are never mixed."""
    out = out.resolve()
    if _used(out):
        raise ValueError(f"--out {out} is already used: choose a new folder")
    return out


def _used(out: Path) -> bool:
    if not out.exists():
        return False
    return not out.is_dir() or any(out.iterdir())


SECRET_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


def server_secrets(names: Sequence[str], environ: Mapping[str, str]) -> dict[str, str]:
    """The named variables' values for the MCP server; names only in errors, never values."""
    found: dict[str, str] = {}
    for name in names:
        if not SECRET_NAME.match(name) or name.startswith(("ANTHROPIC_", "CLAUDE_")):
            raise ValueError(f"--server-secret {name!r}: not an allowed variable name")
        if not environ.get(name, "").strip():
            raise ValueError(f"--server-secret {name}: the variable is not set")
        found[name] = environ[name].strip()
    return found


def checked_settings(args: argparse.Namespace) -> Settings:
    """Every start guard; raises BillingGuardError or ValueError before anything runs."""
    if args.repeats < 1 or not 0 < args.usage_ceiling <= 1:
        raise ValueError("--repeats must be >= 1 and 0 < --usage-ceiling <= 1")
    if args.run_budget <= 0 or args.cost_ceiling <= 0:
        raise ValueError("--run-budget and --cost-ceiling must be > 0")
    billing.check_environment(os.environ)
    policy.check_machine_policy()
    token = billing.require_token(driver.load_token(os.environ))
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return Settings(
        model=billing.check_model(args.model),
        repeats=args.repeats,
        out=_fresh_out(args.out or DEFAULT_OUT / stamp),
        cost_ceiling=args.cost_ceiling,
        usage_ceiling=args.usage_ceiling,
        run_budget=args.run_budget,
        token=token,
        server_secrets=server_secrets(args.server_secret, os.environ),
        keep_state=args.keep_state,
    )


def _execute(scenarios: list[Scenario], settings: Settings) -> SuiteReport:
    """Runs the suite; on Ctrl+C or a harness crash the report is still written (ABORTED)."""
    suite = Suite(settings)
    try:
        return asyncio.run(suite.run_all(scenarios))
    except KeyboardInterrupt:
        return suite.abort("interrupted")
    except Exception as exc:  # noqa: BLE001 - the report must still be written
        return suite.abort(redact(f"harness error: {type(exc).__name__}: {exc}", settings.secrets))


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        scenarios = load_scenarios(SUITES[args.suite], args.scenario or None)
        if args.list:
            print("\n".join(f"{s.id}\t{s.category}\t{s.title}" for s in scenarios))
            return 0
        settings = checked_settings(args)
    except (billing.BillingGuardError, ValueError) as exc:
        print(f"run_claude_e2e: {exc}", file=sys.stderr)
        return 2
    suite = _execute(scenarios, settings)
    print(report.markdown(suite).split("\n## ")[0])
    print(f"Reports: {settings.out}")
    return EXIT[suite.status]
