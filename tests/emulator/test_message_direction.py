"""Review of #31: chat messages follow the same rule as e-mails, and of two copies of one message
the one whose writer HubSpot names is kept."""

from __future__ import annotations

import asyncio
import itertools
from typing import Any

import pytest
from saf_adapter_sdk import CanonicalTimelineEntry
from test_customer_replies import make

from saf_adapter_hs import mapper

BOT = "42"
WHEN = "2026-12-01T09:00:00Z"
UNSURE_MAIL = [None, "", "FORWARDED_EMAIL", "SOMETHING_NEW"]
UNSURE_MESSAGE = [None, "", "outgoing", "SOMETHING_NEW"]


def mail(direction: str | None, **extra: Any) -> Any:
    props = {"hs_email_text": "The answer.", "hs_timestamp": WHEN, "hubspot_owner_id": BOT, **extra}
    known = {} if direction is None else {"hs_email_direction": direction}
    return mapper.email_entry({"id": "1", "properties": {**props, **known}}, BOT)


def message(direction: str | None, text: str = "The answer.") -> Any:
    known = {} if direction is None else {"direction": direction}
    raw = {"id": "9", "text": text, "createdAt": WHEN, "senders": [{"actorId": BOT}], **known}
    return mapper.message_entry(raw, BOT)


# ------------------------------------------------------------------ chat messages


@pytest.mark.parametrize("direction", ["INCOMING", *UNSURE_MESSAGE])
def test_only_an_outgoing_message_is_from_support(direction: str | None) -> None:
    entry = message(direction)
    assert entry.kind == "client" and not entry.is_agent_action
    assert message("OUTGOING").kind == "staff" and message("OUTGOING").is_agent_action


# ------------------------------------------------------------------ two copies


@pytest.mark.parametrize("direction", UNSURE_MAIL)
def test_the_copy_with_a_known_writer_is_kept(direction: str | None) -> None:
    for copies in itertools.permutations([mail(direction), message("OUTGOING")]):
        [kept] = mapper.merge_timeline(copies)
        assert (kept.entry_id, kept.kind, kept.is_agent_action) == ("msg:9", "staff", True)


@pytest.mark.parametrize("direction", UNSURE_MESSAGE)
def test_a_known_mail_is_kept_too(direction: str | None) -> None:
    for copies in itertools.permutations([mail("EMAIL"), message(direction)]):
        [kept] = mapper.merge_timeline(copies)
        assert (kept.entry_id, kept.kind) == ("email:1", "staff")


def test_the_attachments_of_the_other_copy_stay() -> None:
    copies = [mail(None, hs_attachment_ids="7;8"), message("OUTGOING")]
    [kept] = mapper.merge_timeline(copies)
    assert (
        kept.kind == "staff"
        and kept.attachment_ids == mail("", hs_attachment_ids="7;8").attachment_ids
    )
    assert kept.attachment_ids


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (mail("INCOMING_EMAIL"), message("OUTGOING")),
        (mail("EMAIL"), message("INCOMING")),
        (mail(None), message("INCOMING_OR_SO")),
    ],
)
def test_otherwise_the_first_copy_wins_as_before(first: Any, second: Any) -> None:
    [kept] = mapper.merge_timeline([first, second])
    assert kept.entry_id == first.entry_id and kept.kind == first.kind


def test_another_text_or_second_is_another_message() -> None:
    assert len(mapper.merge_timeline([mail(None), message("OUTGOING", "Another text.")])) == 2
    later = mail(None, hs_timestamp="2026-12-01T09:00:01Z")
    assert len(mapper.merge_timeline([later, message("OUTGOING")])) == 2


def test_a_note_with_the_same_text_is_kept() -> None:
    note = {"id": "3", "properties": {"hs_note_body": "The answer.", "hs_timestamp": WHEN}}
    merged = mapper.merge_timeline([mail(None), mapper.note_entry(note, BOT), message("OUTGOING")])
    assert sorted(e.kind for e in merged) == ["internal_note", "staff"]


def test_our_logged_reply_is_not_a_new_customer_message() -> None:
    """The bundle of a ticket whose sent reply HubSpot also logged without a direction."""
    bench = make()
    bench.send(bench.request("Please restart the app."))
    adapter = bench.wired.adapter
    [sent] = [
        e
        for e in asyncio.run(adapter.get_ticket_bundle(bench.ticket)).entries
        if "restart" in e.body
    ]
    copy = {"hs_email_text": sent.body, "hs_timestamp": mapper.format_time(sent.created_at)}
    bench.wired.emulator.create("emails", copy, [("tickets", int(bench.ticket))])
    entries = asyncio.run(adapter.get_ticket_bundle(bench.ticket)).entries
    assert [e.kind for e in entries if "restart" in e.body] == ["staff"]


def test_the_reply_checks_do_not_see_our_logged_reply_as_the_customers() -> None:
    bench = make()
    bench.send(bench.request("Please restart the app."))
    replies = bench.wired.adapter

    def writers(text: str) -> list[str]:
        context = asyncio.run(replies.get_reply_context(bench.ticket))
        return [e.kind for e in context.entries if text in e.body]

    [sent] = [
        e
        for e in asyncio.run(replies.get_ticket_bundle(bench.ticket)).entries
        if "restart" in e.body
    ]
    before = asyncio.run(replies.get_reply_context(bench.ticket)).context_token
    copy = {"hs_email_text": sent.body, "hs_timestamp": mapper.format_time(sent.created_at)}
    bench.wired.emulator.create("emails", copy, [("tickets", int(bench.ticket))])
    assert writers("restart") == ["staff"]
    # The copy still changes the token, so an approval given before it is cancelled.
    assert asyncio.run(replies.get_reply_context(bench.ticket)).context_token != before


def test_a_customers_message_is_never_left_out_of_the_reply_checks() -> None:
    listed = [mail("INCOMING_EMAIL"), message("OUTGOING"), message("INCOMING"), mail("EMAIL")]
    assert mapper.without_unsure_copies(listed) == listed
    assert mapper.without_unsure_copies([mail(None), message(None)]) == [mail(None), message(None)]


def test_the_reply_checks_keep_a_customers_mail_with_the_text_of_ours() -> None:
    """The bundle merges such copies; the checks for a reply must see the customer's message."""
    bench = make()
    bench.send(bench.request("Please restart the app."))
    adapter = bench.wired.adapter
    [sent] = [
        e
        for e in asyncio.run(adapter.get_reply_context(bench.ticket)).entries
        if "restart" in e.body
    ]
    copy = {
        "hs_email_text": sent.body,
        "hs_timestamp": mapper.format_time(sent.created_at),
        "hs_email_direction": "INCOMING_EMAIL",
    }
    bench.wired.emulator.create("emails", copy, [("tickets", int(bench.ticket))])
    entries = asyncio.run(adapter.get_reply_context(bench.ticket)).entries
    assert sorted(e.kind for e in entries if "restart" in e.body) == ["client", "staff"]


# ------------------------------------------------------------------ the reference of a message


def _ref(entry: Any) -> str | None:
    """``None`` also with a core before adapter API 2.2."""
    return getattr(entry, "message_ref", None)


knows_references = pytest.mark.skipif(
    "message_ref" not in CanonicalTimelineEntry.model_fields,
    reason="needs a core with adapter API 2.2",
)


@knows_references
def test_only_a_message_of_a_conversation_has_a_reference() -> None:
    assert _ref(message("OUTGOING")) == "9"
    assert _ref(mail("EMAIL")) is None


@knows_references
@pytest.mark.parametrize("direction", ["EMAIL", None])
@pytest.mark.parametrize("other", ["OUTGOING", None])
def test_the_copy_that_stays_has_the_reference(direction: str | None, other: str | None) -> None:
    for copies in itertools.permutations([mail(direction), message(other)]):
        [kept] = mapper.merge_timeline(copies)
        assert _ref(kept) == "9"


@knows_references
def test_two_messages_that_became_one_entry_have_no_reference() -> None:
    """Nobody can tell which one it is. The core then takes it for a new message: the safe side."""
    copies = [mail("EMAIL"), message("OUTGOING")]
    twin = copies[1].model_copy(update={"entry_id": "msg:10", "message_ref": "10"})
    for order in itertools.permutations([*copies, twin]):
        [kept] = mapper.merge_timeline(order)
        assert _ref(kept) is None


@knows_references
def test_the_same_text_in_a_note_gives_no_reference() -> None:
    note = mapper.note_entry(
        {"id": "3", "properties": {"hs_note_body": "The answer.", "hs_timestamp": WHEN}}, BOT
    )
    merged = {e.entry_id: e for e in mapper.merge_timeline([note, message("OUTGOING")])}
    assert (_ref(merged["note:3"]), _ref(merged["msg:9"])) == (None, "9")
