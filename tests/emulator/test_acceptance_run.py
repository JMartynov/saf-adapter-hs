"""The HubSpot part of the workflow runner, with neutral data: the notes of a session, the
customer's files, and a whole ticket that leaves nothing behind."""

from __future__ import annotations

import asyncio
import importlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
import yaml
from hubspot_acceptance import customer_files, one_ticket, portal_state
from hubspot_acceptance.emulator_run import Content, HubSpotEmulatorRun, json_or_empty
from hubspot_acceptance.reply_settings import customer_replies

from saf_adapter_hs.emulator import server

KNOWLEDGE = Path(__file__).resolve().parents[1] / "data" / "mini_knowledge.jsonl"
RUN_ID = "accept20261223120000fake00"
MODULES = {
    "settings": "smoke.settings",
    "writes": "smoke.writes",
    "manifest": "smoke.manifest",
    "cleanup": "smoke.cleanup",
    "portal": "smoke.portal",
    "hubspot_adapter": "saf_adapter_hs.adapter",
    "chat_stages": "saf_adapter_hs.emulator.cli",
    "service": "saf_mcp_server.service",
}


class SmokeError(Exception):
    """Stands for the smoke helpers' error of an unreadable server database."""


class Record:
    """A manifest that logs what it is told, in order."""

    def __init__(self, with_markers: bool = True) -> None:
        self.log: list[tuple[str, Any]] = []
        self.record = SimpleNamespace(waits_for=lambda _kind: False)
        if with_markers:
            self.server_wrote = lambda markers: self.log.append(("server_wrote", list(markers)))

    def created(self, _kind: str, note_id: str) -> None:
        self.log.append(("created", note_id))

    def not_created(self, _kind: str) -> None:
        self.log.append(("not_created", None))


def env(tmp_path: Path) -> HubSpotEmulatorRun:
    bridge = SimpleNamespace(writes=SimpleNamespace(SmokeError=SmokeError))
    return HubSpotEmulatorRun(bridge, tmp_path, RUN_ID)


def writes(*markers: str) -> Any:
    return SimpleNamespace(notes=[SimpleNamespace(marker=m) for m in markers])


def settle_both(run: HubSpotEmulatorRun, record: Record) -> None:
    customer: Any = SimpleNamespace()
    view = SimpleNamespace(
        writes=[SimpleNamespace(note_id="7")], trace=SimpleNamespace(failure=None)
    )
    with (
        patch.object(HubSpotEmulatorRun, "record", return_value=record),
        patch.object(HubSpotEmulatorRun, "snapshot", return_value={}),
        patch.object(portal_state, "linked", return_value=["8"]),
    ):
        assert run.settle(customer, view) == ["7"]
        assert run.settle_interrupted(customer, "35", []) == ["8"]


def test_the_server_markers_follow_the_note_ids(tmp_path: Path) -> None:
    record = Record()
    found = writes("saf-a", "saf-a.plan")
    with patch.object(HubSpotEmulatorRun, "server_writes", return_value=found):
        settle_both(env(tmp_path), record)
    marked = ("server_wrote", ["saf-a", "saf-a.plan"])
    assert record.log == [("created", "7"), marked, ("created", "8"), marked]


def test_an_unreadable_server_database_keeps_the_notes_and_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record = Record()
    broken = SmokeError("the MCP server's database cannot be read")
    with patch.object(HubSpotEmulatorRun, "server_writes", side_effect=broken):
        settle_both(env(tmp_path), record)
    assert record.log == [("created", "7"), ("created", "8")]
    assert capsys.readouterr().err.count("the cleanup may keep this session's notes") == 2


def test_an_adapter_before_43_is_not_told(tmp_path: Path) -> None:
    record = Record(with_markers=False)
    not_read = AssertionError("not read")
    with patch.object(HubSpotEmulatorRun, "server_writes", side_effect=not_read):
        settle_both(env(tmp_path), record)
    assert record.log == [("created", "7"), ("created", "8")]


def test_log_lines_before_the_answer_of_a_command_do_not_hide_it() -> None:
    answer = {"ok": False, "refused": ["conversation_changed"]}
    log = "ticket really changed: hs_last_message_received_at\n"
    assert json_or_empty(log + json.dumps(answer) + "\n") == answer
    assert json_or_empty(json.dumps(answer, indent=1)) == answer
    assert json_or_empty(log) == json_or_empty("") == {}


def test_removed_counts_what_is_really_gone() -> None:
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE objects (type TEXT, id INTEGER, archived INTEGER)")
    db.execute("CREATE TABLE file_contents (file_id INTEGER, content BLOB)")
    db.executemany("INSERT INTO objects VALUES (?, ?, 0)", [("emails", 1), ("files", 2)])
    db.execute("INSERT INTO file_contents VALUES (2, x'00')")
    emulator = SimpleNamespace(db=db)
    gone = customer_files.remove(emulator, [("emails", "1"), ("files", "2"), ("files", "9")])
    assert gone == 2
    db.close()


# ------------------------------------------------------------------ a whole ticket


@dataclass(frozen=True)
class Customer:
    run_id: str
    email: str
    tag: str


CUSTOMER = Customer(
    f"{RUN_ID}011", f"autotest+a@{RUN_ID}011-shop.example.com", f"[AUTOTEST:{RUN_ID}011]"
)


def with_replies(config: dict[str, Any], recipients: Any, _: Path) -> dict[str, Any]:
    config["adapter"]["settings"]["customer_replies"] = customer_replies(recipients)
    return config


def with_files(config: dict[str, Any], _: Path) -> dict[str, Any]:
    config["mcp"]["attachments"] = {"enabled": True}
    return config


class NeutralRun(HubSpotEmulatorRun):
    content = Content(
        knowledge=KNOWLEDGE,
        policies=(Path("shop_policy.yaml"),),
        acl_scopes=("all",),
        company_rules=lambda: [{"id": "greet", "text": "Greet the customer by name."}],
        with_replies=with_replies,
        with_files=with_files,
    )


async def one_customer_and_ticket(run: HubSpotEmulatorRun) -> None:
    await run.open((CUSTOMER.email,), (server, None))
    before = run.snapshot()
    contact = await run.create(CUSTOMER, "contacts", {"email": CUSTOMER.email}, {})
    pipeline, stage = run.pipeline()
    props = {"subject": f"{CUSTOMER.tag} Late parcel", "content": "Where is it?"}
    props |= {"hs_pipeline": pipeline, "hs_pipeline_stage": stage}
    ticket = await run.create(CUSTOMER, "tickets", props, {"contacts": contact})
    thread = run.open_thread(ticket, "Where is it?")
    assert run.recipient(thread) == CUSTOMER.email
    run.customer_writes(thread, "Any news?")
    assert run.received(thread) == ["Where is it?", "Any news?"]
    assert run.outgoing() == []
    photo = customer_files.CustomerFile("photo", "parcel.txt", b"a torn box")
    assert set(run.attach(ticket, thread, "Any news?", [photo])) == {"photo"}
    assert await run.linked("tickets", ticket, "contacts") == [contact]
    assert run.remove_files() == 2  # the e-mail and its file
    problems, done = await run.clean(CUSTOMER)
    assert (problems, done) == ([], True)
    after = run.snapshot()
    left = [k for k, v in after.objects.items() if not v.get("(archived)")]
    assert left == list(before.objects)


def test_a_ticket_with_neutral_content_leaves_nothing_behind(tmp_path: Path) -> None:
    bridge = SimpleNamespace(**{k: importlib.import_module(m) for k, m in MODULES.items()})
    run = NeutralRun(bridge, tmp_path, RUN_ID, attachments=True)

    async def play() -> None:
        try:
            await one_customer_and_ticket(run)
        finally:
            await run.close()

    asyncio.run(play())
    assert run.config is not None and run.chat_config is not None
    config = yaml.safe_load(run.chat_config.read_text(encoding="utf-8"))
    assert "test_ticket_allowlist" not in config["mcp"], "the tickets do not exist yet"
    run.allow_only(["202", "101"])
    for path in (run.config, run.chat_config):
        listed = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert listed["mcp"].pop("test_ticket_allowlist") == ["101", "202"]
    assert listed == config, "nothing else changes"
    plain = yaml.safe_load(run.config.read_text(encoding="utf-8"))["mcp"]
    assert "support_chat" not in plain and plain["attachments"] == {"enabled": True}
    assert plain["company_rules"][0]["id"] == "greet", "the rules do not need the chat"
    policies = [Path(p).name for p in config["core"]["policy_files"]]
    assert policies == ["emulator_stage_policy.yaml", "shop_policy.yaml"]
    assert config["mcp"]["acl_scopes"] == ["all"]
    assert set(config["mcp"]["support_chat"]) == {"stages"}
    assert config["mcp"]["company_rules"] == plain["company_rules"]
    assert config["mcp"]["attachments"] == {"enabled": True}
    replies = config["adapter"]["settings"]["customer_replies"]
    assert replies["test_recipients"] == [CUSTOMER.email]


def test_one_ticket_is_read_with_our_earlier_reply() -> None:
    emulator = server.HubSpotEmulator()
    ticket = one_ticket.store(emulator, "a@shop.example.com", "Late parcel", "Where is it?")
    thread = one_ticket.open_thread(emulator, ticket, "Where is it?")
    one_ticket.we_replied(emulator, thread, "a@shop.example.com", "It is on its way.")

    async def bodies() -> list[str]:
        adapter = one_ticket.adapter(emulator, "a@shop.example.com", KNOWLEDGE)
        try:
            bundle = await adapter.get_ticket_bundle(ticket)
        finally:
            await adapter.aclose()
        return [str(e.body) for e in bundle.entries]

    found = asyncio.run(bodies())
    assert "Where is it?" in found and "It is on its way." in found
