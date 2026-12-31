"""The list of changed tickets (``pull_changes``) and its cursor, which is opaque for the core.

A position in the list is no safe place to continue: a ticket that changes moves to the end, and all
others move up. So each page starts at the time of the last change on the page before. HubSpot sorts
by one property only; if one moment fills a page, its tickets are read by their number.
"""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from saf_adapter_sdk import ChangeBatch, ChangedTicket, ValidationAdapterError

from . import mapper
from .client import HubSpotClient

TICKETS = "/crm/v3/objects/tickets"
CHANGES_LIMIT = 100
#: HubSpot's search shows a change some time later. The next call goes back by this much [proposed];
#: the real delay is not measured.
OVERLAP_MS = 60_000
MODIFIED = "hs_lastmodifieddate"
NUMBER = "hs_object_id"
_START = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class Place:
    """Where the next page starts. Times are milliseconds."""

    since: int = 0
    #: Set while the tickets of the one moment ``since`` are read: those after this number follow.
    ticket: int | None = None
    #: Of the first page of this round: its ``since``, and the time of this computer.
    first: int | None = None
    began: int | None = None
    newest: int = 0


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _ms(moment: datetime) -> int:
    return (moment - _START) // timedelta(milliseconds=1)


def encode_cursor(place: Place) -> str:
    data = {name: value for name, value in asdict(place).items() if value is not None}
    return base64.urlsafe_b64encode(json.dumps(data, sort_keys=True).encode()).decode()


def decode_cursor(cursor: str | None) -> Place:
    """A cursor from before 2026-12-30 holds a position too (``after``). It starts again at its
    time, so a ticket may come twice and none is lost."""
    if not cursor:
        return Place()
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except ValueError as exc:
        raise ValidationAdapterError("invalid pull_changes cursor") from exc
    if not isinstance(data, dict):
        raise ValidationAdapterError("invalid pull_changes cursor")
    known = {name: data[name] for name in asdict(Place()) if data.get(name) is not None}
    if not all(type(value) is int and value >= 0 for value in known.values()):
        raise ValidationAdapterError("invalid pull_changes cursor")
    return Place(**known)


def _query(place: Place) -> dict[str, Any]:
    filters = [{"propertyName": MODIFIED, "operator": "GTE", "value": str(place.since)}]
    order = MODIFIED
    if place.ticket is not None:
        order = NUMBER
        filters += [
            {"propertyName": MODIFIED, "operator": "LTE", "value": str(place.since)},
            {"propertyName": NUMBER, "operator": "GT", "value": str(place.ticket)},
        ]
    return {
        "filterGroups": [{"filters": filters}],
        "sorts": [{"propertyName": order, "direction": "ASCENDING"}],
        "properties": [MODIFIED],
        "limit": CHANGES_LIMIT,
    }


def _changed(found: Mapping[str, Any]) -> ChangedTicket:
    return ChangedTicket(
        ticket_id=str(found["id"]),
        updated_at=mapper.parse_time(found["properties"][MODIFIED]),
        version_token=mapper.version_of(found),
    )


def _batch(items: list[ChangedTicket], place: Place, *, has_more: bool) -> ChangeBatch:
    return ChangeBatch(items=items, has_more=has_more, next_cursor=encode_cursor(place))


def _next_round(place: Place, first: int, began: int) -> Place:
    """Back by the overlap from the newest change, but not from one of this round: what changed
    just before it may not be in HubSpot's index yet."""
    return Place(since=max(first, min(place.newest, began) - OVERLAP_MS))


async def pull(client: HubSpotClient, cursor: str | None) -> ChangeBatch:
    place = decode_cursor(cursor)
    first = place.since if place.first is None else place.first
    began = _now_ms() if place.began is None else place.began
    place = replace(place, first=first, began=began)
    while True:
        data = await client.read("POST", f"{TICKETS}/search", json=_query(place))
        items = sorted(
            (_changed(found) for found in data.get("results") or []),
            key=lambda item: (item.updated_at, int(item.ticket_id)),
        )
        times = [_ms(item.updated_at) for item in items]
        place = replace(place, newest=max([place.newest, *times]))
        more = bool(((data.get("paging") or {}).get("next") or {}).get("after"))
        if place.ticket is not None:
            if more and items:
                last = max(int(item.ticket_id) for item in items)
                return _batch(items, replace(place, ticket=last), has_more=True)
            after = replace(place, since=place.since + 1, ticket=None)
            return _batch(items, after, has_more=True)
        if not more or not items:
            return _batch(items, _next_round(place, first, began), has_more=False)
        # The last moment may go on after this page: its tickets come with the next one.
        whole = [item for item, at in zip(items, times, strict=True) if at < times[-1]]
        place = replace(place, since=times[-1])
        if whole:
            return _batch(whole, place, has_more=True)
        place = replace(place, ticket=0)
