"""Core issue #52: the script that puts a link to the ticket's chat into a ticket field."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import io
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import Wired, wire
from saf_mcp_server.chat import chat_link

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "chat_links.py"
SPEC = importlib.util.spec_from_file_location("chat_links", SCRIPT)
assert SPEC and SPEC.loader
links: Any = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(links)
FIRST, SECOND = "mini_01_basic", "mini_02_plain"


@pytest.fixture
def wired() -> Wired:
    """An emulated HubSpot; every ticket field exists in it."""
    return wire()


def _run(wired: Wired, *tickets: str, write: bool = True) -> list[str]:
    shown = io.StringIO()
    with contextlib.redirect_stdout(shown):
        asyncio.run(links.run(wired.adapter, tickets, write))
    return shown.getvalue().splitlines()


def _field(wired: Wired, ticket: str) -> str | None:
    params = {"properties": links.FIELD}
    path = f"{links.OBJECTS}/{ticket}"
    found = asyncio.run(wired.adapter.client.read("GET", path, params=params))
    value: str | None = found["properties"].get(links.FIELD)
    return value


def test_the_link_is_written_once(wired: Wired) -> None:
    ticket, other = wired.ticket(FIRST), wired.ticket(SECOND)
    assert _run(wired, ticket, write=False) == [f"ticket {ticket}: would get the link"]
    assert _field(wired, ticket) is None
    assert _run(wired, ticket) == [f"ticket {ticket}: link written"]
    assert _field(wired, ticket) == chat_link(ticket)
    writes = wired.adapter.client.write_requests
    assert _run(wired, ticket) == [f"ticket {ticket}: has the link"]
    assert wired.adapter.client.write_requests == writes
    assert _field(wired, other) is None


def test_another_text_in_the_field_stays(wired: Wired) -> None:
    ticket = wired.ticket(FIRST)
    wired.emulator.update(int(ticket), {links.FIELD: "ours"}, "CRM_UI")
    assert "CHECK" in _run(wired, ticket)[0]
    assert _field(wired, ticket) == "ours"


def test_an_unknown_ticket_does_not_stop_the_others(wired: Wired) -> None:
    ticket = wired.ticket(FIRST)
    assert _run(wired, "999999999", ticket)[1] == f"ticket {ticket}: link written"


def test_without_the_field_nothing_is_written(
    wired: Wired, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(*_: Any, **__: Any) -> httpx.Response:
        return httpx.Response(404, json={})

    monkeypatch.setattr(type(wired.emulator), "_route_property", missing)
    with pytest.raises(SystemExit, match="does not exist"):
        _run(wired, wired.ticket(FIRST))
    assert wired.adapter.client.write_requests == 0


def test_the_configuration_needs_the_support_chat(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "saf.yaml"
    for text in ("", "adapter: {plugin: hubspot}\nmcp: {}\n"):
        config.write_text(text, encoding="utf-8")
        with pytest.raises(SystemExit, match="support_chat is off"):
            links.main(["--config", str(config), "12"])
    config.write_text("mcp: {support_chat: {}}\n", encoding="utf-8")  # on, without stages
    assert links.main(["--config", str(config), "12"]) == 1
    assert "no adapter configured" in capsys.readouterr().err


def test_only_ticket_ids_are_accepted() -> None:
    with pytest.raises(SystemExit):
        links.main(["--config", "saf.yaml", "12?x=1"])
