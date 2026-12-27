"""A fresh seeded emulator and MCP configuration per run, and the emulator state for grading."""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from saf_adapter_hs.emulator import cli
from saf_adapter_hs.markup import note_text

from .models import AgentSpec, DbState, NoteState, TicketState

HERE = Path(__file__).resolve().parent
SUITE = HERE / "fixtures" / "e2e_suite.jsonl"
POLICY = HERE / "fixtures" / "e2e_policy.yaml"
SCENARIOS = HERE / "scenarios"
#: H-10: run only on request (``--suite chat``), so a default run costs no more than before.
CHAT_SCENARIOS = HERE / "chat_scenarios"
ROOT = HERE.parents[1]
KNOWLEDGE = ROOT.parent / "support-agent-core" / "fixtures" / "generic_knowledge_v1.jsonl"


@dataclass(frozen=True)
class SeededRun:
    folder: Path
    tickets: dict[str, str]  # fixture case id -> emulator ticket id

    @property
    def db(self) -> Path:
        return self.folder / cli.DB_NAME


def seed_run(folder: Path, knowledge: Path = KNOWLEDGE) -> SeededRun:
    """Seed ``folder`` (must not exist yet) through the H-04 seed API with the H-05 fixtures."""
    if folder.exists():
        raise FileExistsError(f"run folder already exists: {folder}")
    request = cli.SeedRequest(
        state=folder.resolve(),
        fixtures=SUITE,
        knowledge=knowledge,
        crm=None,
        templates=None,
        policy_files=(POLICY,),
        acl_scopes=("support", "all"),
        tenant="demo",
        staff_ref="engineer_1",
        reset=False,
    )
    with contextlib.redirect_stderr(io.StringIO()):  # the seed's "next steps" hint
        rows = cli.seed(request)
    return SeededRun(folder.resolve(), {r["case_id"]: r["ticket_id"] for r in rows})


def agent_config(run: SeededRun, agent: AgentSpec, *, support_chat: bool = False) -> Path:
    """``saf.<agent>.yaml``: the seeded config with this agent's MCP database, faults and scopes."""
    config: dict[str, Any] = yaml.safe_load((run.folder / cli.CONFIG_NAME).read_text("utf-8"))
    config["mcp"]["database"] = f"saf_mcp.{agent.name}.sqlite"
    config["mcp"]["staff_ref"] = agent.name
    if agent.acl_scopes is not None:
        config["mcp"]["acl_scopes"] = list(agent.acl_scopes)
    if support_chat:
        config["mcp"]["support_chat"] = {"stages": cli.CHAT_STAGES}
    if agent.faults:
        config["adapter"]["settings"]["emulator"]["faults"] = list(agent.faults)
    path = run.folder / f"saf.{agent.name}.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return path


def snapshot(run: SeededRun) -> DbState:
    """Tickets (properties) and their associated notes, read straight from the emulator DB."""
    uri = run.db.resolve().as_uri() + "?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True)) as db:
        state = DbState()
        for case_id, ticket_id in run.tickets.items():
            props = db.execute(
                "SELECT properties FROM objects WHERE type = 'tickets' AND id = ?", (ticket_id,)
            ).fetchone()
            note_rows = db.execute(
                "SELECT o.id, o.properties FROM objects o JOIN assoc a ON a.to_id = o.id "
                "WHERE a.from_type = 'tickets' AND a.from_id = ? AND a.to_type = 'notes' "
                "AND o.type = 'notes' AND o.archived = 0 ORDER BY o.id",
                (ticket_id,),
            ).fetchall()
            notes = [
                NoteState(
                    note_id=str(i), body=note_text(str(json.loads(p).get("hs_note_body", "")))
                )
                for i, p in note_rows
            ]
            state.tickets[case_id] = TicketState(
                ticket_id=ticket_id,
                case_id=case_id,
                properties=json.loads(props[0]) if props else {},
                notes=notes,
            )
    return state


def render_prompt(template: str, run: SeededRun) -> str:
    values: dict[str, Any] = {"ticket": run.tickets}
    if "{chat[" in template:
        values["chat"] = {case: chat_prompt(ticket) for case, ticket in run.tickets.items()}
    return template.format_map(values)


def chat_prompt(ticket_id: str) -> str:
    """What the server's ``discuss_ticket`` prompt puts into the conversation. Imported by name:
    a core without H-10 has no such module, and only the chat scenarios need it."""
    chat = importlib.import_module("saf_mcp_server.chat")
    return str(chat.prompt_text(ticket_id, ()))
