"""Companies that the run did not create, but that belong to its test contact or domain.

HubSpot adds a company for a new contact's email domain some seconds later when the portal
setting for it is on (seen live on 2026-12-22: no name, source label ``CRM_SETTING``).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from saf_adapter_sdk import NotFoundError

from .manifest import Entry, RunRecord
from .ownership import MERGED, Gone
from .portal import Filter, Portal, created_at

#: ``hs_object_source_label`` of a company that HubSpot added for a contact's domain.
AUTOMATIC = "CRM_SETTING"
RECORDS = ("contacts", "tickets", "deals")
ACTIVITIES = ("notes", "emails", "calls", "tasks", "meetings")
LABEL = "hs_object_source_label"
PROPERTIES = ("name", "domain", "hs_object_source", LABEL, MERGED)


@dataclass(frozen=True)
class AddedCompany:
    id: str
    source: str
    #: Older than the contact: it was there before the test and is only linked to it.
    older: bool
    #: It has the run's own domain, which nobody else has a reason to use.
    run_domain: bool


class Companies:
    def __init__(self, portal: Portal, record: RunRecord) -> None:
        self.portal = portal
        self.record = record

    def _contact_created(self) -> datetime | None:
        return next((e.created_at for e in self.record.objects if e.kind == "contacts"), None)

    # ------------------------------------------------------------------ find
    async def linked_to(self, contact: Entry) -> list[AddedCompany]:
        ids = await self.portal.linked("contacts", contact.id, "companies")
        found = [await self.portal.get("companies", i, PROPERTIES) for i in ids]
        return [self._added(c) for c in found if c is not None and not self._of_this_run(c)]

    async def of_the_domain(self) -> list[AddedCompany]:
        """Companies with the run's own domain that still exist."""
        where = Filter("domain", "EQ", (self.record.domain,))
        listed = await self.portal.search("companies", where, ("name",))
        ids = [str(c["id"]) for c in listed if not self._of_this_run(c)]
        found = [await self.portal.get("companies", i, PROPERTIES) for i in ids]
        return [self._added(c) for c in found if c is not None]

    def _of_this_run(self, company: Mapping[str, Any]) -> bool:
        return str(company["properties"].get("name") or "").startswith(self.record.tag)

    def _added(self, company: Mapping[str, Any]) -> AddedCompany:
        properties = company["properties"]
        made, contact = created_at(company), self._contact_created()
        names = ("hs_object_source", LABEL)
        source = " / ".join(str(properties[p]) for p in names if properties.get(p)) or "not given"
        older = made is not None and contact is not None and made < contact
        run_domain = properties.get("domain") == self.record.domain
        return AddedCompany(str(company["id"]), source, older, run_domain)

    # ------------------------------------------------------------------ may it be deleted
    async def objection(self, company_id: str) -> str | None:
        """Why the company must stay; ``None`` when HubSpot surely added it for this run.

        The company itself is read last, directly before the DELETE. Raises ``Gone`` when it
        does not exist."""
        used = await self._used(company_id)
        company = await self.portal.get("companies", company_id, PROPERTIES)
        if company is None:
            raise Gone(company_id)
        return self._not_automatic(company_id, company) or used

    def _not_automatic(self, company_id: str, company: Mapping[str, Any]) -> str | None:
        properties = company["properties"]
        made, contact = created_at(company), self._contact_created()
        after = made is not None and contact is not None and made > contact
        reasons = {
            "it was merged with another record": str(company["id"]) != company_id
            or bool(properties.get(MERGED)),
            "it does not have this run's domain": properties.get("domain") != self.record.domain,
            "its source is not HubSpot's own setting": properties.get(LABEL) != AUTOMATIC,
            "it has a name": bool(properties.get("name")),
            "it is not newer than the test contact": not after,
            "the test contact still exists": bool(self.record.left("contacts")),
        }
        return next((reason for reason, applies in reasons.items() if applies), None)

    async def _used(self, company_id: str) -> str | None:
        """Somebody else works with it."""
        try:
            for kind in RECORDS + ACTIVITIES:
                ours = {e.id for e in self.record.objects if e.kind == kind}
                if await self._others(company_id, kind, ours):
                    return f"it is linked to {kind} of others"
        except NotFoundError:
            return "its links could not be read"
        return None

    async def _others(self, company_id: str, kind: str, ours: Collection[str]) -> set[str]:
        return set(await self.portal.linked("companies", company_id, kind)) - set(ours)
