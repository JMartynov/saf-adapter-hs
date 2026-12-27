"""A ``TicketQuery`` as the filters of HubSpot's search API (H-17)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from saf_adapter_sdk import CapabilityNotSupportedError
from saf_adapter_sdk.search import TicketQuery

from . import mapper

MAX_GROUPS = 5
MAX_FILTERS = 18

Filter = dict[str, Any]


def _ms(moment: datetime) -> int:
    """The first whole millisecond that is not before ``moment``; HubSpot stores milliseconds."""
    since = moment - mapper.parse_time(0)
    return math.ceil(since / timedelta(milliseconds=1))


def _between(name: str, after: datetime | None, before: datetime | None) -> list[Filter]:
    """One filter for both ends, because their number is limited. ``before`` is excluded."""
    if after and before:
        ends = {"value": str(_ms(after)), "highValue": str(_ms(before) - 1)}
        return [{"propertyName": name, "operator": "BETWEEN", **ends}]
    if after:
        return [{"propertyName": name, "operator": "GTE", "value": str(_ms(after))}]
    if before:
        return [{"propertyName": name, "operator": "LT", "value": str(_ms(before))}]
    return []


def _is_empty_range(after: datetime | None, before: datetime | None) -> bool:
    return after is not None and before is not None and _ms(after) >= _ms(before)


def _owner(query: TicketQuery) -> list[Filter]:
    name = "hubspot_owner_id"
    if query.unassigned:
        return [{"propertyName": name, "operator": "NOT_HAS_PROPERTY"}]
    if query.assigned_staff_ref is not None:
        return [{"propertyName": name, "operator": "EQ", "value": query.assigned_staff_ref}]
    return []


def filter_groups(
    query: TicketQuery, stages: Sequence[str] | None, acl: str | None
) -> list[Filter]:
    """HubSpot joins the filters of a group with AND and the groups with OR."""
    filters = [
        *_owner(query),
        *_between("createdate", query.created_after, query.created_before),
        *_between("hs_lastmodifieddate", query.updated_after, query.updated_before),
    ]
    if stages is not None:
        wanted = {"propertyName": "hs_pipeline_stage", "operator": "IN", "values": list(stages)}
        filters.append(wanted)
    if acl is None:  # no ticket has a scope
        return [{"filters": filters}] if filters else []
    # One group for each scope, not ``IN``: that needs lower case for a text property and the exact
    # case for a list property, and the connector does not know which one it is.
    scopes: list[Filter] = [{"propertyName": acl, "operator": "NOT_HAS_PROPERTY"}]
    for scope in dict.fromkeys(query.acl_scopes):
        scopes.append({"propertyName": acl, "operator": "EQ", "value": scope})
    groups = [{"filters": [*filters, scope]} for scope in scopes]
    if len(groups) > MAX_GROUPS or len(groups) * (len(filters) + 1) > MAX_FILTERS:
        raise CapabilityNotSupportedError(
            "HubSpot cannot apply this many access scopes and filters in one search"
        )
    return groups


def finds_nothing(query: TicketQuery, stages: Sequence[str] | None) -> bool:
    return (
        stages == []
        or _is_empty_range(query.created_after, query.created_before)
        or _is_empty_range(query.updated_after, query.updated_before)
    )
