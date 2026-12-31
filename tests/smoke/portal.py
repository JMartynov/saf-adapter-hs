"""HubSpot calls of the smoke tests, all through the sim backend's guarded client.

No request of any kind leaves before ``SandboxGuard`` accepted the portal. Creates are sent once;
deletes are idempotent and may be repeated.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from saf_adapter_sdk import (
    AuthError,
    NotFoundError,
    RateLimitError,
    ValidationAdapterError,
)

from saf_adapter_hs.adapter import HubSpotAdapter
from saf_adapter_hs.associations import associations_path
from saf_adapter_hs.emulator.sim_backend import HubSpotSimBackend
from saf_adapter_hs.mapper import correlation_of, parse_time

from .manifest import Kind, Run
from .report import SmokeError

#: HubSpot answered and refused: nothing was created. Any other error leaves it unknown.
REFUSED = (AuthError, NotFoundError, RateLimitError, ValidationAdapterError)
#: Everything a note must not change on its ticket.
TICKET_FIELDS = (
    "subject",
    "content",
    "hs_pipeline",
    "hs_pipeline_stage",
    "hs_ticket_priority",
    "hubspot_owner_id",
)
TICKET_TITLE = "Smoke test: cannot connect to the database"
TICKET_TEXT = "Synthetic smoke test. I cannot connect to the database server, it times out."
Links = Mapping[Kind, str]


@dataclass(frozen=True)
class Retry:
    """HubSpot's search index lags behind writes: look again, but not for ever."""

    attempts: int
    delay: float
    #: So many looks in a row, ``delay`` apart, must find nothing before "nothing" is believed.
    quiet: int
    #: Seconds after a contact was created during which HubSpot may still add a company.
    watch: float = 0.0


@dataclass(frozen=True)
class Filter:
    prop: str
    operator: str
    values: tuple[str, ...]


@dataclass(frozen=True)
class NoteView:
    id: str
    body: str

    @property
    def correlation_id(self) -> str:
        return correlation_of(self.body) or ""


def created_at(obj: Mapping[str, Any]) -> datetime | None:
    value = obj.get("createdAt")
    return parse_time(value) if value else None


def _results(data: Any) -> list[dict[str, Any]]:
    """An answer without a result list is no proof that there is nothing."""
    results = data.get("results") if isinstance(data, Mapping) else None
    if not isinstance(results, list):
        raise SmokeError("HubSpot's answer holds no result list")
    return results


class Portal:
    def __init__(self, backend: HubSpotSimBackend, portal_id: str, retry: Retry) -> None:
        self.backend = backend
        self.portal_id = portal_id
        self.retry = retry
        self.client = backend.client()
        adapter = backend.adapter()
        assert isinstance(adapter, HubSpotAdapter)
        self.adapter = adapter

    # ------------------------------------------------------------------ reads
    async def _search(self, kind: str, body: Mapping[str, Any]) -> dict[str, Any]:
        data = await self.client.read("POST", f"/crm/v3/objects/{kind}/search", json=body)
        return dict(data or {})

    async def total(self, kind: str) -> int:
        """How many objects of a kind the portal holds; none of their data is kept."""
        data = await self._search(kind, {"limit": 1, "properties": ["hs_object_id"]})
        total = data.get("total")
        if type(total) is not int:
            raise SmokeError(f"HubSpot's answer to a search for {kind} holds no total")
        return total

    async def search(
        self, kind: str, where: Filter, properties: Sequence[str]
    ) -> list[dict[str, Any]]:
        """Objects that match at least one of the filter's values (the first 100)."""
        groups = [
            {"filters": [{"propertyName": where.prop, "operator": where.operator, "value": v}]}
            for v in where.values
        ]
        body = {"limit": 100, "properties": list(properties), "filterGroups": groups}
        return _results(await self._search(kind, body))

    async def get(
        self, kind: str, object_id: str, properties: Sequence[str] = ()
    ) -> dict[str, Any] | None:
        """The object, or ``None`` when it does not exist (any more)."""
        params = {"properties": ",".join(properties)} if properties else None
        path = f"/crm/v3/objects/{kind}/{object_id}"
        try:
            return dict(await self.client.read("GET", path, params=params))
        except NotFoundError:
            return None

    async def linked(self, kind: str, object_id: str, to: str) -> list[str]:
        """Ids of all ``to`` objects associated with one object, which must exist."""
        path = associations_path(kind, object_id, to)
        ids: list[str] = []
        params: dict[str, Any] = {"limit": 500}
        while True:
            data = await self.client.read("GET", path, params=params)
            ids += [str(r["toObjectId"]) for r in _results(data)]
            after = ((data.get("paging") or {}).get("next") or {}).get("after")
            if not after:
                return ids
            params["after"] = after

    async def ticket_fields(self, ticket_id: str) -> dict[str, str | None]:
        ticket = await self.get("tickets", ticket_id, TICKET_FIELDS)
        if ticket is None:
            raise SmokeError(f"ticket {ticket_id} cannot be read back")
        return {name: ticket["properties"].get(name) or None for name in TICKET_FIELDS}

    async def notes(self, ticket_id: str) -> list[NoteView]:
        views = []
        for note_id in await self.linked("tickets", ticket_id, "notes"):
            note = await self.get("notes", note_id, ("hs_note_body",))
            if note is not None:
                views.append(NoteView(note_id, note["properties"].get("hs_note_body") or ""))
        return views

    # ------------------------------------------------------------------ writes
    async def create(
        self, run: Run, kind: Kind, properties: Mapping[str, str], links: Links
    ) -> str:
        """One POST, never repeated. The id is in the manifest before this returns."""
        associations = [self.backend._association(kind, k, i) for k, i in links.items()]
        run.expect(kind)
        try:
            made = await self.client.write(
                "POST",
                f"/crm/v3/objects/{kind}",
                json={"properties": dict(properties), "associations": associations},
                correlation_id=run.record.run_id,
            )
        except REFUSED:
            run.not_created(kind)
            raise
        object_id = str(made["id"])
        run.created(kind, object_id, created_at(made))
        return object_id

    async def add_note(self, run: Run, ticket_id: str, text: str) -> str:
        """An internal note through the adapter (anchor, one POST, read-back)."""
        run.expect("notes")
        try:
            result = await self.adapter.add_internal_note(
                ticket_id, text, note_marker(run.record.run_id)
            )
        except REFUSED:
            run.not_created("notes")
            raise
        if not result.note_id:
            raise SmokeError("the adapter returned no note id")
        run.created("notes", result.note_id)
        return result.note_id

    async def delete(self, kind: str, object_id: str) -> bool:
        """One DELETE (HubSpot's recycle bin); ``False`` when HubSpot did not find the object."""
        try:
            await self.client.write("DELETE", f"/crm/v3/objects/{kind}/{object_id}")
        except NotFoundError:
            return False
        return True


def note_marker(run_id: str) -> str:
    return f"smoke-{run_id}"


# ------------------------------------------------------------------ the imitated intake


@dataclass(frozen=True)
class Intake:
    company_id: str
    contact_id: str
    ticket_id: str


async def find_contact(portal: Portal, email: str) -> str | None:
    found = await portal.search("contacts", Filter("email", "EQ", (email,)), ("email",))
    return str(found[0]["id"]) if found else None


async def open_ticket(portal: Portal, run: Run, links: Links) -> str:
    mapping = portal.backend.sandbox.pipeline_mapping
    properties = {
        "subject": f"{run.record.tag} {TICKET_TITLE}",
        "content": TICKET_TEXT,
        "hs_ticket_priority": "LOW",
        "hs_pipeline": mapping.default_pipeline_id,
        "hs_pipeline_stage": mapping.default_stage_id,
    }
    return await portal.create(run, "tickets", properties, links)


async def first_ticket(portal: Portal, run: Run) -> Intake:
    """A new customer writes: company, contact and ticket are created and linked."""
    # The company comes first and owns the domain, so HubSpot has no reason to add another one.
    company = {"name": f"{run.record.tag} Smoke test company", "domain": run.record.domain}
    company_id = await portal.create(run, "companies", company, {})
    person = {"email": run.record.email, "firstname": "Smoke", "lastname": "Test"}
    contact_id = await portal.create(run, "contacts", person, {"companies": company_id})
    links: Links = {"contacts": contact_id, "companies": company_id}
    return Intake(company_id, contact_id, await open_ticket(portal, run, links))


async def check_links(portal: Portal, intake: Intake) -> None:
    """Each record shows the others when it is read back."""
    ticket, contact, company = intake.ticket_id, intake.contact_id, intake.company_id
    for kind, object_id, to, wanted in (
        ("contacts", contact, "companies", company),
        ("tickets", ticket, "contacts", contact),
        ("tickets", ticket, "companies", company),
        ("contacts", contact, "tickets", ticket),
    ):
        if wanted not in await portal.linked(kind, object_id, to):
            raise SmokeError(f"{kind} {object_id} is not linked to {to} {wanted}")


async def second_ticket(portal: Portal, run: Run, intake: Intake) -> str:
    """The same customer writes again: the contact is found by its email, not created again."""
    contact_id = None
    for attempt in range(portal.retry.attempts):
        if attempt:
            await asyncio.sleep(portal.retry.delay)
        contact_id = await find_contact(portal, run.record.email)
        if contact_id is not None:
            break
    if contact_id != intake.contact_id:
        raise SmokeError("the customer's contact was not found by its email address")
    links: Links = {"contacts": contact_id, "companies": intake.company_id}
    ticket_id = await open_ticket(portal, run, links)
    both = {intake.ticket_id, ticket_id}
    if not both <= set(await portal.linked("contacts", contact_id, "tickets")):
        raise SmokeError("the contact does not show both tickets")
    return ticket_id
