"""``html.unescape`` raises on more than 4,300 decimal digits; a customer can send that."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import wire
from test_mcp_over_stdio import StdioMcp, pytestmark, seeded

from saf_adapter_hs.emulator.server import HubSpotEmulator
from saf_adapter_hs.markup import note_html, note_text, plain_text

ZEROS = "&#" + "0" * 4_400
NINES = "&#" + "9" * 4_400
CASES = [
    (f"a{ZEROS}65;b", "aAb"),
    (f"a{ZEROS}65 b", "aA b"),
    (f"a{NINES};b", "a\ufffdb"),
    (f"a{NINES} b", "a\ufffd b"),
    (f"a{ZEROS};b", "a\ufffdb"),
    ("a&#x" + "f" * 4_400 + ";b", "a\ufffdb"),
    ("&#65;&#0065;&#x41;&#8364;&amp;lt; &#; &#x; 100&#", "AAA\u20ac&lt; &#; &#x; 100&#"),
]


@pytest.mark.parametrize(("body", "text"), CASES)
def test_a_long_character_reference_is_read(body: str, text: str) -> None:
    assert plain_text(body) == note_text(body) == text


@pytest.mark.parametrize("body", [ZEROS + "32;", NINES + ";"])
def test_a_note_keeps_it_as_typed(body: str) -> None:
    assert note_text(note_html(body)) == body


def _put(emulator: HubSpotEmulator, ticket: str, text: str) -> None:
    """Into every customer text of a ticket that the adapter reads."""
    emulator.update(int(ticket), {"content": f"Content {text} end"}, "CRM_UI")
    for field in ("hs_email_text", "hs_email_html"):
        mail = {"hs_email_direction": "INCOMING_EMAIL", field: f"Mail {text} end"}
        emulator.create("emails", mail, [("tickets", int(ticket))])
    emulator.create("notes", {"hs_note_body": f"Note {text} end"}, [("tickets", int(ticket))])


@pytest.mark.parametrize("text", [ZEROS + "32;", NINES + ";"])
def test_the_ticket_stays_readable(text: str) -> None:
    w = wire()
    ticket = w.ticket("mini_02_plain")
    _put(w.emulator, ticket, text)
    bundle: Any = asyncio.run(w.adapter.get_ticket_bundle(ticket))
    assert sum(entry.body.endswith(" end") for entry in bundle.entries) == 4
    assert not asyncio.run(
        w.adapter.add_internal_note(ticket, f"Quoted: {text}", "saf-0123")
    ).already_existed


@pytest.mark.skipif(pytestmark[0].args[0], reason="saf-mcp-server is not installed")
@pytest.mark.skipif(pytestmark[1].args[0], reason="core fixtures not found")
def test_the_mcp_server_reads_such_a_ticket(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config, ids = seeded(tmp_path, capsys)
    data = yaml.safe_load(config.read_text(encoding="utf-8"))
    db = Path(data["adapter"]["settings"]["emulator"]["data_db"])
    ticket = ids["gen_01_clean_connection"]
    once = ZEROS + "32;"
    _put(HubSpotEmulator(db_path=db), ticket, f"{once} and {once.replace('&', '&amp;')}")
    server = StdioMcp(config, tmp_path / "server.log")
    try:
        server.initialize()
        asked = {"ticket_id": ticket}
        bundle = server.call("read_ticket:messages", asked)
        for tool in ("read_ticket:history", "read_ticket:times"):
            assert server.call(tool, asked)["ticket_id"] == ticket
        draft = {"text": "Please check the host."}
        note = {
            **asked,
            "correlation_id": bundle["correlation_id"],
            "content": {"draft": draft},
        }
        assert server.call("write_note:draft", note)["status"] == "WRITTEN"
    finally:
        server.close()
