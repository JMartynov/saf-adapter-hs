"""What an unattended run (``AgentRunner``, Mode A) does with a reply that a person approved.
The core's own desk and sender prepare and send it; runs and replies share one database, as in
one installation."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from saf_adapter_sdk import CanonicalTimelineEntry
from saf_core import (
    AgentRunner,
    AuthContext,
    CoreSettings,
    OrgKillSwitch,
    RunOutcome,
    TicketEvent,
)
from saf_core.config import PolicyFile
from saf_core.knowledge.engine import KnowledgeEngine
from saf_core.models import DraftReplyProposal
from saf_core.reliability import AuditTrailWriter, ExecutionLedger
from saf_core.replies import (
    RepliesConfig,
    ReplyDesk,
    ReplyGate,
    ReplyRecords,
    ReplyRules,
    ReplyState,
    ReplyStore,
)
from saf_core.replies.sender import ReplySender
from saf_storage_sqlite import init_db
from saf_testkit.approvers import made_up_approvers
from test_customer_replies import Bench, make

from saf_adapter_hs.emulator.conversations import EMAIL, LIVE_CHAT

if "message_ref" not in CanonicalTimelineEntry.model_fields:
    pytest.skip(
        "needs a core with adapter API 2.2; with an older one a reply causes one more note",
        allow_module_level=True,
    )

TENANT = "tenant_test"
AUTH = AuthContext(tenant_id=TENANT, acl_scopes=("l1_support",), staff_ref="staff_1")
TEXT = "Hello,\n\nplease start it once more and tell us what you see.\n\nBest regards"
SWITCH = f"tenants:\n  {TENANT}:\n    ai_enabled: true\n    customer_replies_enabled: true\n"
POLICY: dict[str, Any] = {
    "topics": {"start_problem": {"risk": "LOW"}},
    "topic_keywords": {
        "start_problem": ["does not start"],
        "billing_refund": ["refund"],
        "licensing_transfer": ["transfer licen[cs]e"],
        "access_reset": ["reset (?:my )?password"],
        "gdpr_delete": ["delete my data"],
    },
}


def _now() -> datetime:
    return datetime.now(UTC)


class Office:
    """One installation: the loop for unattended runs, and the desk for approved replies."""

    def __init__(self, tmp_path: Path, bench: Bench) -> None:
        self.bench = bench
        self.adapter = bench.wired.adapter
        core = CoreSettings(policy=PolicyFile.model_validate(POLICY))
        db = init_db(tmp_path / "saf.db", fs_type_detector=lambda _path: "ext4")
        self.runner = AgentRunner(self.adapter, db, core)
        switch = tmp_path / "kill_switch.yaml"
        switch.write_text(SWITCH, encoding="utf-8")
        people = tmp_path / "approvers.json"
        config = RepliesConfig(enabled=True, database=tmp_path / "replies.db", approver_file=people)
        [self.approver] = made_up_approvers(people, "staff_1")
        rules = ReplyRules(AUTH, core, OrgKillSwitch(switch), config)
        gate = ReplyGate(self.adapter, KnowledgeEngine(db), rules, _now)
        records = ReplyRecords(ReplyStore(config.database), AuditTrailWriter(db), TENANT, _now)
        self.desk = ReplyDesk(gate, records, config)
        self.sender = ReplySender(gate, records, ExecutionLedger(db), config)
        self.seen = ""

    def reply(self) -> None:
        prepared = asyncio.run(self.desk.prepare(self.ticket, DraftReplyProposal(text=TEXT)))
        assert prepared.draft is not None, prepared
        review = asyncio.run(self.sender.review(prepared.draft.reply_id))
        approval = self.sender.approve(review, self.approver)
        sent = asyncio.run(self.sender.send(approval.approval_id, self.approver))
        assert sent.state == ReplyState.SENT

    def until_quiet(self, rounds: int = 6) -> list[RunOutcome]:
        """The change loop: a run for every new version of the ticket."""
        done: list[RunOutcome] = []
        for _ in range(rounds):
            version = asyncio.run(self.adapter.get_ticket_version(self.ticket))
            if version == self.seen:
                return done
            self.seen = version
            event = TicketEvent(event_id=f"change-{version}", ticket_id=self.ticket)
            done.append(asyncio.run(self.runner.run(event, AUTH, _now())))
        raise AssertionError(f"still running after {rounds} rounds")

    @property
    def ticket(self) -> str:
        return self.bench.ticket

    @property
    def notes(self) -> int:
        return self.bench.wired.emulator.note_posts.get(self.ticket, 0)


def _skipped(outcomes: list[RunOutcome]) -> list[bool]:
    return ["skipped_echo" in o.flags for o in outcomes]


@pytest.fixture(params=[LIVE_CHAT, EMAIL], ids=["chat", "email"])
def office(request: pytest.FixtureRequest, tmp_path: Path) -> Office:
    first = make(channel=request.param)
    customer = first.inbox.customer_address(first.thread)
    office = Office(tmp_path, make(channel=request.param, test_recipients=[customer]))
    office.until_quiet()
    assert office.notes == 1
    return office


def _reply_as_a_crm_email(office: Office) -> None:
    """HubSpot shows a sent e-mail in the CRM as well; that copy stays in the timeline."""
    bench = office.bench
    [sent] = [m for m in bench.inbox._messages(bench.thread) if m["direction"] == "OUTGOING"]
    mail = {"hs_email_text": sent["text"], "hs_email_direction": "EMAIL"}
    mail["hs_timestamp"] = sent["createdAt"]
    bench.wired.emulator.create("emails", mail, [("tickets", int(office.ticket))])


@pytest.mark.parametrize("in_crm", [False, True])
def test_the_own_approved_reply_causes_no_note(office: Office, in_crm: bool) -> None:
    """The reply stays ``staff``: a person approved it, and the next answer must know it."""
    office.reply()
    if in_crm:
        _reply_as_a_crm_email(office)
    outcomes = office.until_quiet()
    assert _skipped(outcomes) == [True] and office.notes == 1
    entries = asyncio.run(office.adapter.get_ticket_bundle(office.ticket)).entries
    [reply] = [e for e in entries if e.kind == "staff"]
    assert reply.entry_id.startswith("email:" if in_crm else "msg:")
    assert reply.body.split() == TEXT.split()  # line breaks may differ
    assert not reply.is_agent_action and reply.correlation_id is None
    assert office.bench.inbox.posts == 1  # no run sends a reply


def test_the_same_text_of_a_colleague_causes_a_note(office: Office) -> None:
    office.reply()
    office.until_quiet()
    colleague = {"direction": "OUTGOING", "senders": [{"actorId": "A-201"}]}
    office.bench.inbox.receive(office.bench.thread, TEXT, **colleague)
    first, *_ = office.until_quiet()
    assert not first.already_existed and office.notes == 2


def test_the_answer_of_the_customer_causes_a_note(office: Office) -> None:
    office.reply()
    office.until_quiet()
    office.bench.inbox.receive(office.bench.thread, "It still does not start.")
    first, *_ = office.until_quiet()
    assert not first.already_existed and office.notes == 2
