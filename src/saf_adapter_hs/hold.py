"""Whether a ticket is on a legal or billing hold: one rule for reading and for replies."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from .config import ReplySettings

log = logging.getLogger(__name__)


def is_on_hold(settings: ReplySettings, properties: Mapping[str, Any]) -> bool | None:
    """Any value that is not known to mean "no hold" is a hold. ``None``: HubSpot does not know the
    property, or did not send it."""
    if settings.hold_property not in properties:
        return None
    value = str(properties[settings.hold_property] or "").strip().lower()
    return bool(value) and value not in {v.lower() for v in settings.no_hold_values}


def counts_as_held(settings: ReplySettings | None, ticket: Mapping[str, Any]) -> bool:
    """For a ticket that is read. Without the property reading goes on, but the ticket counts as
    held: nobody knows that it is not. ``None``: no hold property is configured."""
    if settings is None:
        return False
    found = is_on_hold(settings, ticket.get("properties") or {})
    if found is None:
        log.warning("hubspot did not send the hold_property: the ticket counts as on hold")
    return found is not False
