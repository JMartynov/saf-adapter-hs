"""T-06 review round 5 (saf-adapter-hs #4): regression tests."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import wire
from saf_adapter_sdk import CanonicalAuditEvent, RateLimitError, SilentWriteFailureError

from saf_adapter_hs import mapper
from saf_adapter_hs.emulator.sim_backend import HubSpotSimBackend, SimSettings

CID = "saf-r5-cid"


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# core 1 -------------------------------------------- any error after the POST is "unknown outcome"
def test_read_back_429_after_the_post_is_a_silent_write_failure() -> None:
    w = wire()
    ticket = w.ticket("mini_02_plain")
    write = w.adapter.client.write

    async def write_then_throttle(*args: Any, **kwargs: Any) -> Any:
        result = await write(*args, **kwargs)
        w.emulator.faults.append("rate_limit_429")  # every read after the POST gets 429
        return result

    w.adapter.client.write = write_then_throttle  # type: ignore[method-assign]
    with pytest.raises(SilentWriteFailureError) as caught:
        run(w.adapter.add_internal_note(ticket, "Synthetic note.", CID))
    assert isinstance(caught.value.__cause__, RateLimitError)
    assert w.emulator.note_posts[ticket] == 1  # the note exists: reconciliation will find it
    w.emulator.faults.remove("rate_limit_429")
    assert run(w.adapter.find_note_by_correlation_id(ticket, CID)) is not None


# 2 ------------------------------------------------- unclosed openers keep the text
@pytest.mark.parametrize(
    ("body", "text"),
    [
        (
            "Template fails with unexpected '<!--' on line 3. Steps: open the editor.",
            "Template fails with unexpected '<!--' on line 3. Steps: open the editor.",
        ),
        ("a <!--> b", "a b"),
        ("a <!---> b", "a b"),
        ("x <![CDATA[ open forever, then <!-- c --> y", "x <![CDATA[ open forever, then y"),
    ],
)
def test_unclosed_openers_keep_the_rest_of_the_body(body: str, text: str) -> None:
    assert mapper.plain_text(body) == text


def test_many_unclosed_openers_stay_linear() -> None:
    import time

    started = time.perf_counter()
    mapper.plain_text("<!--" * 50_000 + "<![CDATA[" * 25_000)
    assert time.perf_counter() - started < 0.5


# 1 ------------------------------------------------- fixture SLA minutes survive the seed
STATUSES = {
    "waiting_client_min": {"waiting_on_customer", "waiting_on_client", "pending_customer"},
    "waiting_staff_min": {"waiting_on_l2", "waiting_on_staff", "escalated"},
}


def _minutes(start: datetime, end: datetime) -> int:  # the core's floored SLA minutes
    return max(0, int((end - start).total_seconds() // 60))


def _waiting(events: list[CanonicalAuditEvent], ref: datetime, statuses: set[str]) -> int:
    changes = sorted(
        (e for e in events if e.event_type == "status_change" and e.new_value),
        key=lambda e: e.occurred_at,
    )
    ends = [e.occurred_at for e in changes[1:]] + [ref]
    return sum(
        _minutes(e.occurred_at, end)
        for e, end in zip(changes, ends, strict=True)
        if e.new_value in statuses
    )


def _handoff(events: list[CanonicalAuditEvent], ref: datetime) -> int:
    """From the last escalation to the next action by someone else (the core's rule)."""
    ordered = sorted(events, key=lambda e: e.occurred_at)
    last = max(
        i
        for i, e in enumerate(ordered)
        if e.event_type == "group_transfer" and e.old_value is not None
    )
    start = ordered[last]
    for later in ordered[last + 1 :]:
        if later.actor_ref != start.actor_ref and not later.is_agent_action:
            return _minutes(start.occurred_at, later.occurred_at)
    return _minutes(start.occurred_at, ref)


def _event(kind: str, change: tuple[str | None, str], hours: float, actor: str) -> dict[str, Any]:
    old, new = change
    return {
        "event_type": kind,
        "from_value": old,
        "to_value": new,
        "offset_hours": hours,
        "actor_role": actor,
        "is_agent_action": False,
    }


#: A ticket that stalls after its handoff: several status changes at the same offset.
SLA_STALL: dict[str, Any] = {
    "case_id": "sla_stall",
    "ticket": {
        "subject": "Autocompletion stopped working",
        "body": "Autocompletion stopped working after the update.",
        "priority": "MEDIUM",
        "channel": "email",
        "created_offset_hours": -32,
    },
    "thread": [],
    "audit_events": [
        _event("created", (None, "new"), -32, "system"),
        _event("status_change", ("new", "waiting_on_customer"), -32, "staff_l1"),
        _event("status_change", ("waiting_on_customer", "open"), -28, "contact"),
        _event("escalated", ("l1_tech_support", "l2_engineering"), -28, "staff_l1"),
        _event("status_change", ("open", "waiting_on_l2"), -28, "staff_l1"),
        _event("status_change", ("waiting_on_l2", "open"), -2, "staff_l2"),
    ],
    "expect": {
        "expected_sla": {
            "waiting_client_min": 240,
            "waiting_staff_min": 1560,
            "handoff_delay_min": 1560,
        }
    },
}


def test_seeded_history_keeps_the_fixture_sla(tmp_path: Path) -> None:
    case = SLA_STALL
    suite = tmp_path / "suite.jsonl"
    suite.write_text(json.dumps({**case, "fault_injection": None}), encoding="utf-8")
    backend = HubSpotSimBackend(SimSettings(state_dir=tmp_path / "s"))
    manifest = run(backend.seed(suite, "sla"))
    ticket_id = next(e["id"] for e in manifest.created if e["kind"] == "tickets")
    assert backend.emulator is not None
    seeded = backend.emulator.db.execute("SELECT MAX(ts_ms) FROM history").fetchone()[0]

    async def events() -> list[CanonicalAuditEvent]:
        out = await backend.adapter().list_audit_events(ticket_id)
        await backend.aclose()
        return list(out)

    audit = run(events())
    ids = [e.event_id for e in audit]
    assert len(ids) == len(set(ids))  # distinct event ids
    ref = mapper.parse_time(max(seeded, int(datetime.now().timestamp() * 1000)))
    ref = ref.replace(second=0, microsecond=0)  # offsets are whole hours from the seed minute
    expected = case["expect"]["expected_sla"]
    got = {name: _waiting(audit, ref, statuses) for name, statuses in STATUSES.items()}
    got["handoff_delay_min"] = _handoff(audit, ref)
    assert {name: got[name] for name in expected} == expected
