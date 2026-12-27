"""H-03: one run at a time, damaged manifests and answers, and the checks' own conditions."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from h03_support import (
    PORTAL,
    RUN_ID,
    LiveHubSpot,
    Output,
    lost_answer,
    on,
    on_create,
    write_manifest,
)
from smoke import checks, settings
from smoke.agents import AgentTask, ScriptedAgent
from smoke.lock import state_lock
from smoke.manifest import Pending, RunRecord
from smoke.mcp_client import McpClient
from smoke.report import SmokeError
from test_smoke_agents import needs_core
from test_smoke_hubspot import assert_clean, hub, later, out

__all__ = ["hub", "out"]  # fixtures


# ------------------------------------------------------------------ M1, M2: one writer at a time


def test_cleanup_cannot_touch_an_active_run(hub: LiveHubSpot, out: Output) -> None:
    """The lock is held while the run writes, and free again afterwards."""
    refused: list[str] = []

    async def other_command(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        try:
            with state_lock(live.state):
                pass
        except SmokeError as exc:
            refused.append(str(exc))
        return None

    hub.rules.append(on_create(4, other_command))
    assert hub.run("hubspot", "--allow-writes") == 0
    assert refused and "another smoke test or cleanup is using" in refused[0]
    with state_lock(hub.state):
        hub.requests.clear()
        assert hub.run("cleanup", "--apply") == 1
        assert hub.run("hubspot", "--allow-writes") == 1
        assert "another smoke test or cleanup is using" in out.read() and not hub.requests
        assert hub.run("hubspot") == 0  # reading needs no lock
    assert hub.run("cleanup", "--apply") == 0
    out.read()


@needs_core
@pytest.mark.parametrize("fail", [False, True])
def test_the_mcp_server_has_ended_before_the_cleanup(
    out: Output, monkeypatch: pytest.MonkeyPatch, fail: bool
) -> None:
    from smoke.runner import main

    clients: list[McpClient] = []
    ended: list[bool] = []
    propose, remove = checks._propose, checks.remove

    async def watched(ctx: Any, client: McpClient, *rest: Any) -> tuple[str, str]:
        clients.append(client)
        result = await propose(ctx, client, *rest)
        if fail:
            raise SmokeError("a step after the write failed")
        return result

    async def cleanup(*args: Any, **more: Any) -> None:
        ended.append(all(c.proc.returncode is not None for c in clients))
        await remove(*args, **more)

    monkeypatch.setattr(checks, "_propose", watched)
    monkeypatch.setattr(checks, "remove", cleanup)
    assert main(["mcp", "--allow-writes"]) == int(fail)
    assert "PASS  mcp / cleanup" in out.read()
    assert len(clients) == 1 and ended == [True]


# ------------------------------------------------------------------ M4, M5 and the manifest file


@pytest.mark.parametrize("answer", [{}, {"total": None}, {"total": "3"}, {"total": True}])
def test_a_search_answer_without_a_total_is_a_failure(
    hub: LiveHubSpot, out: Output, answer: dict[str, Any]
) -> None:
    hub.rules.append(on("POST", "/search", httpx.Response(200, json=answer)))
    assert hub.run("hubspot") == 1
    text = out.read()
    assert text.count("holds no total") == 6 and "PASS  hubspot / read tickets" not in text


@pytest.mark.parametrize("path", ["/tickets/search", "/associations/notes"])
def test_an_answer_without_results_is_not_taken_as_nothing(
    hub: LiveHubSpot, out: Output, path: str
) -> None:
    async def damage(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        method = "GET" if "associations" in path else "POST"
        live.rules.append(on(method, path, httpx.Response(200, json={"total": 0})))
        return await lost_answer(live, request)

    hub.rules.append(on_create(5, damage))
    assert hub.run("hubspot", "--allow-writes") == 1
    text = out.read()
    assert "FAIL  hubspot / cleanup" in text and "holds no result list" in text
    assert hub.manifests()[0]["clean"] is False


@pytest.mark.parametrize(
    "left",
    [
        {"objects": [{"kind": "tickets", "id": "5"}]},
        {"pending": [Pending(kind="notes", since=datetime.now(UTC)).model_dump(mode="json")]},
        {"others": ["5"]},
    ],
)
def test_clean_with_something_left_is_a_damaged_manifest(
    hub: LiveHubSpot, out: Output, left: dict[str, Any]
) -> None:
    objects = left.pop("objects", [])
    path = write_manifest(hub, [], clean=True, **left)
    data = json.loads(path.read_text(encoding="utf-8")) | {"objects": objects or []}
    path.write_text(json.dumps(data), encoding="utf-8")
    for command in (["cleanup", "--apply"], ["cleanup"], ["hubspot"]):
        assert hub.run(*command) == 1
        assert f"FAIL  leftovers / {path.name}" in out.read() or "cleanup" in command
    assert not hub.deleted_ids()


def test_a_copied_manifest_is_damaged(hub: LiveHubSpot, out: Output) -> None:
    path = write_manifest(hub, [])
    path.rename(path.with_name("smoke_manifest_copy.json"))
    assert hub.run("cleanup", "--apply") == 1
    assert "smoke_manifest_copy.json" in out.read()


def test_a_run_of_another_portal_is_not_exit_0(hub: LiveHubSpot, out: Output) -> None:
    write_manifest(hub, [("tickets", 5)], portal_id="7000009")
    assert hub.run("cleanup", "--apply") == 1
    assert "it belongs to another portal: tickets 5" in out.read() and not hub.deleted_ids()


def test_the_manifest_knows_of_a_create_before_it_is_sent(hub: LiveHubSpot, out: Output) -> None:
    seen: list[list[str]] = []

    async def look(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        if re.fullmatch(r"POST /crm/v3/objects/\w+", f"{request.method} {request.url.path}"):
            [manifest] = live.manifests()
            pending: Any = manifest["pending"]
            seen.append([p["kind"] for p in pending])
        return None

    hub.rules.append(look)
    assert hub.run("hubspot", "--allow-writes") == 0
    out.read()
    assert seen == [["companies"], ["contacts"], ["tickets"], ["tickets"], ["notes"]]


def test_already_gone_is_not_counted_as_deleted(hub: LiveHubSpot, out: Output) -> None:
    write_manifest(hub, [("tickets", 998)])
    assert hub.run("cleanup", "--apply") == 0
    assert "0 objects deleted, each confirmed gone by its id; 1 were already gone" in out.read()


def test_notes_go_before_tickets_and_companies_last(hub: LiveHubSpot, out: Output) -> None:
    assert hub.run("hubspot", "--allow-writes") == 0
    out.read()
    order = [r.url.path.split("/")[4] for r in hub.requests if r.method == "DELETE"]
    assert order == ["notes", "tickets", "tickets", "contacts", "companies"]


def test_one_failed_search_is_repeated(hub: LiveHubSpot, out: Output) -> None:
    """One 500 in the final search, after everything was deleted."""
    failed: list[int] = []

    async def fail(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        last = any("/companies/" in r.url.path for r in live.requests if r.method == "DELETE")
        search = b"AUTOTEST" in request.content and not failed
        if last and search:
            failed.append(1)
            return httpx.Response(500)
        return None

    hub.rules.append(fail)
    assert hub.run("hubspot", "--allow-writes") == 0
    assert "looking for leftovers again" in out.read() and failed


def test_searches_that_always_fail_are_no_proof(hub: LiveHubSpot, out: Output) -> None:
    async def fail(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        gone = live.deleted_ids() and request.url.path.endswith("/search")
        return httpx.Response(500) if gone else None

    hub.rules.append(fail)
    assert hub.run("hubspot", "--allow-writes") == 1
    assert "too few searches succeeded" in out.read()
    assert hub.manifests()[0]["clean"] is False


FAULTS = {
    "500": httpx.Response(500),
    "404": httpx.Response(404),
    "429": httpx.Response(429, headers={"Retry-After": "0"}),
}


@pytest.mark.parametrize("kind", [*FAULTS, "lost"])
@pytest.mark.parametrize("number", range(9, 80, 10))
def test_one_fault_anywhere_never_hides_a_leftover(
    hub: LiveHubSpot, out: Output, kind: str, number: int
) -> None:
    async def fault(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        if len(live.requests) != number:
            return None
        if kind == "lost":
            live.emulator.handle(request)
            raise httpx.ReadTimeout("no answer", request=request)
        return FAULTS[kind]

    hub.rules.append(fault)
    code = hub.run("hubspot", "--allow-writes")
    text = out.read()
    left = hub.alive() - hub.foreign
    assert hub.foreign <= hub.alive()
    if left:
        assert code == 1 and "PASS  hubspot / cleanup" not in text
        assert not all(m["clean"] for m in hub.manifests())
    hub.rules.clear()
    later(hub)
    assert hub.run("cleanup", "--apply") == 0
    assert_clean(hub)


@needs_core
def test_the_server_log_is_kept_after_a_failure(
    out: Output, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from smoke.runner import main

    async def tools(self: McpClient) -> set[str]:
        return set()

    monkeypatch.setattr(McpClient, "tools", tools)
    assert main(["mcp", "--state-dir", str(tmp_path)]) == 1
    [log] = tmp_path.rglob("mcp_server.log")
    assert log.read_text(encoding="utf-8").strip()
    assert f"MCP server log: {log}" in out.read()


# ------------------------------------------------------------------ the checks' own conditions


@pytest.mark.parametrize("link", ["contacts/companies", "tickets/contacts", "tickets/companies"])
def test_each_missing_link_is_a_failure(hub: LiveHubSpot, out: Output, link: str) -> None:
    kind, to = link.split("/")

    async def unlinked(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        path = request.url.path
        if f"/objects/{kind}/" in path and path.endswith(f"/associations/{to}"):
            return httpx.Response(200, json={"results": []})
        return None

    hub.rules.append(unlinked)
    assert hub.run("hubspot", "--allow-writes") == 1
    assert "FAIL  hubspot / company, contact and ticket are linked" in out.read()
    assert_clean(hub)


def test_the_contact_must_show_both_tickets(hub: LiveHubSpot, out: Output) -> None:
    async def only_first(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        path = request.url.path
        if live.creates() == 4 and re.search(r"/contacts/\d+/associations/tickets$", path):
            first = min(i for k, i in live.alive() - live.foreign if k == "tickets")
            return httpx.Response(200, json={"results": [{"toObjectId": first}]})
        return None

    hub.rules.append(only_first)
    assert hub.run("hubspot", "--allow-writes") == 1
    assert "the contact does not show both tickets" in out.read()
    assert_clean(hub)


@pytest.mark.parametrize(
    "pipeline", [{"id": "0", "stages": [{"id": "9"}]}, {"id": "9", "stages": [{"id": "1"}]}]
)
def test_the_configured_pipeline_must_exist(
    hub: LiveHubSpot, out: Output, pipeline: dict[str, Any]
) -> None:
    answer = httpx.Response(200, json={"results": [pipeline]})
    hub.rules.append(on("GET", "/crm/v3/pipelines/tickets", answer))
    assert hub.run("hubspot") == 1
    assert "default_pipeline_id / default_stage_id do not exist" in out.read()


@needs_core
@pytest.mark.parametrize("wrong", ["tools", "subject"])
def test_the_mcp_server_answers_are_compared(
    out: Output, monkeypatch: pytest.MonkeyPatch, wrong: str
) -> None:
    from smoke.runner import main

    real_tools, real_call = McpClient.tools, McpClient.call

    async def tools(self: McpClient) -> set[str]:
        found = await real_tools(self)
        return found - {"write_note"} if wrong == "tools" else found

    async def call(self: McpClient, tool: str, arguments: Any) -> Any:
        result = await real_call(self, tool, arguments)
        return {**result, "subject": "another"} if "subject" in result else result

    monkeypatch.setattr(McpClient, "tools", tools)
    if wrong == "subject":
        monkeypatch.setattr(McpClient, "call", call)
    assert main(["mcp", "--allow-writes"]) == 1
    expected = {"tools": "different tools: ['write_note']"}
    assert expected.get(wrong, "the tool returned another subject") in out.read()


def test_the_client_is_closed_when_the_guard_refuses(
    hub: LiveHubSpot, out: Output, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[bool] = []
    real = settings.close

    async def close(backend: Any) -> None:
        await real(backend)
        closed.append(True)

    monkeypatch.setattr(settings, "close", close)
    hub.write_config(allowed="42")
    assert hub.run("hubspot") == 1
    hub.write_config()
    hub.write_env(portal="7000002")
    assert hub.run("hubspot") == 1
    out.read()
    assert closed == [True, True]


def test_a_redirect_is_not_followed(hub: LiveHubSpot, out: Output) -> None:
    location = {"Location": "https://elsewhere.test/"}
    hub.rules.append(on("GET", "/account-info", httpx.Response(302, headers=location)))
    assert hub.run("hubspot", "--allow-writes") == 1
    out.read()
    assert {r.url.host for r in hub.requests} == {"api.hubapi.com"} and hub.creates() == 0


def test_the_scripted_agent_says_whether_it_asked_for_a_note(tmp_path: Path) -> None:
    """A server that does not start: no note can exist, and the report says so or it raises."""
    from smoke.mcp_client import ServerLaunch

    task = AgentTask("x", ServerLaunch(tmp_path / "missing.yaml", tmp_path / "log"), "1")
    with pytest.raises(SmokeError):
        asyncio.run(ScriptedAgent().run(task))


def test_manifest_tag_and_addresses() -> None:
    record = RunRecord(
        run_id=RUN_ID, backend="live", portal_id=PORTAL, started_at=datetime.now(UTC)
    )
    assert record.tag == f"[AUTOTEST:{RUN_ID}]"
    assert record.email == f"autotest+{RUN_ID}+customer@{RUN_ID}.example.com"
