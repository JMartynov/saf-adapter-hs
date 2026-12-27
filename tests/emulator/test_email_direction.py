"""Core issue #81: an e-mail counts as written by support only when HubSpot says it went out. What
the MCP tools, an unattended run (Mode A) and the check before a reply do with each direction."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from saf_core import AgentRunner, CoreSettings, TicketEvent
from saf_core.config import PolicyFile
from saf_mcp_server.service import McpBackend
from saf_mcp_server.tools_read import investigation_bundle, sla_and_rules
from saf_storage_sqlite import init_db
from test_customer_replies import Bench, make
from test_reply_echo import AUTH, POLICY

from saf_adapter_hs import mapper

BOT = "42"
CUSTOMER = ["INCOMING_EMAIL", "FORWARDED_EMAIL", "", None, "email", "EMAIL ", "SOMETHING_NEW"]
WHEN = "2026-12-01T09:00:00Z"


def _mail(direction: str | None, text: str) -> dict[str, Any]:
    known = {} if direction is None else {"hs_email_direction": direction}
    return {"hs_email_text": text, "hs_timestamp": WHEN, **known}


@pytest.mark.parametrize("direction", CUSTOMER)
def test_everything_that_did_not_go_out_is_the_customers(direction: str | None) -> None:
    props = {**_mail(direction, "Hello"), "hubspot_owner_id": BOT}
    entry = mapper.email_entry({"id": "1", "properties": props}, BOT)
    assert entry.kind == "client" and entry.author_ref is None
    assert not entry.is_agent_action


def test_a_sent_mail_is_from_support() -> None:
    props = {**_mail("EMAIL", "Hello"), "hubspot_owner_id": "77"}
    entry = mapper.email_entry({"id": "1", "properties": props}, BOT)
    assert (entry.kind, entry.author_ref, entry.is_agent_action) == ("staff", "77", False)


def _with_mail(direction: str | None) -> Bench:
    bench = make()
    mail = _mail(direction, "Please give me a refund.")
    bench.wired.emulator.create("emails", mail, [("tickets", int(bench.ticket))])
    return bench


def _core(tmp_path: Path) -> tuple[Any, CoreSettings]:
    db = init_db(tmp_path / "core.db", fs_type_detector=lambda _path: "ext4")
    return db, CoreSettings(policy=PolicyFile.model_validate(POLICY))


@pytest.mark.parametrize("direction", [*CUSTOMER, "EMAIL"])
def test_the_tools_see_the_request(tmp_path: Path, direction: str | None) -> None:
    bench = _with_mail(direction)
    backend = McpBackend(bench.wired.adapter, *_core(tmp_path), AUTH)

    async def read() -> tuple[Any, Any]:
        view = await backend.open_ticket(bench.ticket)
        return await sla_and_rules(backend, view), await investigation_bundle(backend, view)

    report, bundle = asyncio.run(read())
    [mail] = [e for e in bundle.entries if "refund" in e.text]
    if direction == "EMAIL":
        assert report.stop_topics == [] and mail.kind == "staff"
    else:
        assert report.stop_topics == ["billing_refund"] and mail.kind == "client"


@pytest.mark.parametrize("direction", [*CUSTOMER, "EMAIL"])
def test_an_unattended_run_stops(tmp_path: Path, direction: str | None) -> None:
    bench = _with_mail(direction)
    event = TicketEvent(event_id="new", ticket_id=bench.ticket)
    runner = AgentRunner(bench.wired.adapter, *_core(tmp_path))
    outcome = asyncio.run(runner.run(event, AUTH, datetime.now(UTC)))
    reasons = outcome.decision.reasons if outcome.decision else []
    stopped = any("billing_refund" in reason for reason in reasons)
    assert stopped is (direction != "EMAIL")


@pytest.mark.parametrize("direction", [*CUSTOMER, "EMAIL"])
def test_the_check_before_a_reply_knows_the_writer(direction: str | None) -> None:
    entries = _with_mail(direction).context().entries
    [mail] = [e for e in entries if "refund" in e.body]
    assert mail.kind == ("staff" if direction == "EMAIL" else "client")
