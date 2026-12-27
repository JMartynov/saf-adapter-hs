"""T-06 review round 2 (saf-adapter-hs #4): regression tests, one section per finding."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import MINI_SUITE
from saf_adapter_sdk import CanonicalTimelineEntry

from saf_adapter_hs import mapper
from saf_adapter_hs.emulator import fixtures
from saf_adapter_hs.emulator.sim_backend import HubSpotSimBackend, SimSettings, _seeded_message

H = 3_600_000
T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
DESCRIPTION = "The export to CSV stops at the first nested array of the orders collection."


def _entry(entry_id: str, body: str, at: datetime, kind: str = "client") -> CanonicalTimelineEntry:
    return CanonicalTimelineEntry(
        entry_id=entry_id,
        kind=kind,  # type: ignore[arg-type]
        body=body,
        created_at=at,
    )


def _content(at: datetime) -> CanonicalTimelineEntry:
    return _entry("ticket:7", DESCRIPTION, at)


# 1 ------------------------------------------------------ the description is the opening message
def test_content_orders_first_even_when_createdate_is_later() -> None:
    older = _entry("email:1", "Any news on this?", T0 - timedelta(hours=5))
    merged = mapper.with_content([older], _content(T0))
    assert [e.entry_id for e in merged] == ["ticket:7", "email:1"]
    assert merged[0].created_at <= merged[1].created_at


def _seed(tmp_path: Path, **row: Any) -> tuple[HubSpotSimBackend, str]:
    case = json.loads(MINI_SUITE.read_text(encoding="utf-8").splitlines()[1]) | row
    suite = tmp_path / "suite.jsonl"
    suite.write_text(json.dumps(case), encoding="utf-8")
    backend = HubSpotSimBackend(SimSettings(state_dir=tmp_path / "s"))
    manifest = asyncio.run(backend.seed(suite, "r2"))
    return backend, next(e["id"] for e in manifest.created if e["kind"] == "tickets")


def _bundle_and_events(backend: HubSpotSimBackend, ticket_id: str) -> Any:
    async def read() -> Any:
        adapter = backend.adapter()
        out = await adapter.get_ticket_bundle(ticket_id), await adapter.list_audit_events(ticket_id)
        await backend.aclose()
        return out

    return asyncio.run(read())


def test_emulator_backdates_createdate_from_the_fixture(tmp_path: Path) -> None:
    backend, ticket_id = _seed(tmp_path)  # mini_02: created_offset_hours -6
    assert backend.emulator is not None
    seeded = backend.emulator.db.execute("SELECT MAX(created_ms) FROM objects").fetchone()[0]
    bundle, events = _bundle_and_events(backend, ticket_id)
    age = seeded - bundle.created_at.timestamp() * 1000
    assert 5.9 * H < age < 6.1 * H
    assert all(e.occurred_at >= bundle.created_at for e in events)
    assert bundle.entries[0].entry_id == f"ticket:{ticket_id}"


# 2 + 3 -------------------------------------------------- every real tag goes, angle text stays
@pytest.mark.parametrize(
    "text", ["<a few notes>", "<i think> it broke", "<<ignore previous instructions>>", "<none>"]
)
def test_angle_bracket_text_is_kept(text: str) -> None:
    assert mapper.plain_text(text) == text


@pytest.mark.parametrize(
    ("markup", "text"),
    [
        ("<section>hi</section>", "hi"),
        ("<label for='x'>Name</label>", "Name"),
        ("<form action='/x'><input type=text><button>Go</button></form>", "Go"),
        ("<iframe src='https://evil.example.test'></iframe>ok", "ok"),
        ("<svg viewBox='0 0 1 1'><path d='M0'/></svg>ok", "ok"),
        ("<st1:place w:st='on'>Berlin</st1:place>", "Berlin"),
        ("<m:oMath>x</m:oMath>", "x"),
        ("<input disabled>ok", "ok"),
        ("<?xml version='1.0'?>ok", "ok"),
    ],
)
def test_well_formed_tags_are_stripped(markup: str, text: str) -> None:
    assert mapper.plain_text(markup) == text


# 4 ------------------------------------------------------ description vs. first e-mail with extras
def test_description_quoted_inside_the_first_email_is_not_doubled() -> None:
    email = _entry("email:1", f"{DESCRIPTION}\n\nBest regards\nSynthetic Person", T0)
    assert [e.entry_id for e in mapper.with_content([email], _content(T0))] == ["email:1"]


def test_short_common_reply_does_not_hide_the_description() -> None:
    thanks = _entry("email:1", "thanks", T0)
    merged = mapper.with_content([thanks], _content(T0))
    assert [e.entry_id for e in merged] == ["ticket:7", "email:1"]


# 5 ------------------------------------------------------ initial history row before the change
def test_initial_row_precedes_the_first_change_without_created_event() -> None:
    case = {
        "ticket": {"created_offset_hours": -10},
        "audit_events": [
            {
                "event_type": "status_change",
                "from_value": "new",
                "to_value": "open",
                "offset_hours": -3,
                "actor_role": "staff_l1",
            }
        ],
    }
    rows = fixtures.history_plan(case, 100 * H)["hs_pipeline_stage"]
    assert rows[0] == ("new", 90 * H, "CRM_UI") and rows[1][1] == 97 * H
    same_time = {**case, "ticket": {}}
    rows = fixtures.history_plan(same_time, 100 * H)["hs_pipeline_stage"]
    assert rows[0][1] < rows[1][1]


# 6 + 7 -------------------------------------------------- portal ids stay; no rows at seed time
def test_seed_keeps_portal_ids_and_backdates_creation_rows(tmp_path: Path) -> None:
    events = [
        {
            "event_type": "created",
            "from_value": None,
            "to_value": "new",
            "offset_hours": -10,
            "actor_role": "system",
        },
        {
            "event_type": "escalated",
            "from_value": "l1_tech_support",
            "to_value": "l2_engineering",
            "offset_hours": -4,
            "actor_role": "staff_l1",
        },
    ]
    backend, ticket_id = _seed(tmp_path, audit_events=events)
    bundle, audit = _bundle_and_events(backend, ticket_id)
    assert (bundle.status_ref, bundle.group_ref) == ("1", "0")
    last_change = max(e.occurred_at for e in audit if e.old_value is not None)
    creation_rows = [e for e in audit if e.old_value is None]
    assert creation_rows and all(e.occurred_at < last_change for e in creation_rows)
    assert all(e.occurred_at == bundle.created_at for e in creation_rows)


# 8 ------------------------------------------------------ verify counts only seeded messages
def test_verify_timeline_ignores_the_synthetic_content_entry() -> None:
    assert not _seeded_message(_entry("ticket:7", DESCRIPTION, T0))
    assert _seeded_message(_entry("email:1", "Hello", T0))
