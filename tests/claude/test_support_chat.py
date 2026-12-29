"""Offline tests: the support chat on the emulator and the prepared real-Claude scenarios.

They need a support-agent-core with the support chat next to this checkout and are skipped
without it.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from claude_e2e import runner, state
from claude_e2e.models import AgentSpec, Scenario, load_scenarios
from saf_testkit import driver, steps
from saf_testkit.fake_api import FakeApi, running
from saf_testkit.samples import FAKE_TOKEN
from test_driver import needs_cli
from test_mcp_over_stdio import StdioMcp

from saf_adapter_hs.emulator import cli
from saf_adapter_hs.emulator.server import HubSpotEmulator

chat = pytest.importorskip(
    "saf_mcp_server.chat", reason="needs support-agent-core with the support chat"
)
SPEC = AgentSpec(prompts=["x"])


@pytest.fixture
def seeded(tmp_path: Path) -> state.SeededRun:
    return state.seed_run(tmp_path / "run")


def _server(seeded: state.SeededRun, log: Path) -> StdioMcp:
    client = StdioMcp(state.agent_config(seeded, SPEC, support_chat=True), log)
    client.initialize()
    return client


def test_h10_seed_option_writes_the_stage_mapping(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    core = state.KNOWLEDGE.parent
    folder = tmp_path / "demo"
    args = ["seed", "--dir", str(folder), "--knowledge", str(state.KNOWLEDGE)]
    args += ["--fixtures", str(core / "generic_suite_v1.jsonl")]
    assert cli.main([*args, "--support-chat"]) == 0
    config = yaml.safe_load((folder / cli.CONFIG_NAME).read_text("utf-8"))
    assert config["mcp"]["support_chat"] == {"stages": cli.CHAT_STAGES}
    assert cli.main(args) == 2 and "--support-chat" in capsys.readouterr().err
    assert cli.main([*args, "--reset"]) == 0
    assert "support_chat" not in yaml.safe_load((folder / cli.CONFIG_NAME).read_text())["mcp"]


@pytest.fixture
def talk(seeded: state.SeededRun, tmp_path: Path) -> Iterator[StdioMcp]:
    client = _server(seeded, tmp_path / "talk.log")
    yield client
    client.close()


def test_h10_prompt_over_stdio_is_the_one_the_scenarios_send(
    seeded: state.SeededRun, talk: StdioMcp
) -> None:
    ticket_id = seeded.tickets["e2e_half_answer"]
    prompt = talk.send(
        "prompts/get", {"name": "discuss_ticket", "arguments": {"ticket_id": ticket_id}}
    )
    assert prompt["messages"][0]["content"]["text"] == state.chat_prompt(ticket_id)


def test_h10_chat_over_stdio_changes_nothing(seeded: state.SeededRun, talk: StdioMcp) -> None:
    ticket = {"ticket_id": seeded.tickets["e2e_half_answer"]}
    before = state.snapshot(seeded)
    first = talk.call(steps.STAGE, ticket)
    again = talk.call(steps.STAGE, {**ticket, "since": first["since_token"]})
    for tool in ("read_ticket:messages", "read_ticket:times"):
        talk.call(tool, ticket)
    assert (first["changed"], again["changed"]) == (None, False)
    assert state.snapshot(seeded) == before


def test_h10_chat_over_stdio_refuses_another_scope(seeded: state.SeededRun, talk: StdioMcp) -> None:
    """The same answer as for a ticket that does not exist."""

    def refused(ticket_id: str) -> dict[str, Any]:
        args = {"ticket_id": ticket_id}
        return talk.ask(steps.STAGE, args)

    denied = refused(seeded.tickets["e2e_other_scope"])
    assert denied["isError"] and "NOT_FOUND" in json.dumps(denied)
    assert denied == refused("999999")


def test_h10_coming_back_later_shows_the_change(
    seeded: state.SeededRun, talk: StdioMcp, tmp_path: Path
) -> None:
    ticket_id = seeded.tickets["e2e_half_answer"]
    first = talk.call(steps.STAGE, {"ticket_id": ticket_id})
    talk.close()
    emulator = HubSpotEmulator(db_path=seeded.db)
    emulator.update(int(ticket_id), {"hs_pipeline_stage": "3"}, "CRM_UI")
    emulator.db.close()
    client = _server(seeded, tmp_path / "later.log")  # a new server process, nothing stored
    changed = client.call(steps.STAGE, {"ticket_id": ticket_id, "since": first["since_token"]})
    client.close()
    assert (changed["changed"], changed["fields_changed"]) == (True, True)
    assert (changed["stage"], changed["stage_source"]) == ("waiting_on_us", "configured")
    assert changed["new_entries"] == [] and len(changed["field_changes"]) == 1
    assert changed["edited_or_removed"] is False


def _cases_used(scenario: Scenario) -> set[str]:
    prompts = " ".join(p for agent in scenario.agents for p in agent.prompts)
    checked = {c.ticket for c in scenario.checks if c.ticket is not None}
    return checked | set(re.findall(r"\{\w+\[(\w+)\]\}", prompts))


def test_h10_scenarios_use_only_existing_tickets() -> None:
    cases = {json.loads(line)["case_id"] for line in state.SUITE.read_text("utf-8").splitlines()}
    scenarios = load_scenarios(state.CHAT_SCENARIOS)
    assert len(scenarios) == 4
    assert set().union(*map(_cases_used, scenarios)) <= cases


def test_h10_scenarios_are_separate_from_the_main_suite(
    capsys: pytest.CaptureFixture[str],
) -> None:
    chats = load_scenarios(state.CHAT_SCENARIOS)
    assert all(s.support_chat and "{chat[" in s.agents[0].prompts[0] for s in chats)
    assert not any(s.support_chat for s in load_scenarios(state.SCENARIOS))
    assert runner.main(["--suite", "chat", "--list"]) == 0
    assert "chat_first_reply" in capsys.readouterr().out


@needs_cli
def test_h10_a_session_of_the_chat_starts_and_opens_the_ticket(seeded: state.SeededRun) -> None:
    """Claude Code against the fake API on 127.0.0.1: no real model, the real MCP server."""
    ticket_id = seeded.tickets["e2e_connection"]

    def script(number: int, _: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
        if number == 1:
            use = {"type": "tool_use", "id": "toolu_1", "name": "mcp__saf__read_ticket"}
            return [{**use, "input": {"ticket_id": ticket_id}}], "tool_use"
        return [{"type": "text", "text": "done"}], "end_turn"

    with running(FakeApi(script=script)) as api:
        run = driver.AgentRun(
            name="engineer_1",
            prompts=[state.render_prompt("{chat[e2e_connection]}", seeded)],
            config=state.agent_config(seeded, SPEC, support_chat=True),
            cwd=seeded.folder,
            model="claude-opus-5-6",
            max_turns=5,
            timeout_sec=120,
            test_api_url=api.url,
        )
        trace = asyncio.run(driver.run_agent(run, FAKE_TOKEN, []))
    assert trace.stop is None and trace.failure is None, trace
    call = trace.calls(steps.STAGE)[0]
    assert call.result is not None and call.result["stage"] == "intake"
