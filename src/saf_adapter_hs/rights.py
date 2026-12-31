"""The rights of a HubSpot key: which request needs which one.

HubSpot refuses with 403 ``MISSING_SCOPES`` and lists every right that would do, often dozens
(seen on a test portal, 2026-12-31). A person needs one name, so it is chosen here.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping

import httpx

READ_TICKETS = "crm.objects.tickets.read"
WRITE_TICKETS = "crm.objects.tickets.write"
SEND = "conversations.write"
_READ = "crm.objects.{}.read"
#: Start of the path -> the right for reading it.
READING: tuple[tuple[str, str], ...] = (
    ("/crm/v3/objects/tickets", READ_TICKETS),
    ("/crm/v3/objects/notes", READ_TICKETS),
    ("/crm/v3/pipelines/tickets", READ_TICKETS),
    ("/crm/v3/properties/tickets", READ_TICKETS),
    ("/crm/v3/objects/contacts", _READ.format("contacts")),
    ("/crm/v3/objects/companies", _READ.format("companies")),
    ("/crm/v3/objects/deals", _READ.format("deals")),
    ("/crm/v3/objects/emails", "sales-email-read"),
    ("/crm/v3/owners", _READ.format("owners")),
    ("/conversations/v3/conversations/", "conversations.read"),
)
_IS_SEARCH = re.compile(r"/(search|batch/read)$")


def right_for(method: str, path: str) -> str | None:
    """``None``: every key may do it, for example ask for the account."""
    if method != "GET" and not _IS_SEARCH.search(path):
        if path.startswith("/conversations/"):
            return SEND
        # A key that may change tickets may also write notes on them.
        return WRITE_TICKETS if re.match(r"/crm/v3/objects/(tickets|notes)", path) else None
    return next((right for start, right in READING if path.startswith(start)), None)


def missing_right(
    request: httpx.Request, path: str, rights: Mapping[str, frozenset[str]]
) -> httpx.Response | None:
    """What HubSpot answers when the key lacks the right. For the emulator."""
    key = request.headers.get("Authorization", "").removeprefix("Bearer ")
    needed = right_for(request.method, path)
    if key not in rights or needed is None or needed in rights[key]:
        return None
    body = {
        "status": "error",
        "category": "MISSING_SCOPES",
        "message": "This app hasn't been granted all required scopes to make this call.",
        "errors": [{"message": "One or more", "context": {"requiredGranularScopes": [needed]}}],
    }
    return httpx.Response(403, content=json.dumps(body))
