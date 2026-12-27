"""The search questions of ``saf_testkit.search_questions`` on the HubSpot emulator."""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import saf_core
import yaml
from saf_testkit.search_questions import TICKETS, Desk, Seed, Stored
from saf_testkit.search_run import Helpdesk

from saf_adapter_hs.emulator import cli
from saf_adapter_hs.emulator.server import PIPELINES

from . import state

STAGES = {"new": "1", "on_customer": "2", "on_us": "3", "closed": "4"}
OWNERS = {"me": "201", "colleague": "202"}
HOUR_MS = 3_600_000


def _case(seed: Seed) -> dict[str, Any]:
    first = {"from_value": None, "offset_hours": -seed.hours, "is_agent_action": False}
    stage = {"from_value": STAGES["new"], "to_value": STAGES[seed.status]}
    events = [{**first, "event_type": "created", "to_value": "new", "actor_role": "system"}]
    if seed.status != "new":
        events.append({**first, **stage, "event_type": "status_change", "actor_role": "staff"})
    if seed.owner:
        given = {"from_value": None, "to_value": OWNERS[seed.owner], "actor_role": "staff"}
        events.append({**first, **given, "event_type": "assignment_change"})
    priority = "HIGH" if seed.urgent else "MEDIUM"
    ticket = {"subject": seed.subject, "body": seed.body, "priority": priority, "channel": "email"}
    reply = {"kind": "staff", "body": "We look at it.", "offset_hours": -seed.changed}
    return {
        "case_id": seed.key,
        "cluster_id": None,
        "workflow_tags": ["H17"],
        "acl_scope": "finance" if seed.hidden else "support",
        "visibility": "public",
        "organization_ref": None,
        "contact_ref": f"contact_{seed.writer}",
        "deal_ref": None,
        "ticket": {**ticket, "created_offset_hours": -seed.hours},
        "thread": [reply] if seed.replied is not None else [],
        "audit_events": events,
        "fault_injection": None,
        "expect": {},
    }


def _seed(folder: Path) -> dict[str, str]:
    """Case -> ticket id. Seeding changes every ticket now, so the ages are set afterwards."""
    fixtures = folder / "search_suite.jsonl"
    fixtures.write_text("".join(json.dumps(_case(t)) + "\n" for t in TICKETS), "utf-8")
    request = cli.SeedRequest(
        state=folder / "run",
        fixtures=fixtures,
        knowledge=state.KNOWLEDGE,
        crm=None,
        templates=None,
        policy_files=(state.POLICY,),
        acl_scopes=("support", "all"),
        tenant="demo",
        staff_ref=OWNERS["me"],
        reset=False,
    )
    with contextlib.redirect_stderr(io.StringIO()):  # the seed's "next steps" hint
        ids = {str(r["case_id"]): str(r["ticket_id"]) for r in cli.seed(request)}
    now = int(time.time() * 1000)
    with contextlib.closing(sqlite3.connect(request.db)) as db, db:
        for ticket in TICKETS:
            changed = (now - ticket.changed * HOUR_MS, ids[ticket.key])
            db.execute("UPDATE objects SET updated_ms = ? WHERE id = ?", changed)
    return ids


def _rows(db_path: Path, query: str) -> list[tuple[Any, ...]]:
    with contextlib.closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)) as db:
        return db.execute(query).fetchall()


def _stored(db_path: Path, ids: dict[str, str]) -> dict[str, Stored]:
    stages = {s["id"]: s for p in cast(Any, PIPELINES[:1]) for s in p["stages"]}
    found = {}
    for number, properties, updated in _rows(
        db_path, "SELECT id, properties, updated_ms FROM objects WHERE type = 'tickets'"
    ):
        stage = stages[json.loads(properties)["hs_pipeline_stage"]]
        is_open = stage["metadata"]["ticketState"] == "OPEN"
        found[str(number)] = Stored(str(number), stage["label"], is_open, updated)
    return {key: found[ticket_id] for key, ticket_id in ids.items()}


def _config(path: Path) -> Path:
    config = yaml.safe_load(path.read_text("utf-8"))
    config["mcp"]["ticket_search"] = {"enabled": True}
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return path


@contextlib.contextmanager
def open_desk() -> Iterator[Desk]:
    with tempfile.TemporaryDirectory(prefix="saf-h17-", ignore_cleanup_errors=True) as name:
        folder = Path(name).resolve()
        ids = _seed(folder)
        database = folder / "run" / cli.DB_NAME
        tables = [
            str(t)
            for (t,) in _rows(database, "SELECT name FROM sqlite_master WHERE type = 'table'")
        ]

        def snapshot() -> object:
            return {t: _rows(database, f"SELECT * FROM {t}") for t in tables}  # noqa: S608 - own names

        config = _config(folder / "run" / cli.CONFIG_NAME)
        unknown = str(max(map(int, ids.values())) + 5000)
        yield Desk("HubSpot", config, _stored(database, ids), unknown, snapshot)


HELPDESK = Helpdesk(
    "HubSpot emulator",
    {"saf-adapter-hs": state.ROOT, "support-agent-core": Path(saf_core.__file__).parent},
    open_desk,
)
