"""T-06 review round 4 (saf-adapter-hs #4): regression tests."""

from __future__ import annotations

import time
from typing import Any

import pytest

from saf_adapter_hs import mapper
from saf_adapter_hs.emulator import fixtures

H = 3_600_000


# 1 ---------------------------------------------- linear time on unclosed comment/CDATA openers
@pytest.mark.parametrize(
    "body", ["<!--" * 50_000, "<![CDATA[" * 25_000, "x<!---->" * 25_000 + "<!-- open"]
)
def test_unclosed_openers_are_linear(body: str) -> None:
    started = time.perf_counter()
    mapper.plain_text(body)
    assert time.perf_counter() - started < 0.5


def test_blocks_are_removed_and_an_unclosed_opener_stays_text() -> None:
    """Round 5: an unclosed opener is kept as text (it no longer drops the rest)."""
    text = "a<!-- c -->b<![CDATA[ x ]]>c<!-- never closed d"
    assert mapper.plain_text(text) == "a b c<!-- never closed d"


# 2 ---------------------------------------------- strictly increasing history timestamps
def _event(kind: str, old: Any, new: str, hours: float) -> dict[str, Any]:
    return {
        "event_type": kind,
        "from_value": old,
        "to_value": new,
        "offset_hours": hours,
        "actor_role": "staff_l1",
    }


def test_same_offset_events_get_distinct_increasing_timestamps() -> None:
    case = {  # several stage changes at the same offset as the creation
        "audit_events": [
            _event("created", None, "new", -32),
            _event("status_change", "new", "waiting_on_customer", -32),
            _event("status_change", "waiting_on_customer", "open", -28),
            _event("status_change", "open", "waiting_on_l2", -28),
            _event("status_change", "waiting_on_l2", "open", -2),
        ]
    }
    rows = fixtures.history_plan(case, 100 * H)["hs_pipeline_stage"]
    stamps = [ts for _, ts, _ in rows]
    assert stamps[0] == 68 * H - 1  # round 5: the initial value moves just before the change
    assert all(a < b for a, b in zip(stamps, stamps[1:], strict=False))


def test_changes_before_the_creation_keep_their_time() -> None:
    """Round 5: changes keep their exact offset; the initial value and createdate move back."""
    case = {
        "ticket": {"created_offset_hours": -5},
        "audit_events": [_event("status_change", "new", "open", -9)],
    }
    rows = fixtures.history_plan(case, 100 * H)["hs_pipeline_stage"]
    assert rows[1][1] == 91 * H and rows[0][1] == 91 * H - 1
    assert fixtures.plan_created_ms(case, 100 * H) == 91 * H - 1
