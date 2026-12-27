"""Puts a link into tickets that opens the Claude app with a chat about that ticket.

    uv run python scripts/chat_links.py --config saf.yaml TICKET_ID ...  shows what it would do
    uv run python scripts/chat_links.py --config saf.yaml --write TICKET_ID ...  writes

The link goes into the ticket field ``claude_chat_link``, which an administrator creates once. It
holds the ticket id and nothing else of the ticket. A field with another text is left alone. The
connector's own checks decide which portal may be written to. See docs/chat-link-in-the-ticket.md.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml
from saf_adapter_sdk.errors import (
    AdapterError,
    AdapterRegistryError,
    NotFoundError,
    WriteTimeoutUnknownOutcome,
)
from saf_core.config import load_config, load_configured_adapter
from saf_mcp_server.chat import chat_link

FIELD = "claude_chat_link"
OBJECTS = "/crm/v3/objects/tickets"
NO_FIELD = (
    f"the ticket field {FIELD} does not exist. Create it once in HubSpot: Settings, Properties, "
    'Ticket properties, Create property, label "Claude chat link", single-line text.'
)
NO_CHAT = "mcp.support_chat is off in this configuration; the link needs it."


async def put_link(client: Any, ticket: str, write: bool) -> str:
    """Sets the link of one ticket, unless the field already holds something."""
    path = f"{OBJECTS}/{ticket}"
    try:
        found = await client.read("GET", path, params={"properties": FIELD})
    except NotFoundError:
        return "not found"
    link, now = chat_link(ticket), found["properties"].get(FIELD)
    if now:
        return "has the link" if now == link else "CHECK: the field holds another text, not changed"
    if not write:
        return "would get the link"
    try:
        await client.write("PATCH", path, json={"properties": {FIELD: link}})
    except WriteTimeoutUnknownOutcome:
        return "not known if written: run it again"
    return "link written"


async def run(adapter: Any, tickets: Sequence[str], write: bool) -> None:
    """Prints each ticket at once: what was written stays known if a later ticket fails."""
    try:
        await adapter.client.read("GET", f"/crm/v3/properties/tickets/{FIELD}")
    except NotFoundError:
        raise SystemExit(f"Stopped: {NO_FIELD}") from None
    for ticket in tickets:
        print(f"ticket {ticket}: {await put_link(adapter.client, ticket, write)}", flush=True)


async def _connected(config: Path, tickets: Sequence[str], write: bool) -> None:
    chosen = load_config(config)
    raw = yaml.safe_load(config.read_text(encoding="utf-8")) or {}
    if (raw.get("mcp") or {}).get("support_chat") is None:  # {} switches it on without stages
        raise SystemExit(f"Stopped: {NO_CHAT}")
    adapter = load_configured_adapter(chosen)
    try:
        await run(adapter, tickets, write)
    finally:
        await adapter.aclose()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path, help="saf.yaml of the connector")
    parser.add_argument("--write", action="store_true", help="write; without it only a preview")
    parser.add_argument("tickets", nargs="+")
    args = parser.parse_args(argv)
    if not all(t.isascii() and t.isdigit() for t in args.tickets):
        parser.error("ticket ids are numbers")
    try:
        asyncio.run(_connected(args.config, args.tickets, args.write))
    except (AdapterError, AdapterRegistryError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
