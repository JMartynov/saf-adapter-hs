"""Customer replies through the emulated Conversations API."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import MINI_CRM, MINI_SUITE, Wired, wire
from saf_adapter_sdk import (
    AuthError,
    CanonicalTicketBundle,
    CapabilityNotSupportedError,
    RateLimitError,
    ReplyContext,
    ReplyNotPossibleError,
    ReplyRef,
    ReplyRequest,
    SilentWriteFailureError,
    StaleContextError,
    TransientNetworkError,
    ValidationAdapterError,
    WriteTimeoutUnknownOutcome,
)
from saf_adapter_sdk.conformance import CHECK_IDS, ConformanceTarget, run_check

from saf_adapter_hs.adapter import HubSpotAdapter, create_adapter
from saf_adapter_hs.client import HubSpotClient
from saf_adapter_hs.config import HubSpotSettings, parse_settings
from saf_adapter_hs.emulator.conversations import EMAIL, FORM, LIVE_CHAT
from saf_adapter_hs.emulator.server import HubSpotEmulator
from saf_adapter_hs.mapper import message_entry

SENDER = "A-3001"
TEXT = "Hello,\n\nplease send us the log file.\n\nBest regards"
HOLD = "support_hold"
REPLIES: dict[str, Any] = {"sender_actor_id": SENDER, "hold_property": HOLD}


def run(coro: Any) -> Any:
    return asyncio.run(coro)


@dataclass
class Bench:
    wired: Wired
    ticket: str
    thread: str

    @property
    def inbox(self) -> Any:
        return self.wired.emulator.conversations

    def context(self) -> ReplyContext:
        return run(self.wired.adapter.get_reply_context(self.ticket))  # type: ignore[no-any-return]

    def request(self, text: str = TEXT, **changes: Any) -> ReplyRequest:
        context = self.context()
        request = ReplyRequest(
            ticket_id=self.ticket,
            thread_ref=context.thread_ref,
            recipient_ref=context.recipient_ref,
            text=text,
            after_message_ref=context.after_message_ref,
            expected_version=context.version_token,
            expected_context=context.context_token,
            correlation_id="reply_1",
            not_after=datetime.now(UTC) + timedelta(minutes=2),
        )
        return request.model_copy(update=changes)

    def send(self, request: ReplyRequest) -> ReplyRef:
        return run(self.wired.adapter.send_customer_reply(request))  # type: ignore[no-any-return]

    def reason(self, call: Any, *args: Any) -> str:
        with pytest.raises(ReplyNotPossibleError) as info:
            call(*args)
        return info.value.reason


def make(*faults: str, channel: str = LIVE_CHAT, thread: bool = True, **replies: Any) -> Bench:
    wired = wire(customer_replies={**REPLIES, **replies})
    ticket = wired.ticket("mini_01_basic")
    wired.emulator.update(int(ticket), {HOLD: "false"}, "CRM_UI")
    opened = ""
    if thread:
        opened = wired.emulator.conversations.open_thread(ticket, "It does not start.", channel)
    wired.emulator.faults.extend(faults)
    return Bench(wired, ticket, opened)


# ------------------------------------------------------------------ conformance


def _factory(config: Mapping[str, Any]) -> HubSpotAdapter:
    return make(*config.get("faults", ())).wired.adapter


REPLY_CHECKS = ("CONF-16", "CONF-17", "CONF-18", "CONF-27", "CONF-28", "CONF-30")


# CONF-27 needs a core with adapter API 1.4, CONF-28 one with 2.2, CONF-30 one with 2.5.
@pytest.mark.parametrize("check_id", [c for c in CHECK_IDS if c in REPLY_CHECKS])
@pytest.mark.parametrize("configured", [True, False])
def test_h07_tc_60_reply_conformance(check_id: str, configured: bool) -> None:
    plain = {"emulator": {"data_file": str(MINI_SUITE), "crm_file": str(MINI_CRM)}}
    ticket = make().ticket
    target = ConformanceTarget(
        factory=_factory if configured else create_adapter,
        config={} if configured else plain,
        ticket_id=ticket,
        reply_ticket_id=ticket if configured else None,
        fault_config=lambda f: {"faults": [f]} if configured else plain,
        not_sent_config={"faults": ["write_not_sent"]} if configured else None,
    )
    result = run(run_check(check_id, target))
    assert result.status == "passed", result.detail


def test_h07_tc_60_off_by_default() -> None:
    adapter = wire().adapter
    assert run(adapter.get_capabilities()).supports_customer_replies is False
    with pytest.raises(CapabilityNotSupportedError):
        run(adapter.get_reply_context("1"))


# ------------------------------------------------------------------ sending


def test_a_web_form_is_answered_by_email_through_the_configured_account() -> None:
    b = make(channel=FORM, form_reply_account_id="4242")
    assert b.send(b.request()).delivery == "sent"
    body = b.inbox.sent[0]
    assert (body["channelId"], body["channelAccountId"]) == (EMAIL, "4242")
    identifiers = body["recipients"][0]["deliveryIdentifiers"]
    assert [i["type"] for i in identifiers] == ["HS_EMAIL_ADDRESS"]
    assert identifiers[0]["value"] == b.inbox.customer_address(b.thread)
    ticket = run(b.wired.adapter.read_ticket(b.ticket))
    assert body["subject"] == ticket["properties"]["subject"]


@pytest.mark.parametrize(
    ("channel", "name"), [(LIVE_CHAT, "chat"), (EMAIL, "email"), (FORM, "web"), ("1008", "other")]
)
def test_a_message_names_the_channel_it_came_through(channel: str, name: str) -> None:
    b = make(channel=channel)
    messages = run(b.wired.adapter._replies.messages(b.thread))
    assert [message_entry(m).channel for m in messages] == [name]


@pytest.mark.parametrize(
    ("text", "said"),
    [
        (
            "First Name: Alex\nLast Name: Demo\nEmail: a@example.test\nMessage: Hello,\n\nhelp\n",
            "Hello,\n\nhelp\n",
        ),
        ("Email: a@example.test\nVersion: 26\nMessage: Help", "Version: 26\nMessage: Help"),
        ("Hello\nFirst Name: Alex", "Hello\nFirst Name: Alex"),
    ],
)
def test_the_sender_fields_of_a_web_form_are_no_part_of_the_message(text: str, said: str) -> None:
    form = {"id": "1", "channelId": FORM, "text": text, "createdAt": "2026-12-01T09:00:00Z"}
    chat = form | {"channelId": LIVE_CHAT}
    assert message_entry(form).body == message_entry(chat | {"text": said}).body
    assert message_entry(chat).body.startswith(text[:5])


def test_a_web_form_gets_no_reply_without_the_setting() -> None:
    b = make(channel=FORM)
    assert b.reason(b.context)
    assert b.inbox.posts == 0


def test_a_web_form_with_another_address_gets_no_reply() -> None:
    b = make(channel=FORM, form_reply_account_id="4242")
    stranger = {"type": "HS_EMAIL_ADDRESS", "value": "stranger@example.test"}
    contact = b.inbox._thread(b.thread)[1]["associatedContactId"]
    sender = {"actorId": f"V-{contact}", "deliveryIdentifier": stranger}
    b.inbox.receive(b.thread, "And one more thing.", senders=[sender])
    assert b.reason(b.context) == "recipient_not_ticket_contact"


def test_h07_tc_61_chat_reply_uses_the_documented_fields() -> None:
    b = make()
    sent = b.send(b.request())
    assert (sent.delivery, sent.already_existed) == ("sent", False)
    assert b.inbox.texts(b.thread) == [TEXT]
    body = b.inbox.sent[0]
    assert (body["type"], body["senderActorId"], body["text"]) == ("MESSAGE", SENDER, TEXT)
    assert (body["channelId"], body["channelAccountId"]) == (LIVE_CHAT, "11")
    assert body["recipients"][0]["actorId"].startswith("V-") and "subject" not in body


def test_h07_tc_61_email_reply_goes_to_the_writer_only() -> None:
    b = make(channel=EMAIL)
    b.inbox.receive(b.thread, "Any news?", subject="Help")
    b.send(b.request())
    body = b.inbox.sent[0]
    identifiers = [{"type": "HS_EMAIL_ADDRESS", "value": b.inbox.customer_address(b.thread)}]
    assert [r["deliveryIdentifiers"] for r in body["recipients"]] == [identifiers]
    assert (body["recipients"][0]["recipientField"], body["subject"]) == ("TO", "Help")


def test_h07_tc_62_timeout_after_commit_is_found_not_repeated() -> None:
    b = make("reply_timeout_after_commit")
    request = b.request()
    with pytest.raises(WriteTimeoutUnknownOutcome):
        b.send(request)
    found = run(b.wired.adapter.find_customer_reply(request.lookup()))
    assert found is not None
    assert b.send(request).already_existed is True
    assert (b.inbox.posts, b.inbox.texts(b.thread)) == (1, [TEXT])


@pytest.mark.parametrize(
    ("fault", "error"),
    [
        ("reply_timeout_before_commit", WriteTimeoutUnknownOutcome),
        ("reply_silent_200_no_persist", SilentWriteFailureError),
        ("reply_rate_limit", RateLimitError),
        ("reply_error_500", TransientNetworkError),
    ],
)
def test_h07_tc_63_failed_posts_are_sent_once(fault: str, error: type[Exception]) -> None:
    b = make(fault)
    with pytest.raises(error):
        b.send(b.request())
    assert (b.inbox.posts, b.inbox.texts(b.thread)) == (1, [])


def test_h07_tc_63_failure_after_the_post_is_an_unknown_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    b = make()
    request = b.request()
    write = HubSpotClient.write_booked

    async def write_then_break(self: HubSpotClient, *args: Any, **kwargs: Any) -> Any:
        done = await write(self, *args, **kwargs)
        b.wired.emulator.faults.append("rate_limit")  # every later read answers 429
        return done

    monkeypatch.setattr(HubSpotClient, "write_booked", write_then_break)
    with pytest.raises(SilentWriteFailureError):
        b.send(request)
    assert b.inbox.posts == 1


def test_h07_tc_63_failed_delivery_is_reported() -> None:
    b = make("reply_delivery_failed")
    assert b.send(b.request()).delivery == "failed"


# ------------------------------------------------------------------ stale conversations


def test_h07_tc_64_version_race_on_the_last_check() -> None:
    b = make("occ_version_bump")
    with pytest.raises(StaleContextError):
        b.send(b.request())
    assert b.inbox.posts == 0


@pytest.mark.parametrize("touch", [True, False])
def test_h07_tc_64_new_message_is_noticed_even_if_the_version_stays(touch: bool) -> None:
    b = make()
    b.inbox.touch_ticket = touch
    request = b.request()
    b.inbox.receive(b.thread, "Wait, it works now.")
    with pytest.raises(StaleContextError):
        b.send(request)
    assert b.inbox.posts == 0


def test_h07_tc_64_every_other_change_changes_the_token() -> None:
    b = make()
    b.inbox.touch_ticket = False
    tokens = [b.context().context_token]
    b.inbox.comment(b.thread, "Colleague comment")
    tokens.append(b.context().context_token)
    b.wired.emulator.create("notes", {"hs_note_body": "Human note"}, [("tickets", int(b.ticket))])
    tokens.append(b.context().context_token)
    b.wired.emulator.update(int(b.ticket), {"hs_pipeline_stage": "3"}, "CRM_UI")
    tokens.append(b.context().context_token)
    assert len(set(tokens)) == 4


def _two_emails(b: Bench) -> list[int]:
    b.inbox.touch_ticket = False
    b.wired.emulator.changes_batch_order = True
    incoming = {"hs_email_direction": "INCOMING_EMAIL", "hs_email_text": "It still fails."}
    ours = {"hs_email_direction": "EMAIL", "hs_email_text": "Please restart."}
    on_ticket = [("tickets", int(b.ticket))]
    return [b.wired.emulator.create("emails", mail, on_ticket) for mail in (incoming, ours)]


def test_another_order_of_the_same_emails_does_not_stop_a_reply() -> None:
    """Test portal, 2026-12-27: the same two e-mails came back in another order after 3 s."""
    b = make()
    _two_emails(b)
    assert len({b.context().context_token for _ in range(3)}) == 1
    b.send(b.request())
    assert b.inbox.posts == 1


def test_a_changed_or_new_email_still_changes_the_token() -> None:
    b = make()
    emails = _two_emails(b)
    tokens = [b.context().context_token]
    for number in emails:
        b.wired.emulator.update(number, {"hs_email_text": "Please delete my data."}, "CRM_UI")
        tokens.append(b.context().context_token)
    third = {"hs_email_direction": "INCOMING_EMAIL", "hs_email_text": "Stop, it works."}
    b.wired.emulator.create("emails", third, [("tickets", int(b.ticket))])
    tokens.append(b.context().context_token)
    assert len(set(tokens)) == 4


def test_h07_tc_65_comment_is_internal_and_truncated_text_is_completed() -> None:
    b = make()
    b.inbox.comment(b.thread, "Colleague comment")
    long = "This long message ends with the word refund"
    b.inbox.receive(b.thread, long, truncationStatus="TRUNCATED")
    entries = {e.body: e.kind for e in b.context().entries}
    assert entries["Colleague comment"] == "internal_note" and entries[long] == "client"


def test_h07_tc_65_all_message_pages_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("saf_adapter_hs.replies.MESSAGE_PAGE", 2)
    b = make()
    newest = [b.inbox.receive(b.thread, f"Message {i}") for i in range(6)][-1]
    context = b.context()
    assert context.after_message_ref == newest
    assert sum(e.body.startswith("Message") for e in context.entries) == 6
    monkeypatch.setattr("saf_adapter_hs.replies.MAX_PAGES", 2)
    assert b.reason(b.context) == "conversation_too_long"


# ------------------------------------------------------------------ where a reply may go


def test_h07_tc_66_ticket_without_a_thread_is_refused_and_nothing_is_logged() -> None:
    b = make(thread=False)
    emails = b.wired.emulator.count("emails")
    assert b.reason(b.context) == "no_thread"
    assert b.wired.emulator.count("emails") == emails


def test_h07_tc_66_ambiguous_or_closed_threads() -> None:
    b = make()
    second = b.inbox.open_thread(b.ticket, "Again")
    assert b.reason(b.context) == "several_threads"
    b.inbox.update_thread(second, spam=True)
    b.context()
    b.inbox.update_thread(b.thread, status="CLOSED")
    assert b.reason(b.context) == "thread_not_open"


def test_h07_tc_66_channels() -> None:
    assert make(channel="1001").reason(make(channel="1001").context) == "channel_not_allowed"
    chat = make(channel_ids=["1002"])
    assert chat.reason(chat.context) == "channel_not_allowed"


def test_h07_tc_67_writer_must_be_the_tickets_contact() -> None:
    mail = make(channel=EMAIL)
    other = {"type": "HS_EMAIL_ADDRESS", "value": "someone.else@example.test"}
    sender = {"actorId": "E-someone.else@example.test", "deliveryIdentifier": other}
    mail.inbox.receive(mail.thread, "Send it to me", senders=[sender])
    assert mail.reason(mail.context) == "recipient_not_ticket_contact"
    chat = make()
    chat.inbox.update_thread(chat.thread, associatedContactId="999")
    assert chat.reason(chat.context) == "recipient_not_ticket_contact"
    chat = make()
    chat.inbox.receive(chat.thread, "x", senders=[{"actorId": "V-1"}])
    assert chat.reason(chat.context) == "recipient_unknown"


def test_h07_tc_67_thread_of_another_contact() -> None:
    b = make()
    b.inbox.update_thread(b.thread, associatedContactId="999")
    b.inbox.receive(b.thread, "Hello from somebody else")  # a consistent thread, wrong ticket
    assert b.reason(b.context) == "recipient_not_ticket_contact"


@pytest.mark.parametrize("channel", [LIVE_CHAT, EMAIL])
def test_after_hubspot_has_merged_the_contact_the_reply_still_reaches_it(channel: str) -> None:
    b = make(channel=channel)
    emulator = b.inbox.emulator
    old = int(b.inbox._thread(b.thread)[1]["associatedContactId"])
    other = emulator.create("contacts", {"firstname": "Alex"})
    merged = emulator.merge_contacts(old, other)
    assert merged not in (old, other)
    assert b.inbox._thread(b.thread)[1]["associatedContactId"] == str(old)
    b.send(b.request())
    assert b.inbox.texts(b.thread) == [TEXT]


def test_a_merged_contact_of_another_ticket_gets_no_reply() -> None:
    b = make()
    emulator = b.inbox.emulator
    strangers = [emulator.create("contacts", {"firstname": name}) for name in ("Kim", "Sam")]
    emulator.merge_contacts(*strangers)
    b.inbox.update_thread(b.thread, associatedContactId=str(strangers[0]))
    b.inbox.receive(b.thread, "Hello from somebody else")
    assert b.reason(b.context) == "recipient_not_ticket_contact"


def _outgoing(b: Bench, actor: str) -> None:
    extra = {"direction": "OUTGOING", "senders": [{"actorId": actor}]}
    b.inbox.receive(b.thread, TEXT, **extra)


def test_h07_tc_62_an_older_identical_reply_is_not_taken_for_ours() -> None:
    b = make()
    _outgoing(b, SENDER)
    b.inbox.receive(b.thread, "Which log file?")
    request = b.request()
    assert run(b.wired.adapter.find_customer_reply(request.lookup())) is None
    assert b.send(request).already_existed is False
    assert b.inbox.texts(b.thread) == [TEXT, TEXT]


def test_h07_tc_62_the_same_text_of_another_agent_is_not_ours() -> None:
    b = make()
    request = b.request()
    _outgoing(b, "A-201")
    assert run(b.wired.adapter.find_customer_reply(request.lookup())) is None
    with pytest.raises(StaleContextError):
        b.send(request)


def test_h07_tc_62_an_internal_comment_is_never_a_sent_reply() -> None:
    b = make()
    request = b.request()
    b.inbox.receive(b.thread, TEXT, type="COMMENT", senders=[{"actorId": SENDER}])
    assert run(b.wired.adapter.find_customer_reply(request.lookup())) is None


def test_the_quoted_customer_message_is_not_a_changed_text() -> None:
    """Seen on the test portal: HubSpot adds the customer's e-mail below our reply."""
    b = make(channel=EMAIL)
    b.inbox.quotes_history = True
    request = b.request()
    sent = b.send(request)
    assert not sent.text_changed
    found = run(b.wired.adapter.find_customer_reply(request.lookup()))
    assert found is not None and found.message_ref == sent.message_ref and not found.text_changed
    assert b.send(request).already_existed and b.inbox.posts == 1


def test_a_changed_text_above_the_quote_is_reported() -> None:
    b = make("reply_text_changed", channel=EMAIL)
    b.inbox.quotes_history = True
    assert b.send(b.request()).text_changed


def test_h07_tc_67_changed_recipient() -> None:
    b = make()
    request = b.request(recipient_ref="contact-1-other")
    assert b.reason(b.send, request) == "recipient_changed"
    assert b.inbox.posts == 0


# ------------------------------------------------------------------ test targets


def test_h07_tc_68_emulator_needs_an_allowlisted_recipient() -> None:
    b = make()
    assert b.context().is_test_target is False
    assert b.reason(b.send, b.request(test_only=True)) == "not_a_test_target"
    allowed = make(test_recipients=[b.inbox.customer_address(b.thread)])
    assert allowed.context().is_test_target is True
    assert allowed.send(allowed.request(test_only=True)).delivery == "sent"


GUARDS = [
    ("['1000001']", "['555']", True),
    ("['222']", "['555']", False),
    ("['1000001']", "['1000001']", False),
    ("['1000001']", "[]", False),
    ("[]", "['555']", False),
    ("['1000001', '<SANDBOX>']", "['555']", False),
]


@pytest.mark.parametrize(("allowed", "forbidden", "expected"), GUARDS)
def test_h07_tc_69_live_mode_needs_the_sandbox_allowlist(
    tmp_path: Path, allowed: str, forbidden: str, expected: bool
) -> None:
    guard = tmp_path / "sandbox.yaml"
    guard.write_text(
        f"portal_guard:\n  allowed_sandbox_portal_ids: {allowed}\n"
        f"  forbidden_prod_portal_ids: {forbidden}\n",
        encoding="utf-8",
    )
    b = make()
    address = b.inbox.customer_address(b.thread)
    live = HubSpotSettings(
        mode="live",
        sandbox_config=guard,
        customer_replies={**REPLIES, "test_recipients": [address]},  # type: ignore[arg-type]
    )
    b.wired.adapter = HubSpotAdapter(live, b.wired.adapter.client)
    assert b.context().is_test_target is expected


# ------------------------------------------------------------------ credentials


def _client(portal_id: str) -> HubSpotClient:
    emulator = HubSpotEmulator(portal_id)
    http = httpx.AsyncClient(transport=emulator.transport(), base_url="https://emulator.test")
    return HubSpotClient(http)


def test_h07_tc_70_live_sending_needs_its_own_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUBSPOT_SANDBOX_TOKEN", "FAKE_read_token")
    monkeypatch.delenv("HUBSPOT_REPLY_TOKEN", raising=False)
    adapter = create_adapter({"mode": "live", "customer_replies": REPLIES})
    with pytest.raises(AuthError, match="HUBSPOT_REPLY_TOKEN"):
        adapter._sending_client()
    monkeypatch.setenv("HUBSPOT_REPLY_TOKEN", "FAKE_reply_token")
    client = adapter._sending_client()
    assert client._http.headers["Authorization"] == "Bearer FAKE_reply_token"
    assert adapter.client._http.headers["Authorization"] == "Bearer FAKE_read_token"
    run(adapter.aclose())


def test_h07_tc_70_live_adapter_without_a_sending_client_is_refused() -> None:
    live = HubSpotSettings(mode="live", customer_replies=REPLIES)  # type: ignore[arg-type]
    with pytest.raises(AuthError):
        HubSpotAdapter(live, _client("1"))._sending_client()


def test_h07_tc_71_token_of_another_portal_is_refused() -> None:
    b = make()
    request = b.request()
    settings = b.wired.adapter.settings
    b.wired.adapter = HubSpotAdapter(settings, b.wired.adapter.client, lambda: _client("42"))
    assert b.reason(b.send, request) == "different_portal"
    assert b.inbox.posts == 0


@pytest.mark.parametrize(
    "bad",
    [
        {**REPLIES, "sender_actor_id": "V-1"},
        {"sender_actor_id": SENDER},  # no way to mark a hold
        {**REPLIES, "hold_property": "Not a name"},
        {**REPLIES, "token_env": "HUBSPOT_SANDBOX_TOKEN"},
        {**REPLIES, "channel_ids": ["1001"]},
        {},
    ],
)
def test_h07_tc_72_invalid_settings(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationAdapterError):
        parse_settings({"customer_replies": bad})


# ------------------------------------------------------------------ data protection, bundle


def test_h07_tc_73_logs_hold_no_text_or_address(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    b = make(channel=EMAIL)
    address = b.inbox.customer_address(b.thread)
    context = b.context()
    b.send(b.request())
    assert "status=201" in caplog.text
    for secret in (address, "log file", "does not start"):
        assert secret not in caplog.text
    assert address not in context.recipient_ref


def test_h07_tc_74_bundle_shows_the_conversation() -> None:
    b = make()
    b.send(b.request())
    bodies = [e.body for e in run(b.wired.adapter.get_ticket_bundle(b.ticket)).entries]
    assert "It does not start." in bodies and any("log file" in body for body in bodies)


def test_h07_tc_75_two_processes_share_one_emulator_file(tmp_path: Path) -> None:
    first = HubSpotEmulator(db_path=tmp_path / "e.sqlite")
    second = HubSpotEmulator(db_path=tmp_path / "e.sqlite")
    times = [first.tick(), first.tick(), second.tick(), first.tick()]
    assert times == sorted(set(times))


# ------------------------------------------------------------------ review round 1

READ, WRITE = HubSpotClient.read, HubSpotClient.write_booked


def _log_requests(monkeypatch: pytest.MonkeyPatch, before: Any = None) -> list[tuple[str, str]]:
    """Record every request; ``before(log)`` runs before each read is answered."""
    seen: list[tuple[str, str]] = []

    async def read(self: HubSpotClient, method: str, path: str, **kwargs: Any) -> Any:
        if before is not None:
            before(seen, path)
        seen.append(("read", path))
        return await READ(self, method, path, **kwargs)

    async def write(self: HubSpotClient, method: str, path: str, **kwargs: Any) -> Any:
        seen.append(("write", path))
        return await WRITE(self, method, path, **kwargs)

    monkeypatch.setattr(HubSpotClient, "read", read)
    monkeypatch.setattr(HubSpotClient, "write_booked", write)
    return seen


def test_h3_messages_are_the_very_last_read_before_the_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    b = make()
    request = b.request()
    seen = _log_requests(monkeypatch)
    b.send(request)
    post = next(i for i, (kind, _) in enumerate(seen) if kind == "write")
    assert seen[post - 1] == ("read", seen[post][1]) and seen[post][1].endswith("/messages")


def test_h3_message_at_any_moment_before_the_last_read_stops_the_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The customer writes before the n-th read, and the ticket version does not move."""
    b = make()
    request = b.request()
    seen = _log_requests(monkeypatch)
    b.send(request)
    reads = [kind for kind, _ in seen].index("write")
    assert reads > 5
    for moment in range(reads):
        b = make()
        b.inbox.touch_ticket = False
        request = b.request()

        def write_now(log: list[Any], _path: str, b: Bench = b, moment: int = moment) -> None:
            if len(log) == moment:
                b.inbox.receive(b.thread, "Stop, it is solved.")

        _log_requests(monkeypatch, write_now)
        with pytest.raises(StaleContextError):
            b.send(request)
        assert b.inbox.posts == 0


def test_h3_message_in_the_remaining_window_is_reported() -> None:
    b = make("reply_crossed")
    b.inbox.touch_ticket = False
    request = b.request()
    sent = b.send(request)
    assert sent.crossed is True
    found = run(b.wired.adapter.find_customer_reply(request.lookup()))
    assert found is not None and found.crossed is True
    b.inbox.receive(b.thread, "Thank you.")  # an answer after our message is no crossing
    plain = make()
    request = plain.request()
    assert plain.send(request).crossed is False
    plain.inbox.receive(plain.thread, "Thank you.")
    assert run(plain.wired.adapter.find_customer_reply(request.lookup())).crossed is False


def test_l1_changed_text_is_flagged() -> None:
    b = make("reply_text_changed")
    assert b.send(b.request()).text_changed is True
    plain = make()
    assert plain.send(plain.request()).text_changed is False


@pytest.mark.parametrize(
    ("value", "hold"),
    [
        ("true", True),
        ("yes", True),
        ("unclear", True),
        ("false", False),
        ("", False),
        (None, False),
    ],
)
def test_m2_hold_property(value: str | None, hold: bool) -> None:
    b = make()
    b.wired.emulator.update(int(b.ticket), {HOLD: value}, "CRM_UI")
    assert b.context().is_legal_or_billing_hold is hold
    assert _bundle(b).is_legal_or_billing_hold is hold  # the same answer in both places


def _bundle(b: Bench) -> CanonicalTicketBundle:
    return run(b.wired.adapter.get_ticket_bundle(b.ticket))  # type: ignore[no-any-return]


def test_m2_unknown_hold_property_is_refused(caplog: pytest.LogCaptureFixture) -> None:
    """The ticket can still be read, but it counts as held: nobody knows that it is not."""
    b = make(hold_property="not_in_the_portal")
    assert b.reason(b.context) == "hold_property_unknown"
    assert _bundle(b).is_legal_or_billing_hold
    assert "hold_property" in caplog.text


def test_a_hold_is_read_with_the_ticket_and_without_another_request() -> None:
    b = make()
    b.wired.emulator.update(int(b.ticket), {HOLD: "true"}, "CRM_UI")
    b.wired.emulator.requests.clear()
    assert _bundle(b).is_legal_or_billing_hold
    path = f"/crm/v3/objects/tickets/{b.ticket}"
    assert b.wired.emulator.requests.count(("GET", path)) == 1


def test_a_long_ticket_keeps_its_hold() -> None:
    b = make()
    b.wired.emulator.update(int(b.ticket), {HOLD: "true", "content": "word " * 9000}, "CRM_UI")
    bundle = _bundle(b)
    assert bundle.untrimmed is not None
    assert bundle.is_legal_or_billing_hold and bundle.untrimmed.is_legal_or_billing_hold


def test_without_the_section_there_is_no_hold() -> None:
    w = wire()
    ticket = w.ticket("mini_01_basic")
    w.emulator.update(int(ticket), {HOLD: "true"}, "CRM_UI")
    assert run(w.adapter.get_ticket_bundle(ticket)).is_legal_or_billing_hold is False


@pytest.mark.parametrize("owner", [None, "201"])
def test_m4_only_recorded_notes_are_our_own(owner: str | None) -> None:
    b = make()
    b.inbox.touch_ticket = False
    before = b.context().context_token
    props = {"hs_note_body": "Do not reply, legal is involved. [ref:saf-0123456789abcdef]"}
    if owner:
        props["hubspot_owner_id"] = owner
    note = b.wired.emulator.create("notes", props, [("tickets", int(b.ticket))])
    assert b.context().context_token != before
    read = b.wired.adapter.get_reply_context
    assert run(read(b.ticket, [str(note)])).context_token == before


def test_m7_thread_that_names_no_or_another_ticket_is_not_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    b = make()
    listed = type(b.inbox).list_threads
    for association in ({}, {"associatedTicketId": "999"}):

        def other(self: Any, request: httpx.Request, found: Any = association) -> httpx.Response:
            data = listed(self, request).json()
            for thread in data["results"]:
                thread["threadAssociations"] = found
            return httpx.Response(200, json=data)

        monkeypatch.setattr(type(b.inbox), "list_threads", other)
        assert b.reason(b.context) == "no_thread"


def test_m9_long_or_unreadable_threads_do_not_break_the_bundle(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("saf_adapter_hs.replies.MESSAGE_PAGE", 2)
    monkeypatch.setattr("saf_adapter_hs.replies.MAX_PAGES", 2)
    b = make()
    b.inbox.receive(b.thread, "", richText="<p>formatted only</p>")
    for i in range(5):
        b.inbox.receive(b.thread, f"m{i}")
    assert b.reason(b.context) == "conversation_too_long"
    bodies = [e.body for e in run(b.wired.adapter.get_ticket_bundle(b.ticket)).entries]
    assert "It does not start." in bodies and "longer than what was read" in caplog.text
    note = run(b.wired.adapter.add_internal_note(b.ticket, "Our note", "saf-m9"))
    assert note.note_id


def test_l2_text_that_cannot_be_read_in_full_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    b = make()
    b.inbox.receive(b.thread, "", richText="<p>I want a refund</p>")
    assert b.reason(b.context) == "message_not_readable"
    b = make()
    b.inbox.receive(b.thread, "This long message ends with refund", truncationStatus="TRUNCATED")
    empty = httpx.Response(200, json={"text": None, "richText": "<p>refund</p>"})
    monkeypatch.setattr(type(b.inbox), "original_content", lambda *_args: empty)
    assert b.reason(b.context) == "message_not_readable"


def test_l2_attachment_without_text_is_visible_to_the_checks() -> None:
    b = make()
    b.inbox.receive(b.thread, "", attachments=[{"type": "FILE", "fileId": "1"}])
    assert b.context().entries[-1].body == "[attachment without text]"


def test_l6_email_subject_is_shown_and_bound() -> None:
    b = make(channel=EMAIL)
    b.inbox.receive(b.thread, "Any news?", subject="Help")
    context = b.context()
    assert context.display.subject == "Help"
    bodies = b.inbox._messages(b.thread)
    b.wired.emulator.db.execute("DELETE FROM messages WHERE thread_id = ?", (b.thread,))
    for message in bodies:
        changed = {**message, "subject": "Other"} if "subject" in message else message
        b.wired.emulator.add_message(b.thread, changed)
    assert b.context().context_token != context.context_token


def test_h2_display_names_the_real_target_and_is_never_logged(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG)
    b = make(channel=EMAIL)
    context = b.context()
    show = context.display
    address = b.inbox.customer_address(b.thread)
    assert show.recipient == address
    assert show.sender == f"Emulated Agent agent@example.test ({SENDER})"
    assert show.system == "HubSpot emulator, portal 1000001, test system"
    bundle = run(b.wired.adapter.get_ticket_bundle(b.ticket))
    assert context.requester_ref == bundle.requester_ref
    assert address not in repr(context) and address not in caplog.text
    monkeypatch.setattr(type(b.inbox), "actor", lambda *_args: httpx.Response(404, json={}))
    assert b.context().display.sender == f"name not readable ({SENDER})"


# ------------------------------------------------------------------ review round 2


def test_r2_m2_process_suspended_during_the_last_look_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    b = make()
    request = b.request()
    awake = datetime.now(UTC) + timedelta(seconds=4130)
    look = b.wired.adapter._replies._last_look

    async def slow(*args: Any) -> None:
        await look(*args)
        monkeypatch.setattr("saf_adapter_hs.replies._now", lambda: awake)

    monkeypatch.setattr(b.wired.adapter._replies, "_last_look", slow)
    assert b.reason(b.send, request) == "approval_expired"
    assert b.inbox.posts == 0


CHANGE = "HUBSPOT_CHANGE_TOKEN"


def test_the_variable_of_the_sending_token_is_named() -> None:
    """The core asks for it, so that its MCP server refuses to start with the token."""

    def names(**settings: Any) -> tuple[str, ...]:
        return create_adapter(settings).sending_key_variables()

    assert names() == names(customer_replies=REPLIES) == (CHANGE, "HUBSPOT_REPLY_TOKEN")
    renamed = {**REPLIES, "token_env": "MY_TOKEN"}
    assert names(customer_replies=renamed) == (CHANGE, "HUBSPOT_REPLY_TOKEN", "MY_TOKEN")
    assert names(**{"token_env": "MY_NORMAL_TOKEN"}) == names()


@pytest.mark.parametrize("name", [CHANGE, "HUBSPOT_REPLY_TOKEN"])
@pytest.mark.parametrize("more", [{}, {"customer_replies": {**REPLIES, "token_env": "MY_TOKEN"}}])
def test_the_normal_token_is_never_in_a_variable_for_sending(
    name: str, more: dict[str, Any]
) -> None:
    with pytest.raises(ValidationAdapterError):
        create_adapter({"token_env": name, **more})


def test_the_wait_for_the_limit_comes_before_the_last_look(monkeypatch: pytest.MonkeyPatch) -> None:
    b = make()
    request, steps = b.request(), []
    replies = b.wired.adapter._replies
    client = replies._sender()
    look, wait = replies._last_look, client._wait_for_turn

    async def looked(*args: Any) -> None:
        await look(*args)
        steps.append("looked")

    async def waited(path: str) -> None:
        steps.append("waited" if not path else "read")
        await wait(path)

    monkeypatch.setattr(replies, "_last_look", looked)
    monkeypatch.setattr(client, "_wait_for_turn", waited)
    b.send(request)
    at = steps.index("looked")
    assert steps.count("waited") == 1 and steps.index("waited") < at


def test_the_core_has_the_last_word_directly_before_the_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    b = make()
    request, steps = b.request(), []
    replies = b.wired.adapter._replies
    client = replies._sender()
    look, send = replies._last_look, client._send

    async def looked(*args: Any) -> None:
        await look(*args)
        steps.append("looked")

    async def sent(request: Any, **more: Any) -> Any:
        steps.append(request.method)
        return await send(request, **more)

    def stop() -> None:
        steps.append("asked")
        raise RuntimeError("switched off")

    monkeypatch.setattr(replies, "_last_look", looked)
    monkeypatch.setattr(client, "_send", sent)
    with pytest.raises(RuntimeError, match="switched off"):
        asyncio.run(b.wired.adapter.send_customer_reply(request, stop))
    assert steps[-2:] == ["looked", "asked"] and client.write_requests == 0
    asyncio.run(b.wired.adapter.send_customer_reply(request, lambda: steps.append("allowed")))
    assert steps[steps.index("allowed") + 1] == "POST" and client.write_requests == 1
