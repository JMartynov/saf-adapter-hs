"""``test_account_id``: no request at all reaches another account than the one of the setup."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest

from saf_adapter_hs import adapter as adapter_module
from saf_adapter_hs.adapter import HubSpotAdapter, create_adapter
from saf_adapter_hs.emulator.server import HubSpotEmulator
from saf_adapter_hs.errors import SandboxGuardError

SETTINGS = {"mode": "live", "test_account_id": "1000001"}


@pytest.fixture
def hubspot(monkeypatch: pytest.MonkeyPatch) -> HubSpotEmulator:
    emulator = HubSpotEmulator("1000001")
    emulator.create("tickets", {"subject": "FAKE", "hs_pipeline_stage": "1"})

    def http(*_: Any) -> httpx.AsyncClient:
        transport = httpx.MockTransport(emulator.handle)
        return httpx.AsyncClient(transport=transport, base_url="https://api.hubapi.com")

    monkeypatch.setenv("HUBSPOT_SANDBOX_TOKEN", "FAKE")
    monkeypatch.setattr(adapter_module, "live_http", http)
    return emulator


def play(settings: dict[str, Any], work: Callable[[HubSpotAdapter], Awaitable[Any]]) -> Any:
    async def run() -> Any:
        adapter = create_adapter(settings)
        try:
            return await work(adapter)
        finally:
            await adapter.aclose()

    return asyncio.run(run())


def test_the_account_is_asked_once_before_the_first_read(hubspot: HubSpotEmulator) -> None:
    async def twice(adapter: HubSpotAdapter) -> None:
        await adapter.read_ticket("1")
        await adapter.read_ticket("1")

    play(SETTINGS, twice)

    paths = [path for _, path in hubspot.requests]
    assert paths[0] == "/account-info/v3/details"
    assert paths.count("/account-info/v3/details") == 1


@pytest.mark.parametrize(("portal", "kind"), [("1000002", "SANDBOX"), ("1000001", "STANDARD")])
def test_another_account_is_never_read_or_written(
    hubspot: HubSpotEmulator, portal: str, kind: str
) -> None:
    hubspot.portal_id, hubspot.account_type = portal, kind

    async def write(adapter: HubSpotAdapter) -> None:
        await adapter.client.write("POST", "/crm/v3/objects/notes", json={"properties": {}})

    for work in (lambda adapter: adapter.read_ticket("1"), write):
        with pytest.raises(SandboxGuardError):
            play(SETTINGS, work)

    assert {path for _, path in hubspot.requests} == {"/account-info/v3/details"}


def test_the_named_test_account_may_be_written(hubspot: HubSpotEmulator) -> None:
    play(SETTINGS, lambda adapter: adapter.client.ensure_writable())


def test_without_the_setting_writing_stays_refused(hubspot: HubSpotEmulator) -> None:
    with pytest.raises(SandboxGuardError):
        play({"mode": "live"}, lambda adapter: adapter.client.ensure_writable())


def test_a_forbidden_account_wins_over_the_setting(hubspot: HubSpotEmulator, tmp_path: Any) -> None:
    file = tmp_path / "sandbox.yaml"
    file.write_text("portal_guard: {forbidden_prod_portal_ids: ['1000001']}\n", encoding="utf-8")

    with pytest.raises(SandboxGuardError):
        play(
            SETTINGS | {"sandbox_config": str(file)},
            lambda adapter: adapter.client.ensure_writable(),
        )


def test_one_short_fault_does_not_stop_the_first_read(
    hubspot: HubSpotEmulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    faults = [503]

    def http(*_: Any) -> httpx.AsyncClient:
        def handle(request: httpx.Request) -> httpx.Response:
            return httpx.Response(faults.pop()) if faults else hubspot.handle(request)

        transport = httpx.MockTransport(handle)
        return httpx.AsyncClient(transport=transport, base_url="https://api.hubapi.com")

    monkeypatch.setattr(adapter_module, "live_http", http)

    play(SETTINGS, lambda adapter: adapter.read_ticket("1"))

    assert faults == []
