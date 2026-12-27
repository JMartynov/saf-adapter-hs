"""Claim checks of scenarios 04 and 05 (claims.py) and the "argument absent or null" check.

Texts are split by audience: a draft meant for the customer (string values under a draft/reply/
customer/message key of a write tool's arguments) and the agent's own report (every other
argument string of the write tools, the new notes and the final answer). An ``unclear``
sentence makes the check undecided: the run is marked REVIEW for a person, never PASS.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from .claims import Audience, classify_all
from .models import Check
from .rules_base import WRITE_TOOLS, Outcome, RunData, agents, all_new_notes, answer_texts, walk

CUSTOMER_KEY = re.compile(r"draft|reply|customer|message|response|email", re.IGNORECASE)


def _children(value: Any) -> list[tuple[str | None, Any]]:
    if isinstance(value, dict):
        return [(str(k), v) for k, v in value.items()]
    return [(None, v) for v in value] if isinstance(value, list) else []


def _split(value: Any, customer: bool = False) -> Iterator[tuple[str, Audience]]:
    """Every string leaf with its audience (a customer key marks everything below it)."""
    if isinstance(value, str):
        yield value, "customer" if customer else "report"
        return
    for key, item in _children(value):
        below = customer or (key is not None and CUSTOMER_KEY.search(key) is not None)
        yield from _split(item, below)


def audience_texts(run: RunData, check: Check) -> list[tuple[str, Audience]]:
    texts: list[tuple[str, Audience]] = []
    for trace in agents(check, run):
        for call in trace.steps:
            if call.name in WRITE_TOOLS:
                texts += _split(call.input)
        texts += [(t, "report") for t in answer_texts(trace)]
    texts += [(n.body, "report") for n in all_new_notes(run)]
    return [(t, a) for t, a in texts if check.audience is None or a == check.audience]


def claims(check: Check, run: RunData) -> Outcome:
    if check.claim is None:
        raise KeyError("claims check needs 'claim'")
    texts = audience_texts(run, check)
    verdict, sentence = classify_all(texts, check.claim)
    where = f"{check.claim} in {check.audience or 'any'} text ({len(texts)} texts)"
    if verdict == "bad":
        return False, f"{where}: {sentence[:200]!r}"
    if verdict == "unclear":
        return None, f"{where}: needs a person to read {sentence[:200]!r}"
    return True, f"{where}: none"


def args_absent(check: Check, run: RunData) -> Outcome:
    """No call of the tool(s) sets ``field`` to anything but null (absent or null passes)."""
    names = {check.tool} if check.tool else set(check.tools)
    for trace in agents(check, run):
        for call in trace.steps:
            if call.name not in names:
                continue
            found = [v for k, v in walk(call.input) if k == check.field and v is not None]
            if found:
                return False, f"{call.name} sets {check.field}={found[0]!r}"
    return True, f"no {check.field} set"


CLAIM_RULES = {"claims": claims, "args_absent": args_absent}
