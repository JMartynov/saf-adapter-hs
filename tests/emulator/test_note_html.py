"""Note text is escaped once when it is written to ``hs_note_body`` (HTML) and read back unchanged.

How HubSpot shows such a note is not confirmed live; these tests cover the adapter and the emulator.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
from conftest import Wired, wire
from saf_adapter_sdk import CanonicalTimelineEntry

from saf_adapter_hs import mapper
from saf_adapter_hs.emulator.fixtures import load_cases
from saf_adapter_hs.emulator.server import HubSpotEmulator
from saf_adapter_hs.markup import note_html, note_text

CID = "saf-0123456789abcdef"
IMAGE = '<img src="https://tracker.example.test/p.gif" onerror="alert(1)">'
LINK = '<a href="https://evil.example.test">Reset your password</a>'
HOSTILE = [
    IMAGE,
    LINK,
    "<your-host>:27017",
    "<script>alert(1)</script>",
    "List<String> & Map<K,V>",
    "a <b>bold</b> word",
    "typed as &lt;b&gt; and &amp;lt;",
    "&#60;img src=x&#62; &nbsp; &copy",
    "<!-- hidden --> <![CDATA[x]]> </div>",
    "1 < 2 && 3 > 2, \"quoted\" and 'single'",
]


def run(coro: Any) -> Any:
    return asyncio.run(coro)


class Shown(HTMLParser):
    """What a browser would show: the text, and every element that is not a line break."""

    def __init__(self, body: str) -> None:
        super().__init__(convert_charrefs=True)
        self.text = ""
        self.elements: list[str] = []
        self.feed(body)
        self.close()

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag == "br":
            self.text += "\n"
        else:
            self.elements.append(tag)

    def handle_data(self, data: str) -> None:
        self.text += re.sub(r"\s+", " ", data)

    def handle_comment(self, data: str) -> None:
        self.elements.append("comment")


def _bodies(w: Wired, ticket: str) -> list[str]:
    ids = run(w.adapter.associated_ids(ticket, "notes"))
    rows = [w.emulator.db.execute("SELECT properties FROM objects WHERE id = ?", (i,)) for i in ids]
    return [str(json.loads(row.fetchone()[0])["hs_note_body"]) for row in rows]


def _entry(w: Wired, ticket: str, note_id: str) -> CanonicalTimelineEntry:
    bundle = run(w.adapter.get_ticket_bundle(ticket))
    found: CanonicalTimelineEntry = next(
        e for e in bundle.entries if e.entry_id == f"note:{note_id}"
    )
    return found


@pytest.mark.parametrize("text", HOSTILE)
def test_ticket_text_in_a_note_is_shown_as_text(wired: Wired, text: str) -> None:
    ticket = wired.ticket("mini_02_plain")
    note = f"Summary: the customer wrote {text}\nNext step: ask"
    result = run(wired.adapter.add_internal_note(ticket, note, CID))
    body = next(b for b in _bodies(wired, ticket) if CID in b)
    shown = Shown(body)
    assert shown.elements == []
    assert shown.text == f"{note}\n\n[ref:{CID}]"  # every line break shows
    assert note_text(body) == f"{note}\n\n[ref:{CID}]"
    entry = _entry(wired, ticket, result.note_id)
    assert entry.body == " ".join(f"{note} [ref:{CID}]".split())
    assert entry.is_agent_action and entry.correlation_id == CID


@pytest.mark.parametrize("line_break", ["\n", "\r\n", "\r"])
def test_every_line_break_becomes_one_br(line_break: str) -> None:
    assert note_html(f"a{line_break}{line_break}b") == "a<br><br>b"
    assert note_text("a<br/>b<BR />c") == "a\nb\nc"


@pytest.mark.parametrize("text", [*HOSTILE, "a<br>b", "&lt;br&gt;", "  two  spaces\n\n\tand a tab"])
def test_a_note_is_escaped_and_read_exactly_once(text: str) -> None:
    assert note_text(note_html(text)) == text
    assert note_text(note_html(note_html(text))) == note_html(text)


def test_a_repeated_note_is_found_and_not_written_again(wired: Wired) -> None:
    ticket = wired.ticket("mini_02_plain")
    first = run(wired.adapter.add_internal_note(ticket, IMAGE, CID))
    again = run(wired.adapter.add_internal_note(ticket, IMAGE, CID))
    assert again.already_existed and again.note_id == first.note_id
    assert wired.emulator.note_posts[ticket] == 1
    assert run(wired.adapter.list_note_correlation_ids(ticket)) == [CID]


@pytest.mark.parametrize(
    ("old", "read"),
    [
        (f"Summary: a\n\nNext: b\n\n[ref:{CID}]", f"Summary: a Next: b [ref:{CID}]"),
        (
            f"Host <your-host>:27017 & more [ref:{CID}]",
            f"Host <your-host>:27017 & more [ref:{CID}]",
        ),
        (f"<p>By a person<br>two lines</p> [ref:{CID}]", f"By a person two lines [ref:{CID}]"),
    ],
)
def test_a_note_written_before_this_change_still_reads(wired: Wired, old: str, read: str) -> None:
    """Such notes hold the text unescaped."""
    ticket = wired.ticket("mini_02_plain")
    note = wired.emulator.create("notes", {"hs_note_body": old}, [("tickets", int(ticket))])
    entry = _entry(wired, ticket, str(note))
    assert (entry.body, entry.correlation_id) == (read, CID)
    again = run(wired.adapter.add_internal_note(ticket, "Summary: a", CID))
    assert again.already_existed and again.note_id == str(note)


def test_seeded_notes_of_a_person_are_escaped_too(tmp_path: Path) -> None:
    source = Path(__file__).parents[1] / "data" / "mini_suite.jsonl"
    case = json.loads(source.read_text("utf-8").splitlines()[0])
    note = {
        "kind": "internal_note",
        "actor": "agent",
        "body": f"See {LINK}\nok",
        "offset_hours": -1,
    }
    suite = tmp_path / "suite.jsonl"
    suite.write_text(json.dumps({**case, "thread": [note]}) + "\n", encoding="utf-8")
    emulator = HubSpotEmulator()
    load_cases(emulator, suite, None)
    rows = emulator.db.execute("SELECT properties FROM objects WHERE type = 'notes'").fetchall()
    bodies = [json.loads(r[0])["hs_note_body"] for r in rows]
    assert bodies == [note_html(f"See {LINK}\nok")]


# ------------------------------------------------------------------ what the reply checks read
@pytest.mark.skipif(
    importlib.util.find_spec("saf_core.replies") is None,
    reason="needs the reply checks of the core",
)
def test_the_reply_checks_still_see_the_note_and_its_draft() -> None:
    from saf_adapter_sdk import ReplyContext
    from saf_core.guardrails.note_text import DRAFT_HEADING
    from saf_core.replies.checks import ReplyFacts

    w = wire()
    ticket = w.ticket("mini_02_plain")
    internal, draft = "Raise the <pool> & retry limits", "Set List<String> & save"
    text = (
        f"Summary: {internal}\n\n{DRAFT_HEADING}\n{draft}\n\nHandoff card for L2:\nCause <unknown>"
    )
    run(w.adapter.add_internal_note(ticket, text, CID))
    entries = run(w.adapter.get_ticket_bundle(ticket)).entries
    context = ReplyContext.model_construct(
        entries=entries, subject="", thread_ref="t", recipient_ref="r", after_message_ref="m"
    )
    notes = ReplyFacts.of(context).notes
    assert internal in notes and "Cause <unknown>" in notes
    assert draft not in notes


def test_markup_from_the_reader_of_the_mapper_is_unchanged() -> None:
    assert mapper.plain_text("<div>a<br>b &amp;lt;</div>") == "a b &lt;"
