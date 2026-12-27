"""Ticket search on HubSpot's search API (H-17, core H-16: ``TicketSearch``).

HubSpot filters by access scope, so ``total`` and the counts never include a hidden ticket. The
limits come from HubSpot's search guide, read on 2026-12-24: 5 filter groups, 6 filters in each, 18
in all, one sort rule, 10,000 results for one search.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from saf_adapter_sdk import AdapterError, CapabilityNotSupportedError, ValidationAdapterError
from saf_adapter_sdk.models import TicketState
from saf_adapter_sdk.search import StatusCount, TicketListItem, TicketPage, TicketQuery, is_visible

from . import mapper
from .client import HubSpotClient
from .search_filters import filter_groups, finds_nothing
from .search_stages import stage_states, wanted_stages

PATH = "/crm/v3/objects/tickets/search"
PIPELINES = "/crm/v3/pipelines/tickets"
PROPERTY = "/crm/v3/properties/tickets"
MAX_RESULTS = 10_000
#: What HubSpot compares a text with by default for tickets.
SEARCHED_FIELDS = ("subject", "description", "status ID", "category", "ticket ID")


log = logging.getLogger(__name__)


class Host(Protocol):
    client: HubSpotClient

    @property
    def acl_property(self) -> str | None: ...


def _fingerprint(query: TicketQuery) -> str:
    same = query.model_dump_json(exclude={"cursor", "limit"})
    return hashlib.sha256(same.encode("utf-8")).hexdigest()


def _cursor(query: TicketQuery, after: str) -> str:
    return base64.urlsafe_b64encode(json.dumps([after, _fingerprint(query)]).encode()).decode()


def _offset(query: TicketQuery) -> int:
    if query.cursor is None:
        return 0
    try:
        after, fingerprint = json.loads(base64.urlsafe_b64decode(query.cursor.encode()))
    except (ValueError, TypeError) as exc:
        raise ValidationAdapterError("unknown search cursor") from exc
    if not str(after).isdecimal():
        raise ValidationAdapterError("unknown search cursor")
    if fingerprint != _fingerprint(query):
        raise ValidationAdapterError("this cursor belongs to another search")
    return int(after)


def _total(answer: Mapping[str, Any]) -> int | None:
    """``None`` when HubSpot names no number, or exactly its limit: there may be more."""
    total = answer.get("total")
    return total if isinstance(total, int) and total != MAX_RESULTS else None


def _next(answer: Mapping[str, Any], end: int) -> str | None:
    """Where the next page starts. At HubSpot's limit there always is one, unless all are listed:
    asking for it is refused, so that the limit does not look like the end."""
    after = ((answer.get("paging") or {}).get("next") or {}).get("after")
    if after:
        return str(after)
    total = _total(answer)
    return str(end) if end >= MAX_RESULTS and (total is None or total > end) else None


class SearchOnHubSpot:
    def __init__(self, host: Host) -> None:
        self._host = host
        self._is_exact: bool | None = None

    async def search(self, query: TicketQuery) -> TicketPage:
        offset = _offset(query)
        if offset >= MAX_RESULTS:
            raise CapabilityNotSupportedError(
                f"HubSpot lists at most {MAX_RESULTS} tickets for one search; use more filters"
            )
        is_filtered = query.status_refs or query.state
        stages = wanted_stages(query, await self.states()) if is_filtered else None
        if finds_nothing(query, stages):
            return TicketPage(total=0, searched_fields=SEARCHED_FIELDS)
        answer = await self._ask(query, stages, min(query.limit, MAX_RESULTS - offset), offset)
        return await self._page(query, answer, offset)

    async def _page(self, query: TicketQuery, answer: Mapping[str, Any], offset: int) -> TicketPage:
        items = self._items(answer)
        visible = [t for t in items if is_visible(t.acl_scope, query.acl_scopes)]
        after = _next(answer, offset + len(items))
        is_known = len(visible) == len(items) and await self._counts_exactly()
        return TicketPage(
            items=visible,
            next_cursor=_cursor(query, after) if after else None,
            # Never a number that could include a ticket that must stay hidden.
            total=_total(answer) if is_known else None,
            searched_fields=SEARCHED_FIELDS,
        )

    def _items(self, answer: Mapping[str, Any]) -> list[TicketListItem]:
        return [mapper.list_item(t, self._host.acl_property) for t in answer.get("results") or []]

    async def count(self, query: TicketQuery) -> list[StatusCount]:
        """One search for each status: HubSpot has no grouped count."""
        states = await self.states()
        wanted = wanted_stages(query, states)
        refs = tuple(dict.fromkeys(query.status_refs)) or tuple(states)
        possible = () if finds_nothing(query, wanted) else refs if wanted is None else wanted
        known: dict[str, int | None] = dict.fromkeys(possible)
        if possible and await self._counts_exactly():
            numbers = await asyncio.gather(*(self._number(query, ref) for ref in possible))
            known = dict(zip(possible, numbers, strict=True))
        return [
            StatusCount(status_ref=ref, state=states[ref], count=known.get(ref, 0)) for ref in refs
        ]

    async def _counts_exactly(self) -> bool:
        """HubSpot compares a text property without regard to upper and lower case, so its numbers
        can include tickets of a scope that differs only in that. A list property is exact."""
        acl = self._host.acl_property
        if acl is not None and self._is_exact is None:
            try:
                found = await self._host.client.read("GET", f"{PROPERTY}/{acl}")
            except AdapterError as exc:
                log.warning("type of the scope property not read: %s", type(exc).__name__)
                return False
            self._is_exact = found.get("type") == "enumeration"
        return acl is None or bool(self._is_exact)

    async def _number(self, query: TicketQuery, ref: str) -> int | None:
        answer = await self._ask(query, [ref], 1, 0)
        items = self._items(answer)
        if not all(is_visible(t.acl_scope, query.acl_scopes) for t in items):
            return None
        return _total(answer)

    async def _ask(
        self, query: TicketQuery, stages: Sequence[str] | None, limit: int, offset: int
    ) -> dict[str, Any]:
        acl = self._host.acl_property
        direction = "DESCENDING" if query.sort == "updated_desc" else "ASCENDING"
        body: dict[str, Any] = {
            "filterGroups": filter_groups(query, stages, acl),
            "sorts": [{"propertyName": "hs_lastmodifieddate", "direction": direction}],
            "properties": [*mapper.TICKET_PROPERTIES, *([acl] if acl else [])],
            "limit": limit,
        }
        if query.text is not None:
            body["query"] = query.text
        if offset:
            body["after"] = str(offset)
        return dict(await self._host.client.read("POST", PATH, json=body))

    async def states(self) -> dict[str, TicketState | None]:
        """Every stage and whether HubSpot calls it open or closed; ``None``: it does not say."""
        pipelines = (await self._host.client.read("GET", PIPELINES)).get("results") or []
        return stage_states(pipelines)
