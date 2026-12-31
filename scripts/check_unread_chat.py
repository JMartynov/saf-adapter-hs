"""Can a key without the right to read conversations see that a ticket has one?

    uv run python scripts/check_unread_chat.py --env FILE --portal TEST_PORTAL_ID TICKET_ID ...

Only reads, and only on the test portal: HUBSPOT_PORTAL_ID in the ``.env`` FILE must name the same
portal (nothing else is taken from the file), else it stops before it asks for the key. The key is
typed with hidden input and kept in this process only. Prints yes or no, never a text, an id of a
conversation or the key.
See docs/unread-chat-check.md.
"""

from __future__ import annotations

import argparse
import getpass
import logging
import re
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

import httpx

BASE_URL = "https://api.hubapi.com"
PORTAL_VAR = "HUBSPOT_PORTAL_ID"
PROPERTY = "hs_conversations_originating_thread_id"
#: HubSpot's association types: ticket to thread, ticket to conversation.
TYPES = (32, 278)
TICKETS = "crm.objects.tickets.read"
ALLOWED = {TICKETS, "oauth"}
_KEY = re.compile(r"[!-~]{8,}")
_ID = re.compile(r"\d{1,20}")


class CheckError(Exception):
    """A refusal; the message never holds the key or an answer of HubSpot."""


def configured_portal(file: Path) -> str:
    """The one line of the file that is needed; the keys in it are never kept."""
    try:
        with file.open(encoding="utf-8-sig") as lines:
            named = [line.partition("=")[2] for line in lines if line.startswith(f"{PORTAL_VAR}=")]
    except (OSError, UnicodeDecodeError):
        return ""
    return named[-1].strip().strip("\"'") if named else ""


def _json(response: httpx.Response, what: str) -> dict[str, object]:
    if response.status_code != 200:
        raise CheckError(f"{what}: HubSpot answered HTTP {response.status_code}")
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise CheckError(f"{what}: HubSpot's answer cannot be read")
    return data


def check_key(http: httpx.Client, key: str, portal: str) -> None:
    """The key belongs to the test portal and may read tickets, and nothing else."""
    answer = http.post("/oauth/v2/private-apps/get/access-token-info", json={"tokenKey": key})
    data = _json(answer, "the key")
    if str(data.get("hubId")) != portal:
        raise CheckError("the key does not belong to the portal that you named")
    listed = data.get("scopes")
    scopes = {str(scope) for scope in listed} if isinstance(listed, list) else set()
    if TICKETS not in scopes:
        raise CheckError(f"the key lacks {TICKETS}")
    if more := sorted(scopes - ALLOWED):
        raise CheckError(f"the key has more rights than {TICKETS}: {', '.join(more)}")


def property_visible(http: httpx.Client, ticket: str) -> str:
    answer = http.get(f"/crm/v3/objects/tickets/{ticket}", params={"properties": PROPERTY})
    if answer.status_code == 404:
        raise CheckError("a ticket was not found: compare the ids")
    properties = _json(answer, "the ticket").get("properties")
    value = properties.get(PROPERTY) if isinstance(properties, dict) else None
    return "yes" if value else "no"


def associations_visible(http: httpx.Client, ticket: str) -> dict[int, str]:
    path = f"/crm/objects/2026-09/tickets/{ticket}/associations/conversations"
    answer = http.get(path, params={"limit": "500"})
    if answer.status_code in (401, 403):
        return dict.fromkeys(TYPES, "no, refused")
    found: set[object] = set()
    results = _json(answer, "the associations").get("results")
    for item in results if isinstance(results, list) else []:
        found |= {kind.get("typeId") for kind in item.get("associationTypes", [])}
    return {number: "yes" if number in found else "no" for number in TYPES}


def run(http: httpx.Client, key: str, portal: str, tickets: Sequence[str]) -> list[str]:
    check_key(http, key, portal)
    lines = []
    for ticket in tickets:
        seen = "; ".join(
            f"association {number}: {answer}"
            for number, answer in associations_visible(http, ticket).items()
        )
        lines.append(f"ticket {ticket}: property: {property_visible(http, ticket)}; {seen}")
    return lines


def main(
    argv: Sequence[str] | None = None,
    ask: Callable[[str], str] = getpass.getpass,
    transport: httpx.BaseTransport | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portal", required=True, help="id of the test portal")
    parser.add_argument("--env", required=True, type=Path, help=f".env file with {PORTAL_VAR}")
    parser.add_argument("tickets", nargs="+")
    args = parser.parse_args(argv)
    if not all(_ID.fullmatch(value) for value in (args.portal, *args.tickets)):
        parser.error("portal and tickets are numbers")
    if configured_portal(args.env) != args.portal:
        print(
            f"Stopped: {PORTAL_VAR} in the --env file does not name this portal. It holds the "
            "test portal of your configuration. Nothing was asked.",
            file=sys.stderr,
        )
        return 1
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    key = ask("Temporary key (input hidden, kept in this process only): ").strip()
    if not _KEY.fullmatch(key):
        print("Stopped: that is not a key. Nothing was asked.", file=sys.stderr)
        return 1
    headers = {"Authorization": f"Bearer {key}"}
    try:
        with httpx.Client(
            base_url=BASE_URL,
            headers=headers,
            timeout=20,
            transport=transport,
            verify=httpx.create_ssl_context(),
            trust_env=False,  # a proxy from the environment would see where the key goes
        ) as http:
            print("\n".join(run(http, key, args.portal, args.tickets)))
    except CheckError as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 1
    except httpx.HTTPError as exc:
        print(f"Stopped: no answer from HubSpot ({type(exc).__name__})", file=sys.stderr)
        return 1
    print("Done. Delete the key in HubSpot, or keep it as docs/unread-chat-check.md, part 4, says.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
