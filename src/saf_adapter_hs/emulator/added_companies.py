"""Companies that HubSpot adds for the email domain of a seeded contact (ticket-sim).

With the portal setting "create and associate companies with contacts" HubSpot adds one some
seconds after a contact with a new domain. They are not in the run's manifest, so cleanup never
deletes them: it names them, and a person decides.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Collection
from typing import Any

from saf_adapter_sdk import AdapterError, NotFoundError

from ..associations import associations_path
from ..client import HubSpotClient
from .fixtures import run_domain

#: Seen live: within 8 seconds after the contact.
LATE_SEC = 30.0


class AddedCompanies:
    def __init__(self, client: HubSpotClient, run_id: str, seeded: Collection[str]) -> None:
        self.client = client
        self.domain = run_domain(run_id)
        self.seeded = set(seeded)
        self.found: set[str] = set()
        self.unchecked: list[str] = []

    async def look_at(self, contact_ids: Collection[str], last_contact: float | None) -> None:
        """Before the contacts are deleted; ``last_contact``: when this process made the last one
        on a live portal (``time.monotonic``), which HubSpot may still be working on."""
        if last_contact is not None:
            await asyncio.sleep(max(0.0, last_contact + LATE_SEC - time.monotonic()))
        for contact_id in contact_ids:
            path = associations_path("contacts", contact_id, "companies")
            try:
                data = await self.client.read("GET", path, params={"limit": 500})
            except NotFoundError:
                continue  # deleted by an earlier cleanup
            except AdapterError as exc:
                self.unchecked.append(f"contact {contact_id} ({type(exc).__name__})")
                continue
            self._add(str(r["toObjectId"]) for r in (data or {}).get("results") or [])

    async def search(self) -> None:
        """Companies with the run's domain, linked or not."""
        where = {"propertyName": "domain", "operator": "EQ", "value": self.domain}
        body: dict[str, Any] = {"filterGroups": [{"filters": [where]}], "limit": 100}
        try:
            data = await self.client.read("POST", "/crm/v3/objects/companies/search", json=body)
        except AdapterError as exc:
            self.unchecked.append(f"domain {self.domain} ({type(exc).__name__})")
            return
        self._add(str(r["id"]) for r in (data or {}).get("results") or [])

    def _add(self, ids: Any) -> None:
        self.found |= set(ids) - self.seeded

    def warnings(self) -> list[str]:
        out = []
        if self.found:
            ids = ", ".join(sorted(self.found, key=int))
            out.append(
                f"companies {ids} were added for this run's contacts by HubSpot or a person and "
                "were not deleted; check them by hand"
            )
        if self.unchecked:
            out.append(f"added companies not checked for {', '.join(self.unchecked)}")
        return out
