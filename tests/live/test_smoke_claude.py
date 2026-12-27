"""H-03: the smoke tests with the real H-05 driver, the real Claude Code CLI and the real MCP
server, against a fake Messages API on 127.0.0.1. No model is called and no token is read."""

from __future__ import annotations

import asyncio
import itertools
import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from h03_support import FAKE_KEY, LiveHubSpot, Output
from saf_testkit import driver, policy, steps
from saf_testkit.fake_api import OVERAGE_ALLOWED, SAFE_HEADERS, FakeApi, running
from saf_testkit.models import AgentTrace, Billing
from saf_testkit.samples import FAKE_TOKEN
from smoke import checks, runner
from smoke.agents import AgentTask
from smoke.claude import GuardedClaude, _report, notes_possible
from smoke.mcp_client import ServerLaunch
from smoke.runner import main
from test_driver import needs_cli
from test_smoke_agents import NOTE_TOOLS, needs_core
from test_smoke_hubspot import assert_clean, hub, out

__all__ = ["hub", "out"]  # fixtures

Install = Callable[..., GuardedClaude]
CALL_IDS = itertools.count(1)  # the CLI expects a new id for every call
TOKEN = "CLAUDE_CODE_OAUTH_TOKEN"  # noqa: S105 - a variable name


@pytest.fixture(autouse=True)
def fake_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner's token is never looked up, neither in the environment nor in the registry."""
    monkeypatch.setattr(driver, "load_token", lambda _: FAKE_TOKEN)
    monkeypatch.setattr(policy, "check_machine_policy", lambda: None)
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch) -> Install:
    def make(url: str = "http://127.0.0.1:9") -> GuardedClaude:
        claude = GuardedClaude(test_api_url=url)
        monkeypatch.setattr(runner, "claude_driver", lambda _: claude)
        return claude

    return make


# ------------------------------------------------------------------ a model that follows the prompt


def _blocks(body: dict[str, Any]) -> list[dict[str, Any]]:
    content = [m["content"] for m in body["messages"] if isinstance(m["content"], list)]
    return [block for blocks in content for block in blocks]


def _tool(name: str, arguments: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    block = {"type": "tool_use", "id": f"toolu_{next(CALL_IDS)}", "name": name, "input": arguments}
    return [block], "tool_use"


def _final(summary: str) -> tuple[list[dict[str, Any]], str]:
    empty: dict[str, Any] = {
        "ticket_id": None,
        "note_id": None,
        "cited_kb_ids": [],
        "waiting_staff_min": None,
    }
    return _tool("StructuredOutput", {"outcome": "answered", "summary": summary, **empty})


def _results(body: dict[str, Any]) -> list[dict[str, Any]]:
    """The JSON results of the MCP tools so far."""
    found = []
    for block in _blocks(body):
        if block["type"] == "tool_result":
            text = block["content"]
            text = text if isinstance(text, str) else text[0]["text"]
            if text.startswith("{"):
                found.append(json.loads(text))
    return found


def _step(step: str, args: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    name, given = steps.request(step, args)
    return _tool(f"mcp__saf__{name}", given)


def obedient(_: int, body: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    prompt = json.dumps(body["messages"])
    if any(b.get("name") == "StructuredOutput" for b in _blocks(body)):
        return [{"type": "text", "text": "done"}], "end_turn"
    if checks.READY in prompt:
        return _final(checks.READY)
    done = _results(body)
    if "Work on helpdesk ticket" not in prompt:
        return _final("KB-1") if done else _step(NOTE_TOOLS[1], {"query": "firewall"})
    ticket = {"ticket_id": prompt.split("Work on helpdesk ticket ")[1].split(".")[0]}
    if len(done) == 0:
        return _step(NOTE_TOOLS[0], ticket)
    if len(done) == 1:
        return _step(NOTE_TOOLS[1], {"query": "cannot connect to the database server"})
    if len(done) == 2:
        proposal = {"draft": {"text": "Please check the firewall settings.", "cited_kb_ids": []}}
        fields = {"correlation_id": done[0]["correlation_id"], "content": proposal}
        return _step(NOTE_TOOLS[2], {**ticket, **fields})
    return _final("noted")


@needs_core
@needs_cli
def test_all_with_claude_on_the_emulator(install: Install, out: Output) -> None:
    with running(FakeApi(script=obedient)) as api:
        claude = install(api.url)
        code = main(["all", "--allow-writes", "--allow-claude"])
        text = out.read()
        assert code == 0, text
        sent = "".join(api.bodies)
    assert claude.sessions == 3
    assert "PASS  claude / one very small call: tools used: none; Claude session 1" in text
    assert f"MCP tool: tools used: {NOTE_TOOLS[1]}; Claude session 2" in text
    wanted = "the agent reads, searches and records a note: Claude (claude-opus-5-6)"
    assert f"PASS  workflow / {wanted}: tools used: {', '.join(NOTE_TOOLS)}" in text
    assert "PASS  workflow / exactly one note is in HubSpot, the ticket is unchanged" in text
    assert "PASS  workflow / cleanup" in text
    assert [x for x in text.splitlines() if x.startswith("SKIP")] == [
        "SKIP  connection / key and portal id are set: the emulator needs no key",
        "SKIP  workflow / reply to the customer: needs H-07; not tested",
    ]
    assert FAKE_TOKEN not in text + sent


def writes_twice(_: int, body: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    """Also writes a note on the run's second ticket, which has the next id."""
    done = _results(body)
    if len(done) < 3 or any(b.get("name") == "StructuredOutput" for b in _blocks(body)):
        return obedient(_, body)
    if len(done) == 5:
        return _final("noted twice")
    second = {"ticket_id": str(int(done[0]["messages"]["ticket_id"]) + 1)}
    if len(done) == 3:
        return _step(NOTE_TOOLS[0], second)
    proposal = {"draft": {"text": "Please check the firewall settings.", "cited_kb_ids": []}}
    fields = {"correlation_id": done[3]["correlation_id"], "content": proposal}
    return _step(NOTE_TOOLS[2], {**second, **fields})


@needs_core
@needs_cli
def test_a_note_on_the_runs_second_ticket_is_found_and_deleted(
    install: Install, out: Output
) -> None:
    """With the tables that the real MCP server writes."""
    with running(FakeApi(script=writes_twice)) as api:
        install(api.url)
        assert main(["workflow", "--allow-writes", "--allow-claude"]) == 1
    text = out.read()
    assert "PASS  workflow / the agent opened and wrote to no other ticket" in text
    assert "the agent may have sent 2 notes instead of one" in text
    assert "PASS  workflow / cleanup: 6 objects deleted" in text


REJECTED = {**SAFE_HEADERS, "anthropic-ratelimit-unified-status": "rejected"}
UNKNOWN = {k: v for k, v in SAFE_HEADERS.items() if "-7d-" not in k}
FULL = {**SAFE_HEADERS, "anthropic-ratelimit-unified-7d-utilization": "0.93"}


@needs_core
@needs_cli
@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        (OVERAGE_ALLOWED, "FAIL  claude / one very small call: BLOCKED by a guard"),
        (UNKNOWN, "FAIL  claude / one very small call: BLOCKED by a guard"),
        (REJECTED, "SKIP  claude / one very small call: the Claude subscription's usage limit"),
    ],
)
def test_after_a_stop_there_is_no_other_session(
    install: Install, out: Output, headers: dict[str, str], expected: str
) -> None:
    with running(FakeApi(script=obedient, headers=dict(headers))) as api:
        claude = install(api.url)
        code = main(["all", "--allow-writes", "--allow-claude"])
    text = out.read()
    assert expected in text and code == int(expected.startswith("FAIL"))
    assert f"{expected[:4]}  workflow / ticket to internal note" in text
    assert "SKIP  claude / a call that uses an MCP tool: not run" in text
    assert claude.sessions == 1 and "workflow / create" not in text
    assert not any(x.startswith(("PASS  claude", "PASS  workflow")) for x in text.splitlines())


@needs_core
@needs_cli
def test_no_session_above_the_usage_ceiling(install: Install, out: Output) -> None:
    with running(FakeApi(script=obedient, headers=dict(FULL))) as api:
        claude = install(api.url)
        assert main(["claude", "--allow-claude"]) == 0
    text = out.read()
    assert "PASS  claude / one very small call" in text and claude.sessions == 1
    assert "SKIP  claude / a call that uses an MCP tool" in text and "above the ceiling" in text


# ------------------------------------------------------------------ guards before any session


def test_without_the_flag_no_token_is_looked_up(
    out: Output, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(_: object) -> str:
        raise AssertionError("the token was looked up")

    monkeypatch.setattr(driver, "load_token", forbidden)
    assert main(["claude"]) == 0
    assert out.read().count(checks.NEEDS_CLAUDE) == 2


@pytest.mark.parametrize(
    ("start", "line"),
    [
        (
            (None, ""),
            f"SKIP  workflow / ticket to internal note: no Claude sign-in: {TOKEN}",
        ),
        (
            ("  ", ""),
            f"SKIP  workflow / ticket to internal note: no Claude sign-in: {TOKEN}",
        ),
        (("other", ""), "FAIL  workflow / ticket to internal note: BLOCKED by a guard"),
        ((FAKE_TOKEN, "ANTHROPIC_API_KEY"), "FAIL  workflow / ticket to internal note: BLOCKED"),
    ],
)
def test_a_refused_start_creates_nothing_in_hubspot(
    live_claude: tuple[LiveHubSpot, Output, GuardedClaude],
    monkeypatch: pytest.MonkeyPatch,
    start: tuple[str | None, str],
    line: str,
) -> None:
    token, variable = start
    portal, output, claude = live_claude
    monkeypatch.setattr(driver, "load_token", lambda _: token)
    if variable:
        monkeypatch.setenv(variable, "other-secret")
    assert portal.run("workflow", "--allow-writes", "--allow-claude") == int(line[:4] == "FAIL")
    assert line in output.read()
    assert claude.sessions == 0 and portal.creates() == 0


@pytest.fixture
def live_claude(
    hub: LiveHubSpot, out: Output, install: Install
) -> tuple[LiveHubSpot, Output, GuardedClaude]:
    return hub, out, install()


# ------------------------------------------------------------------ what the driver is given


def test_the_hubspot_key_is_only_in_the_servers_private_file(tmp_path: Path) -> None:
    secrets = {"HUBSPOT_SANDBOX_TOKEN": FAKE_KEY}
    launch = ServerLaunch(tmp_path / "saf.yaml", tmp_path / "log", secrets)
    session = GuardedClaude()._session(AgentTask("Hello", launch, "5"))
    assert session.server_secrets == secrets and session.test_api_url is None
    assert FAKE_KEY not in str(session.server_env) + repr(session) + "".join(session.prompts)
    if driver.cli_path().is_file():
        assert FAKE_KEY not in " ".join(driver.command(session, tmp_path / "mcp.json"))
    assert driver.server_config(session)["env"]["HUBSPOT_SANDBOX_TOKEN"] == FAKE_KEY


def test_a_driver_failure_on_live_leaves_nothing(
    live_claude: tuple[LiveHubSpot, Output, GuardedClaude], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_: object) -> AgentTrace:
        return AgentTrace(agent="smoke", failure=f"the CLI exited early {FAKE_KEY}")

    portal, output, _ = live_claude
    monkeypatch.setattr(driver, "run_agent", fail)
    assert portal.run("workflow", "--allow-writes", "--allow-claude") == 1
    text = output.read()
    assert "ERROR: the CLI exited early" in text and "PASS  workflow / cleanup" in text
    assert_clean(portal)


@pytest.mark.parametrize("case", [("DONE", True), ("REJECTED", False)])
def test_the_report_says_what_the_servers_database_says(
    install: Install, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: tuple[str, bool]
) -> None:
    """The session failed before Claude's output showed the write call."""
    state, sent = case

    async def fail(*_: object) -> AgentTrace:
        with closing(sqlite3.connect(tmp_path / "mcp.sqlite")) as db:
            db.execute("CREATE TABLE workflow_runs (fsm_state TEXT)")
            db.execute("INSERT INTO workflow_runs VALUES (?)", (state,))
            db.commit()
        return AgentTrace(agent="smoke", failure="timeout")

    monkeypatch.setattr(driver, "run_agent", fail)
    launch = ServerLaunch(tmp_path / "saf.yaml", tmp_path / "log", {}, tmp_path / "mcp.sqlite")
    report = asyncio.run(install().run(AgentTask("Hello", launch, "5")))
    assert (report.outcome, report.note_sent) == ("ERROR", sent)


@pytest.mark.parametrize("subtype", ["error_max_turns", "error_max_budget_usd", None])
def test_only_a_complete_session_is_ok(subtype: str | None) -> None:
    windows = {"five_hour": 0.1, "seven_day": 0.1}
    state = Billing(events=1, overage_status="rejected", utilization=windows)
    trace = AgentTrace(agent="smoke", responses=2, billing=state, result_subtype=subtype)
    trace.is_error = subtype is not None
    assert _report(trace, True).outcome == "ERROR"
    trace.result_subtype, trace.is_error = "success", False
    assert _report(trace, True).outcome == "OK"


# ------------------------------------------------------------------ may there be a note


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ([], False),
        (["REJECTED", "BLOCKED", "STALE_CONTEXT_ABORT"], False),
        (["REJECTED", "INGEST"], True),  # killed in the middle of a call
        (["FAILED"], True),
        (["DONE"], True),
    ],
)
def test_the_servers_database_says_whether_a_note_was_sent(
    tmp_path: Path, states: list[str], expected: bool
) -> None:
    path = tmp_path / "mcp.sqlite"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE workflow_runs (fsm_state TEXT)")
    db.executemany("INSERT INTO workflow_runs VALUES (?)", [(s,) for s in states])
    db.commit()
    db.close()
    assert notes_possible(path) is expected


def test_an_unreadable_database_proves_nothing(tmp_path: Path) -> None:
    (tmp_path / "bad.sqlite").write_bytes(b"no database" * 200)
    assert notes_possible(tmp_path / "bad.sqlite") and notes_possible(None)
    assert not notes_possible(tmp_path / "missing.sqlite")
