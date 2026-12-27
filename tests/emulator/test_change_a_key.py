"""Core #262: part B of the core's practice sheet (docs/runbook-practice.md), change a key.

The emulator plays the portal. Live mode, configuration file, environment variable, MCP server and
database are the real ones; a "restart" is a new server object on the same database.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import secrets
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from conftest import MINI_CRM, MINI_SUITE
from mcp import Client
from saf_core.config import load_config
from saf_core.reliability import cli
from saf_mcp_server.auth import load_mcp_section
from saf_mcp_server.server import build_backend, build_server
from saf_testkit import steps

from saf_adapter_hs.emulator.fixtures import load_cases
from saf_adapter_hs.emulator.server import HubSpotEmulator

VARIABLE = "HUBSPOT_SANDBOX_TOKEN"


@pytest.fixture
def portal(monkeypatch: pytest.MonkeyPatch) -> HubSpotEmulator:
    """Live mode reaches this emulator instead of HubSpot, with the headers it would send there."""
    emulator, real = HubSpotEmulator(), httpx.AsyncClient

    def client(**given: Any) -> httpx.AsyncClient:
        return real(**{"transport": emulator.transport(), **given})

    monkeypatch.setattr("saf_adapter_hs.adapter.httpx.AsyncClient", client)
    return emulator


def configure(folder: Path, portal_id: str) -> Path:
    guard = {"allowed_sandbox_portal_ids": [portal_id], "forbidden_prod_portal_ids": ["999"]}
    mapping = {"association_type_ids": {"note_to_ticket": "228"}}
    sandbox = {"portal_guard": guard, "pipeline_mapping": mapping}
    (folder / "sandbox.yaml").write_text(yaml.safe_dump(sandbox), encoding="utf-8")
    settings = {"mode": "live", "sandbox_config": str(folder / "sandbox.yaml")}
    data = {
        "adapter": {"plugin": "hubspot", "settings": settings},
        "core": {"knowledge_visibility": "internal"},
        "mcp": {
            "tenant_id": "TENANT",
            "staff_ref": "staff_1",
            "database": "saf_mcp.sqlite",
            "support_chat": {},
        },
    }
    path = folder / "saf.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def ask(config_file: Path, step: str, given: dict[str, Any]) -> tuple[bool, Any]:
    """A server of its own, as after a restart: refused or not, and the answer."""

    async def run() -> tuple[bool, Any]:
        config = load_config(config_file)
        backend = build_backend(config, load_mcp_section(config))
        async with Client(build_server(backend)) as client:
            result = await client.call_tool(*steps.request(step, given))
        await backend.adapter.aclose()
        if result.is_error:
            return True, str(result.content)
        return False, steps.answer(step, result.structured_content or {})

    return asyncio.run(run())


def works(config_file: Path, step: str, given: dict[str, Any]) -> Any:
    failed, answer = ask(config_file, step, given)
    assert not failed, answer
    return answer


def audit_report(database: Path) -> str:
    """What ``saf-cli audit verify`` prints."""
    with contextlib.redirect_stdout(io.StringIO()) as printed:
        cli.main(["audit", "verify", "--tenant", "TENANT", "--db", str(database)])
    return printed.getvalue()


def test_a_key_is_changed_and_nothing_is_lost(
    portal: HubSpotEmulator,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    ticket = {"ticket_id": str(load_cases(portal, MINI_SUITE, MINI_CRM)["mini_01_basic"])}
    config = configure(tmp_path, portal.portal_id)
    notes = portal.count("notes")
    old, new = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    portal.accepted_keys = {old}
    monkeypatch.setenv(VARIABLE, old)
    seen = works(config, "read_ticket:messages", ticket)
    note = {**ticket, "correlation_id": seen["correlation_id"], "text": "Seen."}
    written = works(config, "write_note:note", note)
    assert written["status"] == "WRITTEN"

    portal.accepted_keys = {old, new}  # step 1: the second key
    monkeypatch.setenv(VARIABLE, new)  # step 2: in the place of the old one, restart
    works(config, "read_ticket:messages", ticket)
    portal.accepted_keys = {new}  # step 3: the old one is withdrawn
    works(config, "read_ticket:messages", ticket)  # step 4

    again = works(config, "write_note:note", note)
    assert (again["already_existed"], again["note_id"]) == (True, written["note_id"])

    # Without the local record of the note: it is found at the helpdesk, with the new key.
    for file in tmp_path.glob("saf_mcp.sqlite*"):
        file.rename(tmp_path / f"lost-{file.name}")
    found = works(config, "write_note:note", note)
    assert (found["already_existed"], found["note_id"]) == (True, written["note_id"])

    monkeypatch.setenv(VARIABLE, old)
    failed, refusal = ask(config, "read_ticket:messages", ticket)
    assert failed and "AuthError" in refusal
    assert portal.count("notes") == notes + 1

    output = audit_report(tmp_path / "lost-saf_mcp.sqlite")
    report = json.loads(output)
    assert report["ok"] and report["entries"]
    said = caplog.text + output + refusal
    assert "status=401" in said and old not in said and new not in said


def test_a_wrong_or_missing_key_is_refused(portal: HubSpotEmulator) -> None:
    portal.accepted_keys = {"right"}

    async def status(path: str, **headers: str) -> int:
        async with httpx.AsyncClient(transport=portal.transport()) as http:
            return (await http.get(f"https://emulator.test{path}", headers=headers)).status_code

    account = "/account-info/v3/details"
    assert asyncio.run(status(account)) == 401
    assert asyncio.run(status(account, Authorization="Bearer wrong")) == 401
    assert asyncio.run(status(account, Authorization="Bearer right")) == 200
    assert asyncio.run(status("/hubfs/1")) == 404  # the file host asks for no key
