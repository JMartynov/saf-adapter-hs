"""Did only HubSpot's own topic calculation change a ticket? (issue #61)

About 40 seconds after a ticket is created, HubSpot writes the topics it has found and moves
``hs_lastmodifieddate`` (seen on the test portal, 2026-12-24). Nobody has changed anything, so a
prepared reply stays valid. The rule needs proof, and every doubt counts as a real change:

- HubSpot's history of *all* ticket properties is read, also of those that the connector never uses.
- Everything that changed after the earlier version must be a topic property, and that property must
  be one that nobody can write (its definition is read-only) or that HubSpot calls calculated.
- Other calculated properties count as real changes: a call or a note of a colleague moves them too.

- A property that is missing in HubSpot's answer counts as changed.

Not seen here: associations. HubSpot gives them no history, and the earlier version keeps no list of
them, so a company or a deal that somebody linked shows only if a property changed with it.
The reply checks compare messages, notes and the fields we read on their own, whatever this says.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any

from saf_adapter_sdk import AdapterError

from . import mapper
from .client import HubSpotClient

log = logging.getLogger(__name__)
PROPERTIES = "/crm/v3/properties/tickets"
BATCH = "/crm/v3/objects/tickets/batch/read"
VERSION = "hs_lastmodifieddate"
TOPICS = ("hs_primary_topic", "hs_all_topics")
CALCULATED = "CALCULATED"

History = Mapping[str, Sequence[Mapping[str, Any]]]


async def only_topics(client: HubSpotClient, ticket_id: str, since: str, until: str) -> bool:
    """Whether HubSpot's topics are all that changed from version ``since`` to ``until``."""
    try:
        return await _only_topics(client, ticket_id, since, until)
    except (AdapterError, AttributeError, KeyError, TypeError, ValueError) as exc:
        log.warning("history of the ticket not read: %s", type(exc).__name__)
        return False


async def _only_topics(client: HubSpotClient, ticket_id: str, since: str, until: str) -> bool:
    if mapper.parse_time(since) >= mapper.parse_time(until):
        return False
    listed = (await client.read("GET", PROPERTIES))["results"]
    definitions = {str(d["name"]): d for d in listed}
    body = {
        "inputs": [{"id": ticket_id}],
        "properties": [VERSION],
        "propertiesWithHistory": sorted(definitions),
    }
    [ticket] = (await client.read("POST", BATCH, json=body))["results"]
    if mapper.version_of(ticket) != until:  # changed again meanwhile
        return False
    history = ticket["propertiesWithHistory"]
    missing = definitions.keys() - history.keys() - {VERSION}
    if missing:  # it may be the one that changed
        log.warning("history not complete, missing: %s", ", ".join(sorted(missing)[:10]))
        return False
    changed = _changed(history, since)
    real = [name for name, new in changed.items() if not _is_topic(definitions[name], new)]
    if real:  # names only, never a value
        log.warning("ticket really changed: %s", ", ".join(sorted(real)[:10]))
    return bool(changed) and not real


def _changed(history: History, since: str) -> dict[str, list[Mapping[str, Any]]]:
    """Each property with what was written to it after ``since``."""
    start = mapper.parse_time(since)
    found = {
        name: [entry for entry in entries if mapper.parse_time(entry["timestamp"]) > start]
        for name, entries in history.items()
        if name != VERSION
    }
    return {name: entries for name, entries in found.items() if entries}


def _is_topic(definition: Mapping[str, Any], entries: Sequence[Mapping[str, Any]]) -> bool:
    if not str(definition["name"]).startswith(TOPICS):
        return False
    if any(entry.get("updatedByUserId") for entry in entries):
        return False
    read_only = (definition.get("modificationMetadata") or {}).get("readOnlyValue") is True
    return read_only or all(entry.get("sourceType") == CALCULATED for entry in entries)
