"""Core issue #102: approved changes of pipeline, stage, priority and owner. Off by default."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from conftest import Wired, wire
from saf_adapter_sdk import (
    AuthError,
    CapabilityNotSupportedError,
    ChangeNotPossibleError,
    FieldChange,
    MetadataChangeRequest,
    MetadataPatch,
    SilentWriteFailureError,
    StaleContextError,
    ValidationAdapterError,
)
from test_portal_allowed_for_replies import Account

from saf_adapter_hs.adapter import HubSpotAdapter, create_adapter
from saf_adapter_hs.client import HubSpotClient
from saf_adapter_hs.config import HubSpotSettings, parse_settings

ALL = {"fields": ["pipeline", "stage", "priority", "owner"]}
ASSIGN = FieldChange(field="assigned_staff_ref", old_value=None, new_value="201")


def on(**settings: Any) -> tuple[Wired, str]:
    w = wire(**{"field_changes": ALL, **settings})
    return w, w.ticket("mini_01_basic")


def do(call: Any) -> Any:
    return asyncio.run(call)


def value(w: Wired, ticket: str, name: str) -> Any:
    return w.emulator._object(w.emulator._row(int(ticket)), None)["properties"].get(name)


def request(w: Wired, ticket: str, *changes: FieldChange, **more: Any) -> MetadataChangeRequest:
    values = {
        "ticket_id": ticket,
        "changes": changes,
        "expected_version": do(w.adapter.get_ticket_version(ticket)),
        "correlation_id": "saf-change-0001",
        "not_after": datetime.now(UTC) + timedelta(minutes=2),
        **more,
    }
    return MetadataChangeRequest.model_validate(values)


def patches(w: Wired) -> int:
    return sum(method == "PATCH" for method, _ in w.emulator.requests)


def test_off_by_default() -> None:
    w, ticket = on(field_changes=None)
    assert do(w.adapter.get_capabilities()).metadata_apply_fields == frozenset()
    with pytest.raises(CapabilityNotSupportedError):
        do(w.adapter.apply_metadata_change(request(w, ticket, ASSIGN)))
    plan = do(w.adapter.plan_metadata_change(ticket, MetadataPatch(status_ref="4")))
    assert plan.refused == ("field_not_enabled:status_ref",) and patches(w) == 0


def test_planned_shown_and_changed_once(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    w, ticket = on()
    patch = MetadataPatch(status_ref="4", assigned_staff_ref="201")
    plan = do(w.adapter.plan_metadata_change(ticket, patch))
    assert plan.refused == () and patches(w) == 0
    shown = do(w.adapter.describe_metadata_change(ticket, plan.changes))
    assert shown.staff_names["201"] == "Test Agent One" and shown.is_test_target
    done = do(w.adapter.apply_metadata_change(request(w, ticket, *plan.changes)))
    assert done.ok and patches(w) == 1
    assert value(w, ticket, "hs_pipeline_stage") == "4"
    assert value(w, ticket, "hubspot_owner_id") == "201"
    assert do(w.adapter.plan_metadata_change(ticket, patch)).changes == ()
    texts = [repr(plan), repr(shown), shown.model_dump_json(), repr(done), caplog.text]
    assert "Agent One" not in " ".join(texts)


def test_the_last_look_is_directly_before_the_write() -> None:
    """The emergency switch may be used while the connector still reads."""
    w, ticket = on()

    def stop() -> None:
        raise RuntimeError("switched off")

    with pytest.raises(RuntimeError, match="switched off"):
        do(w.adapter.apply_metadata_change(request(w, ticket, ASSIGN), stop))
    assert patches(w) == 0 and not value(w, ticket, "hubspot_owner_id")
    seen: list[tuple[str, str]] = []

    def look() -> None:
        seen.extend(w.emulator.requests)

    do(w.adapter.apply_metadata_change(request(w, ticket, ASSIGN), look))
    assert patches(w) == 1 and w.emulator.requests[len(seen)][0] == "PATCH"


def test_the_wait_for_the_limit_comes_before_the_last_look(monkeypatch: pytest.MonkeyPatch) -> None:
    w, ticket = on()
    asked, steps = request(w, ticket, ASSIGN), []
    changes = w.adapter._changes
    client = changes._changing()
    look, wait = changes._last_look, client._wait_for_turn

    async def looked(*args: Any) -> None:
        await look(*args)
        steps.append("looked")

    async def waited(path: str) -> None:
        steps.append("read" if path else "waited")
        await wait(path)

    monkeypatch.setattr(changes, "_last_look", looked)
    monkeypatch.setattr(client, "_wait_for_turn", waited)
    do(w.adapter.apply_metadata_change(asked, lambda: steps.append("allowed")))
    at = steps.index("looked")
    assert steps.count("waited") == 1 and steps.index("waited") < at
    assert steps[at + 1] == "allowed" and patches(w) == 1


def test_which_portal_and_what_a_stage_means() -> None:
    w, ticket = on()
    close = FieldChange(field="status_ref", old_value="1", new_value="4")
    shown = do(w.adapter.describe_metadata_change(ticket, (close,)))
    assert shown.system_id == "1000001"
    assert shown.status_states["1"] == "open" and shown.status_states["4"] == "closed"


@pytest.mark.parametrize(
    "patch",
    [
        MetadataPatch(status_ref="99"),
        MetadataPatch(priority_ref="SOON"),
        MetadataPatch(assigned_staff_ref="999"),
        MetadataPatch(group_ref="7"),  # the stage belongs to the present pipeline
    ],
)
def test_an_unknown_target_is_refused(patch: MetadataPatch) -> None:
    w, ticket = on()
    plan = do(w.adapter.plan_metadata_change(ticket, patch))
    assert plan.refused == ("target_not_available",)
    with pytest.raises(ChangeNotPossibleError, match="target_not_available"):
        do(w.adapter.apply_metadata_change(request(w, ticket, *plan.changes)))
    assert patches(w) == 0


def test_a_wrong_approval_changes_nothing() -> None:
    w, ticket = on()
    stale = request(w, ticket, ASSIGN)
    w.emulator.update(int(ticket), {"subject": "Changed"}, "CRM_UI")
    with pytest.raises(StaleContextError):
        do(w.adapter.apply_metadata_change(stale))
    other = ASSIGN.model_copy(update={"old_value": "202"})
    with pytest.raises(StaleContextError):
        do(w.adapter.apply_metadata_change(request(w, ticket, other)))
    late = request(w, ticket, ASSIGN, not_after=datetime.now(UTC) - timedelta(seconds=1))
    with pytest.raises(ChangeNotPossibleError, match="approval_expired"):
        do(w.adapter.apply_metadata_change(late))
    assert patches(w) == 0


def test_acknowledged_but_not_made(monkeypatch: pytest.MonkeyPatch) -> None:
    w, ticket = on()
    wanted = request(w, ticket, ASSIGN)
    monkeypatch.setattr(w.emulator, "update", lambda *_: None)
    with pytest.raises(SilentWriteFailureError):
        do(w.adapter.apply_metadata_change(wanted))
    assert patches(w) == 1


def live(tmp_path: Path, w: Wired, kind: str = "SANDBOX", other: int = 111) -> HubSpotAdapter:
    """Live mode; every request still ends in the in-memory emulator."""
    guard = {"allowed_sandbox_portal_ids": ["111"], "forbidden_prod_portal_ids": ["999"]}
    config = tmp_path / "sandbox.yaml"
    config.write_text(yaml.safe_dump({"portal_guard": guard}), encoding="utf-8")
    settings = HubSpotSettings(mode="live", sandbox_config=config, field_changes=ALL)  # type: ignore[arg-type]

    def client(portal: int) -> HubSpotClient:
        transport = Account(w.emulator, portal, kind)
        return HubSpotClient(httpx.AsyncClient(transport=transport, base_url="https://live.test"))

    return HubSpotAdapter(settings, client(111), change_client=lambda: client(other))


def test_a_real_portal_is_changed_only_if_it_is_a_test_portal(tmp_path: Path) -> None:
    w, ticket = on()
    wanted = request(w, ticket, ASSIGN)
    standard = live(tmp_path, w, "STANDARD")
    assert not do(standard.describe_metadata_change(ticket, (ASSIGN,))).is_test_target
    with pytest.raises(ChangeNotPossibleError, match="not_a_test_target"):
        do(standard.apply_metadata_change(wanted))
    with pytest.raises(AuthError, match="another portal"):
        do(live(tmp_path, w, other=222).apply_metadata_change(wanted))
    assert patches(w) == 0
    assert do(live(tmp_path, w).apply_metadata_change(wanted)).ok


def test_the_change_token_is_a_separate_one(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValidationAdapterError):
        parse_settings({"field_changes": {**ALL, "token_env": "HUBSPOT_SANDBOX_TOKEN"}})
    names = create_adapter({"field_changes": {**ALL, "token_env": "MY_TOKEN"}})
    assert {"MY_TOKEN", "HUBSPOT_CHANGE_TOKEN"} <= set(names.sending_key_variables())
    monkeypatch.setenv("HUBSPOT_SANDBOX_TOKEN", "FAKE")
    monkeypatch.delenv("HUBSPOT_CHANGE_TOKEN", raising=False)
    adapter = create_adapter({"mode": "live", "field_changes": ALL})  # needs no change token
    with pytest.raises(AuthError):
        do(adapter.describe_metadata_change("1", (ASSIGN,)))
