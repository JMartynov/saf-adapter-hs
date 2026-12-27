"""What the workflow runner reads from the emulator's database file, past the API answers."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hubspot_acceptance.portal_state import Sent, Snapshot, note_text, outgoing, snapshot

from saf_adapter_hs import markup


def test_every_outgoing_message_is_read_with_all_recipients(tmp_path: Path) -> None:
    db_file = tmp_path / "emulator.sqlite"
    assert outgoing(db_file) == [] and snapshot(db_file).objects == {}  # no file: nothing sent
    db = sqlite3.connect(db_file)
    db.execute("CREATE TABLE messages (thread_id TEXT, body TEXT NOT NULL)")
    to = [
        {"deliveryIdentifiers": [{"value": "a@x.example.com"}]},
        {"recipientField": "CC", "deliveryIdentifiers": [{"value": "cc@x.example.com"}]},
    ]
    for body in (
        {"direction": "INCOMING", "text": "hi"},
        {"direction": "OUTGOING", "text": "reply", "recipients": to},
    ):
        db.execute("INSERT INTO messages VALUES ('7', ?)", (json.dumps(body),))
    db.commit()
    db.close()
    assert outgoing(db_file) == [
        Sent("7", ("a@x.example.com", "cc@x.example.com"), "reply", "MESSAGE", "", ())
    ]


def test_a_note_is_compared_as_read_back_through_the_adapter() -> None:
    body = 'Queued for human approval: X\nSummary: 5 < 6 & "quoted"'
    snap = Snapshot({("notes", "9"): {"hs_note_body": markup.note_html(body)}}, frozenset())
    assert note_text(snap, "9", markup.note_text) == body
