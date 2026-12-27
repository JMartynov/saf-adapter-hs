"""HubSpot objects → canonical DTOs (T-05 FR-05-02). Pure functions, no I/O."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from saf_adapter_sdk import (
    CanonicalAttachmentMeta,
    CanonicalAuditEvent,
    CanonicalCustomerContext,
    CanonicalDirectory,
    CanonicalTicketBundle,
    CanonicalTimelineEntry,
    RelatedTicket,
    ValidationAdapterError,
)
from saf_adapter_sdk.models import MAX_RELATED
from saf_adapter_sdk.search import MAX_EXCERPT, TicketListItem

from .attachments import attachment_ids, message_file_ids
from .markup import message_text, note_html
from .markup import plain_text as plain_text

#: Ids that the framework gives to its writes: ``saf-…`` (runs, chat notes, ticket-sim), ``conf-…``
#: (conformance suite) and ``smoke-…`` (live smoke test). Other systems use ``[ref:…]`` as well.
CORRELATION_ID = re.compile(r"(?:saf|conf|smoke)-[A-Za-z0-9._:-]{1,122}")
ANCHOR_RE = re.compile(rf"\[ref:(?P<cid>{CORRELATION_ID.pattern})\]")
_LAST_ANCHOR = re.compile(ANCHOR_RE.pattern + r"\Z")
_ANCHOR_START = re.compile(r"\[(?=ref:)", re.IGNORECASE)
#: Longest ``hs_note_body`` that is sent, in characters of the escaped HTML. [proposed]: not
#: confirmed on a portal.
MAX_NOTE_BODY = 65_536
HISTORY_FIELDS = {
    "hs_pipeline_stage": "status_change",
    "hubspot_owner_id": "assignment_change",
    "hs_ticket_priority": "priority_change",
    "hs_pipeline": "group_transfer",
}
TICKET_PROPERTIES = (
    "subject",
    "content",
    "hs_pipeline",
    "hs_pipeline_stage",
    "hs_ticket_priority",
    "hubspot_owner_id",
    "hs_ticket_category",
    "createdate",
    "hs_lastmodifieddate",
)

#: HubSpot's own list of the tickets that were merged into this one: "12;34".
MERGED_IDS = "hs_merged_object_ids"

Kind = Literal["client", "staff", "internal_note"]


def parse_time(value: Any) -> datetime:
    """HubSpot sends ISO-8601 strings or epoch milliseconds."""
    if isinstance(value, int | float) or (isinstance(value, str) and value.isdigit()):
        return datetime.fromtimestamp(int(value) / 1000, tz=UTC)
    text = str(value).replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def format_time(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def correlation_of(body: str | None) -> str | None:
    """The id in the anchor at the very end of a note (only markup and spaces may follow). An
    anchor anywhere else is quoted text: a customer can write one."""
    match = _LAST_ANCHOR.search(plain_text(body or ""))
    return match.group("cid") if match else None


def note_marker(note: Mapping[str, Any], bot_actor_ref: str | None) -> str | None:
    """The id of a note that the agent wrote. A copy that belongs to another owner has none."""
    owner = str(_props(note).get("hubspot_owner_id") or "")
    if bot_actor_ref is not None and owner not in ("", bot_actor_ref):
        return None
    return correlation_of(_props(note).get("hs_note_body"))


def note_body(text: str, correlation_id: str) -> str:
    """``hs_note_body`` for a note text: anchors in the text are disarmed, the note's own anchor
    is the last thing in it, and the whole is escaped once."""
    return note_html(f"{_ANCHOR_START.sub('(', text)}\n\n[ref:{correlation_id}]")


def checked_note_body(text: str, correlation_id: str) -> str:
    """Refuses a note that is too long: a cut would take the anchor at its end away."""
    body = note_body(text, correlation_id)
    if len(body) > MAX_NOTE_BODY:
        raise ValidationAdapterError(
            f"note is too long: {len(body)} characters as HTML, at most {MAX_NOTE_BODY}"
        )
    return body


def _dedup_key(created: datetime, body: str) -> tuple[int, str]:
    normalized = plain_text(body).lower()
    return int(created.timestamp()), hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _props(obj: Mapping[str, Any]) -> Mapping[str, Any]:
    props = obj.get("properties")
    return props if isinstance(props, Mapping) else {}


def _ours(cid: str | None, owner: Any, bot_actor_ref: str | None) -> bool:
    """Echo suppression (TC-05-10): written by the bot owner, or anchored and not written by
    another owner. Inbound customer messages are never ours, whatever text they quote. Only notes
    carry an anchor: in an e-mail or a chat message it is a quote, so callers pass ``None``."""
    if bot_actor_ref is not None and owner is not None and str(owner) == bot_actor_ref:
        return True
    return cid is not None and (bot_actor_ref is None or owner is None)


_INVISIBLE = re.compile("[\u00ad\u034f\u200b-\u200f\u2060-\u2064\ufeff]")


def has_text(raw: object) -> bool:
    """A reader sees something: not only markup, spaces or invisible characters."""
    return bool(_INVISIBLE.sub("", message_text(str(raw or ""))).strip())


def has_content(activity: Mapping[str, Any]) -> bool:
    """An e-mail or a note has a text or a file. If not, HubSpot probably kept its text back, for
    example because the token has no permission for it."""
    props = _props(activity)
    texts = (props.get(n) for n in ("hs_email_text", "hs_email_html", "hs_note_body"))
    return any(map(has_text, texts)) or bool(attachment_ids(props))


def note_entry(note: Mapping[str, Any], bot_actor_ref: str | None) -> CanonicalTimelineEntry:
    props = _props(note)
    body = str(props.get("hs_note_body") or "")
    cid = note_marker(note, bot_actor_ref)
    owner = props.get("hubspot_owner_id")
    return CanonicalTimelineEntry(
        entry_id=f"note:{note['id']}",
        kind="internal_note",
        channel="api" if cid else "other",
        author_ref=str(owner) if owner else None,
        body=plain_text(body),
        created_at=parse_time(props.get("hs_timestamp") or note.get("createdAt")),
        is_agent_action=_ours(cid, owner, bot_actor_ref),
        correlation_id=cid,
        attachment_ids=attachment_ids(props),
    )


class UnsureEntry(CanonicalTimelineEntry):
    """An entry whose writer HubSpot does not name; it counts as the customer's."""


def _entry_type(known: bool) -> type[CanonicalTimelineEntry]:
    return CanonicalTimelineEntry if known else UnsureEntry


#: ``hs_email_direction`` of an e-mail that support wrote. HubSpot documents three values: ``EMAIL``
#: (sent from the CRM, or sent and logged with the BCC address), ``INCOMING_EMAIL`` (a reply to a
#: logged e-mail) and ``FORWARDED_EMAIL`` (forwarded to the CRM). The list says "include", so others
#: may exist.
OUTGOING_EMAIL = ("EMAIL",)


def email_entry(email: Mapping[str, Any], bot_actor_ref: str | None) -> CanonicalTimelineEntry:
    """Everything that is not known to be outgoing counts as the customer's (core issue #81): only
    then do all of the core's rules look for a refund or a deletion request in it. A false stop is
    possible; a missed request is worse."""
    props = _props(email)
    incoming = props.get("hs_email_direction") not in OUTGOING_EMAIL
    text = str(props.get("hs_email_text") or "")
    body = text if has_text(text) else str(props.get("hs_email_html") or "")
    owner = props.get("hubspot_owner_id")
    known = not incoming or props.get("hs_email_direction") == "INCOMING_EMAIL"
    return _entry_type(known)(
        entry_id=f"email:{email['id']}",
        kind="client" if incoming else "staff",
        channel="email",
        author_ref=None if incoming else (str(owner) if owner else None),
        body=message_text(body),
        created_at=parse_time(props.get("hs_timestamp") or email.get("createdAt")),
        is_agent_action=not incoming and _ours(None, owner, bot_actor_ref),
        attachment_ids=attachment_ids(props),
    )


Channel = Literal["email", "chat", "web", "other"]
#: HubSpot's own channels. Its messages name only this id (seen live on 2026-12-24).
_CHANNELS: dict[str, Channel] = {"1000": "chat", "1002": "email", "1003": "web"}
#: The older field that test data uses.
_ACCOUNT_TYPES: dict[str, Channel] = {"CHAT": "chat", "EMAIL": "email"}


def _channel(message: Mapping[str, Any]) -> Channel:
    kind = str(message.get("channelAccountType") or "").upper()
    known = _CHANNELS.get(str(message.get("channelId") or ""))
    return known or _ACCOUNT_TYPES.get(kind, "other")


#: HubSpot writes the fields of a web form above the message. Name and address belong to the
#: contact; they are not what the customer says. Every other field stays.
_FORM_HEAD = re.compile(
    r"\A(?:(?:First Name|Last Name|Email):[^\n]*\n){1,3}(?:Message:[ \t]*)?", re.IGNORECASE
)


def _said(message: Mapping[str, Any]) -> str:
    text = str(message.get("text") or "")
    return _FORM_HEAD.sub("", text) if _channel(message) == "web" else text


def message_entry(
    message: Mapping[str, Any], bot_actor_ref: str | None = None
) -> CanonicalTimelineEntry:
    """A Conversations inbox message (enabled with ``conversations_enabled``). As for e-mails, only
    a message known to be outgoing is from support."""
    direction = message.get("direction")
    incoming = direction != "OUTGOING"
    senders = message.get("senders") or [{}]
    sender = senders[0].get("actorId") if isinstance(senders[0], Mapping) else None
    return _entry_type(direction in ("INCOMING", "OUTGOING"))(
        entry_id=f"msg:{message['id']}",
        kind="client" if incoming else "staff",
        channel=_channel(message),
        author_ref=None,
        body=message_text(_said(message)),
        created_at=parse_time(message.get("createdAt")),
        is_agent_action=not incoming and _ours(None, sender, bot_actor_ref),
        attachment_ids=message_file_ids(message),
        message_ref=str(message["id"]),  # as in ReplyRef; ignored before adapter API 2.2
    )


def content_entry(ticket: Mapping[str, Any]) -> CanonicalTimelineEntry | None:
    """The ticket's ``content`` (description) as the first customer message.

    Tickets created from a form, the API or by staff carry the customer's text only there; without
    this entry the agent would see the subject alone. ``None`` when the property is empty.
    """
    props = _props(ticket)
    body = message_text(str(props.get("content") or ""))
    if not body:
        return None
    return CanonicalTimelineEntry(
        entry_id=f"ticket:{ticket['id']}",
        kind="client",
        channel="other",
        body=body,
        created_at=parse_time(props.get("createdate") or ticket.get("createdAt")),
    )


def with_content(
    entries: Sequence[CanonicalTimelineEntry], content: CanonicalTimelineEntry | None
) -> list[CanonicalTimelineEntry]:
    """Put the ticket content first, unless the earliest customer message already carries it
    (an e-mail-created ticket copies its first e-mail into ``content``, with or without the
    quote and signature).

    The description is the opening message, so it is dated no later than any other entry: a
    portal may report ``createdate`` after older, imported or back-dated messages.
    """
    ordered = sorted(entries, key=lambda e: (e.created_at, e.entry_id))
    if content is None or _already_there(ordered, content):
        return ordered
    if ordered and ordered[0].created_at < content.created_at:
        content = content.model_copy(update={"created_at": ordered[0].created_at})
    return [content, *ordered]


def _already_there(
    entries: Sequence[CanonicalTimelineEntry], content: CanonicalTimelineEntry
) -> bool:
    same = _comparable(content.body)
    clients = [_comparable(e.body) for e in entries if e.kind == "client"]
    if same in clients:
        return True
    first = clients[0] if clients else ""
    # Only when the description is inside the first message (that message adds a quote or a
    # signature). A longer description carries more detail and is kept.
    return len(same) >= _MIN_OVERLAP and same in first


_MIN_OVERLAP = 20  # shorter texts ("thanks", "hi") are too common to prove a duplicate


def _comparable(body: str) -> str:
    return plain_text(body).lower()


def without_unsure_copies(
    entries: Iterable[CanonicalTimelineEntry],
) -> list[CanonicalTimelineEntry]:
    """Leaves out an entry with an unknown writer if the same message (same second and text) is
    there as one that support wrote: our own mail must not look like a new customer message. Its
    attachments go to the entry that stays. An entry known to be the customer's is never left out.
    """
    listed = list(entries)
    staff = {_dedup_key(e.created_at, e.body) for e in listed if e.kind == "staff"}
    files: dict[tuple[int, str], list[str]] = {}
    kept: list[CanonicalTimelineEntry] = []
    for entry in listed:
        key = _dedup_key(entry.created_at, entry.body)
        if isinstance(entry, UnsureEntry) and key in staff:
            files.setdefault(key, []).extend(entry.attachment_ids)
        else:
            kept.append(entry)
    return [_with_files(e, files) if e.kind == "staff" else e for e in kept]


def _with_files(
    entry: CanonicalTimelineEntry, files: Mapping[tuple[int, str], list[str]]
) -> CanonicalTimelineEntry:
    more = files.get(_dedup_key(entry.created_at, entry.body), [])
    ids = list(dict.fromkeys([*entry.attachment_ids, *more]))
    return entry.model_copy(update={"attachment_ids": ids})


def _reference(entry: CanonicalTimelineEntry) -> str | None:
    """``None`` also with a core before adapter API 2.2, which does not know the field."""
    return getattr(entry, "message_ref", None)


def _with_references(
    merged: Iterable[CanonicalTimelineEntry], copies: Iterable[CanonicalTimelineEntry]
) -> list[CanonicalTimelineEntry]:
    """Two different messages in one entry have no reference: the core must not take a colleague's
    message for our own reply (core issue #86)."""
    found: dict[tuple[int, str], set[str]] = {}
    for copy in copies:
        ref = _reference(copy)
        if ref is not None and copy.kind != "internal_note":
            found.setdefault(_dedup_key(copy.created_at, copy.body), set()).add(ref)

    def fixed(entry: CanonicalTimelineEntry) -> CanonicalTimelineEntry:
        refs = found.get(_dedup_key(entry.created_at, entry.body), set())
        ref = next(iter(refs)) if len(refs) == 1 else None
        if entry.kind == "internal_note" or ref == _reference(entry):
            return entry
        return entry.model_copy(update={"message_ref": ref})

    return [fixed(e) for e in merged]


def merge_timeline(entries: Iterable[CanonicalTimelineEntry]) -> list[CanonicalTimelineEntry]:
    """Chronological list; one entry per real message (EC-05-06).

    Duplicates are recognised by entry id and by (second, normalised-body hash); the first
    stream (Emails before Conversations) wins, unless only the other one names its writer.
    The entry that stays keeps the reference and the files, also if only the other copy had them.
    """
    listed = list(entries)
    seen_ids: set[str] = set()
    seen_keys: set[tuple[int, str]] = set()
    merged: list[CanonicalTimelineEntry] = []
    for entry in without_unsure_copies(listed):
        key = _dedup_key(entry.created_at, entry.body)
        if entry.entry_id in seen_ids or (entry.kind != "internal_note" and key in seen_keys):
            continue
        seen_ids.add(entry.entry_id)
        if entry.kind != "internal_note":
            seen_keys.add(key)
        merged.append(entry)
    merged = _with_own_files(_with_references(merged, listed), listed)
    return sorted(merged, key=lambda e: (e.created_at, e.entry_id))


def _with_own_files(
    merged: Iterable[CanonicalTimelineEntry], listed: Iterable[CanonicalTimelineEntry]
) -> list[CanonicalTimelineEntry]:
    """The files of both copies. HubSpot could give a file another id in each copy: lists without
    a common id are taken as the same files, and the entry keeps its own."""
    copies = [e for e in listed if e.kind != "internal_note" and e.attachment_ids]

    def with_all(entry: CanonicalTimelineEntry) -> CanonicalTimelineEntry:
        key, own = _dedup_key(entry.created_at, entry.body), set(entry.attachment_ids)
        same = [c for c in copies if _dedup_key(c.created_at, c.body) == key]
        more = [i for c in same if not own or own & set(c.attachment_ids) for i in c.attachment_ids]
        return _with_files(entry, {key: more})

    return [e if e.kind == "internal_note" else with_all(e) for e in merged]


def _first_id(ticket: Mapping[str, Any], kind: str) -> str | None:
    assoc = ticket.get("associations") or {}
    results = (assoc.get(kind) or {}).get("results") or []
    return str(results[0]["id"]) if results else None


def associated_ids(obj: Mapping[str, Any], kind: str) -> list[str]:
    assoc = obj.get("associations") or {}
    return [str(r["id"]) for r in (assoc.get(kind) or {}).get("results") or []]


def has_more_associated(obj: Mapping[str, Any], kind: str) -> bool:
    """The object names only the first page of its associations."""
    listed = (obj.get("associations") or {}).get(kind) or {}
    return bool((listed.get("paging") or {}).get("next"))


def _optional(props: Mapping[str, Any], key: str | None) -> str | None:
    """A property as text; ``None`` for no key, a missing property or an empty value."""
    value = props.get(key) if key else None
    return str(value) if value else None


def merged_tickets(props: Mapping[str, Any]) -> tuple[list[RelatedTicket], int]:
    ids = re.findall(r"\d+", str(props.get(MERGED_IDS) or ""))
    found = [RelatedTicket(ticket_id=i, relation="merged_from") for i in dict.fromkeys(ids)]
    return found[:MAX_RELATED], len(found[MAX_RELATED:])


def ticket_bundle(
    ticket: Mapping[str, Any],
    entries: Sequence[CanonicalTimelineEntry],
    acl_scope_property: str | None = None,
    attachments: Sequence[CanonicalAttachmentMeta] = (),
    customer_fields: Mapping[str, str] | None = None,
) -> CanonicalTicketBundle:
    """``customer_fields``: property -> label (``HubSpotSettings.customer_fields``)."""
    props = _props(ticket)
    fields = {name: value for name in customer_fields or {} if (value := _optional(props, name))}
    modified = props.get("hs_lastmodifieddate") or ticket.get("updatedAt")
    merged, merged_omitted = merged_tickets(props)
    return CanonicalTicketBundle(
        ticket_id=str(ticket["id"]),
        number=str(ticket["id"]),
        subject=str(props.get("subject") or ""),
        status_ref=str(props.get("hs_pipeline_stage") or ""),
        priority_ref=_optional(props, "hs_ticket_priority"),
        group_ref=_optional(props, "hs_pipeline"),
        category_ref=_optional(props, "hs_ticket_category"),
        assigned_staff_ref=_optional(props, "hubspot_owner_id"),
        requester_ref=_first_id(ticket, "contacts"),
        organization_ref=_first_id(ticket, "companies"),
        acl_scope=_optional(props, acl_scope_property),
        created_at=parse_time(props.get("createdate") or ticket.get("createdAt")),
        updated_at=parse_time(modified),
        version_token=version_of(ticket),
        entries=list(entries),
        attachments=list(attachments),
        custom_fields=fields,
        customer_field_labels={
            n: label for n, label in (customer_fields or {}).items() if n in fields
        },
        related=merged,
        related_omitted=merged_omitted,
        # HubSpot leaves out a property that it does not have; an empty one is ``null``.
        is_merge_known=MERGED_IDS in props,
    )


def list_item(ticket: Mapping[str, Any], acl_scope_property: str | None) -> TicketListItem:
    """A search result, with the same values as the opened ticket (:func:`ticket_bundle`)."""
    content = content_entry(ticket)
    excerpt = content.body[:MAX_EXCERPT] if content else ""
    bundle = ticket_bundle(ticket, (), acl_scope_property)
    return TicketListItem.model_validate({**bundle.model_dump(), "excerpt": excerpt})


def version_of(ticket: Mapping[str, Any]) -> str:
    modified = _props(ticket).get("hs_lastmodifieddate") or ticket.get("updatedAt")
    return format_time(parse_time(modified))


def audit_events(ticket: Mapping[str, Any], bot_actor_ref: str | None) -> list[CanonicalAuditEvent]:
    """``propertiesWithHistory`` → one event per value change (FR-05-02, TC-05-10)."""
    history = ticket.get("propertiesWithHistory") or {}
    events: list[CanonicalAuditEvent] = []
    for field, event_type in HISTORY_FIELDS.items():
        values = sorted(history.get(field) or [], key=lambda h: parse_time(h["timestamp"]))
        previous: str | None = None
        for item in values:
            value = item.get("value") or None
            actor = item.get("updatedByUserId") or item.get("sourceId")
            cid = correlation_of(str(item.get("sourceLabel") or "")) or correlation_of(
                str(item.get("sourceId") or "")
            )
            is_bot = bool(cid) or (bot_actor_ref is not None and str(actor) == bot_actor_ref)
            events.append(
                CanonicalAuditEvent(
                    event_id=f"{ticket['id']}:{field}:{item['timestamp']}",
                    ticket_id=str(ticket["id"]),
                    event_type=event_type,  # type: ignore[arg-type]
                    field=field,
                    old_value=previous,
                    new_value=value,
                    actor_ref=str(actor) if actor else None,
                    occurred_at=parse_time(item["timestamp"]),
                    is_agent_action=is_bot,
                    correlation_id=cid,
                )
            )
            previous = value
    return sorted(events, key=lambda e: (e.occurred_at, e.event_id))


_FACT_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_FACT_VALUE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,39}$")


def _safe_facts(facts: Mapping[str, Any]) -> dict[str, Any]:
    """Provider output is untrusted, so only flag-like facts pass (ADR-002): booleans, numbers and
    single-token labels starting with a letter (``enterprise``, ``medium``). Free text, anything
    with spaces, ``@`` or a leading digit (names, emails, phone numbers) is dropped. A single-word
    label can still be a name: providers must only return flags and labels."""
    safe: dict[str, Any] = {}
    for key, value in facts.items():
        if not _FACT_KEY.fullmatch(str(key)):
            continue
        if isinstance(value, bool | int | float) or (
            isinstance(value, str) and _FACT_VALUE.fullmatch(value)
        ):
            safe[str(key)] = value
    return safe


def customer_context(
    contact: Mapping[str, Any] | None,
    company: Mapping[str, Any] | None,
    deals: Sequence[Mapping[str, Any]],
    facts: Mapping[str, Any] | None = None,
) -> CanonicalCustomerContext | None:
    """Base allowlist projection of Contact ↔ Company ↔ open Deals (no e-mail, no names)."""
    if contact is None:
        return None
    extra = _safe_facts(facts or {})
    open_deals = [
        str(d["id"]) for d in deals if str(_props(d).get("hs_is_closed", "false")).lower() != "true"
    ]
    risk = extra.pop("renewal_risk", None)
    return CanonicalCustomerContext(
        contact_ref=str(contact["id"]),
        organization_ref=str(company["id"]) if company else None,
        is_vip=bool(extra.pop("is_vip", False)),
        open_sales_refs=open_deals,
        renewal_risk=risk if risk in ("none", "low", "medium", "high") else None,
        facts={str(k): str(v).lower() if isinstance(v, bool) else str(v) for k, v in extra.items()},
    )


def directory(
    pipelines: Sequence[Mapping[str, Any]],
    owners: Sequence[Mapping[str, Any]],
    priorities: list[dict[str, str]],
    categories: list[dict[str, str]],
) -> CanonicalDirectory:
    return CanonicalDirectory.model_validate(
        {
            "groups": [{"ref": str(p["id"]), "name": p.get("label", "")} for p in pipelines],
            "statuses": [
                {"ref": str(s["id"]), "name": s.get("label", ""), "parent_ref": str(p["id"])}
                for p in pipelines
                for s in p.get("stages", [])
            ],
            "priorities": priorities,
            "categories": categories,
            "staff_access": {
                str(o["id"]): [str(t["id"]) for t in o.get("teams", [])] for o in owners
            },
        }
    )
