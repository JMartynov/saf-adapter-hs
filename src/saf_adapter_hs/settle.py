"""The ticket version after our own note, once HubSpot has finished recalculating the ticket.

HubSpot answers a new note at once and changes the ticket one to two seconds later: it recalculates
fields such as the number of notes, and with them ``hs_lastmodifieddate`` (seen on the test portal,
2026-12-24). A version read right after the note is therefore the old one, and the recalculation
later looks like somebody else's change: every reply prepared before the note was cancelled.

The new version counts as ours only if HubSpot names our note as the ticket's last activity, the
fields a person changes are the same as before the note, and the version stays the same for a
moment. Otherwise the version from before the note is returned, so a prepared reply is cancelled
as before. New messages are not judged here: the sender compares the conversation itself.

Known limit: a field that we do not read, changed by a person in these seconds, counts as ours.
A field that can make a reply outdated belongs in the configured extra fields.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from saf_adapter_sdk import AdapterError

from .mapper import version_of

LAST_ACTIVITY = "hs_notes_last_activity"  # "0-46-<note id>"
#: What a person (or a workflow) changes; a change of one of them is never taken for ours.
WATCHED = (
    "hs_pipeline",
    "hs_pipeline_stage",
    "hs_ticket_priority",
    "hubspot_owner_id",
    "subject",
    "content",
)
PROPERTIES = ("hs_lastmodifieddate", LAST_ACTIVITY, *WATCHED)
READS = 12
PAUSE_SEC = 1.0
#: For the whole wait, slow answers and repeated requests included.
LIMIT_SEC = 20.0


@dataclass(frozen=True)
class Portal:
    """How to read the ticket (with ``PROPERTIES``) and how to wait."""

    read: Callable[[], Awaitable[Mapping[str, Any]]]
    sleep: Callable[[float], Awaitable[None]]


def _props(ticket: Mapping[str, Any]) -> Mapping[str, Any]:
    return ticket.get("properties") or {}


def _same_work(before: Mapping[str, Any], now: Mapping[str, Any]) -> bool:
    old, new = _props(before), _props(now)
    return all((old.get(name) or None) == (new.get(name) or None) for name in WATCHED)


def _names(ticket: Mapping[str, Any], note_id: str) -> bool:
    return str(_props(ticket).get(LAST_ACTIVITY) or "").endswith(f"-{note_id}")


async def settled_version(portal: Portal, before: Mapping[str, Any], note_id: str) -> str:
    """The version to go on with after our note ``note_id``; ``before``: the ticket as read
    before the note, with ``PROPERTIES``."""
    try:
        async with asyncio.timeout(LIMIT_SEC):
            return await _settled(portal, before, note_id)
    except TimeoutError:
        return version_of(before)


async def _settled(portal: Portal, before: Mapping[str, Any], note_id: str) -> str:
    old = last = version_of(before)
    if LAST_ACTIVITY not in _props(before):  # an unknown property: nothing to recognise ours by
        return old
    for _ in range(READS):
        try:
            now = await portal.read()
        except AdapterError:  # the note itself is confirmed; only its version stays unknown
            return old
        if not _same_work(before, now):
            return old
        version = version_of(now)
        settled = old != version == last
        if settled and _names(now, note_id):
            return version
        last = version
        await portal.sleep(PAUSE_SEC)
    return old
