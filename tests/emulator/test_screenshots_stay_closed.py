"""Core issue #238 on the emulator: customers' screenshots are named, and nothing of them goes on.

The pictures are made up. Each carries a hidden text, as real ones carry the name of a computer or
its user. That text must not reach Claude, the server's database or its log.

On the engineer's computer: a picture that calls itself a text is downloaded, recognised and deleted
at once. A picture inside an archive stays there with the archive until the archive expires.
"""

from __future__ import annotations

import json
import struct
import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import test_attachments_through_mcp as attachments
from test_attachments_through_mcp import GET, LIST, READ, Chat, pytestmark, start, zipped

from saf_adapter_hs.emulator.server import HubSpotEmulator

__all__ = ["pytestmark", "start"]
HIDDEN = b"TEST_HIDDEN_IN_PICTURE"
REFUSED = "image_needs_engineers_ok"


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png() -> bytes:
    """A valid picture of one grey point, with a comment."""
    header = _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
    comment = _chunk(b"tEXt", b"Comment\0" + HIDDEN)
    body = _chunk(b"IDAT", zlib.compress(b"\0\x80")) + _chunk(b"IEND", b"")
    return b"\x89PNG\r\n\x1a\n" + header + comment + body


#: Only the first bytes and the hidden text are real in the other formats: nobody may read more.
JPEG = b"\xff\xd8\xff\xfe" + struct.pack(">H", len(HIDDEN) + 2) + HIDDEN + b"\xff\xd9"
GIF = b"GIF89a\x01\0\x01\0\0\0\0!\xfe" + bytes([len(HIDDEN)]) + HIDDEN + b"\0;"
WEBP = b"RIFF\x40\0\0\0WEBPVP8 " + bytes(8) + HIDDEN + bytes(24)

PICTURES = {
    "Screenshot 2026-12-27.png": png(),
    "photo.JPG": JPEG,
    "moving.gif": GIF,
    "error.webp": WEBP,
    "error.txt": png(),  # a picture that calls itself a text
    "error.log": JPEG,
}


@pytest.fixture
def chat(start: Callable[..., Chat], monkeypatch: pytest.MonkeyPatch) -> Chat:
    archive = {"all.zip": zipped(client_log=b"INFO started", screen_png=png())}
    monkeypatch.setattr(attachments, "FILES", PICTURES | archive)
    return start()


def _kept(folder: Path) -> list[Path]:
    return [p for p in folder.rglob("*") if p.is_file()]


def test_a_picture_is_named_and_refused_and_nothing_of_it_is_kept(
    chat: Chat, tmp_path: Path
) -> None:
    listed = json.dumps(chat.call(LIST))
    assert all(name in listed for name in PICTURES)
    answers = [chat.error(tool, name) for name in PICTURES for tool in (GET, READ)]
    assert all(REFUSED in answer for answer in answers), answers
    assert _kept(tmp_path / "files") == []
    assert HIDDEN.decode() not in listed + "".join(answers)
    _only_the_portal_holds_it(tmp_path)


def _only_the_portal_holds_it(tmp_path: Path) -> None:
    """The emulated HubSpot holds the pictures; the server's own files must not."""
    portal = {p for p in _kept(tmp_path) if "emulator" in p.name}
    assert any(HIDDEN in p.read_bytes() for p in portal)  # else the search proves nothing
    own = [p for p in _kept(tmp_path) if p not in portal]
    assert own and not [p.name for p in own if HIDDEN in p.read_bytes()]


def test_a_picture_on_the_customers_own_message_is_refused(chat: Chat, tmp_path: Path) -> None:
    database = next(p for p in _kept(tmp_path) if "emulator" in p.name and p.suffix != ".db-wal")
    emulator = HubSpotEmulator(db_path=database)
    chat.files["mine.png"] = str(emulator.add_file("mine.png", png()))
    sent = {
        "hs_email_direction": "INCOMING_EMAIL",
        "hs_email_text": "Here is the screenshot.",
        "hs_attachment_ids": chat.files["mine.png"],
    }
    emulator.create("emails", sent, [("tickets", int(chat.ticket_id))])
    emulator.db.commit()
    emulator.db.close()
    assert "mine.png" in json.dumps(chat.call(LIST))
    assert REFUSED in chat.error(GET, "mine.png")


def test_a_picture_in_an_archive_is_refused_and_the_log_beside_it_is_read(
    chat: Chat, tmp_path: Path
) -> None:
    chat.call(GET, "all.zip")
    whole: dict[str, Any] = chat.call(READ, "all.zip")
    assert "INFO started" in json.dumps(whole)
    assert HIDDEN.decode() not in json.dumps(whole)
    stored = [zipfile.ZipFile(p) for p in _kept(tmp_path / "files") if zipfile.is_zipfile(p)]
    assert [z.read("screen.png") == png() for z in stored] == [True]  # with the archive, unopened
    where = {"ticket_id": chat.ticket_id, "file_id": chat.files["all.zip"], "member": 2}
    refused = chat.client.ask(READ, where)
    assert refused["isError"] and "image" in refused["content"][0]["text"]
