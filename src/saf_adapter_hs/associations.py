"""Where HubSpot lists the objects associated with one object."""

from __future__ import annotations

#: The dated version of HubSpot's API that replaces v4. Its support ends too: see
#: "Versions of HubSpot's API" in docs/hubspot-connector.md.
VERSION = "2026-09"


def associations_path(kind: str, object_id: str, to: str) -> str:
    """The list of all ``to`` objects of one object: paged, at most 500 on a page."""
    return f"/crm/objects/{VERSION}/{kind}/{object_id}/associations/{to}"
