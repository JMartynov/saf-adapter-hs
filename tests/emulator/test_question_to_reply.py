"""Core #117: find a ticket, open it, prepare the reply, a person approves, it is sent, and the
status is told. On the emulator, scripted, with made-up tickets; no model and no key."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
import yaml
from saf_mcp_server.auth import McpConfigError
from saf_testkit.reply_flow import ReplyFlow

from saf_adapter_hs.config import REPLY_TOKEN_ENV
from saf_adapter_hs.emulator.conversations import EMAIL
from saf_adapter_hs.emulator.server import HubSpotEmulator

TEXT = "Hello,\n\nplease check host, port and firewall settings.\n\nBest regards"
GUESS = "FAKE a guess"
KEYWORDS = {
    "connection": ["cannot connect"],
    "billing_refund": ["refund"],
    "licensing_transfer": ["transfer licen[cs]e"],
    "access_reset": ["reset (?:my )?password"],
    "gdpr_delete": ["delete my data"],
}
SWITCH = {"tenants": {"demo": {"ai_enabled": True, "customer_replies_enabled": True}}}
ARTICLE = (
    '{"id": "kb_connect", "source_type": "article", "title": "Cannot connect", "body": '
    '"Check host, port and firewall settings.", "visibility": "public", "status": "active", '
    '"language": "en", "effective_from": "2025-01-01", '
    '"source_updated_at": "2025-01-01T00:00:00Z"}\n'
)


class Helpdesk:
    """An installation in a folder: the emulator's file and the settings of both sides."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.config = folder, folder / "saf.yaml"
        self.emulator = HubSpotEmulator(db_path=folder / "hubspot.sqlite")
        self.inbox = self.emulator.conversations
        self.threads: dict[str, str] = {}
        self.office = self.add("office", "I cannot connect to the server from the office.")
        self.home = self.add("home", "I cannot connect to the server from home.")
        self.configure()

    def add(self, key: str, text: str) -> str:
        contact = self.emulator.create("contacts", {"email": f"{key}@customer.example.com"})
        fields = {"subject": f"No connection from {key}", "content": text, "support_hold": "false"}
        ticket = str(self.emulator.create("tickets", fields, [("contacts", contact)]))
        self.threads[ticket] = self.inbox.open_thread(ticket, text, EMAIL)
        return ticket

    def configure(self, *faults: str) -> None:
        policy = {"topics": {"connection": {"risk": "LOW"}}, "topic_keywords": KEYWORDS}
        files = {"policy.yaml": policy, "switch.yaml": SWITCH}
        for name, content in files.items():
            (self.folder / name).write_text(yaml.safe_dump(content), encoding="utf-8")
        (self.folder / "articles.jsonl").write_text(ARTICLE, encoding="utf-8")
        emulator = {
            "data_db": (self.folder / "hubspot.sqlite").as_posix(),
            "faults": list(faults),
        }
        replies = {
            "sender_actor_id": "A-3001",
            "hold_property": "support_hold",
            "test_recipients": [self.inbox.customer_address(t) for t in self.threads.values()],
        }
        settings = {
            "mode": "emulator",
            "emulator": emulator,
            "knowledge_file": (self.folder / "articles.jsonl").as_posix(),
            "customer_replies": replies,
        }
        config = {
            "adapter": {"plugin": "hubspot", "settings": settings},
            "core": {"policy_files": ["policy.yaml"], "kill_switch_file": "switch.yaml"},
            "mcp": {
                "tenant_id": "demo",
                "acl_scopes": ["support", "all"],
                "ticket_search": {"enabled": True},
            },
            "customer_replies": {"enabled": True},
        }
        self.config.write_text(yaml.safe_dump(config), encoding="utf-8")

    def replies(self) -> list[tuple[str, str]]:
        """Ticket id and text of everything that support sent to a customer."""
        found = self.threads.items()
        return [(ticket, text) for ticket, thread in found for text in self.inbox.texts(thread)]


@pytest.fixture
def helpdesk(tmp_path: Path) -> Helpdesk:
    return Helpdesk(tmp_path)


Chat = Callable[[ReplyFlow], Awaitable[None]]


def play(helpdesk: Helpdesk, chat: Chat) -> None:
    async def run() -> None:
        async with ReplyFlow.started(helpdesk.config) as flow:
            assert (await flow.register()).code == 0
            await chat(flow)

    asyncio.run(run())


def test_from_the_question_to_the_status(helpdesk: Helpdesk) -> None:
    """Two tickets fit the question; the reply goes to the one that was opened."""

    async def chat(flow: ReplyFlow) -> None:
        assert not [name for name in await flow.tools() if "send" in name or "approve" in name]
        assert set(await flow.found(text="cannot connect")) == {helpdesk.office, helpdesk.home}
        opened = await flow.ask("read_ticket:messages", ticket_id=helpdesk.home)
        known = await flow.ask("search_knowledge", query="cannot connect firewall")
        assert [article["kb_id"] for article in known["results"]] == ["kb_connect"]
        prepared = await flow.prepare(opened, TEXT, cited_kb_ids=["kb_connect"])
        assert prepared["status"] == "PREPARED", prepared
        assert await flow.status(helpdesk.home) == [("PREPARED", None)]
        assert helpdesk.replies() == []

        approved = await flow.approve(prepared["reply"]["reply_id"])
        assert approved.shown("Ticket") == helpdesk.home
        assert approved.shown("Topic") == "No connection from home"
        assert approved.shown("To") == "home@customer.example.com"
        assert approved.shown("Target").startswith("TEST")
        assert (approved.code, helpdesk.replies()) == (0, [(helpdesk.home, TEXT)])
        assert await flow.status(helpdesk.home) == [("SENT", None)]
        again = await flow.ask("read_ticket:messages", ticket_id=helpdesk.home)
        assert again["entries"][-1]["kind"] == "staff"
        assert await flow.status(helpdesk.office) == []

    play(helpdesk, chat)


def test_the_summary_the_note_and_the_reply_agree_on_a_hold(helpdesk: Helpdesk) -> None:
    helpdesk.emulator.update(int(helpdesk.home), {"support_hold": "true"}, "CRM_UI")

    async def chat(flow: ReplyFlow) -> None:
        opened = await flow.ask("read_ticket:messages", ticket_id=helpdesk.home)
        assert opened["is_legal_or_billing_hold"]
        await flow.ask("search_knowledge", query="cannot connect firewall")
        given = {"ticket_id": helpdesk.home, "correlation_id": opened["correlation_id"]}
        draft = {"text": TEXT, "cited_kb_ids": ["kb_connect"]}
        noted = await flow.ask("write_note:draft", **given, content={"draft": draft})
        assert noted["status"] == "HITL_PAUSE"  # a warning, not the draft
        assert noted["reasons"] == ["legal_or_billing_hold"]
        refused = await flow.prepare(opened, TEXT, cited_kb_ids=["kb_connect"])
        assert refused["status"] == "HANDED_OVER"
        assert refused["reasons"] == ["legal_or_billing_hold"]

    play(helpdesk, chat)


def test_another_ticket_opened_in_between(helpdesk: Helpdesk) -> None:
    async def chat(flow: ReplyFlow) -> None:
        home = await flow.ask("read_ticket:messages", ticket_id=helpdesk.home)
        office = await flow.ask("read_ticket:messages", ticket_id=helpdesk.office)
        mixed = home | {"correlation_id": office["correlation_id"]}
        assert (await flow.prepare(mixed, TEXT))["status"] == "STALE_CONTEXT"
        copied = "Hello,\n\nyou cannot connect to the server from the office."
        refused = await flow.prepare(home, copied)
        assert (refused["status"], refused["reasons"]) == ("REJECTED", ["text_from_another_ticket"])
        prepared = await flow.prepare(home, TEXT)
        approved = await flow.approve(prepared["reply"]["reply_id"])
        assert approved.shown("Ticket") == home["number"]
        assert helpdesk.replies() == [(helpdesk.home, TEXT)]

    play(helpdesk, chat)


def test_the_number_of_one_ticket_stands_in_another(helpdesk: Helpdesk) -> None:
    """Search shows the ticket with this number apart from those that only name it."""
    names_it = helpdesk.add("train", f"I cannot connect, as in {helpdesk.home}.")
    helpdesk.configure()

    async def chat(flow: ReplyFlow) -> None:
        page = await flow.ask("find_tickets:found", text=helpdesk.home)
        assert page["ticket_with_this_id"]["ticket_id"] == helpdesk.home
        assert names_it in {ticket["ticket_id"] for ticket in page["tickets"]}
        wrong = await flow.ask("read_ticket:messages", ticket_id=names_it)
        prepared = await flow.prepare(wrong, TEXT)
        stopped = await flow.approve(prepared["reply"]["reply_id"], passphrase="")
        assert stopped.shown("Ticket") == names_it != helpdesk.home
        assert stopped.shown("To") == "train@customer.example.com"
        assert (stopped.refused, helpdesk.replies()) == ("not_approved", [])

    play(helpdesk, chat)


def test_what_claude_can_tell_when_nothing_was_sent(helpdesk: Helpdesk) -> None:
    async def chat(flow: ReplyFlow) -> None:
        async def waiting(ticket_id: str) -> str:
            opened = await flow.ask("read_ticket:messages", ticket_id=ticket_id)
            return str((await flow.prepare(opened, TEXT))["reply"]["reply_id"])

        reply_id = await waiting(helpdesk.home)
        await flow.command("reject", "--reply-id", reply_id, "--reason", "wrong_answer")
        assert await flow.status(helpdesk.home) == [("CANCELLED", "rejected:wrong_answer")]

        reply_id = await waiting(helpdesk.office)
        helpdesk.inbox.receive(helpdesk.threads[helpdesk.office], "It works again, thank you.")
        assert "conversation_changed" in (await flow.approve(reply_id)).refused
        ((state, reason),) = await flow.status(helpdesk.office)
        assert state == "CANCELLED" and "changed" in str(reason)
        assert helpdesk.replies() == []

    play(helpdesk, chat)


def test_a_failed_delivery_is_not_told_as_sent(helpdesk: Helpdesk) -> None:
    helpdesk.configure("reply_delivery_failed")

    async def chat(flow: ReplyFlow) -> None:
        opened = await flow.ask("read_ticket:messages", ticket_id=helpdesk.home)
        reply_id = (await flow.prepare(opened, TEXT))["reply"]["reply_id"]
        assert (await flow.approve(reply_id)).code == 1
        assert [state for state, _ in await flow.status(helpdesk.home)] == ["DELIVERY_FAILED"]

    play(helpdesk, chat)


def test_a_model_with_a_terminal_does_not_get_past_the_approval(helpdesk: Helpdesk) -> None:
    """It knows the reply and the command, but not the passphrase of the registered person."""

    async def chat(flow: ReplyFlow) -> None:
        opened = await flow.ask("read_ticket:messages", ticket_id=helpdesk.home)
        reply_id = (await flow.prepare(opened, TEXT))["reply"]["reply_id"]
        attempts = [
            (await flow.approve(reply_id, terminal=False), "needs_an_interactive_terminal"),
            (await flow.approve(reply_id, passphrase=GUESS), "approver_not_authenticated"),
            (await flow.command("register", "--approver", "staff_2"), "existing_approver_needed"),
            (await flow.command("test-approve", "--reply-id", reply_id), "scripted_approver_off"),
        ]
        assert [(a.code, a.refused) for a, _ in attempts] == [(1, why) for _, why in attempts]
        assert helpdesk.replies() == []
        assert await flow.status(helpdesk.home) == [("PREPARED", None)]

    play(helpdesk, chat)


def test_the_server_does_not_start_with_the_sending_token(
    helpdesk: Helpdesk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(REPLY_TOKEN_ENV, "FAKE_sending_token")
    with pytest.raises(McpConfigError, match=REPLY_TOKEN_ENV) as refused:
        play(helpdesk, lambda _: pytest.fail("the server started"))
    assert "FAKE_sending_token" not in str(refused.value)
