"""The four checks: hubspot, mcp, claude, workflow."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import suppress
from dataclasses import dataclass, field, replace
from typing import Any

from saf_adapter_hs.emulator.server import HubSpotEmulator

from .agents import (
    KNOWLEDGE_QUERY,
    AgentDriver,
    AgentReport,
    AgentTask,
    ScriptedAgent,
    note_arguments,
)
from .cleanup import LATER, Cleaner
from .keys import Key
from .manifest import Run
from .mcp_client import EXPECTED_TOOLS, McpClient, mcp_server
from .portal import (
    TICKET_TITLE,
    NoteView,
    Portal,
    check_links,
    first_ticket,
    note_marker,
    second_ticket,
)
from .report import Abort, Report, SmokeError, explain
from .settings import Options, server_launch
from .writes import expect_sent, no_replies, only_one_sent, only_own_tickets, read_writes

READY = "READY"
NEEDS_WRITES = "needs --allow-writes"
NEEDS_CLAUDE = "needs --allow-claude (uses the Claude subscription)"
#: Read access: what is read, and the scope to name when HubSpot answers 403.
READS = {
    "tickets": "crm.objects.tickets.read",
    "contacts": "crm.objects.contacts.read",
    "companies": "crm.objects.companies.read",
    "deals": "crm.objects.deals.read",
    "emails": "sales-email-read",
    "notes": "crm.objects.contacts.read or another CRM object read scope",
}
OWNERS_SCOPE = "crm.objects.owners.read"
#: Without these a test could not prove that its cleanup worked.
NEEDED_FOR_WRITES = ("tickets", "contacts", "companies", "notes")
COUNTED = ("tickets", "contacts", "companies", "deals", "notes")
NOTE_TOOLS = (
    "read_ticket:messages",
    "search_knowledge",
    "write_note:draft",
)
#: The MCP server's answers that say for certain that it sent no note.
NOTHING_WRITTEN = ("REJECTED", "BLOCKED", "STALE_CONTEXT")
WORKFLOW_PROMPT = (
    "Work on helpdesk ticket {ticket_id}. Read it with read_ticket, look for a "
    "matching article with search_knowledge, then record exactly one internal note with "
    "write_note, kind draft: a draft with a short reply for staff review that uses only "
    "facts from the ticket and the articles, and cited_kb_ids. If the tool rejects the proposal or "
    "says the context is stale, follow its next_step. Use no other tool that writes."
)


RECYCLE_BIN = (
    "Deleted records are in HubSpot's recycle bin and can be restored there for a time. "
    "These tests create no conversation thread."
)


@dataclass
class Context:
    options: Options
    report: Report
    claude: AgentDriver | None = None
    key: Key | None = None
    connection: Portal | None = None
    #: Result of the read checks per object type, once they ran.
    readable: dict[str, bool] = field(default_factory=dict)

    @property
    def portal(self) -> Portal:
        assert self.connection is not None
        return self.connection


# ------------------------------------------------------------------ writes always end in cleanup


async def with_cleanup(ctx: Context, check: str, body: Callable[[Run], Awaitable[None]]) -> None:
    """Runs a writing test; whatever happens to it, deletes what it created and proves it."""
    try:
        before = await _totals(ctx, check)
    except Abort:
        return  # nothing was created yet
    run = Run.start(ctx.options.state, ctx.options.backend, ctx.portal.portal_id)
    try:
        async with asyncio.timeout(ctx.options.time_limit):
            await body(run)
    except Abort:
        pass  # the failing step is reported
    except TimeoutError:
        ctx.report.failed(check, "time limit", f"stopped after {ctx.options.time_limit:.0f} s")
    except Exception as exc:
        ctx.report.failed(check, "run", f"unexpected {type(exc).__name__}")
    finally:  # also after Ctrl+C, which cancels this task once
        await _to_the_end(remove(ctx, check, run))
    with suppress(Abort):
        await _compare_totals(ctx, check, before)


async def _to_the_end(work: Coroutine[Any, Any, object]) -> None:
    """A first Ctrl+C during the cleanup does not stop it (a second one does)."""
    task = asyncio.ensure_future(work)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


async def remove(ctx: Context, check: str, run: Run, *, later: bool = False) -> None:
    cleaner = Cleaner(ctx.portal, run, later=later)
    problems = await cleaner.clean()
    for text in cleaner.notes:
        ctx.report.note(text)
    if cleaner.removed and ctx.options.live:
        ctx.report.note(RECYCLE_BIN)
    counts = f"{cleaner.removed} objects deleted, each confirmed gone by its id"
    if cleaner.gone:
        counts += f"; {cleaner.gone} were already gone"
    if not problems:
        ctx.report.passed(check, "cleanup", f"{counts}. {LATER}")
        return
    left = ", ".join(e.label for e in run.record.left()) or "none known"
    text = f"{'; '.join(problems)}. Not confirmed gone: {left}. {counts}. Manifest: {run.path}"
    ctx.report.failed(check, "cleanup", text)


async def _totals(ctx: Context, check: str) -> dict[str, int]:
    with ctx.report.step(check, "count the portal's objects before the test"):
        return {
            kind: await ctx.portal.total(kind) for kind in COUNTED if ctx.readable.get(kind, True)
        }


async def _compare_totals(ctx: Context, check: str, before: dict[str, int]) -> None:
    """An extra check: other people may change the portal, so a difference is not a FAIL."""
    name = "same totals as before the test"
    changed = ""
    for attempt in range(ctx.portal.retry.attempts):
        if attempt:
            await asyncio.sleep(ctx.portal.retry.delay)
        try:
            after = {kind: await ctx.portal.total(kind) for kind in before}
        except Exception:
            ctx.report.skipped(check, name, "the totals could not be read again")
            return
        changed = ", ".join(f"{k} {before[k]} -> {n}" for k, n in after.items() if n != before[k])
        if not changed:
            ctx.report.passed(check, name)
            return
    reason = f"not conclusive ({changed}): someone else changed the portal, or search is behind"
    ctx.report.skipped(check, name, reason)


async def writes_possible(ctx: Context, check: str, name: str) -> bool:
    if not ctx.options.allow_writes:
        ctx.report.skipped(check, name, NEEDS_WRITES)
        return False
    if not ctx.readable:
        await read_access(ctx, check)
    missing = [k for k in NEEDED_FOR_WRITES if not ctx.readable[k]]
    if missing:
        reason = f"cannot read {', '.join(missing)}, so a cleanup could not be proven"
        ctx.report.skipped(check, name, reason)
    return not missing


# ------------------------------------------------------------------ 1. hubspot


async def read_access(ctx: Context, check: str) -> None:
    for kind, scope in READS.items():
        ctx.readable[kind] = False
        with suppress(Abort), ctx.report.step(check, f"read {kind}", scope):
            await ctx.portal.total(kind)
            ctx.readable[kind] = True


async def check_hubspot(ctx: Context) -> None:
    check = "hubspot"
    await read_access(ctx, check)
    with suppress(Abort), ctx.report.step(check, "read owners", OWNERS_SCOPE):
        await ctx.portal.client.read("GET", "/crm/v3/owners", params={"limit": 1})
    with suppress(Abort), ctx.report.step(check, "read ticket pipelines", READS["tickets"]):
        await _configured_pipeline(ctx.portal)
    if await writes_possible(ctx, check, "write, read back and delete"):
        await with_cleanup(ctx, check, lambda run: _customer_records(ctx, check, run))


async def _configured_pipeline(portal: Portal) -> None:
    data = await portal.client.read("GET", "/crm/v3/pipelines/tickets")
    stages = {
        str(p["id"]): {str(s["id"]) for s in p.get("stages") or []}
        for p in (data or {}).get("results") or []
    }
    mapping = portal.backend.sandbox.pipeline_mapping
    if mapping.default_stage_id not in stages.get(mapping.default_pipeline_id, set()):
        raise SmokeError("the configured default_pipeline_id / default_stage_id do not exist")


async def _customer_records(ctx: Context, check: str, run: Run) -> None:
    ticket_id = await intake(ctx, check, run)
    portal, text = ctx.portal, "Synthetic internal note of the smoke test."
    with ctx.report.step(check, "add an internal note and read it back"):
        note_id = await portal.add_note(run, ticket_id, text)
        await only_note(portal, ticket_id, note_marker(run.record.run_id), note_id)
    with ctx.report.step(check, "the cleanup's search finds the test tickets"):
        await Cleaner(portal, run).check_search()


async def intake(ctx: Context, check: str, run: Run) -> str:
    """A real intake: customer records and their links; the same customer writes twice."""
    with ctx.report.step(check, "create company, contact and ticket through the API"):
        made = await first_ticket(ctx.portal, run)
        fields = await ctx.portal.ticket_fields(made.ticket_id)
        if fields["subject"] != f"{run.record.tag} {TICKET_TITLE}":
            raise SmokeError("the ticket's subject is not what was sent")
    with ctx.report.step(check, "company, contact and ticket are linked"):
        await check_links(ctx.portal, made)
    with ctx.report.step(check, "a second ticket from the same email reuses the contact"):
        await second_ticket(ctx.portal, run, made)
    return made.ticket_id


async def only_note(portal: Portal, ticket_id: str, marker: str, note_id: str = "") -> NoteView:
    """The one note with exactly this marker, and no other note."""
    notes = await portal.notes(ticket_id)
    if len(notes) != 1:
        raise SmokeError(f"expected exactly one note on ticket {ticket_id}, found {len(notes)}")
    if notes[0].correlation_id == f"{marker}.warn":
        raise SmokeError(f"note {notes[0].id} is only a warning: the policy asks for a human")
    if notes[0].correlation_id != marker or note_id not in ("", notes[0].id):
        raise SmokeError(f"note {notes[0].id} is not the one this test wrote")
    return notes[0]


# ------------------------------------------------------------------ 2. mcp


async def check_mcp(ctx: Context) -> None:
    check = "mcp"
    launch = server_launch(ctx.options, check, ctx.key, ())
    try:
        async with mcp_server(launch) as client:
            with ctx.report.step(check, "start the server and initialise") as detail:
                detail.text = await client.initialize()
            with ctx.report.step(check, "the expected tools are listed") as detail:
                tools = await client.tools()
                if tools != EXPECTED_TOOLS:
                    raise SmokeError(f"different tools: {sorted(tools ^ EXPECTED_TOOLS)}")
                detail.text = f"{len(tools)} tools"
            with ctx.report.step(check, "clean shutdown, no process left"):
                await client.stop()
    except Abort:
        return
    if await writes_possible(ctx, check, "read a ticket and write a note"):
        await with_cleanup(ctx, check, lambda run: _note_over_mcp(ctx, run))


async def _note_over_mcp(ctx: Context, run: Run) -> None:
    check, portal = "mcp", ctx.portal
    with ctx.report.step(check, "create company, contact and ticket through the API"):
        ticket_id = (await first_ticket(portal, run)).ticket_id
        before = await portal.ticket_fields(ticket_id)
    launch = server_launch(ctx.options, check, ctx.key, [ticket_id])
    async with mcp_server(launch) as client:  # ends before the cleanup starts, always
        await client.initialize()
        marker, note_id = await _propose(ctx, client, run, ticket_id)
        with ctx.report.step(check, "clean shutdown after the write"):
            await client.stop()
    with ctx.report.step(check, "the note is in HubSpot, the ticket is unchanged"):
        await only_note(portal, ticket_id, marker, note_id)
        await _unchanged(portal, ticket_id, before)


async def _propose(ctx: Context, client: McpClient, run: Run, ticket_id: str) -> tuple[str, str]:
    """The note's marker and id."""
    check = "mcp"
    with ctx.report.step(check, "read the ticket with a tool"):
        bundle = await _bundle(client, ticket_id)
    with ctx.report.step(check, "propose an internal note") as detail:
        written = await _write(client, run, bundle)
        if written["status"] == "STALE_CONTEXT":  # HubSpot still worked on the new ticket
            detail.text = "after one STALE_CONTEXT, with a new read"
            bundle = await _bundle(client, ticket_id)
            written = await _write(client, run, bundle)
        if written["status"] != "WRITTEN" or not written["note_id"]:
            raise SmokeError(f"the note was not written: {written['status']}")
        run.created("notes", str(written["note_id"]))
    return str(bundle["correlation_id"]), str(written["note_id"])


async def _bundle(client: McpClient, ticket_id: str) -> dict[str, Any]:
    bundle = await client.call("read_ticket:messages", {"ticket_id": ticket_id})
    if TICKET_TITLE not in bundle["subject"]:
        raise SmokeError("the tool returned another subject")
    return bundle


async def _write(client: McpClient, run: Run, bundle: dict[str, Any]) -> dict[str, Any]:
    """One proposal; the manifest knows before it is sent that there may be a note."""
    marker = str(bundle["correlation_id"])
    hits = await client.call("search_knowledge", {"query": KNOWLEDGE_QUERY})
    arguments = note_arguments(str(bundle["ticket_id"]), marker, hits["results"])
    run.expect_marker(marker)
    run.expect("notes")
    written = await client.call("write_note:draft", arguments)
    if written["status"] in NOTHING_WRITTEN:
        run.not_created("notes")
    return written


async def _unchanged(portal: Portal, ticket_id: str, before: dict[str, str | None]) -> None:
    after = await portal.ticket_fields(ticket_id)
    changed = [name for name in before if before[name] != after[name]]
    if changed:
        raise SmokeError(f"the ticket changed: {', '.join(changed)}")


# ------------------------------------------------------------------ 3. claude


def accept(report: AgentReport, needed: tuple[str, ...]) -> None:
    """The agent finished and used the tools, in this order."""
    if report.outcome != "OK":
        raise SmokeError(f"{report.outcome}: {report.detail or 'no detail'}")
    remaining = iter(report.tools)
    if not all(tool in remaining for tool in needed):
        raise SmokeError(f"expected tools {list(needed)}, used {report.tools}")


async def check_claude(ctx: Context) -> None:
    """Uses its own empty emulator: this check never touches HubSpot."""
    check, tiny, tool = "claude", "one very small call", "a call that uses an MCP tool"
    if ctx.claude is None:
        ctx.report.skipped(check, tiny, NEEDS_CLAUDE)
        ctx.report.skipped(check, tool, NEEDS_CLAUDE)
        return
    work = ctx.options.work / "claude"
    work.mkdir(exist_ok=True)
    HubSpotEmulator(db_path=work / "emulator.sqlite").db.close()
    server = server_launch(replace(ctx.options, backend="emulator", work=work), check, None, ())
    first = AgentTask(
        f"This is a connection test. Use no tool of the server. Give the final answer with the "
        f"outcome answered and exactly {READY} as the summary.",
        server,
        max_turns=4,
        timeout=120,
    )
    second = AgentTask(
        f"Call search_knowledge once with the query {KNOWLEDGE_QUERY!r}. Then give the "
        "final answer with the outcome answered and the id of the first article as the summary.",
        server,
        max_turns=6,
        timeout=180,
    )
    if await _claude_call(ctx, tiny, first, ()):
        await _claude_call(ctx, tool, second, ("search_knowledge",))
    else:
        ctx.report.skipped(check, tool, "not run: the call before it did not pass")


def _says_ready(answer: str) -> bool:
    return answer.strip(" \n.!\"'*`").upper() == READY


def _any_answer(answer: str) -> bool:
    return bool(answer.strip())


async def _claude_call(ctx: Context, name: str, task: AgentTask, needed: tuple[str, ...]) -> bool:
    assert ctx.claude is not None
    result = await run_agent(ctx, ("claude", name), ctx.claude, task)
    if result is None or not_tested(ctx, ("claude", name), result):
        return False
    with suppress(Abort), ctx.report.step("claude", name) as detail:
        accept(result, needed)
        expected = _any_answer if needed else _says_ready
        if not expected(result.answer):
            raise SmokeError("Claude did not give the answer it was asked for")
        detail.text = _session(result)
        return True
    return False


async def run_agent(
    ctx: Context, step: tuple[str, str], agent: AgentDriver, task: AgentTask
) -> AgentReport | None:
    """The agent's report; ``None`` when it raised (already reported)."""
    try:
        return await agent.run(task)
    except Exception as exc:
        ctx.report.failed(*step, explain(exc))
        return None


def _session(result: AgentReport) -> str:
    used = f"tools used: {', '.join(result.tools) or 'none'}"
    return f"{used}; {result.usage}" if result.usage else used


def not_tested(ctx: Context, step: tuple[str, str], result: AgentReport) -> bool:
    """No sign-in or no usage left is not a failure, but nothing was tested either. A guard that
    refused (``BLOCKED``) is a FAIL: a person has to look at it."""
    if result.outcome == "BLOCKED":
        ctx.report.failed(*step, f"BLOCKED by a guard: {result.detail or 'no detail'}")
    elif result.outcome == "LIMIT":
        reason = f"the Claude subscription's usage limit is reached. {result.detail}".strip()
        ctx.report.skipped(*step, reason)
    elif result.outcome == "MISSING":
        ctx.report.skipped(*step, f"no Claude sign-in: {result.detail}")
    return result.outcome in ("BLOCKED", "LIMIT", "MISSING")


# ------------------------------------------------------------------ 4. workflow


async def check_workflow(ctx: Context) -> None:
    check, name = "workflow", "ticket to internal note"
    agent = ctx.claude or (None if ctx.options.live else ScriptedAgent())
    if agent is None:
        ctx.report.skipped(check, name, NEEDS_CLAUDE)
    elif await writes_possible(ctx, check, name):
        problem = agent.problem()  # before anything is created
        if problem is None or not not_tested(ctx, (check, name), problem):
            await with_cleanup(ctx, check, lambda run: _workflow(ctx, agent, run))
    # EXTENSION POINT (H-07): approve a reply, send it to the imitated customer once, read it back
    # and let the customer answer. Until then ``_workflow`` fails when a reply was sent.
    ctx.report.skipped(check, "reply to the customer", "needs H-07; not tested")


async def server_marker(portal: Portal, ticket_id: str) -> str:
    """The correlation id that the MCP server gives its note on this ticket."""
    from saf_mcp_server.service import correlation_id_for_ticket, last_message_hash

    bundle = await portal.adapter.get_ticket_bundle(ticket_id)
    return correlation_id_for_ticket(ticket_id, last_message_hash(bundle))


async def _expect_markers(portal: Portal, run: Run) -> dict[str, str]:
    """Every ticket of the run and the marker of a note on it: the agent may take a wrong one."""
    markers = {e.id: await server_marker(portal, e.id) for e in run.record.left("tickets")}
    for marker in markers.values():
        run.expect_marker(marker)
    return markers


async def _workflow(ctx: Context, agent: AgentDriver, run: Run) -> None:
    check, portal = "workflow", ctx.portal
    ticket_id = await intake(ctx, check, run)
    with ctx.report.step(check, "read the ticket before the agent works"):
        before = await portal.ticket_fields(ticket_id)
        marker = (await _expect_markers(portal, run))[ticket_id]
    tickets = [e.id for e in run.record.left("tickets")]
    server = server_launch(ctx.options, check, ctx.key, tickets)
    task = AgentTask(WORKFLOW_PROMPT.format(ticket_id=ticket_id), server, ticket_id)
    name = f"the agent reads, searches and records a note: {agent.name}"
    run.expect("notes")
    result = await run_agent(ctx, (check, name), agent, task)
    with ctx.report.step(check, "the agent opened and wrote to no other ticket"):
        writes = read_writes(server.database)
        expect_sent(run, writes, result is None or result.note_sent)
        only_own_tickets(run, writes)
    with ctx.report.step(check, "the agent sent no customer reply"):
        no_replies(writes)
    if result is None or not_tested(ctx, (check, name), result):
        return
    with ctx.report.step(check, name) as detail:
        accept(result, NOTE_TOOLS)
        detail.text = _session(result)
    with ctx.report.step(check, "exactly one note is in HubSpot, the ticket is unchanged"):
        run.created("notes", (await only_note(portal, ticket_id, marker)).id)
        only_one_sent(writes, ticket_id)
        await _unchanged(portal, ticket_id, before)
