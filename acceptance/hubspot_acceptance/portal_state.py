"""What is really in the emulated portal, read straight from the emulator's database file.

Used for the checks that must not trust the API answers of the system under test: every message
sent in any conversation, every object and link that exists, and the exact text of a note.
Read-only: the file is opened with ``mode=ro`` and closed after each read.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: Properties HubSpot (and the emulator) sets by itself; every other one is compared.
TECHNICAL = frozenset(
    {
        "hs_object_id",
        "createdate",
        "hs_createdate",
        "hs_lastmodifieddate",
        "lastmodifieddate",
        "hs_last_message_received_at",
        "hs_last_message_sent_at",
    }
)
Key = tuple[str, str]  # (object type, id)
Link = tuple[str, str, str, str]


@dataclass(frozen=True)
class Sent:
    """One message of ours in a conversation (a reply or a comment): the conversation, every
    recipient address, the text, its kind, its delivery status and every sender."""

    thread_id: str
    to: tuple[str, ...]
    text: str
    kind: str = "MESSAGE"
    status: str = "SENT"
    senders: tuple[str, ...] = ()


@dataclass(frozen=True)
class Snapshot:
    objects: dict[Key, dict[str, Any]]
    links: frozenset[Link]

    def without(self, own: Iterable[Key]) -> Snapshot:
        """Everything except the given objects and their links."""
        mine = set(own)
        return Snapshot(
            {k: v for k, v in self.objects.items() if k not in mine},
            frozenset(
                link
                for link in self.links
                if (link[0], link[1]) not in mine and (link[2], link[3]) not in mine
            ),
        )


def _rows(db_file: Path, sql: str, args: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    if not db_file.is_file():
        return []
    uri = f"{db_file.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        return list(db.execute(sql, args).fetchall())


def _properties(text: str) -> dict[str, Any]:
    found = json.loads(text)
    return {k: v for k, v in found.items() if k not in TECHNICAL and v not in (None, "")}


def note_text(snap: Snapshot, note_id: str, read: Callable[[str], str]) -> str:
    """A note's text as the adapter reads it back (``read``: ``markup.note_text`` of
    saf-adapter-hs, which turns the ``<br>`` line breaks and escaped characters it writes back
    into the text)."""
    return read(str(snap.objects.get(("notes", note_id), {}).get("hs_note_body", "")))


def snapshot(db_file: Path) -> Snapshot:
    """Every object (an archived one under the property ``(archived)``) and every link."""
    objects = {
        (str(kind), str(oid)): {**_properties(props), **({"(archived)": True} if gone else {})}
        for oid, kind, props, gone in _rows(
            db_file, "SELECT id, type, properties, archived FROM objects"
        )
    }
    links = frozenset(
        (str(a), str(b), str(c), str(d))
        for a, b, c, d in _rows(db_file, "SELECT from_type, from_id, to_type, to_id FROM assoc")
    )
    return Snapshot(objects, links)


def outgoing(db_file: Path) -> list[Sent]:
    """Every message of every conversation that the customer did not write (replies, comments,
    anything else), in the order they were stored."""
    found = []
    for thread_id, body in _rows(db_file, "SELECT thread_id, body FROM messages ORDER BY rowid"):
        message = json.loads(body)
        if message.get("direction") != "INCOMING":
            found.append(_sent(str(thread_id), message))
    return found


def _sent(thread_id: str, message: dict[str, Any]) -> Sent:
    to = tuple(
        str(i.get("value", ""))
        for r in message.get("recipients") or []
        for i in r.get("deliveryIdentifiers") or []
    )
    status = message.get("status")
    senders = tuple(str(s.get("actorId", "")) for s in message.get("senders") or [])
    return Sent(
        thread_id,
        to,
        str(message.get("text", "")),
        str(message.get("type", "MESSAGE")),
        str(status.get("statusType", "")) if isinstance(status, dict) else "",
        senders,
    )


def received(db_file: Path, thread_id: str) -> list[str]:
    """The texts the customer wrote in the conversation, as stored."""
    rows = _rows(
        db_file, "SELECT body FROM messages WHERE thread_id = ? ORDER BY rowid", (thread_id,)
    )
    texts = [json.loads(body) for (body,) in rows]
    return [str(m.get("text", "")) for m in texts if m.get("direction") == "INCOMING"]


def links_of(snap: Snapshot, key: Key) -> frozenset[Link]:
    """Every link from or to the object."""
    return frozenset(
        link for link in snap.links if (link[0], link[1]) == key or (link[2], link[3]) == key
    )


def ticket_links(note_id: str, ticket_id: str) -> frozenset[Link]:
    """The only links a note of the agent may have: to its ticket, in both directions."""
    return frozenset(
        {("notes", note_id, "tickets", ticket_id), ("tickets", ticket_id, "notes", note_id)}
    )


def linked(snap: Snapshot, kind: str, object_id: str, to: str) -> list[str]:
    return sorted(d for a, b, c, d in snap.links if (a, b, c) == (kind, object_id, to))


def changes(before: Mapping[Key, dict[str, Any]], after: Mapping[Key, dict[str, Any]]) -> list[str]:
    """Objects added, removed or changed, as short labels (no property values)."""
    found = [f"{k[0]} {k[1]} added" for k in after if k not in before]
    found += [f"{k[0]} {k[1]} removed" for k in before if k not in after]
    for key in before.keys() & after.keys():
        props = sorted(
            name
            for name in before[key].keys() | after[key].keys()
            if before[key].get(name) != after[key].get(name)
        )
        found += [f"{key[0]} {key[1]} changed: {', '.join(props)}"] if props else []
    return sorted(found)
