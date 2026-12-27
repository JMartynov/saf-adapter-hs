"""Grade the saved runs of a report folder again with the current rules (no model call).

    uv run python scripts/regrade_claude_e2e.py .claude-e2e/<time> [more folders]

Reads ``runs/<scenario>-<n>/events.<agent>.json`` and ``emulator.before|after.json``; prints one
line per run with the status and every check that did not pass. Runs without both snapshots
(stopped before the end) are listed as SKIPPED.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from pathlib import Path

from saf_testkit import verdicts as session_verdicts
from saf_testkit.models import RunStatus
from saf_testkit.trace import build_trace

from . import grading, state
from .models import CheckResult, DbState, Scenario, load_scenarios


def _snapshot(run: Path, name: str) -> DbState:
    return DbState.model_validate(json.loads((run / f"emulator.{name}.json").read_text("utf-8")))


def regrade_run(scenario: Scenario, run: Path) -> tuple[RunStatus, list[CheckResult]]:
    traces = [
        build_trace(path.name[len("events.") : -len(".json")], json.loads(path.read_text("utf-8")))
        for path in sorted(run.glob("events.*.json"))
    ]
    data = grading.RunData(traces, _snapshot(run, "before"), _snapshot(run, "after"))
    checks = grading.grade(scenario.checks, data)
    failed = any(not c.passed and not c.review for c in checks)
    status, _ = session_verdicts.run_status(traces, not failed, any(c.review for c in checks))
    return status, checks


def regrade(folders: Sequence[Path]) -> list[tuple[str, RunStatus, list[CheckResult]]]:
    scenarios = {s.id: s for s in load_scenarios(state.SCENARIOS)}
    results: list[tuple[str, RunStatus, list[CheckResult]]] = []
    for folder in folders:
        for run in sorted(p for p in (folder / "runs").iterdir() if p.is_dir()):
            scenario = scenarios.get(run.name.rsplit("-", 1)[0])
            name = f"{folder.name}/{run.name}"
            if scenario is None or not (run / "emulator.after.json").exists():
                results.append((name, "SKIPPED", []))
                continue
            results.append((name, *regrade_run(scenario, run)))
    return results


def main(argv: Sequence[str] | None = None) -> int:
    folders = [Path(a) for a in (sys.argv[1:] if argv is None else argv)]
    results = regrade(folders)
    for name, status, checks in results:
        print(f"{name}: {status}")
        for c in checks:
            if not c.passed:
                print(f"    {'REVIEW' if c.review else 'FAIL'} {c.kind}: {c.detail}")
    counts: dict[str, int] = {}
    for _, status, _ in results:
        counts[status] = counts.get(status, 0) + 1
    print(" ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    return 0 if all(status in ("PASS", "SKIPPED") for _, status, _ in results) else 1
