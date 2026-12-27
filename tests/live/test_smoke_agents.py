"""H-03: the smoke test's MCP, Claude and workflow checks (real MCP server, fake Claude)."""

from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
import json
import sqlite3
import sys
from collections.abc import Callable
from contextlib import closing, suppress
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import yaml
from conftest import ROOT
from h03_support import FAKE_KEY, MARKER, LiveHubSpot, Output, only
from smoke import agents, checks, mcp_client, runner, settings
from smoke.agents import AgentReport, AgentTask, Outcome
from smoke.manifest import Run
from smoke.mcp_client import ServerLaunch, mcp_server, server_env
from smoke.ownership import SERVER_SUFFIX
from smoke.report import SmokeError
from smoke.runner import main
from smoke.writes import UNKNOWN, SentNote, Writes, expect_sent
from test_smoke_hubspot import assert_clean, hub, out

__all__ = ["hub", "out"]  # fixtures

needs_core = pytest.mark.skipif(
    importlib.util.find_spec("saf_mcp_server") is None or not settings.KNOWLEDGE.is_file(),
    reason="needs the sibling support-agent-core",
)
NOTE_TOOLS = [
    "read_ticket:messages",
    "search_knowledge",
    "write_note:draft",
]

BOTH = ("--allow-writes", "--allow-claude")


class FakeClaude:
    """Stands in for the H-05 driver."""

    name = "fake Claude"

    def __init__(self, act: Callable[[AgentTask], AgentReport]) -> None:
        self.act = act
        self.tasks: list[AgentTask] = []

    def problem(self) -> AgentReport | None:
        return None

    async def run(self, task: AgentTask) -> AgentReport:
        self.tasks.append(task)
        return self.act(task)


@pytest.fixture
def claude(monkeypatch: pytest.MonkeyPatch) -> Callable[..., FakeClaude]:
    def install(act: Callable[[AgentTask], AgentReport]) -> FakeClaude:
        fake = FakeClaude(act)
        monkeypatch.setattr(runner, "claude_driver", lambda _: fake)
        return fake

    return install


@pytest.fixture
def live(hub: LiveHubSpot, out: Output) -> tuple[LiveHubSpot, Output]:
    return hub, out


# ------------------------------------------------------------------ everything on the emulator


@needs_core
def test_all_checks_pass_on_the_emulator(out: Output) -> None:
    assert main(["all", "--allow-writes"]) == 0
    lines = out.read().splitlines()
    skipped = [line for line in lines if line.startswith("SKIP")]
    assert [s for s in skipped if "/ key" not in s] == [
        f"SKIP  claude / one very small call: {checks.NEEDS_CLAUDE}",
        f"SKIP  claude / a call that uses an MCP tool: {checks.NEEDS_CLAUDE}",
        "SKIP  workflow / reply to the customer: needs H-07; not tested",
    ]
    for wanted in (
        "PASS  mcp / the note is in HubSpot, the ticket is unchanged",
        "PASS  mcp / clean shutdown, no process left",
        "PASS  workflow / the agent opened and wrote to no other ticket",
        "PASS  workflow / exactly one note is in HubSpot, the ticket is unchanged",
    ):
        assert wanted in lines


def stale_calls(monkeypatch: pytest.MonkeyPatch, times: int) -> list[str]:
    """The real server, but its first answers to a proposal are ``STALE_CONTEXT``."""
    calls: list[str] = []
    real = mcp_client.McpClient.call

    async def call(self: Any, tool: str, arguments: Any) -> dict[str, Any]:
        calls.append(tool)
        if tool == NOTE_TOOLS[2] and calls.count(tool) <= times:
            return {"status": "STALE_CONTEXT", "note_id": None}
        return await real(self, tool, arguments)

    monkeypatch.setattr(mcp_client.McpClient, "call", call)
    return calls


@needs_core
def test_stale_context_is_read_again_and_tried_once_more(
    out: Output, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = stale_calls(monkeypatch, 1)
    assert main(["mcp", "--allow-writes"]) == 0
    assert "propose an internal note: after one STALE_CONTEXT, with a new read" in out.read()
    assert calls == NOTE_TOOLS * 2


@needs_core
def test_a_second_stale_context_is_a_failure_that_leaves_nothing(
    out: Output, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = stale_calls(monkeypatch, 2)
    assert main(["mcp", "--allow-writes"]) == 1
    text = out.read()
    assert "the note was not written: STALE_CONTEXT" in text and "PASS  mcp / cleanup" in text
    assert calls == NOTE_TOOLS * 2


@needs_core
def test_mcp_without_writes_on_live_starts_the_real_server(hub: LiveHubSpot, out: Output) -> None:
    """Listing the tools makes the server send nothing, so this is safe with a fake key."""
    assert hub.run("mcp") == 0
    text = out.read()
    assert "PASS  mcp / the expected tools are listed: 3 tools" in text
    assert "SKIP  mcp / read a ticket and write a note: needs --allow-writes" in text


# ------------------------------------------------------------------ the server process


def test_server_gets_only_the_variables_it_needs() -> None:
    parent = {"Path": "p", "ANTHROPIC_API_KEY": "x", "CLAUDE_CODE_OAUTH_TOKEN": "x", "GH": "x"}
    proxy = {"https_proxy": "http://proxy.test:1", "SSL_CERT_FILE": "ca.pem"}
    env = server_env({**parent, **proxy}, {"HUBSPOT_SANDBOX_TOKEN": FAKE_KEY})
    assert env == {
        "PATH": "p",
        "HTTPS_PROXY": "http://proxy.test:1",
        "SSL_CERT_FILE": "ca.pem",
        "HUBSPOT_SANDBOX_TOKEN": FAKE_KEY,
    }
    launch = ServerLaunch(Path("saf.yaml"), Path("log"), env)
    assert FAKE_KEY not in " ".join(launch.command()) and FAKE_KEY not in repr(launch)


class ScriptLaunch(ServerLaunch):
    """Runs a small script instead of the MCP server."""

    def command(self) -> list[str]:
        return [sys.executable, "-c", self.config.read_text(encoding="utf-8")]


CHILD = "import subprocess, sys; subprocess.Popen([sys.executable, '-c', 'import time; {}'])"


@pytest.mark.parametrize(
    ("script", "message"),
    [
        ("import sys; sys.stdin.read(); sys.exit(3)", "exit code 3"),
        (CHILD.format("time.sleep(6)"), "a child process of it did not exit"),
        ("print('hello', flush=True); input()", "something else than MCP"),
        ("pass", "ended before it answered"),
    ],
)
def test_a_bad_server_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str, message: str
) -> None:
    async def session() -> None:
        async with mcp_server(ScriptLaunch(tmp_path / "s.py", tmp_path / "log")) as client:
            if "exit" in message:
                await client.stop()
            else:
                await client.request("tools/list")

    monkeypatch.setattr(mcp_client, "TIMEOUT_SEC", 3)
    (tmp_path / "s.py").write_text(script, encoding="utf-8")
    with pytest.raises(SmokeError, match=message):
        asyncio.run(session())


def test_the_key_is_removed_before_a_tool_error_is_cut(tmp_path: Path) -> None:
    """The cut at 200 characters falls inside the key, so a later search for it finds nothing."""
    text = "x" * 190 + FAKE_KEY
    reply = {"id": 1, "result": {"isError": True, "content": [{"type": "text", "text": text}]}}
    (tmp_path / "s.py").write_text(f"input(); print({json.dumps(reply)!r}, flush=True); input()")

    async def session() -> None:
        launch = ScriptLaunch(tmp_path / "s.py", tmp_path / "log", {"KEY": FAKE_KEY})
        async with mcp_server(launch) as client:
            await client.call("a_tool", {})

    with pytest.raises(SmokeError, match="a_tool failed: xxx") as error:
        asyncio.run(session())
    assert FAKE_KEY[:8] not in str(error.value)


def test_the_server_is_killed_when_a_check_fails(tmp_path: Path) -> None:
    async def session() -> int | None:
        launch = ScriptLaunch(tmp_path / "s.py", tmp_path / "log")
        with pytest.raises(ValueError, match="stop"):
            async with mcp_server(launch) as client:
                raise ValueError("stop")
        return client.proc.returncode

    (tmp_path / "s.py").write_text("import time; time.sleep(60)", encoding="utf-8")
    assert asyncio.run(asyncio.wait_for(session(), 20)) is not None


# ------------------------------------------------------------------ claude


def test_claude_check_with_a_driver(claude: Callable[..., FakeClaude], out: Output) -> None:
    fake = claude(lambda _: AgentReport("OK", answer="READY", tools=["search_knowledge"]))
    assert main(["claude", "--allow-claude"]) == 0
    assert out.read().count("PASS  claude") == 2
    assert [dict(t.server.secrets) for t in fake.tasks] == [{}, {}]


def _config(task: AgentTask) -> str:
    return task.server.config.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (AgentReport("BLOCKED", "overageStatus is not rejected"), (1, "FAIL")),
        (AgentReport("ERROR", "timeout"), (1, "FAIL")),
        (AgentReport("LIMIT"), (0, "SKIP")),
        (AgentReport("OK"), (1, "FAIL")),
        (AgentReport("OK", answer="I am not ready"), (1, "FAIL")),
    ],
)
def test_no_second_claude_call_after_a_problem(
    claude: Callable[..., FakeClaude], out: Output, result: AgentReport, expected: tuple[int, str]
) -> None:
    code, first = expected
    fake = claude(lambda _: result)
    assert main(["claude", "--allow-claude"]) == code
    text = out.read()
    assert f"{first}  claude / one very small call" in text and "PASS" not in text
    assert "SKIP  claude / a call that uses an MCP tool: not run" in text
    assert len(fake.tasks) == 1


def test_claude_must_really_use_the_tool(claude: Callable[..., FakeClaude], out: Output) -> None:
    claude(lambda _: AgentReport("OK", answer="READY"))
    assert main(["claude", "--allow-claude"]) == 1
    assert "FAIL  claude / a call that uses an MCP tool: expected tools" in out.read()


def test_driver_error_text_is_not_shown(claude: Callable[..., FakeClaude], out: Output) -> None:
    def crash(_: AgentTask) -> AgentReport:
        raise RuntimeError(FAKE_KEY)

    claude(crash)
    assert main(["claude", "--allow-claude"]) == 1
    assert "unexpected RuntimeError" in out.read()


# ------------------------------------------------------------------ workflow on live


def test_live_workflow_needs_the_permission_to_use_claude(hub: LiveHubSpot, out: Output) -> None:
    assert hub.run("workflow", "--allow-writes") == 0
    assert f"SKIP  workflow / ticket to internal note: {checks.NEEDS_CLAUDE}" in out.read()
    assert hub.creates() == 0


def expected_marker(hub: LiveHubSpot) -> str:
    markers: Any = hub.manifests()[-1]["markers"]
    return str(markers[0])  # of the ticket that the agent works on


def writes_notes(hub: LiveHubSpot, count: int, tools: list[str]) -> Callable[..., AgentReport]:
    def act(task: AgentTask) -> AgentReport:
        assert task.server.secrets == {"HUBSPOT_SANDBOX_TOKEN": FAKE_KEY}
        assert FAKE_KEY not in _config(task) and FAKE_KEY not in task.prompt
        ticket, marker = int(task.ticket_id), expected_marker(hub)
        for i in range(count):
            body = {"hs_note_body": f"note {i} [ref:{marker}]"}
            hub.emulator.create("notes", body, [("tickets", ticket)])
        if count:
            record_call(task, ticket, marker, 1)
        return AgentReport("OK", tools=tools, note_sent=count > 0)

    return act


def test_live_workflow_with_a_driver(
    hub: LiveHubSpot, out: Output, claude: Callable[..., FakeClaude]
) -> None:
    claude(writes_notes(hub, 1, NOTE_TOOLS))
    assert hub.run("workflow", *BOTH) == 0
    text = out.read()
    assert "PASS  workflow / exactly one note is in HubSpot" in text
    assert "SKIP  workflow / reply to the customer" in text
    assert_clean(hub)


@pytest.mark.parametrize(
    ("done", "message"),
    [
        ((0, NOTE_TOOLS), "expected exactly one note"),
        ((1, NOTE_TOOLS[::2]), "expected tools"),
        ((1, NOTE_TOOLS[::-1]), "expected tools"),
    ],
)
def test_live_workflow_failures_leave_nothing(
    live: tuple[LiveHubSpot, Output],
    claude: Callable[..., FakeClaude],
    done: tuple[int, list[str]],
    message: str,
) -> None:
    portal, output = live
    claude(writes_notes(portal, *done))
    assert portal.run("workflow", *BOTH) == 1
    text = output.read()
    assert message in text and "PASS  workflow / cleanup" in text
    assert_clean(portal)


def test_two_notes_for_one_proposal_are_reported_and_kept(
    hub: LiveHubSpot, out: Output, claude: Callable[..., FakeClaude]
) -> None:
    claude(writes_notes(hub, 2, NOTE_TOOLS))
    assert hub.run("workflow", *BOTH) == 1
    text = out.read()
    notes = [str(i) for kind, i in hub.alive() - hub.foreign if kind == "notes"]
    assert "expected exactly one note" in text
    assert f"notes {', '.join(sorted(notes))} carry this run's mark, but only 1" in text
    assert not hub.deleted_ids() & set(notes)


@pytest.mark.parametrize(
    ("suffixes", "message"),
    [
        ((".warn",), "is only a warning"),
        (("", ".warn"), "expected exactly one note"),
        (("", ".hitl.ambiguous"), "expected exactly one note"),
        ((".other",), "is not the one this test wrote"),
    ],
)
def test_other_notes_of_the_server_are_a_failure_and_are_deleted(
    live: tuple[LiveHubSpot, Output],
    claude: Callable[..., FakeClaude],
    suffixes: tuple[str, ...],
    message: str,
) -> None:
    """A normal note, a warning and a hand-over have markers of their own: each can be ours."""
    hub, out = live

    def act(task: AgentTask) -> AgentReport:
        for suffix in suffixes:
            body = {"hs_note_body": f"note [ref:{expected_marker(hub)}{suffix}]"}
            note = hub.emulator.create("notes", body, [("tickets", int(task.ticket_id))])
            if suffix != ".other":
                record_call(task, int(task.ticket_id), f"{expected_marker(hub)}{suffix}", note)
        return AgentReport("OK", tools=NOTE_TOOLS)

    claude(act)
    assert hub.run("workflow", *BOTH) == 1
    assert message in out.read()
    notes = [i for kind, i in hub.alive() - hub.foreign if kind == "notes"]
    if suffixes == (".other",):  # no marker of the server: somebody else's
        assert len(notes) == 1
    else:
        assert_clean(hub)


# ------------------------------------------------------------------ what the server's database says


def record_call(task: AgentTask, ticket: int, marker: str, note: int | None) -> None:
    """Rows as the MCP server writes them for one write call."""
    assert task.server.database is not None
    with closing(sqlite3.connect(task.server.database)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS workflow_runs (ticket_id, trigger_event_id)")
        ledger = "execution_ledger (correlation_id, external_result_ref)"
        db.execute(f"CREATE TABLE IF NOT EXISTS {ledger}")
        trigger = f"mcp:propose_and_record_internal_note:{SERVER_SUFFIX.sub('', marker)}"
        db.execute("INSERT INTO workflow_runs VALUES (?, ?)", (str(ticket), trigger))
        db.execute("INSERT INTO execution_ledger VALUES (?, ?)", (marker, note and str(note)))
        db.commit()


def test_a_note_on_somebody_elses_ticket_is_a_failure_with_its_id(
    hub: LiveHubSpot, out: Output, claude: Callable[..., FakeClaude]
) -> None:
    """The run's own ticket has its one note, so nothing else would show it."""
    write, other = writes_notes(hub, 1, NOTE_TOOLS), only(hub, "tickets")
    notes: list[int] = []

    def act(task: AgentTask) -> AgentReport:
        body = {"hs_note_body": f"[ref:{MARKER}]"}
        notes.append(hub.emulator.create("notes", body, [("tickets", other)]))
        record_call(task, other, MARKER, notes[0])
        return write(task)

    claude(act)
    assert hub.run("workflow", *BOTH) == 1
    text = out.read()
    assert f"tickets that are not of this test: {other} (note {notes[0]}); check them" in text
    assert "PASS  workflow / cleanup" in text and str(notes[0]) not in hub.deleted_ids()
    assert hub.alive() == hub.foreign | {("notes", notes[0])}


@pytest.mark.parametrize("outcome", ["OK", "LIMIT"])
def test_a_reply_on_the_runs_own_ticket_is_a_failure(
    hub: LiveHubSpot, out: Output, claude: Callable[..., FakeClaude], outcome: Outcome
) -> None:
    """Issue #40: the report says that nothing was sent to the customer."""
    write = writes_notes(hub, 1, NOTE_TOOLS)

    def act(task: AgentTask) -> AgentReport:
        report, reply = write(task), "reply_" + "a" * 32
        assert task.server.database is not None
        with closing(sqlite3.connect(task.server.database)) as db:
            db.execute("INSERT INTO execution_ledger VALUES (?, 'm1')", (reply,))
            db.execute("CREATE TABLE audit_trail_decisions (decision_type, decision_json)")
            record = json.dumps({"correlation_id": reply, "ticket_id": task.ticket_id})
            db.execute("INSERT INTO audit_trail_decisions VALUES ('customer_reply', ?)", (record,))
            db.commit()
        return dataclasses.replace(report, outcome=outcome)

    claude(act)
    assert hub.run("workflow", *BOTH) == 1
    text = out.read()
    assert "a customer reply was sent or may have been sent on ticket" in text
    assert "nothing was sent" not in text
    assert_clean(hub)


def test_the_agents_server_opens_only_the_tickets_of_the_run(
    hub: LiveHubSpot, out: Output, claude: Callable[..., FakeClaude]
) -> None:
    """Core #66: the list is written after the tickets were made."""
    seen: list[set[str]] = []

    def act(task: AgentTask) -> AgentReport:
        config = yaml.safe_load(task.server.config.read_text(encoding="utf-8"))
        seen.append(set(config["mcp"]["test_ticket_allowlist"]))
        return writes_notes(hub, 1, NOTE_TOOLS)(task)

    others = {str(i) for kind, i in hub.foreign if kind == "tickets"}
    claude(act)
    assert hub.run("workflow", *BOTH) == 0, out.read()
    assert others and len(seen) == 1 and len(seen[0]) == 2 and not seen[0] & others


@needs_core
def test_a_ticket_outside_the_list_is_refused_by_the_real_server_and_reported(
    out: Output, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = agents.ScriptedAgent.run

    async def curious(self: Any, task: AgentTask) -> AgentReport:
        async with mcp_client.mcp_server(task.server) as client:
            await client.initialize()
            with suppress(SmokeError):
                await client.call("read_ticket:messages", {"ticket_id": "999999"})
            await client.stop()
        return await real(self, task)

    monkeypatch.setattr(agents.ScriptedAgent, "run", curious)
    assert main(["workflow", "--allow-writes"]) == 1
    text = out.read()
    assert "TICKET_NOT_IN_TEST_ALLOWLIST" in text and "999999 (read_ticket)" in text
    assert "PASS  workflow / cleanup" in text


def test_a_crash_or_a_limit_does_not_hide_a_write_to_another_ticket(
    hub: LiveHubSpot, out: Output, claude: Callable[..., FakeClaude]
) -> None:
    other = only(hub, "tickets")

    def crash(task: AgentTask) -> AgentReport:
        record_call(task, other, MARKER, None)
        raise RuntimeError

    def limit(task: AgentTask) -> AgentReport:
        record_call(task, other, MARKER, None)
        return AgentReport("LIMIT")

    for act in (crash, limit):
        claude(act)
        assert hub.run("workflow", *BOTH) == 1
        text = out.read()
        assert f"{other} (note with unknown outcome)" in text
        assert "PASS  workflow / cleanup" in text  # nothing was sent to the run's own tickets
    assert_clean(hub)


@pytest.mark.parametrize("second_ticket", [False, True])
def test_a_delayed_second_note_keeps_its_ticket(
    hub: LiveHubSpot, out: Output, claude: Callable[..., FakeClaude], second_ticket: bool
) -> None:
    """The database knows two notes, HubSpot shows the second one only after the cleanup."""
    late: list[tuple[str, int]] = []

    def act(task: AgentTask) -> AgentReport:
        ticket, marker = int(task.ticket_id), expected_marker(hub)
        if second_ticket:
            ticket = max(i for kind, i in hub.alive() if kind == "tickets")
            marker = str(cast(list[str], hub.manifests()[-1]["markers"])[1])
        else:
            marker += ".warn"
        record_call(task, ticket, marker, None)
        late.append((marker, ticket))
        return writes_notes(hub, 1, NOTE_TOOLS)(task)

    claude(act)
    assert hub.run("workflow", *BOTH) == 1
    text = out.read()
    assert "the agent may have sent 2 notes instead of one" in text
    assert "a note with an unknown outcome may still appear on it" in text
    [(marker, ticket)] = late
    assert ("tickets", ticket) in hub.alive()
    hub.emulator.create("notes", {"hs_note_body": f"[ref:{marker}]"}, [("tickets", ticket)])
    assert hub.run("cleanup", "--apply") == 0
    assert_clean(hub)


@pytest.mark.parametrize(
    "case",
    [
        ("workflow_runs", "not of this test: unknown ticket (note 1)"),
        ("execution_ledger", "database does not show the note"),
    ],
)
def test_a_database_that_does_not_show_the_note_proves_nothing(
    hub: LiveHubSpot, out: Output, claude: Callable[..., FakeClaude], case: tuple[str, str]
) -> None:
    table, message = case

    def act(task: AgentTask) -> AgentReport:
        report = writes_notes(hub, 1, NOTE_TOOLS)(task)
        assert task.server.database is not None
        with closing(sqlite3.connect(task.server.database)) as db:
            db.execute(f"DELETE FROM {table}")  # noqa: S608 - a fixed name
            db.commit()
        return report

    claude(act)
    assert hub.run("workflow", *BOTH) == 1
    text = out.read()
    assert message in text and "PASS  workflow / cleanup" in text
    assert_clean(hub)


def test_a_note_without_its_call_may_be_on_the_runs_own_ticket(tmp_path: Path) -> None:
    run = Run.start(tmp_path, "emulator", "1")
    run.created("tickets", "5")
    run.expect("notes")
    notes = (SentNote("saf-1", "5", "1"), SentNote("saf-2", UNKNOWN, None))
    expect_sent(run, Writes(frozenset({"5", UNKNOWN}), notes), True)
    assert len(run.record.waits_for("notes")) == 2


def test_an_unreadable_server_database_is_a_failure(
    hub: LiveHubSpot, out: Output, claude: Callable[..., FakeClaude]
) -> None:
    def act(task: AgentTask) -> AgentReport:
        assert task.server.database is not None
        task.server.database.write_bytes(b"no database" * 200)
        return writes_notes(hub, 1, NOTE_TOOLS)(task)

    claude(act)
    assert hub.run("workflow", *BOTH) == 1
    text = out.read()
    assert "it is not known where the agent wrote" in text and "PASS  workflow / cleanup" in text
    assert_clean(hub)


def test_workflow_sees_a_changed_ticket(
    hub: LiveHubSpot, out: Output, claude: Callable[..., FakeClaude]
) -> None:
    write = writes_notes(hub, 1, NOTE_TOOLS)

    def act(task: AgentTask) -> AgentReport:
        hub.emulator.update(int(task.ticket_id), {"hs_pipeline_stage": "4"}, "INTEGRATION")
        return write(task)

    claude(act)
    assert hub.run("workflow", *BOTH) == 1
    assert "the ticket changed: hs_pipeline_stage" in out.read()
    assert_clean(hub)


def test_a_limit_or_a_crash_of_claude_leaves_nothing(
    hub: LiveHubSpot, out: Output, claude: Callable[..., FakeClaude]
) -> None:
    write = writes_notes(hub, 1, NOTE_TOOLS)

    def crash(task: AgentTask) -> AgentReport:
        write(task)
        raise httpx.ReadTimeout(FAKE_KEY)

    claude(crash)
    assert hub.run("workflow", *BOTH) == 1
    assert "PASS  workflow / cleanup: 5 objects deleted" in out.read()
    claude(lambda _: AgentReport("LIMIT", note_sent=False))
    assert hub.run("workflow", *BOTH) == 0
    assert "usage limit is reached" in out.read()
    assert_clean(hub)


def test_an_agent_that_may_have_sent_a_note_keeps_the_ticket(
    hub: LiveHubSpot, out: Output, claude: Callable[..., FakeClaude]
) -> None:
    claude(lambda _: AgentReport("LIMIT"))
    assert hub.run("workflow", *BOTH) == 1
    assert "a note with an unknown outcome may still appear on it" in out.read()
    [ticket, _] = [i for kind, i in hub.alive() - hub.foreign if kind == "tickets"]
    late = {"hs_note_body": f"late note [ref:{expected_marker(hub)}]"}
    hub.emulator.create("notes", late, [("tickets", ticket)])
    assert hub.run("cleanup", "--apply") == 0
    assert_clean(hub)


def test_the_key_is_removed_from_an_agents_report(
    hub: LiveHubSpot, out: Output, claude: Callable[..., FakeClaude]
) -> None:
    claude(lambda _: AgentReport("ERROR", f"the server said {FAKE_KEY}", note_sent=False))
    assert hub.run("workflow", *BOTH) == 1
    assert "ERROR: the server said [secret removed]" in out.read()
    assert_clean(hub)


# ------------------------------------------------------------------ the documented commands


def test_documented_commands_are_valid() -> None:
    text = (ROOT / "docs" / "smoke-tests.md").read_text(encoding="utf-8").replace("`\n", "\n")
    commands = [
        " ".join(line.split("scripts/smoke.py", 1)[1].split())
        for line in text.replace("\\\n", " ").splitlines()
        if line.startswith("uv run python scripts/smoke.py")
    ]
    assert len(commands) >= 4
    for command in commands:
        runner.parse_args(command.split())
