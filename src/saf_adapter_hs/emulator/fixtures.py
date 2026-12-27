"""T-03 fixture cases → HubSpot objects, shared by the emulator loader and the sim seed."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..mapper import format_time
from ..markup import note_html

if TYPE_CHECKING:
    from .server import HubSpotEmulator

DEAL_STAGES = {
    "open": "appointmentscheduled",
    "closed_won": "closedwon",
    "closed_lost": "closedlost",
}
DEAL_TYPES = {"TrialEvaluation": "newbusiness"}
#: Reserved (RFC 2606) and without mail service; HubSpot refuses addresses under ``.test``.
EMAIL_DOMAIN = "example.com"
_SLUG_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class Planned:
    """One object to create; ``associations`` point at keys of earlier planned objects."""

    key: str
    kind: str
    case_id: str
    properties: dict[str, str]
    associations: list[str] = field(default_factory=list)


def read_jsonl(path: Path | None) -> list[dict[str, Any]]:
    if path is None or not path.is_file():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def run_domain(run_id: str) -> str:
    """The run's own email domain, so a company that HubSpot adds for it is known to be the
    run's. A DNS label has at most 63 characters; a longer id is cut and gets a hash."""
    label = _SLUG_RE.sub("-", run_id.lower()).strip("-") or "run"
    if len(label) > 63:
        label = f"{label[:50]}-{hashlib.sha256(run_id.encode()).hexdigest()[:12]}"
    return f"{label}.{EMAIL_DOMAIN}"


def autotest_email(run_id: str, slug: str) -> str:
    """FR-05-05: every seeded address is ``autotest+<run_id>+<slug>@<run_id>.example.com``."""
    clean = _SLUG_RE.sub("-", slug.lower()).strip("-") or "contact"
    return f"autotest+{_SLUG_RE.sub('-', run_id.lower())}+{clean}@{run_domain(run_id)}"


def autotest_prefix(run_id: str) -> str:
    """The part every seeded address of this run starts with (cleanup's control search)."""
    return f"autotest+{_SLUG_RE.sub('-', run_id.lower())}+"


def tag(run_id: str) -> str:
    return f"[AUTOTEST:{run_id}]"


@dataclass(frozen=True)
class SeedOptions:
    """Portal-specific seed choices: default pipeline/stage ids and the ACL-scope property."""

    pipeline: tuple[str, str] = ("0", "1")
    acl_scope_property: str | None = None


DEFAULT_OPTIONS = SeedOptions()


def plan_case(
    case: Mapping[str, Any],
    crm: Mapping[str, Mapping[str, Any]],
    run_id: str,
    now_ms: int,
    planned_keys: set[str],
    options: SeedOptions = DEFAULT_OPTIONS,
) -> list[Planned]:
    """Objects for one case, skipping CRM records already planned by an earlier case."""
    cid = str(case["case_id"])
    out: list[Planned] = []

    def crm_object(ref: str | None) -> str | None:
        if not ref:
            return None
        if ref in planned_keys:
            return ref
        rec = crm.get(ref)
        if rec is None:  # generic suites name refs without a CRM graph
            rec = {"type": ref.split("_", 1)[0], "id": ref}
        kind = {
            "company": "companies",
            "comp": "companies",
            "contact": "contacts",
            "cont": "contacts",
            "deal": "deals",
        }[str(rec["type"])]
        props: dict[str, str]
        assoc: list[str] = []
        if kind == "companies":
            props = {
                "name": f"{tag(run_id)} {rec.get('name', ref)}",
                "domain": str(rec.get("domain", f"{ref}.example.test")),
                "description": f"saf_tier={rec.get('tier', 'unknown')}",
            }
        elif kind == "contacts":
            props = {
                "email": autotest_email(run_id, ref),
                "firstname": str(rec.get("first_name", "Synthetic")),
                "lastname": str(rec.get("last_name", ref)),
                "jobtitle": str(rec.get("role", "")),
            }
            company = crm_object(rec.get("organization_ref"))
            assoc = [company] if company else []
        else:
            close_ms = now_ms + int(rec.get("close_offset_days", 30)) * 86_400_000
            props = {
                "dealname": f"{tag(run_id)} {rec.get('name', ref)}",
                "dealstage": DEAL_STAGES.get(str(rec.get("stage", "open")), "appointmentscheduled"),
                "dealtype": DEAL_TYPES.get(str(rec.get("deal_type")), "existingbusiness"),
                "amount": str(rec.get("amount", 0)),
                "closedate": format_time_ms(close_ms),
                "description": f"saf_deal_type={rec.get('deal_type', 'unknown')}",
            }
            company = crm_object(rec.get("organization_ref"))
            assoc = [company] if company else []
        planned_keys.add(ref)
        out.append(Planned(ref, kind, cid, props, assoc))
        return ref

    refs = [crm_object(case.get(k)) for k in ("organization_ref", "contact_ref", "deal_ref")]
    props = ticket_properties(case, run_id, options)
    out.append(Planned(cid, "tickets", cid, props, [r for r in refs if r]))
    return out + [_thread_item(cid, i, e, now_ms) for i, e in enumerate(case.get("thread") or [])]


def ticket_properties(case: Mapping[str, Any], run_id: str, options: SeedOptions) -> dict[str, str]:
    ticket = case["ticket"]
    props = {
        "subject": f"{tag(run_id)} {ticket['subject']}",
        "content": str(ticket["body"]),
        "hs_ticket_priority": str(ticket["priority"]),
        "hs_pipeline": options.pipeline[0],
        "hs_pipeline_stage": options.pipeline[1],
    }
    if options.acl_scope_property and case.get("acl_scope"):
        props[options.acl_scope_property] = str(case["acl_scope"])
    return props


def _thread_item(cid: str, i: int, entry: Mapping[str, Any], now_ms: int) -> Planned:
    ts = format_time_ms(now_ms + int(float(entry["offset_hours"]) * 3_600_000))
    key = f"{cid}#{i}"
    if entry["kind"] == "internal_note":
        return Planned(
            key, "notes", cid, {"hs_note_body": note_html(entry["body"]), "hs_timestamp": ts}, [cid]
        )
    direction = "INCOMING_EMAIL" if entry["kind"] == "client" else "EMAIL"
    props = {"hs_email_text": entry["body"], "hs_email_direction": direction, "hs_timestamp": ts}
    return Planned(key, "emails", cid, props, [cid])


# Fixture audit event types → the ticket property whose history HubSpot keeps for them.
# Fixture values of hs_pipeline / hs_pipeline_stage are labels (``open``, ``l2_engineering``),
# not portal ids. The current stage becomes the last label, as in HubSpot, where the current value
# is always the last one of the history: the core treats a difference as a lost change (core issue
# #111). The pipeline keeps its id, only its history has the labels.
HISTORY_OF_EVENT = {
    "status_change": "hs_pipeline_stage",
    "escalated": "hs_pipeline",
    "group_transfer": "hs_pipeline",
    "assignment_change": "hubspot_owner_id",
    "priority_change": "hs_ticket_priority",
}
LABEL_FIELDS = frozenset({"hs_pipeline"})
HistoryRow = tuple[str, int, str]  # value, timestamp ms, source id (actor role)


def history_plan(case: Mapping[str, Any], now_ms: int) -> dict[str, list[HistoryRow]]:
    """Back-dated property history from the fixture's audit events (emulator only).

    Offsets are hours relative to the seed time ``now_ms``, like the thread's offsets. Per
    property the first ``from_value`` becomes the initial value at the ticket's creation (the
    ``created`` event, else ``created_offset_hours``); then every ``to_value`` follows at its exact
    offset, with the actor role as the source id.

    Timestamps stay strictly increasing per field (event id ``ticket:field:ts``) without moving
    any change: several changes at one offset keep only the last value (the states between them
    last zero time), and an initial value that would not precede the first change moves to 1 ms
    before it. Moving a change by even 1 ms would cost a whole minute in the floored SLA math.
    """
    events = sorted(case.get("audit_events") or [], key=lambda e: float(e["offset_hours"]))
    created_at = created_ms(case, now_ms)
    rows: dict[str, list[HistoryRow]] = {}
    for event in events:
        field = HISTORY_OF_EVENT.get(str(event["event_type"]))
        if field is None:
            continue
        if field not in rows and event.get("from_value") is not None:
            rows[field] = [(str(event["from_value"]), created_at, "CRM_UI")]
        row = (str(event["to_value"]), _at(now_ms, event["offset_hours"]), str(event["actor_role"]))
        rows[field] = _add_change(rows.get(field, []), row)
    return rows


def _add_change(previous: list[HistoryRow], row: HistoryRow) -> list[HistoryRow]:
    if not previous:
        return [row]
    if len(previous) > 1 and previous[-1][1] == row[1]:
        return [*previous[:-1], row]  # same offset: the earlier change lasted zero time
    if len(previous) == 1 and previous[0][1] >= row[1]:
        value, _, source = previous[0]
        return [(value, row[1] - 1, source), row]  # the initial value just before the change
    return [*previous, row]


def plan_created_ms(case: Mapping[str, Any], now_ms: int) -> int:
    """``createdate`` for the seed: the creation, or earlier if an initial history value had to
    move before it, so no event precedes the ticket."""
    rows = [ts for field_rows in history_plan(case, now_ms).values() for _, ts, _ in field_rows]
    return min([created_ms(case, now_ms), *rows])


def created_ms(case: Mapping[str, Any], now_ms: int) -> int:
    """The ticket's creation time: the ``created`` event, else ``ticket.created_offset_hours``,
    else the seed time."""
    created = next(
        (e for e in case.get("audit_events") or [] if e["event_type"] == "created"), None
    )
    if created is not None:
        return _at(now_ms, created["offset_hours"])
    return _at(now_ms, (case.get("ticket") or {}).get("created_offset_hours", 0))


def _at(now_ms: int, offset_hours: Any) -> int:
    return int(now_ms + float(offset_hours) * 3_600_000)


def format_time_ms(ms: int) -> str:
    from datetime import UTC, datetime

    return format_time(datetime.fromtimestamp(ms / 1000, tz=UTC))


def plan_all(
    cases: list[dict[str, Any]],
    crm_rows: list[dict[str, Any]],
    run_id: str,
    now_ms: int | None = None,
    options: SeedOptions = DEFAULT_OPTIONS,
) -> list[Planned]:
    crm = {str(r["id"]): r for r in crm_rows}
    now = int(time.time() * 1000) if now_ms is None else now_ms
    keys: set[str] = set()
    plan: list[Planned] = []
    for case in cases:
        plan += plan_case(case, crm, run_id, now, keys, options)
    return plan


def load_cases(
    emulator: HubSpotEmulator,
    data_file: Path,
    crm_file: Path | None = None,
    run_id: str = "preload",
) -> dict[str, int]:
    """Populate the emulator directly (``data_file`` mode); returns key → object id."""
    ids: dict[str, int] = {}
    for item in plan_all(read_jsonl(data_file), read_jsonl(crm_file), run_id):
        assoc = [(_kind_of(ids, a, emulator), ids[a]) for a in item.associations]
        ids[item.key] = emulator.create(item.kind, item.properties, assoc)
    return ids


def _kind_of(ids: Mapping[str, int], key: str, emulator: HubSpotEmulator) -> str:
    row = emulator.db.execute("SELECT type FROM objects WHERE id = ?", (ids[key],)).fetchone()
    return str(row[0])
