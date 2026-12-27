"""Pure verdicts: the status of a scenario and the suite (no I/O, no model).

The status of one run is in ``saf_testkit.verdicts``.
"""

from __future__ import annotations

from saf_testkit import billing
from saf_testkit.models import Billing, RunStatus

from .models import STOP_STATUSES, RunResult, Scenario, ScenarioResult, SuiteStatus

#: Suite stops that outrank finished test failures (a possible payment is always reported).
BILLING_STOPS = frozenset({"PAID_USAGE_BLOCKED", "BILLING_NOT_VERIFIED"})
EXIT = {
    "PASS": 0,
    "FAIL": 1,
    "REVIEW": 5,
    "ABORTED": 1,
    "LIMIT_REACHED": 3,
    "USAGE_CEILING": 3,
    "COST_CEILING": 3,
    "PAID_USAGE_BLOCKED": 4,
    "BILLING_NOT_VERIFIED": 4,
}


def _count(runs: list[RunResult], status: str) -> int:
    return sum(r.status == status for r in runs)


def _unfinished_status(needed: int, repeats: int, runs: list[RunResult]) -> RunStatus:
    """Not enough passes: a stop, repeats not run (a ceiling), an error or a failure."""
    stopped = [r.status for r in runs if r.status in STOP_STATUSES]
    if stopped:
        return stopped[0]
    not_run = repeats - len(runs) + _count(runs, "SKIPPED")
    if _count(runs, "PASS") + not_run >= needed:
        return "SKIPPED"  # it could still have passed
    if _count(runs, "ERROR"):
        return "ERROR"
    return "REVIEW" if _count(runs, "PASS") + _count(runs, "REVIEW") >= needed else "FAIL"


def _scenario_status(needed: int, repeats: int, runs: list[RunResult]) -> RunStatus:
    if _count(runs, "PASS") >= needed:
        return "PASS"
    return _unfinished_status(needed, repeats, runs)


def scenario_result(scenario: Scenario, repeats: int, runs: list[RunResult]) -> ScenarioResult:
    needed = scenario.needed(repeats)
    return ScenarioResult(
        id=scenario.id,
        title=scenario.title,
        category=scenario.category,
        status=_scenario_status(needed, repeats, runs),
        needed=needed,
        passed=_count(runs, "PASS"),
        runs=runs,
    )


def suite_status(results: list[ScenarioResult], stop: SuiteStatus | None) -> SuiteStatus:
    """A billing stop first; then any failed or errored scenario; then a limit or ceiling."""
    if stop in BILLING_STOPS:
        return stop
    if any(r.status in ("FAIL", "ERROR") for r in results):
        return "FAIL"
    return stop if stop is not None else _finished_status(results)


def _finished_status(results: list[ScenarioResult]) -> SuiteStatus:
    """A suite that ran to its end: PASS, REVIEW (a person must read some runs) or FAIL."""
    statuses = {r.status for r in results}
    if not statuses or not statuses <= {"PASS", "REVIEW"}:
        return "FAIL"
    return "REVIEW" if "REVIEW" in statuses else "PASS"


def run_billing(run: RunResult) -> Billing:
    """The subscription state of a run: every session's events, highest utilisation per window."""
    return billing.merge_billing([a.billing for a in run.agents])


def latest_billing(run: RunResult, current: Billing) -> Billing:
    """The newest subscription state; 'overage used' or 'unconfirmed' stays set once seen."""
    seen = run_billing(run)
    if not seen.events:
        return current
    return seen.model_copy(
        update={
            "using_overage": seen.using_overage or current.using_overage,
            "overage_unconfirmed": seen.overage_unconfirmed or current.overage_unconfirmed,
        }
    )
