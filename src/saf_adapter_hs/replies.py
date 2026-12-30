"""Customer replies through the HubSpot Conversations API (core ADR-013).

A reply goes only into an *existing* conversation thread of the ticket (form, chat or e-mail
intake). A ticket without one is refused with ``no_thread``: logging an e-mail on the ticket would
only create a record, it does not reach the customer.

What HubSpot documents and what still has to be checked in a test portal is listed in
``docs/customer-replies.md``. This module never logs a text, an address or a delivery identifier.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote

from saf_adapter_sdk import (
    AdapterError,
    AuthError,
    CanonicalTimelineEntry,
    CapabilityNotSupportedError,
    DeliveryState,
    NotFoundError,
    ReplyContext,
    ReplyDisplay,
    ReplyLookup,
    ReplyNotPossibleError,
    ReplyRef,
    ReplyRequest,
    SilentWriteFailureError,
    StaleContextError,
    StillAllowed,
    ValidationAdapterError,
    is_same_version,
    reply_match_hash,
)

from . import mapper
from .client import HubSpotClient, before_the_write
from .config import CHANNEL_CHAT, CHANNEL_EMAIL, CHANNEL_FORMS, ReplySettings
from .hold import is_on_hold
from .portal import Portal, TestBasis

if TYPE_CHECKING:
    from .adapter import HubSpotAdapter

log = logging.getLogger(__name__)
THREADS = "/conversations/v3/conversations/threads"
ACTORS = "/conversations/v3/conversations/actors"
MESSAGE_PAGE = 100
_NOTE = "note:"  # before the id of a note in the timeline
MAX_PAGES = 20  # a longer thread is refused, never judged by a part of it
_ATTACHMENT_ONLY = "[attachment without text]"
_FULL_TEXT = "NOT_TRUNCATED"
#: The list shows the message without the earlier e-mails quoted below it.
_WITHOUT_QUOTES = "TRUNCATED_TO_MOST_RECENT_REPLY"
#: Our own key: the text as listed, kept next to the full text.
_LISTED = "_saf_listed_text"
_DELIVERY: Mapping[str, DeliveryState] = {
    "SENT": "sent",
    "READ": "read",
    "RECEIVED": "received",
    "FAILED": "failed",
}
#: Ticket properties that are not part of the conversation state (the version covers them).
_NOT_FINGERPRINTED = frozenset({"hs_lastmodifieddate"})


def _created(message: Mapping[str, Any]) -> datetime:
    return mapper.parse_time(message.get("createdAt"))


def _is(message: Mapping[str, Any], direction: str) -> bool:
    return message.get("type") == "MESSAGE" and message.get("direction") == direction


def _first_sender(message: Mapping[str, Any]) -> Mapping[str, Any]:
    senders = message.get("senders") or []
    if len(senders) != 1 or not isinstance(senders[0], Mapping):
        raise ReplyNotPossibleError("sender_not_unique")
    return senders[0]


def _hash(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Recipient:
    """The one person a reply goes to: who wrote the newest customer message."""

    contact_id: str
    actor_id: str
    kind: str  # delivery identifier type
    address: str = field(repr=False)

    @classmethod
    def of(cls, contact_id: str, incoming: Mapping[str, Any]) -> Recipient:
        sender = _first_sender(incoming)
        identifier = sender.get("deliveryIdentifier") or {}
        found = [sender.get("actorId"), identifier.get("type"), identifier.get("value")]
        if not all(found):
            raise ReplyNotPossibleError("recipient_unknown")
        actor_id, kind, address = map(str, found)
        return cls(contact_id, actor_id, kind, address)

    @property
    def ref(self) -> str:
        """Opaque: a changed address changes it, and it does not show the address."""
        return f"contact-{self.contact_id}-{_hash([self.kind, self.address.lower()])[:16]}"

    def payload(self, is_email: bool) -> dict[str, Any]:
        to = {"recipientField": "TO"} if is_email else {}
        identifiers = [{"type": self.kind, "value": self.address}]
        return {"actorId": self.actor_id, "deliveryIdentifiers": identifiers, **to}


@dataclass(frozen=True)
class VisibleMessages:
    """For the ticket bundle."""

    entries: list[CanonicalTimelineEntry]
    complete: bool
    #: ``None``: nobody can tell.
    reply_recipients: int | None = None


@dataclass(frozen=True)
class Conversation:
    ticket: Mapping[str, Any]
    thread: Mapping[str, Any]
    messages: Sequence[Mapping[str, Any]]  # oldest first
    entries: list[CanonicalTimelineEntry]
    recipient: Recipient
    own_notes: Collection[str] = ()  # ids of notes this installation recorded as its own

    @property
    def thread_id(self) -> str:
        return str(self.thread["id"])

    @property
    def newest(self) -> Mapping[str, Any]:
        return [m for m in self.messages if m.get("type") == "MESSAGE"][-1]

    @property
    def newest_incoming(self) -> Mapping[str, Any]:
        return [m for m in self.messages if _is(m, "INCOMING")][-1]

    @property
    def is_email(self) -> bool:
        """Whether the reply leaves as an e-mail: also the answer to a web form."""
        return str(self.newest_incoming.get("channelId")) == CHANNEL_EMAIL or self.is_form

    @property
    def is_form(self) -> bool:
        return str(self.newest_incoming.get("channelId")) == CHANNEL_FORMS

    @property
    def email_subject(self) -> str:
        if self.is_form:  # HubSpot calls the message "Form submission on <date>"
            return str((self.ticket.get("properties") or {}).get("subject") or "")
        return str(self.newest_incoming.get("subject") or "") if self.is_email else ""

    def token(self, portal: Portal) -> str:
        """Bound to the account that was read. Changes with every ticket field that we read (the
        standard ones and the configured extras), message, comment, note or e-mail subject. Only
        notes whose id we recorded are left out: a marker in a note's text proves nothing."""
        own = {f"{_NOTE}{note_id}" for note_id in self.own_notes}
        properties = self.ticket.get("properties") or {}
        fields = {k: v for k, v in properties.items() if k not in _NOT_FINGERPRINTED}
        entries = [[e.entry_id, e.kind, e.body] for e in self.entries if e.entry_id not in own]
        state = [
            portal.portal_id,
            portal.account_type,
            self.thread_id,
            self.thread.get("status"),
            self.email_subject,
        ]
        return _hash([fields, state, entries])


def _by_note_id(entry: CanonicalTimelineEntry) -> CanonicalTimelineEntry:
    """The core knows our own notes by the id that writing them returned. With the ``note:`` of the
    timeline it took them for notes of a person and refused a reply that shares words with them."""
    if not entry.entry_id.startswith(_NOTE):
        return entry
    return entry.model_copy(update={"entry_id": entry.entry_id.removeprefix(_NOTE)})


class ConversationReplies:
    """The three methods of the SDK's ``CustomerReplyAdapter`` for one adapter."""

    def __init__(
        self,
        adapter: HubSpotAdapter,
        settings: ReplySettings | None,
        sender: Callable[[], HubSpotClient],
    ) -> None:
        self._adapter = adapter
        self._client = adapter.client
        self._optional = settings
        self._sender = sender

    @property
    def enabled(self) -> bool:
        return self._optional is not None

    @property
    def _settings(self) -> ReplySettings:
        if self._optional is None:
            raise CapabilityNotSupportedError("customer replies are not configured")
        return self._optional

    # ------------------------------------------------------------------ reads
    async def threads(self, ticket_id: str) -> list[dict[str, Any]]:
        """Open and closed threads HubSpot associates with the ticket (documented filter)."""
        return (await self._threads(ticket_id))[0]

    async def _threads(self, ticket_id: str) -> tuple[list[dict[str, Any]], bool]:
        """The threads of the first page, and whether those are all."""
        params = {"associatedTicketId": ticket_id, "association": "TICKET", "limit": MESSAGE_PAGE}
        data = await self._client.read("GET", THREADS, params=params) or {}
        found = [t for t in data.get("results") or [] if _belongs(t, ticket_id)]
        kept = [t for t in found if not (t.get("archived") or t.get("spam"))]
        return kept, not _next_page(data)

    async def messages(self, thread_id: str) -> list[dict[str, Any]]:
        """All messages and comments, oldest first, with their full text."""
        path = f"{THREADS}/{quote(thread_id, safe='')}/messages"
        listed = [m for m in await self._listed(path) if not m.get("archived")]
        full = [await self._full(path, m) for m in listed]
        return _ordered(full)

    async def _message_ids(self, thread_id: str) -> set[str]:
        listed = await self._listed(f"{THREADS}/{quote(thread_id, safe='')}/messages")
        return {m["id"] for m in listed if not m.get("archived")}

    async def _listed(self, path: str) -> list[dict[str, Any]]:
        found, complete = await self._pages(path)
        if not complete:
            raise ReplyNotPossibleError("conversation_too_long")
        return found

    async def _pages(self, path: str) -> tuple[list[dict[str, Any]], bool]:
        """The messages, and whether those are all."""
        found: list[dict[str, Any]] = []
        params: dict[str, Any] = {"limit": MESSAGE_PAGE}
        for _ in range(MAX_PAGES):
            data = await self._client.read("GET", path, params=params) or {}
            found += data.get("results") or []
            after = _next_page(data)
            if not after:
                return found, True
            params["after"] = after
        return found, False

    async def _full(self, path: str, message: dict[str, Any]) -> dict[str, Any]:
        """HubSpot cuts long e-mails; checks must see the whole text. A message whose text we
        cannot read in full is refused, not judged by a part of it."""
        if message.get("truncationStatus", _FULL_TEXT) == _FULL_TEXT:
            return _readable(message)
        message_id = quote(str(message["id"]), safe="")
        original = await self._client.read("GET", f"{path}/{message_id}/original-content") or {}
        if not mapper.has_text(original.get("text")):
            raise ReplyNotPossibleError("message_not_readable")
        return {**message, "text": original["text"], _LISTED: message.get("text")}

    async def _thread(self, ticket_id: str) -> dict[str, Any]:
        threads = await self.threads(ticket_id)
        if not threads:
            raise ReplyNotPossibleError("no_thread")
        if len(threads) > 1:
            raise ReplyNotPossibleError("several_threads")
        if threads[0].get("status") != "OPEN":
            raise ReplyNotPossibleError("thread_not_open")
        return threads[0]

    async def _recipient(
        self, ticket: Mapping[str, Any], thread: Mapping[str, Any], incoming: Mapping[str, Any]
    ) -> Recipient:
        """The writer of the newest customer message, if that is the ticket's own contact."""
        recipient = Recipient.of(str(thread.get("associatedContactId") or ""), incoming)
        contacts = mapper.associated_ids(ticket, "contacts")
        known = recipient.contact_id in contacts
        if not known and await self._merged_into(recipient.contact_id) not in contacts:
            raise ReplyNotPossibleError("recipient_not_ticket_contact")
        if not await self._is_contact(recipient):
            raise ReplyNotPossibleError("recipient_not_ticket_contact")
        return recipient

    async def _merged_into(self, contact_id: str) -> str:
        """The id that this contact has now. After HubSpot has merged two contacts, the ticket names
        the new one, but the conversation still the old one; HubSpot answers for the old id with the
        merged contact."""
        try:
            path = f"/crm/v3/objects/contacts/{quote(contact_id, safe='')}"
            data = await self._client.read("GET", path) if contact_id else {}
        except NotFoundError:
            return ""
        return str(data.get("id") or "")

    async def _is_contact(self, recipient: Recipient) -> bool:
        if recipient.kind != "HS_EMAIL_ADDRESS":
            return recipient.actor_id == f"V-{recipient.contact_id}"
        data = await self._client.read(
            "GET",
            f"/crm/v3/objects/contacts/{quote(recipient.contact_id, safe='')}",
            params={"properties": "email,hs_additional_emails"},
        )
        props = data.get("properties") or {}
        known = [props.get("email"), *str(props.get("hs_additional_emails") or "").split(";")]
        return recipient.address.lower() in {str(k).strip().lower() for k in known if k}

    async def conversation(self, ticket_id: str, own_notes: Collection[str] = ()) -> Conversation:
        settings = self._settings
        forms = (CHANNEL_FORMS,) if settings.form_reply_account_id else ()
        allowed = (*settings.channel_ids, *forms)
        ticket = await self._adapter.read_ticket(ticket_id)
        thread = await self._thread(ticket_id)
        messages = await self.messages(str(thread["id"]))
        incoming = [m for m in messages if _is(m, "INCOMING")]
        if not incoming:
            raise ReplyNotPossibleError("no_customer_message")
        if str(incoming[-1].get("channelId")) not in allowed:
            raise ReplyNotPossibleError("channel_not_allowed")
        crm = await self._adapter.crm_entries(ticket_id)
        first = mapper.content_entry(ticket)
        entries = [
            *([first] if first else []),
            *crm,
            *(self.entry(m) for m in messages if _text(m)),
        ]
        recipient = await self._recipient(ticket, thread, incoming[-1])
        return Conversation(ticket, thread, messages, entries, recipient, own_notes)

    async def visible_entries(self, ticket_id: str, named_thread: str = "") -> VisibleMessages:
        """The messages of all the ticket's threads, for the ticket bundle, and whether nothing is
        missing. ``named_thread``: one more thread that a property of the ticket names."""
        threads, complete = await self._threads(ticket_id)
        ids = dict.fromkeys([*(str(t["id"]) for t in threads), named_thread])
        messages: list[dict[str, Any]] = []
        for thread_id in filter(None, ids):
            found, all_read = await self._visible_messages(thread_id, ticket_id)
            messages += found
            complete = complete and all_read
        one = complete and len(list(filter(None, ids))) == 1
        return VisibleMessages(
            [self.entry(m) for m in _ordered(messages)], complete, _recipients(messages, one)
        )

    async def _visible_messages(
        self, thread_id: str, ticket_id: str
    ) -> tuple[list[dict[str, Any]], bool]:
        """The messages of one thread, and whether all were read in full. Unlike the reads for a
        reply this one is tolerant: investigation and notes must work on every ticket."""
        path = f"{THREADS}/{quote(thread_id, safe='')}/messages"
        try:
            listed, complete = await self._pages(path)
        except NotFoundError:  # a deleted thread that the ticket still names
            listed, complete = [], False
        if not complete:
            log.warning(
                "hubspot thread is missing or longer than what was read ticket=%s", ticket_id
            )
        found = [await self._best(path, m) for m in listed if _is_shown(m)]
        messages = [message for message, _ in found]
        return messages, complete and all(in_full for _, in_full in found)

    async def _best(self, path: str, message: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """The full text if there is one, else what the list shows; and whether it is the full
        text. An error that a second try can solve is raised: the ticket is then read again."""
        try:
            return await self._full(path, message), True
        except (ReplyNotPossibleError, NotFoundError, AuthError, ValidationAdapterError) as exc:
            log.warning("hubspot message not read in full: %s", type(exc).__name__)
            return message, False

    def entry(self, message: Mapping[str, Any]) -> CanonicalTimelineEntry:
        """A message; a thread comment is visible to staff only, so it counts as a note."""
        entry = mapper.message_entry(message, self._adapter.bot_ref)
        if message.get("type") == "COMMENT":
            note = {"kind": "internal_note", "channel": "other", "is_agent_action": False}
            return entry.model_copy(update=note)
        return entry

    async def context(self, ticket_id: str, own_notes: Collection[str] = ()) -> ReplyContext:
        return await self._context(await self.conversation(ticket_id, own_notes))

    def _on_hold(self, properties: Mapping[str, Any]) -> bool:
        found = is_on_hold(self._settings, properties)
        if found is None:
            raise ReplyNotPossibleError("hold_property_unknown")
        return found

    async def _display(self, found: Conversation, portal: Portal) -> ReplyDisplay:
        """For the approver's screen only; never logged or stored."""
        actor_id = self._settings.sender_actor_id
        try:
            actor = await self._client.read("GET", f"{ACTORS}/{quote(actor_id, safe='')}") or {}
        except AdapterError:  # no reason to refuse: the id is shown in any case
            actor = {"name": "name not readable"}
        basis = self._basis(portal)
        kind = portal.account_type or "unknown"
        why = basis.text if basis else f"NOT a test portal, HubSpot account type {kind}"
        names = [str(actor.get(key) or "") for key in ("name", "email")]
        return ReplyDisplay(
            recipient=found.recipient.address,
            sender=" ".join([*filter(None, names), f"({actor_id})"]),
            system=f"HubSpot {self._adapter.settings.mode}, portal {portal.portal_id}, {why}",
            subject=found.email_subject,
        )

    async def _context(self, found: Conversation) -> ReplyContext:
        properties = found.ticket.get("properties") or {}
        scope = self._adapter.settings.acl_scope_property
        portal = await _portal(self._client)
        basis = self._basis(portal)
        channel: Literal["email", "chat"] = "email" if found.is_email else "chat"
        return ReplyContext(
            ticket_id=str(found.ticket["id"]),
            thread_ref=found.thread_id,
            channel=channel,
            recipient_ref=found.recipient.ref,
            version_token=mapper.version_of(found.ticket),
            context_token=found.token(portal),
            after_message_ref=str(found.newest["id"]),
            is_test_target=self._is_test_target(found.recipient, portal),
            test_target_basis=basis.label if basis else None,
            acl_scope=(properties.get(scope) or None) if scope else None,
            subject=str(properties.get("subject") or ""),
            entries=[_by_note_id(e) for e in mapper.without_unsure_copies(found.entries)],
            customer_fields=[
                (label, str(properties[name]))
                for name, label in self._adapter.settings.customer_fields.items()
                if properties.get(name)
            ],
            is_legal_or_billing_hold=self._on_hold(properties),
            connection=self._adapter.reply_connection(),
            requester_ref=next(iter(mapper.associated_ids(found.ticket, "contacts")), None),
            display=await self._display(found, portal),
        )

    # ------------------------------------------------------------------ test targets
    def _is_test_target(self, recipient: Recipient, portal: Portal) -> bool:
        """An allowlisted recipient in a test system; see ``Portal.test_basis``."""
        allowed = {r.lower() for r in self._settings.test_recipients}
        if recipient.address.lower() not in allowed:
            return False
        return self._basis(portal) is not None

    def _basis(self, portal: Portal) -> TestBasis | None:
        settings = self._adapter.settings
        if settings.mode == "emulator":
            return TestBasis("test_system:emulator", "test system")
        return portal.test_basis(settings.sandbox().portal_guard)

    async def _sending_client(self) -> HubSpotClient:
        """The client with the sending token; it must belong to the portal that was read."""
        client = self._sender()
        if client is not self._client and await _portal(client) != await _portal(self._client):
            raise ReplyNotPossibleError("different_portal")
        await client.ensure_writable()  # now, so that nothing stands between last look and POST
        return client

    # ------------------------------------------------------------------ send and find
    async def send(
        self, request: ReplyRequest, still_allowed: StillAllowed | None = None
    ) -> ReplyRef:
        settings = self._settings
        with before_the_write():
            existing = await self.find(request.lookup())
            if existing is not None:
                return existing.model_copy(update={"already_existed": True})
            client = await self._sending_client()
            found = await self.conversation(request.ticket_id, request.own_notes)
            now = await self._context(found)
            await self._require_version(request, now.version_token)
            _compare(request, now, self._test_only(request))
            await client.book_write()  # a wait for HubSpot's limit comes before the last look
            await self._last_look(request, found)
        if _now() >= request.not_after:  # this process may have been suspended meanwhile
            raise ReplyNotPossibleError("approval_expired")
        if still_allowed is not None:
            still_allowed()
        created = await client.write_booked(  # exactly one POST, never retried
            "POST",
            f"{THREADS}/{quote(found.thread_id, safe='')}/messages",
            json=_payload(found, request.text, settings),
            correlation_id=request.correlation_id,
        )
        return await self._confirmed(request, str((created or {}).get("id") or ""))

    def _test_only(self, request: ReplyRequest) -> bool:
        """Live replies reach test targets only, whatever the core's settings say (ADR-013)."""
        return request.test_only or self._adapter.settings.mode == "live"

    async def _require_version(self, request: ReplyRequest, actual: str) -> None:
        expected = request.expected_version
        if not await is_same_version(self._adapter, request.ticket_id, expected, actual):
            raise StaleContextError(expected, actual)

    async def _last_look(self, request: ReplyRequest, found: Conversation) -> None:
        actual = await self._adapter.get_ticket_version(request.ticket_id)
        await self._require_version(request, actual)
        # The very last request before the POST: a message does not always move the version.
        if await self._message_ids(found.thread_id) != {m["id"] for m in found.messages}:
            raise StaleContextError(request.expected_version, actual)

    async def _confirmed(self, request: ReplyRequest, message_id: str) -> ReplyRef:
        """Read the message back; after the POST every error means "outcome unknown"."""
        try:
            messages = await self.messages(request.thread_ref)
        except AdapterError as exc:
            raise SilentWriteFailureError(
                f"reply sent but not confirmed: {type(exc).__name__}"
            ) from exc
        stored = next((m for m in messages if m["id"] == message_id), None)
        if stored is None:
            raise SilentWriteFailureError("reply acknowledged but not readable")
        log.info("hubspot reply stored ticket=%s", request.ticket_id)
        return _ref(stored, messages, request.lookup())

    async def find(self, lookup: ReplyLookup) -> ReplyRef | None:
        """Our sender's message with the same text, posted after the approved conversation."""
        sender = self._settings.sender_actor_id
        messages = await self.messages(lookup.thread_ref)
        for message in _after(messages, lookup.after_message_ref):
            if _sent_by(message, sender) and _same_text(message, lookup.match_hash):
                return _ref(message, messages, lookup)
        return None


def _after(messages: Sequence[Mapping[str, Any]], anchor_id: str) -> list[Mapping[str, Any]]:
    """Messages not older than the anchor (HubSpot times may be equal), without the anchor."""
    anchor = next((m for m in messages if m["id"] == anchor_id), None)
    if anchor is None:
        return []
    return [m for m in messages if _created(m) >= _created(anchor) and m is not anchor]


def _same_text(message: Mapping[str, Any], match_hash: str) -> bool:
    """In an e-mail HubSpot quotes the customer's message below ours (seen on the test portal,
    2026-12-24). Without the quote it is the same text; everything else counts as a change."""
    full = _lines(message.get("text"))
    if reply_match_hash(full) == match_hash:
        return True
    listed = _lines(message.get(_LISTED))
    if message.get("truncationStatus") != _WITHOUT_QUOTES or not full.startswith(listed):
        return False
    return reply_match_hash(listed) == match_hash and _is_quote(full[len(listed) :])


def _lines(text: object) -> str:
    return str(text or "").replace("\r\n", "\n")


def _is_quote(text: str) -> bool:
    """One paragraph that ends with a colon ("On ... wrote:"), then only quoted lines."""
    head, mark, quoted = text.strip().partition("\n>")
    one_paragraph = head.endswith(":") and "\n\n" not in head
    return bool(mark) and one_paragraph and _all_quoted(quoted)


def _all_quoted(text: str) -> bool:
    return all(line.startswith(">") for line in text.splitlines()[1:] if line.strip())


def _next_page(data: Mapping[str, Any]) -> str | None:
    return ((data.get("paging") or {}).get("next") or {}).get("after")


def _belongs(thread: Mapping[str, Any], ticket_id: str) -> bool:
    """HubSpot's filter, checked again: a thread that does not name this ticket is not used."""
    named = (thread.get("threadAssociations") or {}).get("associatedTicketId")
    return str(named) == ticket_id


def _ordered(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(messages, key=lambda m: (_created(m), str(m["id"])))


def _recipients(messages: Iterable[Mapping[str, Any]], is_one_thread: bool) -> int | None:
    """An answer in a chat, or to a web form, reaches the one person who wrote. An e-mail can have
    more readers than HubSpot names here (a copy, a forwarded address), so nobody can tell."""
    incoming = [m for m in messages if _is(m, "INCOMING")]
    channels = {str(m.get("channelId")) for m in incoming}
    if not is_one_thread or not incoming or channels - {CHANNEL_CHAT, CHANNEL_FORMS}:
        return None
    writers = {json.dumps(m.get("senders"), sort_keys=True) for m in incoming}
    return 1 if len(writers) == 1 and "null" not in writers else None


def _is_shown(message: Mapping[str, Any]) -> bool:
    """In the ticket bundle; comments are left out of it."""
    return not message.get("archived") and message.get("type", "MESSAGE") == "MESSAGE"


def _readable(message: dict[str, Any]) -> dict[str, Any]:
    if mapper.has_text(message.get("text")) or not _text(message):
        return message
    # Only formatted text, or nothing at all: the checks would see nothing.
    if message.get("richText") or not message.get("attachments"):
        raise ReplyNotPossibleError("message_not_readable")
    return {**message, "text": _ATTACHMENT_ONLY}


def _crossed(
    ours: Mapping[str, Any], messages: Sequence[Mapping[str, Any]], anchor_id: str
) -> bool:
    """Did somebody write after the approved conversation and before our message?"""
    between = [m for m in _after(messages, anchor_id) if _created(m) <= _created(ours)]
    return any(m.get("type") == "MESSAGE" and m["id"] != ours["id"] for m in between)


def _text(message: Mapping[str, Any]) -> bool:
    return message.get("type") in ("MESSAGE", "COMMENT")


def _sent_by(message: Mapping[str, Any], actor_id: str) -> bool:
    """An outgoing message (not a comment) of this actor."""
    actors = [s.get("actorId") for s in message.get("senders") or []]
    return _is(message, "OUTGOING") and actor_id in actors


def _now() -> datetime:
    return datetime.now(UTC)


async def _portal(client: HubSpotClient) -> Portal:
    portal = await Portal.of(client)
    if not portal.portal_id:
        raise ReplyNotPossibleError("portal_unknown")
    return portal


def _compare(request: ReplyRequest, now: ReplyContext, test_only: bool) -> None:
    if now.context_token != request.expected_context:
        raise StaleContextError(request.expected_version, now.version_token)
    if (now.thread_ref, now.recipient_ref) != (request.thread_ref, request.recipient_ref):
        raise ReplyNotPossibleError("recipient_changed")
    if test_only and not now.is_test_target:
        raise ReplyNotPossibleError("not_a_test_target")


def _payload(found: Conversation, text: str, settings: ReplySettings) -> dict[str, Any]:
    """Channel and account are copied from the customer's newest message, as HubSpot advises.
    The answer to a web form leaves through the configured e-mail account instead."""
    incoming = found.newest_incoming
    subject = found.email_subject
    channel, account = str(incoming["channelId"]), str(incoming.get("channelAccountId") or "")
    if found.is_form:
        channel, account = CHANNEL_EMAIL, str(settings.form_reply_account_id)
    return {
        "type": "MESSAGE",
        "text": text,
        "senderActorId": settings.sender_actor_id,
        "channelId": channel,
        "channelAccountId": account,
        "recipients": [found.recipient.payload(found.is_email)],
        "attachments": [],
        **({"subject": subject} if subject else {}),
    }


def _ref(
    message: Mapping[str, Any], messages: Sequence[Mapping[str, Any]], lookup: ReplyLookup
) -> ReplyRef:
    status = str((message.get("status") or {}).get("statusType") or "")
    return ReplyRef(
        message_ref=str(message["id"]),
        thread_ref=lookup.thread_ref,
        created_at=_created(message),
        delivery=_DELIVERY.get(status, "unknown"),
        crossed=_crossed(message, messages, lookup.after_message_ref),
        text_changed=not _same_text(message, lookup.match_hash),
    )
