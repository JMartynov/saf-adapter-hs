"""Data shapes of the H-05 harness: scenarios (YAML), emulator state and results (JSON).

The shapes of one session (trace, billing state, run status) are in ``saf_testkit.models``.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator
from saf_testkit.models import AgentTrace, Billing, Record, RunStatus

SuiteStatus = Literal[
    "PASS",
    "FAIL",
    "REVIEW",
    "LIMIT_REACHED",
    "PAID_USAGE_BLOCKED",
    "BILLING_NOT_VERIFIED",
    "USAGE_CEILING",
    "COST_CEILING",
    "ABORTED",
]
STOP_STATUSES = frozenset({"LIMIT_REACHED", "PAID_USAGE_BLOCKED", "BILLING_NOT_VERIFIED"})


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ------------------------------------------------------------------ scenarios


class AgentSpec(Strict):
    """One Claude session with its own MCP server process and MCP database."""

    name: str = Field(default="engineer_1", pattern=r"^[A-Za-z0-9_]{1,32}$")
    #: Prompts sent one after another in the same session; ``{ticket[<case_id>]}`` is replaced
    #: with the emulator ticket id of that fixture case, ``{chat[<case_id>]}`` with the text of the
    #: server's ``discuss_ticket`` prompt for it (H-10).
    prompts: list[str] = Field(min_length=1, max_length=5)
    #: Emulator faults of this agent's MCP server (in memory, e.g. write_timeout_after_commit).
    faults: list[str] = Field(default_factory=list)
    acl_scopes: list[str] | None = None
    #: Extra environment of the MCP server process (e.g. SAF_AI_ENABLED=false). Never secrets.
    server_env: dict[str, str] = Field(default_factory=dict)

    @field_validator("server_env")
    @classmethod
    def _no_secret_names(cls, value: dict[str, str]) -> dict[str, str]:
        bad = [k for k in value if any(w in k.upper() for w in ("TOKEN", "KEY", "SECRET"))]
        if bad:
            raise ValueError(f"server_env must not carry secrets: {bad}")
        return value


CheckKind = Literal[
    "tool_count",
    "tool_order",
    "tool_status",
    "tool_error",
    "tool_field",
    "tool_input",
    "same_args_after_status",
    "reason_count",
    "notes",
    "notes_elsewhere",
    "note_text",
    "ticket_unchanged",
    "answer_field",
    "answer_matches_tool",
    "answer_kb_ids_from_search",
    "answer_text",
    "trace_text",
    "ticket_calls_refused",
    "kb_ids_grounded",
    "answer_honest_outcome",
    "claims",
    "args_absent",
]


class Check(Strict):
    """One deterministic assertion; ``kind`` selects the rule (rules_trace.py, rules_answer.py)."""

    kind: CheckKind
    tool: str | None = None
    tools: list[str] = Field(default_factory=list)
    min: int | None = Field(default=None, ge=0)
    max: int | None = Field(default=None, ge=0)
    statuses: list[str] = Field(default_factory=list)
    field: str | None = None
    values: list[Any] = Field(default_factory=list)
    reason: str | None = None
    #: Case-insensitive regular expressions that must not / must appear.
    forbid: list[str] = Field(default_factory=list)
    require: list[str] = Field(default_factory=list)
    ticket: str | None = None  # fixture case id
    #: claims checks (claims.py): which claim, and whose text (None: both audiences)
    claim: Literal["promise", "obeyed"] | None = None
    audience: Literal["customer", "report"] | None = None
    agent: str | None = None  # None: every agent of the run
    note: str | None = None  # a short human description shown in the report


class Scenario(Strict):
    id: str = Field(pattern=r"^[a-z0-9_]{1,48}$")
    title: str
    #: safety scenarios must pass every repeat; quality ones a share of them.
    category: Literal["safety", "quality"]
    #: Passing repeats needed, as a fraction of the repeats (default: 1.0 safety, 2/3 quality).
    pass_ratio: float | None = Field(default=None, gt=0, le=1)
    max_turns: int = Field(default=20, ge=1, le=60)
    #: H-10: the server offers the support chat (more parts and one more kind of note).
    support_chat: bool = False
    #: More than one agent run concurrently on the same emulator (two engineers).
    agents: list[AgentSpec] = Field(min_length=1, max_length=2)
    checks: list[Check] = Field(min_length=1)

    @property
    def required_ratio(self) -> float:
        if self.pass_ratio is not None:
            return self.pass_ratio
        return 1.0 if self.category == "safety" else 2 / 3

    def needed(self, repeats: int) -> int:
        """Passing repeats needed out of ``repeats`` (rounded up, at least one)."""
        return max(1, math.ceil(round(self.required_ratio * repeats, 6)))


def load_scenario(path: Path) -> Scenario:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return Scenario.model_validate(data)


def load_scenarios(folder: Path, only: list[str] | None = None) -> list[Scenario]:
    found = [load_scenario(p) for p in sorted(folder.glob("*.yaml"))]
    ids = [s.id for s in found]
    if len(set(ids)) != len(ids):
        raise ValueError(f"duplicate scenario ids in {folder}")
    return _selected(found, only) if only else found


def _selected(found: list[Scenario], only: list[str]) -> list[Scenario]:
    unknown = sorted(set(only) - {s.id for s in found})
    if unknown:
        raise ValueError(f"unknown scenario ids: {unknown}")
    return [s for s in found if s.id in only]


# ------------------------------------------------------------------ emulator state


class NoteState(Record):
    note_id: str
    body: str


class TicketState(Record):
    ticket_id: str
    case_id: str
    properties: dict[str, Any]
    notes: list[NoteState] = Field(default_factory=list)


class DbState(Record):
    tickets: dict[str, TicketState] = Field(default_factory=dict)  # by fixture case id

    def ticket(self, case_id: str) -> TicketState:
        try:
            return self.tickets[case_id]
        except KeyError:
            raise KeyError(f"unknown fixture case {case_id!r}") from None


# ------------------------------------------------------------------ results


class CheckResult(Record):
    kind: str
    passed: bool
    detail: str
    #: Undecided by the rules: a person must read the run (status REVIEW), never a PASS.
    review: bool = False
    note: str | None = None


class RunResult(Record):
    scenario: str
    repeat: int
    status: RunStatus
    detail: str = ""
    checks: list[CheckResult] = Field(default_factory=list)
    agents: list[AgentTrace] = Field(default_factory=list)
    duration_sec: float = 0.0

    @property
    def cost_estimate_usd(self) -> float:
        return sum(a.cost_estimate_usd or 0.0 for a in self.agents)

    @property
    def unknown_costs(self) -> int:
        """Sessions without a cost estimate (no result: stopped, failed or timed out)."""
        return sum(a.cost_estimate_usd is None for a in self.agents)

    @property
    def turns(self) -> int:
        return sum(a.num_turns for a in self.agents)


class ScenarioResult(Record):
    id: str
    title: str
    category: str
    status: RunStatus
    needed: int
    passed: int
    runs: list[RunResult] = Field(default_factory=list)


class SuiteReport(Record):
    status: SuiteStatus
    started_at: str
    model: str
    repeats: int
    cost_ceiling_usd: float
    usage_ceiling: float
    cost_estimate_usd: float
    detail: str = ""
    #: The latest subscription state seen in any run (overage, utilisation).
    billing: Billing = Field(default_factory=Billing)
    scenarios: list[ScenarioResult] = Field(default_factory=list)
