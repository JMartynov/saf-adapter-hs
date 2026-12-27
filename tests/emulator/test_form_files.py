"""Core issue #233: a file that a customer sent with a web form is on the conversation's message."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest
from conftest import Wired, wire
from saf_adapter_sdk import CanonicalTimelineEntry

from saf_adapter_hs import mapper
from saf_adapter_hs.emulator.conversations import FORM

LOG = b"2026-12-26 ERROR TEST_ connection timed out\n"
ON: dict[str, Any] = {
    "conversations_enabled": True,
    "attachment_names_enabled": True,
    "attachment_downloads_enabled": True,
}


def _file(file_id: object, **more: Any) -> dict[str, Any]:
    """As the test portal answered on 2026-12-26."""
    return {"type": "FILE", "fileId": str(file_id), "fileUsageType": "OTHER", **more}


def _with_form_file(w: Wired) -> tuple[str, int]:
    ticket = w.ticket("mini_01_basic")
    thread = w.emulator.conversations.open_thread(ticket, "First question.", FORM)
    file_id = w.emulator.add_file("TEST_form.log", LOG)
    w.emulator.conversations.receive(thread, "Here is my log.", attachments=[_file(file_id)])
    return ticket, file_id


def test_a_form_file_is_on_the_ticket_and_can_be_read() -> None:
    async def run() -> None:
        w = wire(**ON)
        ticket, file_id = _with_form_file(w)
        bundle = await w.adapter.get_ticket_bundle(ticket)
        mine = [a for a in bundle.attachments if a.attachment_id == str(file_id)]
        assert [(a.filename, a.size_bytes) for a in mine] == [("TEST_form.log", len(LOG))]
        entry = next(e for e in bundle.entries if str(file_id) in e.attachment_ids)
        assert entry.kind == "client" and "Here is my log." in entry.body
        stream = await w.adapter.download_attachment_stream(str(file_id))
        assert stream is not None
        assert b"".join([chunk async for chunk in stream]) == LOG

    asyncio.run(run())


def test_without_the_conversation_there_is_no_form_file() -> None:
    w = wire(**{**ON, "conversations_enabled": False})
    ticket, file_id = _with_form_file(w)
    bundle = asyncio.run(w.adapter.get_ticket_bundle(ticket))
    assert str(file_id) not in [a.attachment_id for a in bundle.attachments]


@pytest.mark.parametrize(
    "attachments",
    [
        None,
        "546",
        ["546"],
        [{"type": "FILE"}],
        [{"type": "QUICK_REPLIES", "fileId": "546"}],
        [_file("../../crm/v3/objects/contacts")],
    ],
)
def test_only_a_file_with_a_number_counts(attachments: Any) -> None:
    message = {"id": "m1", "createdAt": "2026-12-26T22:17:12Z", "attachments": attachments}
    assert mapper.message_entry(message).attachment_ids == []


def _entry(entry_id: str, *files: str) -> CanonicalTimelineEntry:
    return CanonicalTimelineEntry(
        entry_id=entry_id,
        kind="client",
        channel="email",
        body="The same message.",
        created_at=datetime(2026, 12, 26, tzinfo=UTC),
        attachment_ids=list(files),
    )


@pytest.mark.parametrize(
    ("email", "message", "kept"),
    [
        ((), ("2",), ["2"]),
        (("1",), ("2",), ["1"]),
        (("1",), ("1", "2"), ["1", "2"]),
        (("1",), (), ["1"]),
        ((), (), []),
    ],
)
def test_one_of_two_copies_gives_the_files(
    email: tuple[str, ...], message: tuple[str, ...], kept: list[str]
) -> None:
    """An e-mail is also a message of the conversation; the same file must not be listed twice."""
    merged = mapper.merge_timeline([_entry("email:1", *email), _entry("msg:1", *message)])
    assert [e.attachment_ids for e in merged] == [kept]
