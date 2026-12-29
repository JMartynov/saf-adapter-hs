"""Offline: a customer's log with a known cause, found through the real MCP server over stdio.

Needs a support-agent-core with the attachment tools next to this checkout, else it is skipped.
"""

from __future__ import annotations

import gzip
import io
import json
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from test_mcp_over_stdio import StdioMcp, pytestmark, seeded

from saf_adapter_hs.emulator.server import HubSpotEmulator

pytest.importorskip(
    "saf_mcp_server.attachments", reason="needs support-agent-core with attachments"
)
__all__ = ["pytestmark"]

LIST, GET, READ = (
    "read_ticket:files",
    "open_ticket_file:file",
    "open_ticket_file:content",
)
HIDDEN = "Hunter2-geheim"
CALM = [f"2026-12-01 10:00:{n % 60:02} INFO  poll {n} ok" for n in range(5000)]
CAUSE = [
    "2026-12-01 10:01:00 INFO  login user=jane.doe@customer.example password=" + HIDDEN,
    "2026-12-01 10:01:01 ERROR could not reach db-prod-7.customer.example:27017",
    "2026-12-01 10:01:02 ERROR certificate expired on 2026-11-30",
]
FAULTY = "\n".join(CALM[:3000] + CAUSE + CALM[3000:]).encode()
KNOWN = {
    "problems": [
        {
            "id": "expired_certificate",
            "meaning": "The server's certificate has expired. Renew it on the server.",
            "all_of": ["certificate expired"],
        }
    ]
}


def zipped(**files: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name.replace("_", "."), content)
    return out.getvalue()


class Chat:
    def __init__(self, client: StdioMcp, ticket_id: str, files: dict[str, str]) -> None:
        self.client, self.ticket_id, self.files = client, ticket_id, files

    def call(self, tool: str, name: str | None = None, **extra: Any) -> dict[str, Any]:
        file = {} if name is None else {"file_id": self.files[name]}
        return self.client.call(tool, {"ticket_id": self.ticket_id, **file, **extra})

    def error(self, tool: str, name: str) -> str:
        arguments = {"ticket_id": self.ticket_id, "file_id": self.files[name]}
        result = self.client.ask(tool, arguments)
        assert result["isError"], result
        return str(result["content"][0]["text"])


FILES = {
    "client.log": FAULTY,
    "logs.zip": zipped(client_log=FAULTY, calm_log="\n".join(CALM).encode()),
    "client.log.gz": gzip.compress(FAULTY),
    "calm.log": "\n".join(CALM).encode(),
    "screen.png": b"\x89PNG\r\n\x1a\n" + bytes(100),
    "manual.pdf": b"%PDF-1.7 " + bytes(100),
}


@pytest.fixture
def start(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Iterator[Callable[..., Chat]]:
    clients: list[StdioMcp] = []

    def _start(in_the_chat: bool = True, **attachments: Any) -> Chat:
        path, ids = seeded(tmp_path, capsys)
        ticket_id = ids["gen_01_clean_connection"]
        config = yaml.safe_load(path.read_text("utf-8"))
        settings = config["adapter"]["settings"]
        settings.update(attachment_downloads_enabled=True, attachment_names_enabled=True)
        (tmp_path / "known.yaml").write_text(yaml.safe_dump(KNOWN), encoding="utf-8")
        section = {
            "enabled": True,
            "folder": str(tmp_path / "files"),
            "known_problems_file": str(tmp_path / "known.yaml"),
            **attachments,
        }
        chat = {"support_chat": {"attachments": section}}  # the older place, still accepted
        config["mcp"] |= chat if in_the_chat else {"attachments": section}
        path.write_text(yaml.safe_dump(config), encoding="utf-8")
        emulator = HubSpotEmulator(db_path=settings["emulator"]["data_db"])
        files = {name: str(emulator.add_file(name, data)) for name, data in FILES.items()}
        note = {"hs_note_body": "Files", "hs_attachment_ids": ";".join(files.values())}
        emulator.create("notes", note, [("tickets", int(ticket_id))])
        emulator.db.commit()
        emulator.db.close()
        clients.append(StdioMcp(path, tmp_path / "server.log"))
        clients[0].initialize()
        return Chat(clients[0], ticket_id, files)

    yield _start
    for client in clients:
        client.close()


@pytest.mark.parametrize("name", ["client.log", "logs.zip", "client.log.gz"])
def test_the_cause_in_the_log_is_found_and_the_file_is_shown_as_it_is(
    start: Callable[..., Chat], tmp_path: Path, name: str
) -> None:
    chat = start()
    listed = chat.call(LIST)
    assert name in json.dumps(listed) and "web form" in json.dumps(listed)
    assert "unmasked, including any passwords" in listed["note"]
    chat.call(GET, name)
    found = chat.call(READ, name)
    assert [p["problem_id"] for p in found["known_problems"]] == ["expired_certificate"]
    assert found["everything_read"] is True
    assert "not confirmed by the product team" in found["known_problems"][0]["certainty"]
    assert "certificate expired" in found["extract"]
    login = chat.call(READ, name, find="login user")["extract"]
    assert "db-prod-7.customer.example:27017" in login
    assert f"user=jane.doe@customer.example password={HIDDEN}" in login
    stored = " ".join(p.name for p in (tmp_path / "files").rglob("*.bin"))
    assert stored and "client" not in stored and "logs" not in stored
    private = (HIDDEN, "jane.doe", "db-prod-7", "customer.example", name)
    assert [p for p in private if p in chat.client.stderr()] == []


def test_a_file_is_read_without_the_support_chat(start: Callable[..., Chat]) -> None:
    chat = start(in_the_chat=False)
    tools = {t["name"]: t["inputSchema"] for t in chat.client.send("tools/list")["tools"]}
    parts = tools["read_ticket"]["properties"]["parts"]["items"]["enum"]
    assert "files" in parts and not {"stage", "guide"} & set(parts)
    assert "unmasked, including any passwords" in chat.call(LIST)["note"]
    found = chat.call(READ, "client.log")
    assert [p["problem_id"] for p in found["known_problems"]] == ["expired_certificate"]


def test_a_password_from_a_file_is_replaced_in_a_note(start: Callable[..., Chat]) -> None:
    chat = start()
    chat.call(GET, "client.log")
    chat.call(READ, "client.log", find="login user")
    cid = chat.call("read_ticket:messages")["correlation_id"]
    note = {"ticket_id": chat.ticket_id, "correlation_id": cid, "text": f"They use {HIDDEN}."}
    result = chat.client.ask("write_note:note", note)
    assert not result.get("isError"), result
    told = json.dumps(result)
    assert "WRITTEN" in told and "[REDACTED:SECRET] in 1 place" in told
    assert HIDDEN not in told + chat.client.stderr()


def test_passwords_can_be_hidden_by_a_setting(start: Callable[..., Chat]) -> None:
    chat = start(hide_passwords=True)
    chat.call(GET, "client.log")
    found = chat.call(READ, "client.log", find="login user")
    assert HIDDEN not in json.dumps(found) and "jane.doe" in found["extract"]


def test_a_log_without_a_known_cause_says_how_much_was_read(start: Callable[..., Chat]) -> None:
    chat = start()
    chat.call(GET, "calm.log")
    found = chat.call(READ, "calm.log")
    assert found["known_problems"] == [] and found["everything_read"] is True
    assert "No known problem found" in found["summary"] and "5000 lines" in found["summary"]


def test_a_screenshot_and_a_pdf_are_refused_with_a_reason(
    start: Callable[..., Chat], tmp_path: Path
) -> None:
    chat = start()
    assert "image_needs_engineers_ok" in chat.error(GET, "screen.png")
    assert "PDF" in chat.error(GET, "manual.pdf")
    assert not [p for p in (tmp_path / "files").rglob("*") if p.is_file()]


def test_without_the_setting_there_are_no_attachment_tools(start: Callable[..., Chat]) -> None:
    chat = start(enabled=False)
    tools = {t["name"]: t["inputSchema"] for t in chat.client.send("tools/list")["tools"]}
    assert "open_ticket_file" not in tools
    assert "files" not in tools["read_ticket"]["properties"]["parts"]["items"]["enum"]
