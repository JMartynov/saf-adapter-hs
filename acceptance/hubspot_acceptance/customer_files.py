"""The customer's files on the emulator: by e-mail or in the chat, removed after the run."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

#: The emulator's closed stage: the server deletes the files of a closed ticket.
CLOSED_STAGE = "4"
#: The key of the customer's e-mail in what ``attach`` returns.
EMAIL = "(email)"


@dataclass(frozen=True)
class CustomerFile:
    key: str  # the name the run knows it by
    name: str  # the file name that the ticket shows
    content: bytes


def attach(
    emulator: Any, where: tuple[str, str], text: str, files: Sequence[CustomerFile]
) -> dict[str, str]:
    """The customer's e-mail with its files, at the same second as the conversation message (so
    the adapter shows one message); ``where``: ticket and thread; key of the file -> file id."""
    ticket_id, thread_id = where
    ids = {f.key: str(emulator.add_file(f.name, f.content)) for f in files}
    props = {
        "hs_email_direction": "INCOMING_EMAIL",
        "hs_email_text": text,
        "hs_attachment_ids": ";".join(ids.values()),
    }
    sent = _last_incoming(emulator, thread_id)
    if sent:
        props["hs_timestamp"] = sent
    email = emulator.create("emails", props, [("tickets", int(ticket_id))])
    emulator.db.commit()
    return {**ids, EMAIL: str(email)}


def attach_in_chat(emulator: Any, thread_id: str, files: Sequence[CustomerFile]) -> dict[str, str]:
    """The files on the visitor's last chat message; HubSpot makes no e-mail for a chat. That a
    real chat looks like this is not checked; a web form does (2026-12-26)."""
    ids = {f.key: str(emulator.add_file(f.name, f.content)) for f in files}
    rows = emulator.db.execute(
        "SELECT rowid, body FROM messages WHERE thread_id = ? ORDER BY rowid DESC", (thread_id,)
    )
    row, message = next(
        (row, found)
        for row, found in ((r[0], json.loads(r[1])) for r in rows.fetchall())
        if found.get("direction") == "INCOMING"
    )
    message["attachments"] = [{"type": "FILE", "fileId": i} for i in ids.values()]
    emulator.db.execute("UPDATE messages SET body = ? WHERE rowid = ?", (json.dumps(message), row))
    emulator.db.commit()
    return ids


def remove(emulator: Any, objects: Sequence[tuple[str, str]]) -> int:
    """Deletes the customer's e-mails and files of the run (archived, as HubSpot does, and the
    file contents removed); how many are really gone afterwards, read back."""
    for kind, oid in objects:
        emulator.db.execute(
            "UPDATE objects SET archived = 1 WHERE type = ? AND id = ?", (kind, int(oid))
        )
        if kind == "files":
            emulator.db.execute("DELETE FROM file_contents WHERE file_id = ?", (int(oid),))
    emulator.db.commit()
    return sum(_gone(emulator.db, kind, int(oid)) for kind, oid in objects)


def _gone(db: Any, kind: str, oid: int) -> bool:
    """The object is archived, and a file has no content left."""
    row = db.execute("SELECT archived FROM objects WHERE type = ? AND id = ?", (kind, oid))
    found = row.fetchone()
    if found is None or not found[0]:
        return False  # not there at all (never made) or still there
    if kind != "files":
        return True
    content = db.execute("SELECT 1 FROM file_contents WHERE file_id = ?", (oid,)).fetchone()
    return content is None


def _last_incoming(emulator: Any, thread_id: str) -> str:
    if not thread_id:
        return ""
    found = [
        m
        for m in emulator.conversations._messages(thread_id)  # noqa: SLF001 - the emulator's own rows
        if m.get("direction") == "INCOMING"
    ]
    return str(found[-1].get("createdAt") or "") if found else ""
