"""H07-TC-80 … 86: the whole reply path in separate processes, on a seeded emulator.

``saf-mcp-server`` (the model's side) prepares; ``saf-cli reply`` (the approver's side) approves and
sends; the reply is then read from the emulator's thread. No LLM and no network.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from saf_testkit.models import BASE_TOOLS
from smoke.writes import read_writes
from test_mcp_over_stdio import StdioMcp, pytestmark, seeded

from saf_adapter_hs.emulator.conversations import EMAIL, LIVE_CHAT, Conversations
from saf_adapter_hs.emulator.server import HubSpotEmulator

__all__ = ["pytestmark"]
TEXT = "Hello,\n\nplease check host, port, firewall and DNS settings.\n\nBest regards"
KEYWORDS = {
    "connection": ["cannot connect"],
    "billing_refund": ["refund"],
    "licensing_transfer": ["transfer licen[cs]e"],
    "access_reset": ["reset (?:my )?password"],
    "gdpr_delete": ["delete my data"],
}


class Desk:
    """One installation: configuration, emulator file, model side and approver side."""

    def __init__(
        self, tmp_path: Path, config: Path, ticket_id: str, channel: str = LIVE_CHAT
    ) -> None:
        self.tmp_path = tmp_path
        self.config = config
        self.ticket_id = ticket_id
        self.data = yaml.safe_load(config.read_text(encoding="utf-8"))
        db = Path(self.data["adapter"]["settings"]["emulator"]["data_db"])
        self.emulator = HubSpotEmulator(db_path=db)
        self.thread_id = self.inbox.open_thread(ticket_id, "I still cannot connect.", channel)
        self.emulator.update(int(ticket_id), {"support_hold": "false"}, "CRM_UI")
        self._configure([self.inbox.customer_address(self.thread_id)])
        self.server = StdioMcp(config, tmp_path / "server.log")
        self.server.initialize()

    @property
    def inbox(self) -> Conversations:
        return self.emulator.conversations

    def _configure(self, recipients: list[str]) -> None:
        root = self.config.parent
        tenant = self.data["mcp"]["tenant_id"]
        switch = {"tenants": {tenant: {"ai_enabled": True, "customer_replies_enabled": True}}}
        (root / "kill_switch.yaml").write_text(yaml.safe_dump(switch), encoding="utf-8")
        policy = {"topics": {"connection": {"risk": "LOW"}}, "topic_keywords": KEYWORDS}
        (root / "policy.yaml").write_text(yaml.safe_dump(policy), encoding="utf-8")
        self.data["core"] |= {
            "kill_switch_file": "kill_switch.yaml",
            "policy_files": ["policy.yaml"],
        }
        replies = {
            "sender_actor_id": "A-3001",
            "hold_property": "support_hold",
            "test_recipients": recipients,
        }
        self.data["adapter"]["settings"]["customer_replies"] = replies
        self.data["customer_replies"] = {"enabled": True, "scripted_approver": {"enabled": True}}
        self.config.write_text(yaml.safe_dump(self.data), encoding="utf-8")

    def prepare(self, text: str = TEXT) -> dict[str, Any]:
        ticket = {"ticket_id": self.ticket_id}
        bundle = self.server.call("read_ticket:messages", ticket)
        args = {**ticket, "correlation_id": bundle["correlation_id"], "text": text}
        return self.server.call("prepare_customer_reply", args)

    def prepared_id(self, text: str = TEXT) -> str:
        prepared = self.prepare(text)
        assert prepared["status"] == "PREPARED", prepared
        return str(prepared["reply"]["reply_id"])

    def json(self, *args: str) -> dict[str, Any]:
        done = self.cli(*args)
        assert done.returncode == 0, done.stderr
        return dict(json.loads(done.stdout))

    def cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, "-m", "saf_core.reliability.cli", "reply", *args]
        return subprocess.run(  # noqa: S603 - this interpreter, constant arguments
            [*command, "--config", str(self.config)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            stdin=subprocess.DEVNULL,
            check=False,
        )


@pytest.fixture(params=[LIVE_CHAT])
def desk(
    request: pytest.FixtureRequest, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> Iterator[Desk]:
    config, ids = seeded(tmp_path, capsys)
    found = Desk(tmp_path, config, ids["gen_01_clean_connection"], request.param)
    yield found
    found.server.close()


def test_h07_tc_80_prepare_approve_and_send_across_processes(desk: Desk) -> None:
    tools = {t["name"] for t in desk.server.send("tools/list")["tools"]}
    assert tools == BASE_TOOLS | {"prepare_customer_reply"}
    prepared = desk.prepare()
    assert prepared["status"] == "PREPARED", prepared
    assert desk.inbox.texts(desk.thread_id) == []
    reply_id = prepared["reply"]["reply_id"]
    done = desk.cli("test-approve", "--reply-id", reply_id)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["state"] == "SENT"
    assert desk.inbox.texts(desk.thread_id) == [TEXT]
    assert desk.cli("test-approve", "--reply-id", reply_id).returncode == 1  # single use
    status = desk.server.call("read_ticket:replies", {"ticket_id": desk.ticket_id})
    assert [r["state"] for r in status["replies"]] == ["SENT"]
    assert desk.inbox.texts(desk.thread_id) == [TEXT]


def test_the_smoke_helpers_find_the_ticket_of_a_sent_reply(desk: Desk) -> None:
    """Issue #25, with the database of the real server: a reply is no note on an unknown ticket."""
    reply_id = desk.prepared_id()
    assert desk.json("test-approve", "--reply-id", reply_id)["state"] == "SENT"
    writes = read_writes(desk.config.parent / desk.data["mcp"]["database"])
    assert writes.replies == (desk.ticket_id,) and writes.notes == ()
    assert writes.elsewhere([desk.ticket_id]) == ""
    assert writes.elsewhere([]) == f"{desk.ticket_id} (a customer reply)"


def test_our_own_later_note_with_the_same_words_does_not_refuse_the_reply(desk: Desk) -> None:
    """Core issue #183: reply first, then the hand-over note that repeats some of its words."""
    reply_id = desk.prepared_id()
    summary = "Asked the customer: please check host, port, firewall and DNS settings."
    bundle = {"ticket_id": desk.ticket_id, "reason": "HITL_PAUSE"}
    note = desk.server.call("write_note:handover", {**bundle, "content": {"summary": summary}})
    assert note["status"] == "QUEUED", note
    assert desk.json("test-approve", "--reply-id", reply_id)["state"] == "SENT"
    assert desk.inbox.texts(desk.thread_id) == [TEXT]


def test_our_own_earlier_note_still_refuses_its_words(desk: Desk) -> None:
    summary = "Finding: please check host, port, firewall and DNS settings."
    bundle = {"ticket_id": desk.ticket_id, "reason": "HITL_PAUSE"}
    desk.server.call("write_note:handover", {**bundle, "content": {"summary": summary}})
    refused = desk.prepare()
    assert (refused["status"], refused["reasons"]) == ("REJECTED", ["internal_note_text"])


def test_h07_tc_81_new_customer_message_from_another_process(desk: Desk) -> None:
    reply_id = desk.prepare()["reply"]["reply_id"]
    desk.inbox.receive(desk.thread_id, "It works again, thank you.")
    done = desk.cli("test-approve", "--reply-id", reply_id)
    assert done.returncode == 1 and "conversation_changed" in done.stderr
    assert desk.inbox.texts(desk.thread_id) == []


def test_the_topics_that_hubspot_adds_later_keep_the_reply(desk: Desk) -> None:
    """Issue #61, with approver and server in processes of their own."""
    reply_id = desk.prepared_id()
    desk.emulator.recalculate_topics(int(desk.ticket_id))
    assert desk.json("test-approve", "--reply-id", reply_id)["state"] == "SENT"
    assert desk.inbox.texts(desk.thread_id) == [TEXT]


def test_h07_tc_82_person_command_needs_a_terminal(desk: Desk) -> None:
    reply_id = desk.prepare()["reply"]["reply_id"]
    done = desk.cli("approve", "--reply-id", reply_id, "--approver", "staff_1")
    assert done.returncode == 1 and "needs_an_interactive_terminal" in done.stderr
    assert desk.inbox.texts(desk.thread_id) == []


both_intakes = pytest.mark.parametrize("desk", [LIVE_CHAT, EMAIL], indirect=True)


@both_intakes
def test_h07_tc_83_acceptance_approve_without_windows(desk: Desk) -> None:
    """Two rounds: reply, the customer answers, second reply. Every stage from JSON."""
    texts = [TEXT, "Hello,\n\nplease send us the error text.\n\nBest regards"]
    for number, text in enumerate(texts, 1):  # the same text twice is refused
        reply_id = desk.prepared_id(text)
        before = desk.json("status", "--reply-id", reply_id)["stages"]
        assert (before["prepared"], before["approved"], before["sent"]) == (True, False, False)
        assert desk.json("test-approve", "--reply-id", reply_id)["state"] == "SENT"
        stages = desk.json("status", "--reply-id", reply_id)["stages"]
        assert stages == {
            "prepared": True,
            "approved": True,
            "approved_by": "scripted-test-approver",
            "sent": True,
            "delivery": "sent",
            "finished": True,
        }
        assert desk.inbox.texts(desk.thread_id) == texts[:number]
        desk.inbox.receive(desk.thread_id, "Thank you, but it still cannot connect.")


@both_intakes
def test_h07_tc_84_acceptance_reject(desk: Desk) -> None:
    reply_id = desk.prepared_id()
    rejected = desk.json("reject", "--reply-id", reply_id, "--reason", "wrong_answer")
    assert (rejected["state"], rejected["reason"]) == ("CANCELLED", "rejected:wrong_answer")
    assert desk.cli("test-approve", "--reply-id", reply_id).returncode == 1
    assert desk.inbox.texts(desk.thread_id) == []


@both_intakes
def test_h07_tc_85_acceptance_edit_then_approve(desk: Desk) -> None:
    reply_id = desk.prepared_id()
    better = desk.tmp_path / "better.txt"
    better.write_text("Hello,\n\nplease check the port first.\n", encoding="utf-8")
    edited = desk.json("edit", "--reply-id", reply_id, "--text-file", str(better))
    assert edited["state"] == "PREPARED" and edited["reply_id"] != reply_id
    assert desk.cli("test-approve", "--reply-id", reply_id).returncode == 1
    assert desk.json("test-approve", "--reply-id", edited["reply_id"])["state"] == "SENT"
    assert desk.inbox.texts(desk.thread_id) == ["Hello,\n\nplease check the port first."]


def test_h07_tc_86_hold_stops_prepared_and_new_replies(desk: Desk) -> None:
    ticket = int(desk.ticket_id)
    reply_id = desk.prepared_id()
    desk.emulator.update(ticket, {"support_hold": "true"}, "CRM_UI")
    done = desk.cli("test-approve", "--reply-id", reply_id)
    assert done.returncode == 1 and "conversation_changed" in done.stderr
    again = desk.prepare()
    assert again["status"] == "HANDED_OVER" and "hold" in json.dumps(again["reasons"])
    assert desk.inbox.texts(desk.thread_id) == []


MARKED = "Hello,\n\nplease check host, port and firewall.\nWe guarantee that it works then."


@pytest.mark.parametrize("switched_on", [True, False])
def test_the_script_confirms_marked_wording_only_if_configured(
    desk: Desk, tmp_path: Path, switched_on: bool
) -> None:
    text = tmp_path / "marked.txt"
    text.write_text(MARKED, encoding="utf-8")
    edited = desk.json("edit", "--reply-id", desk.prepared_id(), "--text-file", str(text))
    assert edited["doubtful"] == ["unsupported_promise"]
    scripted = {"enabled": True, "confirm_doubtful_on_emulator": switched_on}
    desk.data["customer_replies"]["scripted_approver"] = scripted
    desk.config.write_text(json.dumps(desk.data), encoding="utf-8")
    done = desk.cli("test-approve", "--reply-id", edited["reply_id"])
    if switched_on:
        assert done.returncode == 0, done.stderr
        assert json.loads(done.stdout)["stages"]["doubts_confirmed_by"] == "test_script"
        assert desk.inbox.texts(desk.thread_id) == [MARKED]
    else:
        assert done.returncode == 1 and "doubtful_wording_needs_a_person" in done.stderr
        assert desk.inbox.texts(desk.thread_id) == []


def test_several_short_chat_messages_are_read_as_one_question(desk: Desk) -> None:
    """Internal issue #11: people in a chat press Enter often. One reply answers them all."""
    for line in ("It worked yesterday.", "Version 2026.1", "Can you help?"):
        desk.inbox.receive(desk.thread_id, line)
    bundle = json.dumps(desk.server.call("read_ticket:messages", {"ticket_id": desk.ticket_id}))
    assert all(line in bundle for line in ("It worked yesterday.", "Version 2026.1", "help?"))
    assert desk.json("test-approve", "--reply-id", desk.prepared_id())["state"] == "SENT"
    assert desk.inbox.texts(desk.thread_id) == [TEXT]
