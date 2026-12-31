"""A refused write says which property and which error, never a value."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from conftest import Wired
from saf_adapter_sdk import CapabilityNotSupportedError, MetadataPatch, ValidationAdapterError

from saf_adapter_hs.client import HubSpotClient
from saf_adapter_hs.emulator.server import HubSpotEmulator

SECRET = "pat-eu1-fake-0000"  # noqa: S105 - fake value
DETAIL = {"isValid": False, "message": SECRET, "error": "INVALID_EMAIL", "name": "email"}


def refused(body: Any, properties: Any = None) -> str:
    async def post() -> None:
        transport = httpx.MockTransport(lambda _: httpx.Response(400, content=body))
        async with httpx.AsyncClient(transport=transport, base_url="https://hub.test") as http:
            sent = {"properties": properties or {"email": SECRET, "name": "x"}}
            await HubSpotClient(http).write("POST", "/crm/v3/objects/contacts", json=sent)

    with pytest.raises(ValidationAdapterError) as error:
        asyncio.run(post())
    return str(error.value).removeprefix("hubspot rejected the request (400)")


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            {"message": f"Property values were not valid: {json.dumps([DETAIL])}"},
            ": email (INVALID_EMAIL)",
        ),
        (
            {"errors": [{"message": SECRET, "code": "X_Y", "context": {"propertyName": ["name"]}}]},
            ": name (X_Y)",
        ),
        (
            {"message": "[broken " + SECRET, "category": "VALIDATION_ERROR"},
            ": VALIDATION_ERROR",
        ),
        ({"message": json.dumps([{**DETAIL, "name": SECRET}]), "category": SECRET}, ""),
        ({"message": json.dumps([{**DETAIL, "error": SECRET}])}, ": email (refused)"),
        ([SECRET], ""),
        ({"errors": [SECRET, {"context": SECRET}, {"context": {"propertyName": SECRET}}]}, ""),
    ],
)
def test_only_names_are_shown(body: Any, expected: str) -> None:
    assert refused(json.dumps(body)) == expected


def test_an_answer_that_is_not_json() -> None:
    assert refused(f"<html>{SECRET}") == ""


# ------------------------------------------------------------------ the emulator does as HubSpot


def _post(emulator: HubSpotEmulator, kind: str, properties: dict[str, str]) -> httpx.Response:
    url = f"https://hub.test/crm/v3/objects/{kind}"
    return emulator.handle(httpx.Request("POST", url, json={"properties": properties}))


def test_emulator_refuses_an_address_under_test() -> None:
    emulator = HubSpotEmulator()
    response = _post(emulator, "contacts", {"email": "a@run.example.test"})
    assert response.status_code == 400 and "INVALID_EMAIL" in response.text
    assert _post(emulator, "contacts", {"email": "a@run.example.com"}).status_code == 201


def _companies(emulator: HubSpotEmulator) -> list[dict[str, Any]]:
    rows = emulator.db.execute("SELECT properties FROM objects WHERE type = 'companies'")
    return [json.loads(r[0]) for r in rows]


def test_emulator_adds_a_company_only_when_the_setting_is_on_and_none_fits() -> None:
    emulator = HubSpotEmulator()
    _post(emulator, "contacts", {"email": "a@one.example.com"})
    assert not _companies(emulator)
    emulator.companies_for_contacts = True
    for name in ("a", "b"):
        _post(emulator, "contacts", {"email": f"{name}@one.example.com"})
    _post(emulator, "contacts", {"firstname": "no address"})
    added = {"domain": "one.example.com", "hs_object_source_label": "CRM_SETTING"}
    assert _companies(emulator) == [added]
    linked = emulator.db.execute(
        "SELECT COUNT(*) FROM assoc WHERE from_type = 'companies'"
    ).fetchone()
    assert linked[0] == 2


@pytest.mark.parametrize(
    "values",
    [
        {"tags": ["x"]},
        {"tags": ["x"], "priority_ref": "HIGH"},
        {"priority_ref": "URGENT"},
        {"status_ref": "4", "group_ref": "0", "assigned_staff_ref": "1"},
    ],
)
def test_no_field_is_changed_without_an_approval_and_nothing_is_sent(
    wired: Wired, values: dict[str, Any]
) -> None:
    ticket = wired.ticket("mini_01_basic")
    before = asyncio.run(wired.adapter.get_ticket_bundle(ticket))
    patch = MetadataPatch.model_validate(values)
    asked = len(wired.emulator.requests)
    with pytest.raises(CapabilityNotSupportedError, match="apply_metadata_change"):
        asyncio.run(wired.adapter.update_metadata(ticket, patch, "saf-tags", mode="apply"))
    assert len(wired.emulator.requests) == asked
    after = asyncio.run(wired.adapter.get_ticket_bundle(ticket))
    assert (after.version_token, after.priority_ref) == (before.version_token, before.priority_ref)
