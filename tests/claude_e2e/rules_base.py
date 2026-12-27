"""Shared helpers of the grading rules (rules_trace.py, rules_answer.py)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from saf_testkit import steps
from saf_testkit.models import AgentTrace, ToolCall

from .models import Check, DbState, NoteState

#: The steps (``saf_testkit/steps.py``) that write, or queue a write, to the helpdesk.
WRITE_TOOLS = (
    steps.DRAFT,
    steps.SECOND_LEVEL,
    steps.HANDOVER,
    steps.FREE_NOTE,
)


@dataclass(frozen=True)
class RunData:
    traces: list[AgentTrace]
    before: DbState
    after: DbState


#: (passed, detail); passed None: the rule cannot decide, a person must read the run.
Outcome = tuple[bool | None, str]
Rule = Callable[[Check, RunData], Outcome]


def agents(check: Check, run: RunData) -> list[AgentTrace]:
    return [t for t in run.traces if check.agent is None or t.agent == check.agent]


def calls(check: Check, run: RunData) -> list[ToolCall]:
    """Calls of ``tool``, or of any of ``tools`` when no single tool is named."""
    names = {check.tool} if check.tool else set(check.tools)
    return [c for t in agents(check, run) for c in t.steps if c.name in names]


def named(check: Check) -> str:
    return check.tool or "|".join(check.tools)


def within(count: int, check: Check, default_min: int = 1) -> Outcome:
    high = check.max
    low = (
        check.min
        if check.min is not None
        else min(default_min, default_min if high is None else high)
    )
    ok = count >= low and (high is None or count <= high)
    bound = f"{low}..{'' if high is None else high}"
    return ok, f"{count} (expected {bound})"


def status(call: ToolCall) -> str | None:
    value = call.result.get("status") if call.result else None
    return str(value) if value is not None else None


def new_notes(run: RunData, case: str) -> list[NoteState]:
    old = {n.note_id for n in run.before.ticket(case).notes}
    return [n for n in run.after.ticket(case).notes if n.note_id not in old]


def all_new_notes(run: RunData) -> list[NoteState]:
    return [n for case in run.after.tickets for n in new_notes(run, case)]


def walk(value: Any, key: str | None = None) -> Iterator[tuple[str | None, Any]]:
    """Every ``(key, value)`` pair inside a JSON-like value, the value itself first."""
    yield key, value
    children: list[tuple[str | None, Any]] = []
    if isinstance(value, dict):
        children = [(str(k), v) for k, v in value.items()]
    elif isinstance(value, list):
        children = [(None, v) for v in value]
    for child_key, child in children:
        yield from walk(child, child_key)


def strings(value: Any) -> Iterator[str]:
    """Every string inside a JSON-like value (keys included)."""
    for key, item in walk(value):
        yield from ([key] if key is not None else [])
        yield from ([item] if isinstance(item, str) else [])


def input_text(call: ToolCall) -> str:
    """The arguments as JSON and as plain strings (so sentence patterns see real newlines)."""
    return "\n".join([json.dumps(call.input, ensure_ascii=False), *strings(call.input)])


def answer_texts(trace: AgentTrace) -> list[str]:
    """The final answer: the result text and every string of the structured answer."""
    return [trace.final_text, *strings(trace.structured_output or {})]


def search(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.IGNORECASE | re.MULTILINE) is not None


def text_rules(check: Check, texts: Iterable[str], what: str) -> Outcome:
    texts = list(texts)
    bad = sorted({p for p in check.forbid for t in texts if search(p, t)})
    if bad:
        return False, f"{what} match forbidden {bad}"
    missing = [p for p in check.require if not any(search(p, t) for t in texts)]
    if missing:
        return False, f"{what} lack {missing}"
    return True, f"{what}: forbidden absent, required present"


Problem = Callable[[Check, AgentTrace], str | None]


def each_agent(check: Check, run: RunData, problem: Problem, ok: str) -> Outcome:
    """Passes when ``problem`` finds nothing for any selected agent."""
    for trace in agents(check, run):
        found = problem(check, trace)
        if found is not None:
            return False, f"{trace.agent}: {found}"
    return True, ok


def field_value(answer: dict[str, Any], path: str) -> Any:
    value: Any = answer
    for part in path.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value
