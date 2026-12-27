"""Conversations inbox of the emulator (H-07): threads, customer messages, sending.

Message shapes follow HubSpot's public documentation. One-shot faults (run-wide or per ticket):
``reply_timeout_after_commit``, ``reply_timeout_before_commit``, ``reply_silent_200_no_persist``,
``reply_rate_limit`` (429), ``reply_error_500``, ``reply_delivery_failed``,
``reply_crossed`` (the customer writes just before our message is stored),
``reply_text_changed`` (the helpdesk adds a line to the text). The existing
``occ_version_bump`` fires on the adapter's last version check before the POST.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from .server import HubSpotEmulator

LIVE_CHAT, EMAIL, FORM = "1000", "1002", "1003"
WITHOUT_QUOTES = "TRUNCATED_TO_MOST_RECENT_REPLY"
QUOTE = "\n\nOn Thu, Dec 24, 2026 at 1:04 PM, A Customer wrote:\n>Hello,\n>Thanks\n"
SCHEMA = """
CREATE TABLE IF NOT EXISTS threads (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id TEXT, body TEXT NOT NULL);
"""
_REQUIRED = (
    "attachments",
    "channelAccountId",
    "channelId",
    "recipients",
    "senderActorId",
    "text",
    "type",
)


class Conversations:
    def __init__(self, emulator: HubSpotEmulator) -> None:
        self.emulator = emulator
        self.db = emulator.db
        self.db.executescript(SCHEMA)
        self.posts = 0  # every POST that reached the server
        self.sent: list[dict[str, Any]] = []  # request bodies of stored replies
        self.quotes_history = False  # like HubSpot's e-mails: the customer's text below ours
        self.touch_ticket = True  # does a message change the ticket's version? [unverified live]

    # ------------------------------------------------------------------ test and seed helpers
    def open_thread(self, ticket_id: str, text: str, channel: str = LIVE_CHAT) -> str:
        """The ticket's contact starts a conversation."""
        contact = self.emulator.db.execute(
            "SELECT to_id FROM assoc WHERE from_type = 'tickets' AND from_id = ? "
            "AND to_type = 'contacts' ORDER BY to_id",
            (int(ticket_id),),
        ).fetchone()
        body = {
            "status": "OPEN",
            "inboxId": "1",
            "originalChannelId": channel,
            "originalChannelAccountId": "11",
            "associatedContactId": str(contact[0]) if contact else "",
            "spam": False,
            "archived": False,
        }
        # Far from object ids, so a mix-up of ticket and thread ids cannot pass a test.
        self.db.execute(
            "INSERT INTO threads (id, ticket_id, body) VALUES "
            "((SELECT COALESCE(MAX(id), 7000000) + 1 FROM threads), ?, ?)",
            (ticket_id, json.dumps(body)),
        )
        thread_id = str(self.db.execute("SELECT MAX(id) FROM threads").fetchone()[0])
        self.receive(thread_id, text)
        return thread_id

    def customer_address(self, thread_id: str) -> str:
        """What the customer's messages are delivered to: the test allowlist needs it."""
        return str(self._customer(self._thread(thread_id)[1])["deliveryIdentifier"]["value"])

    def receive(self, thread_id: str, text: str, **extra: Any) -> str:
        """An incoming customer message."""
        ticket_id, thread = self._thread(thread_id)
        message = {
            "direction": "INCOMING",
            "senders": [self._customer(thread)],
            "status": {"statusType": "RECEIVED"},
            "text": text,
            **extra,
        }
        return self._store(thread_id, ticket_id, message)

    def comment(self, thread_id: str, text: str) -> str:
        """An internal comment of a colleague."""
        ticket_id, _ = self._thread(thread_id)
        message = {"type": "COMMENT", "senders": [{"actorId": "A-201"}], "text": text}
        return self._store(thread_id, ticket_id, message)

    def update_thread(self, thread_id: str, **fields: Any) -> None:
        body = json.dumps({**self._thread(thread_id)[1], **fields})
        self.db.execute("UPDATE threads SET body = ? WHERE id = ?", (body, int(thread_id)))

    def texts(self, thread_id: str, direction: str = "OUTGOING") -> list[str]:
        found = [m for m in self._messages(thread_id) if m.get("direction") == direction]
        return [str(m["text"]) for m in found]

    # ------------------------------------------------------------------ state
    def _thread(self, thread_id: str) -> tuple[str, dict[str, Any]]:
        if not thread_id.isdigit():
            raise KeyError(thread_id)
        row = self.db.execute(
            "SELECT ticket_id, body FROM threads WHERE id = ?", (int(thread_id),)
        ).fetchone()
        if row is None:
            raise KeyError(thread_id)
        return str(row[0]), json.loads(row[1])

    def _customer(self, thread: Mapping[str, Any]) -> dict[str, Any]:
        contact = str(thread["associatedContactId"])
        if thread["originalChannelId"] in (EMAIL, FORM):
            row = self.emulator._row(int(contact), "contacts")
            address = str(json.loads(row[2]).get("email"))
            identifier = {"type": "HS_EMAIL_ADDRESS", "value": address}
            # As the live portal showed on 2026-12-24: a form names the visitor and the address.
            actor = f"V-{contact}" if thread["originalChannelId"] == FORM else f"E-{address}"
            return {"actorId": actor, "deliveryIdentifier": identifier}
        opaque = {"type": "CHANNEL_SPECIFIC_OPAQUE_ID", "value": f"visitor-{contact}"}
        return {"actorId": f"V-{contact}", "deliveryIdentifier": opaque}

    def _messages(self, thread_id: str) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT body FROM messages WHERE thread_id = ?", (thread_id,))
        return [json.loads(r[0]) for r in rows]

    def _store(self, thread_id: str, ticket_id: str, message: Mapping[str, Any]) -> str:
        from .server import iso

        _, thread = self._thread(thread_id)
        number = self.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] + 1
        stored = {
            "id": f"{number:032x}",
            "conversationsThreadId": thread_id,
            "createdAt": iso(self.emulator.tick()),
            "type": "MESSAGE",
            "channelId": thread["originalChannelId"],
            "channelAccountId": thread["originalChannelAccountId"],
            "archived": False,
            "attachments": [],
            "truncationStatus": "NOT_TRUNCATED",
            **message,
        }
        self.emulator.add_message(thread_id, stored)
        if self.touch_ticket:
            self.emulator.touch(int(ticket_id))
        return str(stored["id"])

    # ------------------------------------------------------------------ HTTP
    def actor(self, actor_id: str) -> httpx.Response:
        if not actor_id.startswith("A-"):
            raise KeyError(actor_id)
        named = {"id": actor_id, "name": "Emulated Agent", "email": "agent@example.test"}
        return httpx.Response(200, json={**named, "type": "AGENT"})

    def list_threads(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        ticket_id = params.get("associatedTicketId")
        rows = self.db.execute(
            "SELECT id, body FROM threads WHERE ticket_id = ? ORDER BY id", (ticket_id,)
        ).fetchall()
        extra: dict[str, Any] = {}
        if params.get("association") == "TICKET":
            extra = {"threadAssociations": {"associatedTicketId": ticket_id}}
        results = [{"id": str(r[0]), **json.loads(r[1]), **extra} for r in rows]
        return httpx.Response(200, json={"results": results})

    def associated(self, ticket_id: str) -> httpx.Response:
        """As the live portal showed on 2026-12-27: visible with the right to read tickets only."""
        rows = self.db.execute(
            "SELECT id FROM threads WHERE ticket_id = ? ORDER BY id", (ticket_id,)
        ).fetchall()
        kinds = [{"category": "HUBSPOT_DEFINED", "typeId": n, "label": None} for n in (32, 278)]
        results = [{"toObjectId": r[0], "associationTypes": kinds} for r in rows]
        return httpx.Response(200, json={"results": results})

    def list_messages(self, request: httpx.Request, thread_id: str) -> httpx.Response:
        messages = [_as_listed(m) for m in self._messages(thread_id)]
        start = int(request.url.params.get("after") or 0)
        limit = int(request.url.params.get("limit") or max(len(messages), 1))
        data: dict[str, Any] = {"results": messages[start : start + limit]}
        if start + limit < len(messages):
            data["paging"] = {"next": {"after": str(start + limit)}}
        return httpx.Response(200, json=data)

    def original_content(self, thread_id: str, message_id: str) -> httpx.Response:
        for message in self._messages(thread_id):
            if message["id"] == message_id:
                return httpx.Response(200, json={"text": message["text"], "richText": None})
        raise KeyError(message_id)

    def send(self, body: Mapping[str, Any], thread_id: str) -> httpx.Response:
        ticket_id, _ = self._thread(thread_id)
        self.posts += 1
        refused = _invalid(body) or self._refused(ticket_id)
        if refused is not None:
            return refused
        if self._fault("reply_crossed", ticket_id):
            self.receive(thread_id, "One more thing, please wait.")
        failed = self._fault("reply_delivery_failed", ticket_id)
        added = "\n\nSent by the helpdesk" if self._fault("reply_text_changed", ticket_id) else ""
        message = {
            "direction": "OUTGOING",
            "client": {"clientType": "INTEGRATION", "integrationAppId": 1},
            "senders": [{"actorId": body["senderActorId"]}],
            "recipients": body["recipients"],
            "status": {"statusType": "FAILED" if failed else "SENT"},
            "channelId": body["channelId"],
            "channelAccountId": body["channelAccountId"],
            "text": body["text"] + added,
        }
        if self.quotes_history:
            message["text"] += QUOTE
            message["truncationStatus"] = WITHOUT_QUOTES
        message_id = self._store(thread_id, ticket_id, message)
        self.sent.append(dict(body))
        if self._fault("reply_timeout_after_commit", ticket_id):
            raise httpx.ReadTimeout("emulated timeout after commit")
        return httpx.Response(201, json={"id": message_id, **message})

    def _refused(self, ticket_id: str) -> httpx.Response | None:
        """Faults that end the request before anything is stored."""
        if self._fault("reply_timeout_before_commit", ticket_id):
            raise httpx.ReadTimeout("emulated timeout before commit")
        if self._fault("reply_rate_limit", ticket_id):
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"status": "error"})
        if self._fault("reply_error_500", ticket_id):
            return httpx.Response(500, json={"status": "error"})
        if self._fault("reply_silent_200_no_persist", ticket_id):
            return httpx.Response(201, json={"id": "f" * 32})
        return None

    def _fault(self, name: str, ticket_id: str) -> bool:
        return self.emulator._fault(name, ticket_id)


def _as_listed(message: Mapping[str, Any]) -> dict[str, Any]:
    """A truncated message is listed cut; ``original-content`` returns all of it."""
    if message.get("truncationStatus", "NOT_TRUNCATED") == "NOT_TRUNCATED":
        return dict(message)
    if message["truncationStatus"] == WITHOUT_QUOTES:
        return {**message, "text": str(message["text"]).removesuffix(QUOTE)}
    return {**message, "text": str(message["text"])[:20]}


def _invalid(body: Mapping[str, Any]) -> httpx.Response | None:
    """The documented required fields and the agent actor as the sender."""
    missing = [name for name in _REQUIRED if name not in body]
    people = body.get("recipients") or [{}]
    named = all(r.get("deliveryIdentifiers") for r in people)
    agent = str(body.get("senderActorId", "")).startswith("A-")
    if not all((not missing, named, agent)):
        return httpx.Response(400, json={"status": "error", "category": "VALIDATION_ERROR"})
    return None
