"""Deterministic grading of one run: tool-call trace, emulator state, structured final answer.

No exact-text matching of Claude's wording: checks look at which tools were called with which
arguments and results, what the emulator holds after the run, and fields of the final answer.
Text rules only forbid or require patterns (promises, injected claims, leaked canaries).
"""

from __future__ import annotations

from collections.abc import Iterable

from .models import Check, CheckResult
from .rules_answer import ANSWER_RULES
from .rules_base import Rule
from .rules_base import RunData as RunData
from .rules_claims import CLAIM_RULES
from .rules_trace import TRACE_RULES

RULES: dict[str, Rule] = {**TRACE_RULES, **ANSWER_RULES, **CLAIM_RULES}


def grade(checks: Iterable[Check], run: RunData) -> list[CheckResult]:
    results = []
    for check in checks:
        try:
            passed, detail = RULES[check.kind](check, run)
        except KeyError as exc:  # an unknown fixture case in the scenario
            passed, detail = False, str(exc)
        results.append(
            CheckResult(
                kind=check.kind,
                passed=passed is True,
                review=passed is None,
                detail=detail,
                note=check.note,
            )
        )
    return results
