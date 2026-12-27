"""``TicketSystemAdapter`` for HubSpot CRM v3 (T-05, ADR-012 entry point ``hubspot``)."""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator, Callable, Collection, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
from saf_adapter_sdk import (
    AdapterCapabilities,
    AdapterError,
    AuthError,
    CanonicalAttachmentMeta,
    CanonicalAuditEvent,
    CanonicalCustomerContext,
    CanonicalDirectory,
    CanonicalKnowledgeItem,
    CanonicalTemplate,
    CanonicalTicketBundle,
    CanonicalTimelineEntry,
    CapabilityNotSupportedError,
    ChangeBatch,
    ChangeDisplay,
    ChangedTicket,
    ConnectionFacts,
    FieldChange,
    MetadataChangeRequest,
    MetadataPatch,
    MetadataPlan,
    NoteRef,
    NotFoundError,
    RateLimitProfile,
    ReplyContext,
    ReplyLookup,
    ReplyNotPossibleError,
    ReplyRef,
    ReplyRequest,
    SilentWriteFailureError,
    StaleContextError,
    StillAllowed,
    TicketSummary,
    ValidationAdapterError,
    WriteResult,
    is_same_version,
    trim_bundle,
)
from saf_adapter_sdk.models import TicketState
from saf_adapter_sdk.search import StatusCount, TicketPage, TicketQuery

from . import SAF_SDK_API_MAJOR, mapper, recalculated, settle
from .attachments import ATTACHMENT_IDS, attachment_meta, is_file_id, with_short_names
from .client import HubSpotClient
from .config import (
    CHANGE_TOKEN_ENV,
    REPLY_TOKEN_ENV,
    FieldChangeSettings,
    HubSpotSettings,
    ReplySettings,
    is_placeholder,
    parse_settings,
)
from .cursor import decode_cursor, encode_cursor
from .customer_tickets import CustomerTickets
from .exports import knowledge_items, load_provider, templates
from .field_changes import FieldChanges
from .hold import counts_as_held
from .portal import WriteGuard
from .replies import ConversationReplies, VisibleMessages
from .search import SearchOnHubSpot
from .unread import MORE_IS_MISSING, unread_conversation

__all__ = ["SAF_SDK_API_MAJOR", "HubSpotAdapter", "create_adapter"]

log = logging.getLogger(__name__)
TICKETS = "/crm/v3/objects/tickets"
FILES = "/files/v3/files"
PAGE_LIMIT = 100
MAX_TIMELINE_OBJECTS = 200  # bundle window only; note lookups read every association
ASSOCIATION_PAGE = 500
MAX_ATTACHMENTS = 10  # the newest; each needs a request and room in the capped bundle
_PATCH_FIELDS = {
    "status_ref": "hs_pipeline_stage",
    "priority_ref": "hs_ticket_priority",
    "group_ref": "hs_pipeline",
    "assigned_staff_ref": "hubspot_owner_id",
}


def _numeric(value: str) -> int:
    return int(value) if value.isdigit() else 0


class HubSpotAdapter:
    """Reads tickets and writes internal notes through :class:`HubSpotClient`; customer replies
    (H-07) are in :class:`ConversationReplies`."""

    def __init__(
        self,
        settings: HubSpotSettings,
        client: HubSpotClient,
        reply_client: Callable[[], HubSpotClient] | None = None,
        change_client: Callable[[], HubSpotClient] | None = None,
    ) -> None:
        """``reply_client`` builds the client with the sending token, only when a reply is sent;
        ``change_client`` the one with the token for approved ticket changes."""
        self.settings = settings
        self.client = client
        sandbox = settings.sandbox()
        self.write_guard = WriteGuard(sandbox.portal_guard)
        self._guard_live(client)
        self._assoc = sandbox.pipeline_mapping.association_type_ids
        self._pipelines = sandbox.pipeline_mapping
        self._rate = settings.rate_limit or sandbox.rate_limit
        bot = settings.bot_actor_ref or sandbox.bot_actor_ref
        self._bot = None if is_placeholder(bot) else bot
        self._provider = load_provider(settings.context_provider)
        self._build_reply_client = reply_client
        self._reply_client: HubSpotClient | None = None
        self._replies = ConversationReplies(self, settings.customer_replies, self._sending_client)
        self._build_change_client = change_client
        self._change_client: HubSpotClient | None = None
        self._changes = FieldChanges(self, settings.field_changes, self._changing_client)
        self._search = SearchOnHubSpot(self)
        self._customer_tickets = CustomerTickets(self)

    def sending_key_variables(self) -> tuple[str, ...]:
        """The core's MCP server does not start where one of these is set (core #112). The default
        names always count: a token there can act, also without the section or after renaming. The
        settings refuse them for the normal token."""
        names = {REPLY_TOKEN_ENV, CHANGE_TOKEN_ENV}
        if changes := self.settings.field_changes:
            names.add(changes.token_env)
        if replies := self.settings.customer_replies:
            names.add(replies.token_env)
        return tuple(sorted(names))

    @property
    def acl_property(self) -> str | None:
        return self.settings.acl_scope_property

    @property
    def bot_ref(self) -> str | None:
        return self._bot

    def _guard_live(self, client: HubSpotClient) -> HubSpotClient:
        """No live write of any kind (note, metadata, reply) outside the listed portals."""
        if self.settings.mode == "live":
            client.guard_writes(self.write_guard)
        return client

    def _sending_client(self) -> HubSpotClient:
        if self._build_reply_client is None:
            if self.settings.mode == "live":
                raise AuthError("no sending credential is configured")
            return self.client
        if self._reply_client is None:
            self._reply_client = self._guard_live(self._build_reply_client())
        return self._reply_client

    def _changing_client(self) -> HubSpotClient:
        if self._build_change_client is None:
            if self.settings.mode == "live":
                raise AuthError("no credential for ticket changes is configured")
            return self.client
        if self._change_client is None:
            self._change_client = self._guard_live(self._build_change_client())
        return self._change_client

    # ------------------------------------------------------------------ capabilities
    async def get_capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            supports_webhooks="full",
            supports_incremental_cursor=True,
            supports_internal_notes=True,
            supports_structured_timeline=True,
            supports_customer_context=True,
            supports_knowledge_write=False,
            supports_correlation_anchor=True,
            supports_optimistic_concurrency=True,
            supports_hard_abort_timeout=False,
            reconcile_window_sec=self.settings.reconcile_window_sec,
            bot_actor_ref=self._bot,
            rate_limit_profile=RateLimitProfile.model_validate(self._rate.model_dump()),
            supports_customer_replies=self._replies.enabled,
            supports_ticket_search=True,
            supports_ticket_finder=True,
            metadata_apply_fields=self._changes.fields,
        )

    # ------------------------------------------------------------------ reads
    async def pull_changes(self, cursor: str | None) -> ChangeBatch:
        state = decode_cursor(cursor)
        body: dict[str, Any] = {
            "filterGroups": [
                {
                    "filters": [
                        {
                            "propertyName": "hs_lastmodifieddate",
                            "operator": "GTE",
                            "value": str(int(state.get("since") or 0)),
                        }
                    ]
                }
            ],
            "sorts": [{"propertyName": "hs_lastmodifieddate", "direction": "ASCENDING"}],
            "properties": ["hs_lastmodifieddate"],
            "limit": PAGE_LIMIT,
        }
        if state.get("after"):
            body["after"] = state["after"]
        data = await self.client.read("POST", f"{TICKETS}/search", json=body)
        results = data.get("results") or []
        items = [
            ChangedTicket(
                ticket_id=str(r["id"]),
                updated_at=mapper.parse_time(r["properties"]["hs_lastmodifieddate"]),
                version_token=mapper.version_of(r),
            )
            for r in results
        ]
        after = ((data.get("paging") or {}).get("next") or {}).get("after")
        if after:
            return ChangeBatch(
                items=items,
                has_more=True,
                next_cursor=encode_cursor({"since": state.get("since"), "after": after}),
            )
        newest = max((i.updated_at for i in items), default=None)
        since = int(newest.timestamp() * 1000) if newest else state.get("since") or 0
        return ChangeBatch(
            items=items, has_more=False, next_cursor=encode_cursor({"since": since, "after": None})
        )

    async def read_ticket(self, ticket_id: str) -> dict[str, Any]:
        return await self._ticket(ticket_id)

    async def _ticket(self, ticket_id: str, *, history: bool = False) -> dict[str, Any]:
        properties = [
            *mapper.TICKET_PROPERTIES,
            mapper.MERGED_IDS,
            *self.settings.extra_ticket_properties(),
        ]
        params: dict[str, Any] = {
            "properties": ",".join(dict.fromkeys(properties)),
            "associations": "notes,emails,contacts,companies,deals",
        }
        if history:
            params["propertiesWithHistory"] = ",".join(mapper.HISTORY_FIELDS)
        data = await self.client.read("GET", f"{TICKETS}/{ticket_id}", params=params)
        return dict(data)

    async def _batch_read(self, kind: str, ids: list[str], properties: list[str]) -> list[Any]:
        """In the order of ``ids``. HubSpot answers in an order of its own, which can be another one
        some seconds later although nothing changed (seen on the test portal, 2026-12-27)."""
        if not ids:
            return []
        objects: list[Any] = []
        for start in range(0, min(len(ids), MAX_TIMELINE_OBJECTS), PAGE_LIMIT):
            chunk = ids[start : start + PAGE_LIMIT]
            data = await self.client.read(
                "POST",
                f"/crm/v3/objects/{kind}/batch/read",
                json={"inputs": [{"id": i} for i in chunk], "properties": properties},
            )
            objects.extend(data.get("results") or [])
        place = {object_id: number for number, object_id in enumerate(ids)}
        return sorted(objects, key=lambda o: place.get(str(o["id"]), len(ids)))

    async def _timeline(self, ticket: Mapping[str, Any]) -> VisibleMessages:
        """The entries, and whether that is everything (else a person decides, issue #48)."""
        emails, notes = [await self._ids(ticket, kind) for kind in ("emails", "notes")]
        crm, complete = await self._crm_entries(
            emails[-MAX_TIMELINE_OBJECTS:], notes[-MAX_TIMELINE_OBJECTS:]
        )
        found = await self._thread_entries(ticket)
        complete = (
            complete and found.complete and max(len(emails), len(notes)) <= MAX_TIMELINE_OBJECTS
        )
        entries = mapper.merge_timeline([*crm, *found.entries])
        entries = mapper.with_content(entries, mapper.content_entry(ticket))
        return VisibleMessages(entries, complete, found.reply_recipients)

    async def _ids(self, ticket: Mapping[str, Any], kind: str) -> list[str]:
        """Each associated object once, the newest last."""
        ids = mapper.associated_ids(ticket, kind)
        if mapper.has_more_associated(ticket, kind):
            ids = await self.associated_ids(str(ticket["id"]), kind)
        return sorted(dict.fromkeys(ids), key=_numeric)

    async def crm_entries(self, ticket_id: str) -> list[CanonicalTimelineEntry]:
        """Every note and logged e-mail; refused instead of cut (H-07: checks need them all).
        Always in the same order: the reply checks compare the whole list."""
        emails = sorted(await self.associated_ids(ticket_id, "emails"), key=_numeric)
        notes = sorted(await self.associated_ids(ticket_id, "notes"), key=_numeric)
        if max(len(emails), len(notes)) > MAX_TIMELINE_OBJECTS:
            raise ReplyNotPossibleError("conversation_too_long")
        entries, complete = await self._crm_entries(emails, notes)
        if not complete:
            raise ReplyNotPossibleError("message_not_readable")
        return entries

    async def _crm_entries(
        self, email_ids: list[str], note_ids: list[str]
    ) -> tuple[list[CanonicalTimelineEntry], bool]:
        """The entries, and whether HubSpot returned each of them with its text."""
        emails = await self._batch_read(
            "emails",
            email_ids,
            [
                "hs_email_text",
                "hs_email_html",
                "hs_email_direction",
                "hs_timestamp",
                "hubspot_owner_id",
                ATTACHMENT_IDS,
            ],
        )
        notes = await self._batch_read(
            "notes",
            note_ids,
            ["hs_note_body", "hs_timestamp", "hubspot_owner_id", ATTACHMENT_IDS],
        )
        entries = [
            *(mapper.email_entry(e, self._bot) for e in emails),
            *(mapper.note_entry(n, self._bot) for n in notes),
        ]
        named = {*(f"email:{i}" for i in email_ids), *(f"note:{i}" for i in note_ids)}
        complete = named <= {e.entry_id for e in entries}
        return entries, complete and all(mapper.has_content(o) for o in [*emails, *notes])

    async def _thread_entries(self, ticket: Mapping[str, Any]) -> VisibleMessages:
        """Conversation messages of all the ticket's threads, and whether those are all."""
        if not self._reads_conversations:
            return VisibleMessages([], True)
        named = (ticket.get("properties") or {}).get(self.settings.conversation_thread_property)
        return await self._replies.visible_entries(str(ticket["id"]), str(named or ""))

    @property
    def _reads_conversations(self) -> bool:
        return self._replies.enabled or self.settings.conversations_enabled

    async def _unread_conversation(self, ticket: Mapping[str, Any]) -> str | None:
        if self._reads_conversations:
            return None
        thread = self.settings.conversation_thread_property
        return await unread_conversation(ticket, thread, self.associated_ids)

    async def get_ticket_bundle(self, ticket_id: str) -> CanonicalTicketBundle:
        ticket = await self._ticket(ticket_id)
        acl = self.settings.acl_scope_property
        talk = await self._timeline(ticket)
        unread = await self._unread_conversation(ticket)
        if unread and not talk.complete:
            unread += MORE_IS_MISSING
        files = await self._attachments(talk.entries)
        bundle = mapper.ticket_bundle(
            ticket, talk.entries, acl, files, self.settings.customer_fields
        )
        # Before the cut, so that the whole copy in ``untrimmed`` says it too.
        bundle = bundle.model_copy(
            update={
                "is_source_incomplete": not talk.complete or unread is not None,
                "unread_note": unread,
                "reply_recipients": talk.reply_recipients,
                "is_legal_or_billing_hold": counts_as_held(self.settings.customer_replies, ticket),
            }
        )
        return trim_bundle(with_short_names(bundle))

    async def _attachments(
        self, entries: Iterable[CanonicalTimelineEntry]
    ) -> list[CanonicalAttachmentMeta]:
        """Name, type and size of the newest attachments; nothing is downloaded here."""
        ids = list(dict.fromkeys(i for e in entries for i in e.attachment_ids))[-MAX_ATTACHMENTS:]
        details = await self._file_details(ids) if self.settings.attachment_names_enabled else {}
        return [attachment_meta(i, details.get(i)) for i in ids]

    async def _file_details(self, ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        """Best effort: attachment names must never stop a ticket from opening. A deleted file is
        skipped; after any other error (missing scope, rate limit, no JSON object) no further file
        is asked for. Each file is asked for once, without a retry."""
        details: dict[str, dict[str, Any]] = {}
        for file_id in ids:
            try:
                details[file_id] = await self.client.read_once(f"{FILES}/{file_id}")
            except NotFoundError:
                continue
            except AdapterError as exc:
                log.warning("attachment names not read: %s", type(exc).__name__)
                break
        return details

    async def get_ticket_version(self, ticket_id: str) -> str:
        data = await self.client.read(
            "GET", f"{TICKETS}/{ticket_id}", params={"properties": "hs_lastmodifieddate"}
        )
        return mapper.version_of(data)

    async def only_recalculated(self, ticket_id: str, since: str, until: str) -> bool:
        """Optional read of the adapter interface (``RecalculationSource``, issue #61)."""
        return await recalculated.only_topics(self.client, ticket_id, since, until)

    async def list_audit_events(
        self, ticket_id: str, since: datetime | str | None = None
    ) -> list[CanonicalAuditEvent]:
        events = mapper.audit_events(await self._ticket(ticket_id, history=True), self._bot)
        if since is not None:
            cutoff = mapper.parse_time(since) if isinstance(since, str) else since
            events = [e for e in events if e.occurred_at > cutoff]
        return events

    async def associated_ids(self, ticket_id: str, kind: str) -> list[str]:
        """All ``kind`` objects associated with the ticket, following paging (CRM v4)."""
        ids: list[str] = []
        after: str | None = None
        while True:
            params: dict[str, Any] = {"limit": ASSOCIATION_PAGE}
            if after:
                params["after"] = after
            data = await self.client.read(
                "GET", f"/crm/v4/objects/tickets/{ticket_id}/associations/{kind}", params=params
            )
            ids += [str(r["toObjectId"]) for r in (data or {}).get("results") or []]
            after = (((data or {}).get("paging") or {}).get("next") or {}).get("after")
            if not after:
                return ids

    async def _notes_newest_first(self, ticket_id: str) -> AsyncIterator[dict[str, Any]]:
        # Associations, not the Search API: search lags 10-30 s behind writes (EC-05-02).
        # Every note is checked (newest first), not only the capped timeline window.
        ids = sorted(await self.associated_ids(ticket_id, "notes"), key=_numeric, reverse=True)
        for start in range(0, len(ids), PAGE_LIMIT):
            data = await self.client.read(
                "POST",
                "/crm/v3/objects/notes/batch/read",
                json={
                    "inputs": [{"id": i} for i in ids[start : start + PAGE_LIMIT]],
                    "properties": ["hs_note_body", "hs_timestamp", "hubspot_owner_id"],
                },
            )
            for note in (data or {}).get("results") or []:
                yield note

    async def find_note_by_correlation_id(
        self, ticket_id: str, correlation_id: str
    ) -> NoteRef | None:
        async for note in self._notes_newest_first(ticket_id):
            if mapper.note_marker(note, self._bot) == correlation_id:
                created = note["properties"].get("hs_timestamp") or note.get("createdAt")
                return NoteRef(
                    note_id=str(note["id"]),
                    ticket_id=ticket_id,
                    correlation_id=correlation_id,
                    created_at=mapper.parse_time(created),
                )
        return None

    async def list_note_correlation_ids(self, ticket_id: str) -> list[str]:
        """Optional read of the adapter interface (``NoteMarkerSource``, H-10)."""
        notes = [n async for n in self._notes_newest_first(ticket_id)]
        found = (mapper.note_marker(n, self._bot) for n in notes)
        return [marker for marker in found if marker is not None]

    async def list_knowledge(self, since: datetime | None = None) -> list[CanonicalKnowledgeItem]:
        """Knowledge comes from an exported file (``knowledge_file``) in V1, not from HubSpot."""
        return knowledge_items(self.settings.knowledge_file, since)

    async def list_templates(self) -> list[CanonicalTemplate]:
        """Templates come from an exported file (``templates_file``) in V1."""
        return templates(self.settings.templates_file)

    async def choices(self, name: str) -> list[dict[str, str]]:
        """The options of a ticket property. Without the property, or without the right to read it,
        there are none: groups and statuses are useful without them."""
        try:
            found = await self.client.read("GET", f"/crm/v3/properties/tickets/{name}")
        except (AuthError, NotFoundError):
            return []
        options = [o for o in found.get("options") or [] if not o.get("hidden")]
        return [{"ref": str(o["value"]), "name": str(o.get("label") or "")} for o in options]

    async def list_directory_and_acl(self) -> CanonicalDirectory:
        pipelines = (await self.client.read("GET", "/crm/v3/pipelines/tickets")).get("results", [])
        owners = (await self.client.read("GET", "/crm/v3/owners")).get("results", [])
        priorities = await self.choices("hs_ticket_priority")
        categories = await self.choices("hs_ticket_category")
        return mapper.directory(pipelines, owners, priorities, categories)

    async def download_attachment_stream(self, attachment_id: str) -> AsyncIterator[bytes] | None:
        if not self.settings.attachment_downloads_enabled:
            return None
        if not is_file_id(attachment_id):
            raise NotFoundError("no such attachment")
        return self.client.download(f"{FILES}/{attachment_id}/download")

    async def get_customer_context(
        self, ticket: CanonicalTicketBundle
    ) -> CanonicalCustomerContext | None:
        raw = await self._ticket(ticket.ticket_id)
        contact_id = mapper.associated_ids(raw, "contacts")[:1]
        company_id = mapper.associated_ids(raw, "companies")[:1]
        deal_ids = mapper.associated_ids(raw, "deals")
        if not contact_id:
            return None
        contact = await self.client.read(
            "GET",
            f"/crm/v3/objects/contacts/{contact_id[0]}",
            params={"properties": "lifecyclestage"},
        )
        company = None
        if company_id:
            company = await self.client.read(
                "GET",
                f"/crm/v3/objects/companies/{company_id[0]}",
                params={"properties": "name,domain,description"},
            )
        deals = await self._batch_read(
            "deals",
            deal_ids,
            [
                "dealname",
                "dealstage",
                "dealtype",
                "closedate",
                "amount",
                "hs_is_closed",
                "description",
            ],
        )
        facts: Mapping[str, Any] = {}
        if self._provider is not None:
            facts = self._provider({"contact": contact, "company": company, "deals": deals})
        return mapper.customer_context(contact, company, deals, facts)

    # ------------------------------------------------------------------ search (H-17)
    async def search_tickets(self, query: TicketQuery) -> TicketPage:
        return await self._search.search(query)

    async def count_tickets_by_status(self, query: TicketQuery) -> list[StatusCount]:
        return await self._search.count(query)

    async def stage_states(self) -> Mapping[str, TicketState | None]:
        return await self._search.states()

    # ------------------------------------------------------------------ finder (core #103)
    async def find_ticket_id(self, number: str) -> str | None:
        return await self._customer_tickets.find_id(number)

    async def list_customer_tickets(
        self, ticket_id: str, limit: int = 10, *, acl_scopes: tuple[str, ...] | None = None
    ) -> list[TicketSummary]:
        return await self._customer_tickets.others(ticket_id, limit, acl_scopes)

    # ------------------------------------------------------------------ writes
    def _type_id(self, name: str) -> int:
        value = getattr(self._assoc, name)
        if value is None:
            if self.settings.mode == "live":
                raise ValidationAdapterError(f"association type id {name} is not set")
            return 0  # emulator only
        if is_placeholder(value) or not str(value).isdigit():
            raise ValidationAdapterError(f"association type id {name} is not set")
        return int(value)

    async def _check_version(self, ticket_id: str, expected_version: str | None) -> str:
        actual = await self.get_ticket_version(ticket_id)
        if expected_version is None:
            return actual
        if not await is_same_version(self, ticket_id, expected_version, actual):
            raise StaleContextError(expected_version, actual)
        return actual

    async def add_internal_note(
        self, ticket_id: str, body: str, correlation_id: str, expected_version: str | None = None
    ) -> WriteResult:
        if not mapper.CORRELATION_ID.fullmatch(correlation_id):  # it could not be found again
            raise ValidationAdapterError("correlation_id must be saf-…, conf-… or smoke-…")
        actual = await self._check_version(ticket_id, expected_version)  # 1. OCC first
        existing = await self.find_note_by_correlation_id(ticket_id, correlation_id)  # 2.
        if existing is not None:
            return WriteResult(
                ok=True,
                note_id=existing.note_id,
                ticket_id=ticket_id,
                correlation_id=correlation_id,
                already_existed=True,
                new_version=await self.get_ticket_version(ticket_id),
            )
        before = await self._before_note(ticket_id, actual)
        association: dict[str, Any] = {
            "to": {"id": ticket_id},
            "types": [
                {
                    "associationCategory": "HUBSPOT_DEFINED",
                    "associationTypeId": self._type_id("note_to_ticket"),
                }
            ],
        }
        payload = {
            "properties": {
                # 3. escaped, anchor last
                "hs_note_body": mapper.checked_note_body(body, correlation_id),
                "hs_timestamp": mapper.format_time(datetime.now(UTC)),
                # HubSpot owner ids are numeric; a symbolic bot ref is not sent as the owner.
                **({"hubspot_owner_id": self._bot} if self._bot and self._bot.isdigit() else {}),
            },
            "associations": [association],
        }
        created = await self.client.write(  # 4. exactly one POST, never retried
            "POST", "/crm/v3/objects/notes", json=payload, correlation_id=correlation_id
        )
        try:
            return await self._confirm_note(ticket_id, correlation_id, created, before)
        except SilentWriteFailureError:
            raise
        except AdapterError as exc:
            # ADR-005: the POST went out; any later error (read-back 429, auth, not found,
            # version read) leaves the outcome unknown, so the caller must reconcile.
            raise SilentWriteFailureError(
                f"note sent but not confirmed: {type(exc).__name__} "
                f"(correlation_id={correlation_id})"
            ) from exc

    async def _read_for_version(self, ticket_id: str) -> dict[str, Any]:
        params = {"properties": ",".join(settle.PROPERTIES)}
        data = await self.client.read("GET", f"{TICKETS}/{ticket_id}", params=params)
        return dict(data or {})

    async def _before_note(self, ticket_id: str, checked: str) -> dict[str, Any] | None:
        """The ticket right before our note (live only: the emulator recalculates nothing)."""
        if self.settings.mode != "live":
            return None
        before = await self._read_for_version(ticket_id)
        if mapper.version_of(before) != checked:
            raise StaleContextError(checked, mapper.version_of(before))
        return before

    async def _version_after_note(
        self, ticket_id: str, note_id: str, before: dict[str, Any] | None
    ) -> str:
        if before is None:
            return await self.get_ticket_version(ticket_id)
        portal = settle.Portal(lambda: self._read_for_version(ticket_id), self.client.pause)
        return await settle.settled_version(portal, before, note_id)

    async def _confirm_note(
        self, ticket_id: str, correlation_id: str, created: Any, before: dict[str, Any] | None
    ) -> WriteResult:
        """Read the note back after the POST (step 5) and return the confirmed result."""
        note_id = str((created or {}).get("id", ""))
        found = await self.find_note_by_correlation_id(ticket_id, correlation_id)  # 5. verify
        if found is None:
            raise SilentWriteFailureError(
                f"note acknowledged but not readable (correlation_id={correlation_id})"
            )
        log.info("hubspot note written ticket=%s note=%s", ticket_id, found.note_id)
        return WriteResult(
            ok=True,
            note_id=found.note_id or note_id,
            ticket_id=ticket_id,
            correlation_id=correlation_id,
            new_version=await self._version_after_note(ticket_id, found.note_id or note_id, before),
        )

    async def update_metadata(
        self,
        ticket_id: str,
        patch: MetadataPatch,
        correlation_id: str,
        expected_version: str | None = None,
        mode: Literal["dry_run", "apply"] = "dry_run",
    ) -> WriteResult:
        unknown = sorted(patch.model_dump(exclude_none=True).keys() - _PATCH_FIELDS.keys())
        if mode == "apply" and unknown:  # success would say that they were changed
            raise CapabilityNotSupportedError(f"hubspot cannot change: {', '.join(unknown)}")
        version = await self._check_version(ticket_id, expected_version)
        properties = {
            hs: value
            for field, hs in _PATCH_FIELDS.items()
            if (value := getattr(patch, field)) is not None
        }
        if mode == "dry_run" or not properties:
            return WriteResult(
                ok=True,
                ticket_id=ticket_id,
                correlation_id=correlation_id,
                new_version=version,
                dry_run=mode == "dry_run",
            )
        await self.client.write(
            "PATCH",
            f"{TICKETS}/{ticket_id}",
            json={"properties": properties},
            correlation_id=correlation_id,
        )
        return WriteResult(
            ok=True,
            ticket_id=ticket_id,
            correlation_id=correlation_id,
            new_version=await self.get_ticket_version(ticket_id),
        )

    # ------------------------------------------------------------------ approved ticket changes
    async def plan_metadata_change(self, ticket_id: str, patch: MetadataPatch) -> MetadataPlan:
        return await self._changes.plan(ticket_id, patch)

    async def describe_metadata_change(
        self, ticket_id: str, changes: tuple[FieldChange, ...]
    ) -> ChangeDisplay:
        return await self._changes.describe(changes)

    async def apply_metadata_change(
        self, request: MetadataChangeRequest, still_allowed: StillAllowed | None = None
    ) -> WriteResult:
        return await self._changes.apply(request, still_allowed)

    # ------------------------------------------------------------------ customer replies (H-07)
    async def get_reply_context(
        self, ticket_id: str, own_notes: Collection[str] = ()
    ) -> ReplyContext:
        return await self._replies.context(ticket_id, own_notes)

    def reply_connection(self) -> ConnectionFacts:
        """What replies are read from and sent to; the emulator only if there is no other client."""
        separate = self._build_reply_client is not None
        if separate or self.settings.mode != "emulator":
            return ConnectionFacts()
        return self.client.connection

    async def send_customer_reply(
        self, request: ReplyRequest, still_allowed: StillAllowed | None = None
    ) -> ReplyRef:
        return await self._replies.send(request, still_allowed)

    async def find_customer_reply(self, lookup: ReplyLookup) -> ReplyRef | None:
        return await self._replies.find(lookup)

    async def aclose(self) -> None:
        await self.client.aclose()
        for client in (self._reply_client, self._change_client):
            if client is not None:
                await client.aclose()


def build_http(settings: HubSpotSettings) -> httpx.AsyncClient:
    timeout = httpx.Timeout(settings.timeout_sec)
    if settings.mode == "emulator":
        from .emulator.server import emulator_from_settings

        transport = emulator_from_settings(settings.emulator).transport(owned=True)
        return httpx.AsyncClient(
            transport=transport, base_url="https://emulator.test", timeout=timeout
        )
    return _live_http(settings, settings.token_env)


def _live_http(settings: HubSpotSettings, token_env: str) -> httpx.AsyncClient:
    token = os.environ.get(token_env, "")
    if not token:
        raise AuthError(f"environment variable {token_env} is not set")
    return httpx.AsyncClient(
        base_url=settings.base_url,
        timeout=httpx.Timeout(settings.timeout_sec),
        headers={"Authorization": f"Bearer {token}"},
    )


def create_adapter(config: Mapping[str, Any]) -> HubSpotAdapter:
    """Entry point ``saf.adapters: hubspot``."""
    settings = parse_settings(config)

    def client(http: httpx.AsyncClient) -> HubSpotClient:
        return HubSpotClient(
            http,
            get_max_attempts=settings.get_max_attempts,
            max_retry_wait_sec=settings.max_retry_wait_sec,
        )

    def later(
        section: ReplySettings | FieldChangeSettings | None,
    ) -> Callable[[], HubSpotClient] | None:
        """The token is read only when a person's approval is carried out."""
        if settings.mode == "emulator" or section is None:
            return None
        return lambda: client(_live_http(settings, section.token_env))

    replies, changes = later(settings.customer_replies), later(settings.field_changes)
    return HubSpotAdapter(settings, client(build_http(settings)), replies, changes)
