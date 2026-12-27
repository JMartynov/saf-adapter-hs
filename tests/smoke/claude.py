"""Claude for the smoke tests: an adapter over the H-05 driver, its guards and its verdicts.

Nothing here starts a process or talks to a model; ``saf_testkit.driver.run_agent`` does, and it
returns only when Claude and its MCP server have ended.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

from saf_testkit import billing, driver, policy
from saf_testkit import verdicts as session_verdicts
from saf_testkit.models import AgentTrace, Billing

from .agents import AgentReport, AgentTask, Outcome
from .mcp_client import server_env

DEFAULT_MODEL = "claude-opus-5-6"
MODELS = billing.ALLOWED_MODELS
#: The CLI's estimate at which it ends a session. On a subscription nothing is charged.
SESSION_BUDGET_USD = 2.0
OUTCOMES: dict[str, Outcome] = {
    "LIMIT_REACHED": "LIMIT",
    "PAID_USAGE_BLOCKED": "BLOCKED",
    "BILLING_NOT_VERIFIED": "BLOCKED",
}
#: States of a write call in the MCP server's database that prove that no note was sent.
NOT_SENT = ("REJECTED", "BLOCKED", "STALE_CONTEXT_ABORT")


class GuardedClaude:
    def __init__(self, model: str = DEFAULT_MODEL, test_api_url: str | None = None) -> None:
        self.model = model
        self.sessions = 0
        self._test_api_url = test_api_url  # offline tests only; the driver accepts loopback only
        self._seen = Billing()
        self._stopped: AgentReport | None = None

    @property
    def name(self) -> str:
        return f"Claude ({self.model})"

    def problem(self) -> AgentReport | None:
        """Every guard that needs no session, in the order of H-05. A stop is final."""
        if self._stopped is not None:
            return self._stopped
        try:
            billing.check_environment(os.environ)
            policy.check_machine_policy()
            billing.check_model(self.model)
            token = driver.load_token(os.environ)
            if not (token or "").strip():
                return AgentReport("MISSING", f"{billing.TOKEN_VAR} is not set", note_sent=False)
            billing.require_token(token)
        except billing.BillingGuardError as exc:
            return AgentReport("BLOCKED", str(exc), note_sent=False)
        over = billing.usage_ceiling_problem(self._seen, billing.DEFAULT_USAGE_CEILING)
        return AgentReport("LIMIT", over, note_sent=False) if over else None

    async def run(self, task: AgentTask) -> AgentReport:
        problem = self.problem()
        if problem is not None:
            return problem
        self.sessions += 1
        token = billing.require_token(driver.load_token(os.environ))
        trace = await driver.run_agent(self._session(task), token, [])
        self._seen = trace.billing if trace.billing.events else self._seen
        report = _report(trace, notes_possible(task.server.database))
        report.usage = f"Claude session {self.sessions}: {report.usage}"
        if report.outcome in ("LIMIT", "BLOCKED"):
            self._stopped = AgentReport(report.outcome, report.detail, note_sent=False)
        return report

    def _session(self, task: AgentTask) -> driver.AgentRun:
        return driver.AgentRun(
            name="smoke",
            prompts=[task.prompt],
            config=task.server.config,
            cwd=task.server.config.parent,
            model=self.model,
            max_turns=task.max_turns,
            server_env=server_env(os.environ, {}),
            server_secrets=dict(task.server.secrets),
            max_budget_usd=SESSION_BUDGET_USD,
            timeout_sec=task.timeout,
            test_api_url=self._test_api_url,
        )


def _verdict(trace: AgentTrace) -> tuple[Outcome, str]:
    """Billing stops first, then errors, as in H-05; only a complete session is ``OK``."""
    stop = session_verdicts.stop_status([trace])
    if stop is not None:
        return OUTCOMES[stop[0]], stop[1]
    cause = session_verdicts.error_cause(trace)
    if cause is None and trace.result_subtype != "success":
        cause = f"the session ended with {trace.result_subtype}"
    return ("OK", "") if cause is None else ("ERROR", cause)


def _report(trace: AgentTrace, note_sent: bool) -> AgentReport:
    outcome, detail = _verdict(trace)
    summary = (trace.structured_output or {}).get("summary")
    cost = trace.cost_estimate_usd
    return AgentReport(
        outcome,
        detail,
        answer=str(summary or trace.final_text),
        tools=[
            c.name
            for c in trace.steps
            if c.name != "StructuredOutput" and not c.is_error and c.text  # answered
        ],
        note_sent=note_sent,
        usage=f"{trace.responses} model responses"
        + (f", estimate ${cost:.2f} (not a charge)" if cost is not None else ""),
    )


def notes_possible(database: Path | None) -> bool:
    """``False`` only when the MCP server certainly sent no note: before it sends one it records
    the call in its database, also a call that Claude's output did not show any more."""
    if database is None:
        return True
    if not database.exists():
        return False  # the server never started
    try:
        with closing(sqlite3.connect(database)) as db:
            states = [str(row[0]) for row in db.execute("SELECT fsm_state FROM workflow_runs")]
    except sqlite3.Error:
        return True
    return any(state not in NOT_SENT for state in states)
