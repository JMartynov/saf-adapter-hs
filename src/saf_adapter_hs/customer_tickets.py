"""A customer's other tickets (adapter API 1.2, ``TicketFinder``). Read-only.

From HubSpot's associations, not from the search: the search index lags. The contact of the ticket
is the customer, the company of the ticket the organisation. A ticket with several contacts has no
one customer, and nobody chooses here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from saf_adapter_sdk import (
    CustomerUnclearError,
    NotFoundError,
    TicketSummaries,
    TicketSummary,
    is_visible,
)
from saf_adapter_sdk.models import TicketState

from . import mapper
from .associations import associations_path
from .client import HubSpotClient

TICKETS = "/crm/v3/objects/tickets"
PAGE = 500
#: For the contact and again for the company, so that neither takes the other's share.
MAX_PAGES, MAX_BATCHES = 4, 5
#: HubSpot's limit for one batch read of objects.
MAX_READ = 100


class Host(Protocol):
    client: HubSpotClient

    @property
    def acl_property(self) -> str | None: ...

    async def stage_states(self) -> Mapping[str, TicketState | None]: ...


class CustomerTickets:
    def __init__(self, host: Host) -> None:
        self._host = host

    async def find_id(self, number: str) -> str | None:
        """HubSpot shows no other number than the id."""
        if not (number.isascii() and number.isdecimal()):
            return None
        try:
            found = await self._host.client.read(
                "GET", f"{TICKETS}/{number}", params={"properties": "subject"}
            )
        except NotFoundError:
            return None
        # After a merge HubSpot answers with the other ticket.
        return number if str(found["id"]) == number else None

    async def others(
        self, ticket_id: str, limit: int, acl_scopes: tuple[str, ...] | None
    ) -> TicketSummaries:
        """At most ``1 + 2 * (MAX_PAGES + MAX_BATCHES) + 1`` requests. What ``acl_scopes`` does not
        allow is dropped after each batch, so it takes no place in the list."""
        ticket = await self._host.client.read(
            "GET",
            f"{TICKETS}/{ticket_id}",
            params={"properties": "subject", "associations": "contacts,companies"},
        )
        wanted = _Wanted(min(max(limit, 1), MAX_READ), acl_scopes)
        own = await self._listed("contacts", _customer(ticket))
        own.ids.discard(ticket_id)
        found, is_complete = await self._visible(own, wanted)
        is_whole = own.is_whole
        # Of a list that is not whole nobody knows whether a ticket of the company is the contact's.
        if len(found) < wanted.count and own.is_whole:
            related = await self._listed("companies", _organisation(ticket))
            related.ids -= {*own.ids, ticket_id}
            rest = _Wanted(wanted.count - len(found), acl_scopes)
            others, is_rest_complete = await self._visible(related, rest)
            found += [t.model_copy(update={"same_customer": False}) for t in others]
            is_complete = is_complete and is_rest_complete
            is_whole = related.is_whole
        states = await self._host.stage_states() if found else {}
        return TicketSummaries(
            (t.model_copy(update={"state": states.get(t.status_ref)}) for t in found),
            # Of a list that is not whole the newest can be missing, also when enough were found.
            is_complete=is_whole and (is_complete or len(found) == wanted.count),
        )

    async def _listed(self, kind: str, object_id: str | None) -> _Listed:
        """The same ticket can be named for several labels."""
        found = _Listed(set())
        if object_id is None:
            return found
        params: dict[str, Any] = {"limit": PAGE}
        for _ in range(MAX_PAGES):
            path = associations_path(kind, object_id, "tickets")
            answer = await self._host.client.read("GET", path, params=params) or {}
            found.ids |= {str(r["toObjectId"]) for r in answer.get("results") or []}
            after = ((answer.get("paging") or {}).get("next") or {}).get("after")
            found.is_whole = not after
            if not after:
                break
            params = {"limit": PAGE, "after": after}
        return found

    async def _visible(self, listed: _Listed, wanted: _Wanted) -> tuple[list[TicketSummary], bool]:
        """The newest visible ones, and whether no limit was reached on the way."""
        ids = _newest_first(listed.ids)
        found: dict[str, TicketSummary] = {}
        read, most = 0, min(len(ids), MAX_BATCHES * MAX_READ)
        while read < most and len(found) < wanted.count:
            batch = ids[read : read + MAX_READ]
            read += len(batch)
            tickets = await self._read(batch)
            # A merged ticket is answered with the other one, which can be this ticket itself.
            found |= {
                t.ticket_id: t for t in tickets if t.ticket_id in listed.ids and wanted.allows(t)
            }
        newest = sorted(found.values(), key=lambda t: t.created_at, reverse=True)
        return newest[: wanted.count], listed.is_whole and read == len(ids)

    async def _read(self, ids: list[str]) -> list[TicketSummary]:
        acl = self._host.acl_property
        properties = [*mapper.TICKET_PROPERTIES, *([acl] if acl else [])]
        properties.remove("content")  # long, and not shown
        answer = await self._host.client.read(
            "POST",
            f"{TICKETS}/batch/read",
            json={"inputs": [{"id": i} for i in ids], "properties": properties},
        )
        bundles = [mapper.ticket_bundle(t, (), acl) for t in (answer or {}).get("results") or []]
        return [TicketSummary.of(b, same_customer=True) for b in bundles]


@dataclass
class _Listed:
    """The tickets that HubSpot names for one contact or company; ``is_whole``: all of them."""

    ids: set[str]
    is_whole: bool = True


@dataclass(frozen=True)
class _Wanted:
    count: int
    acl_scopes: tuple[str, ...] | None

    def allows(self, ticket: TicketSummary) -> bool:
        return self.acl_scopes is None or is_visible(ticket.acl_scope, self.acl_scopes)


def _customer(ticket: Mapping[str, Any]) -> str | None:
    contacts = set(mapper.associated_ids(ticket, "contacts"))
    if len(contacts) > 1:
        raise CustomerUnclearError("the ticket has several contacts")
    return contacts.pop() if contacts else None


def _organisation(ticket: Mapping[str, Any]) -> str | None:
    """Nothing for several companies: they can be different customers, such as a reseller."""
    companies = set(mapper.associated_ids(ticket, "companies"))
    return companies.pop() if len(companies) == 1 else None


def _newest_first(ids: set[str]) -> list[str]:
    """Which batch is read first. Assumes that newer objects have higher ids, which HubSpot does
    not promise; within what was read the time of creation counts."""
    return sorted(ids, key=lambda i: int(i) if i.isdecimal() else 0, reverse=True)
