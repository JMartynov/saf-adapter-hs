"""Core issue #155: the lists of groups, statuses, priorities and categories have names."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from conftest import wire

from saf_adapter_hs.emulator.server import HubSpotEmulator


def test_every_list_has_names() -> None:
    found = asyncio.run(wire().adapter.list_directory_and_acl())
    assert {p.ref: p.name for p in found.priorities}["HIGH"] == "High"
    assert {c.ref: c.name for c in found.categories}["PRODUCT_ISSUE"] == "Product issue"
    assert found.groups[0].name == "Support Pipeline"
    assert {s.name for s in found.statuses} >= {"New", "Closed"}


@pytest.mark.parametrize("status", [403, 404])
def test_groups_are_there_without_the_right_to_read_the_options(
    status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: HubSpotEmulator, request: httpx.Request, body: object, id: str) -> object:
        return httpx.Response(status, json={"status": "error"})

    monkeypatch.setattr(HubSpotEmulator, "_route_property", refuse)
    found = asyncio.run(wire().adapter.list_directory_and_acl())
    assert found.groups and found.priorities == [] == found.categories
