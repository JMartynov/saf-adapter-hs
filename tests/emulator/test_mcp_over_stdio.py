"""H04-TC-15: Claude's view of the quick-start: ``saf-mcp-server`` over stdio on a seeded emulator.

The server runs as a subprocess, as Claude Code / Claude Desktop start it, and is driven with
raw MCP JSON-RPC (no LLM, no network). It is restarted once to prove that notes persist and that a
second propose is idempotent. Runs wherever the sibling core checkout is installed (CI checks it
out); skips otherwise.
"""

from __future__ import annotations

import importlib.util
import json
import queue
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from conftest import CORE_FIXTURES
from saf_testkit import steps
from saf_testkit.models import BASE_TOOLS

from saf_adapter_hs.emulator.cli import main as emulator_cli

SUITE = CORE_FIXTURES / "generic_suite_v1.jsonl"
KNOWLEDGE = CORE_FIXTURES / "generic_knowledge_v1.jsonl"
TIMEOUT_SEC = 30

pytestmark = [
    pytest.mark.skipif(
        importlib.util.find_spec("saf_mcp_server") is None,
        reason="H-04 e2e: saf-mcp-server is not installed (needs the sibling support-agent-core)",
    ),
    pytest.mark.skipif(
        not SUITE.is_file(), reason=f"H-04 e2e: core fixtures not found at {CORE_FIXTURES}"
    ),
]


class StdioMcp:
    """A minimal MCP client over the server's stdin/stdout (newline-delimited JSON-RPC)."""

    def __init__(self, config: Path, log: Path) -> None:
        command = [sys.executable, "-m", "saf_mcp_server.server"]
        # stderr goes to a file: an unread pipe would fill up with the server's logs and block it
        self.log = log
        self.log_file = log.open("w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [*command, "--transport", "stdio", "--config", str(config)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.log_file,
            text=True,
            encoding="utf-8",
        )
        self.lines: queue.Queue[str] = queue.Queue()
        self.next_id = 0
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self.lines.put(line)

    def send(
        self, method: str, params: dict[str, Any] | None = None, *, notify: bool = False
    ) -> Any:
        assert self.proc.stdin is not None
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        if not notify:
            self.next_id += 1
            message["id"] = self.next_id
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()
        if notify:
            return None
        while True:
            try:
                reply = json.loads(self.lines.get(timeout=TIMEOUT_SEC))
            except queue.Empty:
                raise AssertionError(f"no reply to {method}: {self.stderr()}") from None
            if reply.get("id") == self.next_id:  # skip server notifications
                assert "error" not in reply, reply
                return reply["result"]

    def initialize(self) -> dict[str, Any]:
        params = {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "h04-e2e", "version": "0"},
        }
        result = self.send("initialize", params)
        self.send("notifications/initialized", notify=True)
        assert isinstance(result, dict)
        return result

    def ask(self, step: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """The whole answer. ``step``: a tool or one part of it (``saf_testkit/steps.py``)."""
        name, given = steps.request(step, arguments)
        return dict(self.send("tools/call", {"name": name, "arguments": given}))

    def call(self, step: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """The part's own answer."""
        result = self.ask(step, arguments)
        assert not result.get("isError"), result
        return steps.answer(step, result["structuredContent"])

    def stderr(self) -> str:
        self.close()
        return self.log.read_text(encoding="utf-8")[-2000:]

    def close(self) -> None:
        if self.proc.poll() is None:
            assert self.proc.stdin is not None
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=TIMEOUT_SEC)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.log_file.close()


def seeded(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> tuple[Path, dict[str, str]]:
    state = tmp_path / "demo"
    args = ["seed", "--dir", str(state), "--fixtures", str(SUITE), "--knowledge", str(KNOWLEDGE)]
    assert emulator_cli([*args, "--format", "json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    return state / "saf.yaml", {r["case_id"]: r["ticket_id"] for r in rows}


def test_h04_tc_15_claude_quickstart_over_stdio_survives_a_restart(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config, ids = seeded(tmp_path, capsys)
    ticket_id = ids["gen_01_clean_connection"]
    proposal = {
        "draft": {
            "text": "Please check host, port, firewall and DNS settings.",
            "cited_kb_ids": ["gkb_connection_01"],
        }
    }

    first = StdioMcp(config, tmp_path / "server_1.log")
    try:
        assert first.initialize()["serverInfo"]["name"]
        tools = {t["name"] for t in first.send("tools/list")["tools"]}
        assert tools == BASE_TOOLS
        bundle = first.call("read_ticket:messages", {"ticket_id": ticket_id})
        assert "Cannot connect" in bundle["subject"]
        hits = first.call("search_knowledge", {"query": "cannot connect firewall DNS"})
        assert "gkb_connection_01" in [r["kb_id"] for r in hits["results"]]
        sla = first.call("read_ticket:times", {"ticket_id": ticket_id})
        assert 119 <= sla["waiting_staff_min"] <= 130  # a new ticket, two hours old (#8)
        args = {
            "ticket_id": ticket_id,
            "correlation_id": bundle["correlation_id"],
            "content": proposal,
        }
        written = first.call("write_note:draft", args)
        assert written["status"] == "WRITTEN" and written["already_existed"] is False, written
    finally:
        first.close()

    second = StdioMcp(config, tmp_path / "server_2.log")  # Claude restarted the server
    try:
        second.initialize()
        again = second.call("read_ticket:messages", {"ticket_id": ticket_id})
        notes = [e for e in again["entries"] if e["entry_id"] == f"note:{written['note_id']}"]
        assert len(notes) == 1, again["entries"]
        assert again["correlation_id"] == bundle["correlation_id"]
        # A new session has no evidence yet: cited articles must be read again (Grounding
        # Verifier), exactly as Claude does in a new conversation.
        second.call("search_knowledge", {"query": "cannot connect firewall DNS"})
        repeat = second.call("write_note:draft", args)
        assert repeat["already_existed"] is True, json.dumps(repeat)
        assert repeat["note_id"] == written["note_id"]
    finally:
        second.close()
