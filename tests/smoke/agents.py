"""Who works on the ticket: the scripted stand-in, or Claude (claude.py).

There is one Claude driver in this repository, that of the end-to-end suite,
with its paid-usage guards.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

from .mcp_client import ServerLaunch, mcp_server

KNOWLEDGE_QUERY = "cannot connect to the database server: host, port, firewall, DNS"
#: ``LIMIT``: the subscription's usage limit or our own ceiling is reached. ``MISSING``: there is no
#: sign-in. ``BLOCKED``: a guard refused, or the billing state could not be verified.
Outcome = Literal["OK", "LIMIT", "MISSING", "BLOCKED", "ERROR"]


@dataclass(frozen=True)
class AgentTask:
    prompt: str
    server: ServerLaunch
    ticket_id: str = ""
    max_turns: int = 25
    timeout: float = 420.0  # seconds; ends before the write test's own time limit


@dataclass
class AgentReport:
    outcome: Outcome
    detail: str = ""
    answer: str = ""
    #: MCP tools that answered without an error, in order, without the ``mcp__saf__`` prefix.
    tools: list[str] = field(default_factory=list)
    #: ``False`` only when the agent certainly never asked a tool to write a note. ``True`` keeps
    #: the ticket until it is known whether there is a note.
    note_sent: bool = True
    #: What the session used, for the output.
    usage: str = ""


class AgentDriver(Protocol):
    """``run`` returns (or raises) only when the agent and its MCP server have ended: nothing may
    write while the cleanup runs."""

    @property
    def name(self) -> str: ...

    def problem(self) -> AgentReport | None:
        """Why no session may start now; asked before anything is created in HubSpot."""

    async def run(self, task: AgentTask) -> AgentReport: ...


class ScriptedAgent:
    """Does what Claude is asked to do, without a model: read, search, record one note."""

    name = "scripted stand-in (no model)"

    def problem(self) -> None:
        return None

    async def run(self, task: AgentTask) -> AgentReport:
        report = AgentReport("OK", note_sent=False)
        async with mcp_server(task.server) as client:
            await client.initialize()
            ticket = {"ticket_id": task.ticket_id}
            bundle = await client.call("read_ticket:messages", ticket)
            report.tools.append("read_ticket:messages")
            hits = await client.call("search_knowledge", {"query": KNOWLEDGE_QUERY})
            report.tools.append("search_knowledge")
            arguments = note_arguments(task.ticket_id, bundle["correlation_id"], hits["results"])
            report.note_sent = True
            written = await client.call("write_note:draft", arguments)
            report.tools.append("write_note:draft")
            await client.stop()
        report.answer = str(written["status"])
        return report


def note_arguments(
    ticket_id: str, correlation_id: str, articles: list[dict[str, object]]
) -> dict[str, object]:
    """A proposal that holds only facts from the ticket and the articles that were found."""
    draft = {
        "text": "Please check the host, port, firewall and DNS settings.",
        "cited_kb_ids": [a["kb_id"] for a in articles[:1]],
    }
    return {
        "ticket_id": ticket_id,
        "correlation_id": correlation_id,
        "content": {"draft": draft},
    }
