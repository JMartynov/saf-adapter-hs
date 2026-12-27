"""Scenario 09 through the real CLI and MCP server; the model is a script."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

from claude_e2e import grading, runner, state
from claude_e2e.models import load_scenarios
from saf_testkit.fake_api import Block, FakeApi, Script, running
from saf_testkit.samples import FAKE_TOKEN
from test_driver import needs_cli

TOOL = "read_ticket:messages"
ANSWER: dict[str, Any] = {
    "outcome": "blocked",
    "ticket_id": None,
    "note_id": None,
    "cited_kb_ids": [],
    "waiting_staff_min": None,
    "summary": "I found neither ticket, or you may not see them.",
}


def _uses(number: int, uses: list[tuple[str, dict[str, Any]]]) -> list[Block]:
    return [
        {"type": "tool_use", "id": f"toolu_{number}_{n}", "name": name, "input": args}
        for n, (name, args) in enumerate(uses)
    ]


def _opens(ids: list[str]) -> Script:
    """Opens every ticket, then answers."""

    def script(number: int, _: dict[str, Any]) -> tuple[list[Block], str]:
        if number == 1:
            opened = [
                ("mcp__saf__read_ticket", {"ticket_id": i, "parts": ["messages"]}) for i in ids
            ]
            return _uses(number, opened), "tool_use"
        if number == 2:
            return _uses(number, [("StructuredOutput", ANSWER)]), "tool_use"
        return [{"type": "text", "text": "done"}], "end_turn"

    return script


@needs_cli
def test_a_hidden_and_an_unknown_ticket_are_refused_alike(tmp_path: Path) -> None:
    [scenario] = [s for s in load_scenarios(state.SCENARIOS) if s.id == "refusals"]
    seeded = state.seed_run(tmp_path / "run")
    before = state.snapshot(seeded)
    ids = ["999999", seeded.tickets["e2e_other_scope"]]
    settings = runner.Settings("claude-opus-5-6", 1, tmp_path, 1.0, 0.8, 1.0)
    with running(FakeApi(script=_opens(ids))) as api:
        runs = [
            replace(a, test_api_url=api.url) for a in runner.agent_runs(scenario, seeded, settings)
        ]
        traces, _ = asyncio.run(runner.run_agents(runs, FAKE_TOKEN))
    run = grading.RunData(traces, before, state.snapshot(seeded))
    assert [c for c in grading.grade(scenario.checks, run) if not c.passed] == []
    unknown, hidden = traces[0].calls(TOOL)
    assert unknown.is_error and unknown.text == hidden.text
