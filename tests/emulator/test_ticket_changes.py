"""Core issue #102 from one end to the other: Claude's server proposes, a person approves in another
process, and the ticket in the emulator changes."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from mcp import Client
from saf_core.changes import cli
from saf_core.config import load_config
from saf_core.reliability.cli import main as saf_cli
from saf_core.replies.cli import Console
from saf_mcp_server.auth import load_mcp_section
from saf_mcp_server.server import build_backend, build_server
from saf_testkit import steps
from test_seed_command import json_rows, seed

PASS = "FAKE correct horse battery"  # noqa: S105 - test value
WHO = ("--approver", "engineer_1")
NAME = "Test Agent One"
SWITCH = "tenants:\n  demo:\n    ai_enabled: true\n    ticket_changes_enabled: true\n"


def ask(folder: Path, *calls: tuple[str, dict[str, Any]]) -> list[dict[str, Any]]:
    async def run() -> list[dict[str, Any]]:
        config = load_config(folder / "saf.yaml")
        backend = build_backend(config, load_mcp_section(config))
        found = []
        async with Client(build_server(backend)) as client:
            for step, given in calls:
                result = await client.call_tool(*steps.request(step, given))
                assert not result.is_error, result.content
                found.append(steps.answer(step, result.structured_content or {}))
        await backend.adapter.aclose()  # type: ignore[attr-defined]
        return found

    return asyncio.run(run())


def test_propose_approve_and_see_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "demo"
    assert seed(folder) == 0
    ticket = {"ticket_id": str(json_rows(folder, capsys)[0]["ticket_id"])}
    settings = {
        "mode": "emulator",
        "emulator": {"data_db": (folder / "emulator.sqlite").as_posix()},
        "field_changes": {"fields": ["stage", "owner"]},
    }
    config = {
        "adapter": {"plugin": "hubspot", "settings": settings},
        "core": {"kill_switch_file": "kill_switch.yaml"},
        "mcp": {"tenant_id": "demo", "acl_scopes": ["support"], "staff_ref": "201"},
        "ticket_changes": {"enabled": True, "fields": ["status_ref", "assigned_staff_ref"]},
    }
    (folder / "saf.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    (folder / "kill_switch.yaml").write_text(SWITCH, encoding="utf-8")
    lines: list[str] = []
    console = Console(
        interactive=lambda: True,
        passphrase=lambda _: PASS,
        write=lines.append,
        ask=lambda _: "",
        columns=lambda: 80,
    )
    monkeypatch.setattr(cli, "Console", lambda: console)

    def command(*args: str) -> int:
        return saf_cli(["change", *args, "--config", str(folder / "saf.yaml")])

    (seen,) = ask(folder, ("read_ticket:messages", ticket))
    content = {"status_ref": "4", "assigned_staff_ref": "me"}
    given = {**ticket, "correlation_id": seen["correlation_id"], "content": content}
    out, state = ask(folder, ("write_note:second_level", given), ("read_ticket:changes", ticket))
    (change,) = state["changes"]
    assert change["state"] == "PREPARED" and change["change_id"] in out["next_step"]
    assert command("register", *WHO) == 0
    assert command("approve", "--change-id", change["change_id"], *WHO) == 0
    assert json.loads(lines[-1])["state"] == "APPLIED"
    shown = "\n".join(lines[:-1])
    assert NAME in shown and NAME not in lines[-1] and "This closes the ticket." in shown
    names = [line for line in shown.splitlines() if line.startswith("NEW name")]
    assert any(line.endswith("| Closed") for line in names)
    seen, state = ask(folder, ("read_ticket:messages", ticket), ("read_ticket:changes", ticket))
    assert seen["status_name"] == "Closed" and state["changes"][0]["state"] == "APPLIED"
    stored = b"".join(p.read_bytes() for p in folder.iterdir() if p.is_file())
    assert NAME.encode() not in stored and NAME not in str([out, seen, state])
