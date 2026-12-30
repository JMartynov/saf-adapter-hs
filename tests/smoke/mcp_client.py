"""Starts the real ``saf-mcp-server`` over stdio and talks MCP JSON-RPC to it.

The server gets an allowlisted environment (:func:`server_env`), never the caller's: the HubSpot
key is the only secret in it, and only on the live backend. Nothing secret is on a command line.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
from collections.abc import AsyncIterator, Collection, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from saf_testkit import steps

from .report import SmokeError

TIMEOUT_SEC = 60
LINE_LIMIT = 16 * 1024 * 1024
#: What Python and the server need from the operating system, and the AI kill switch, which can
#: only switch writes off.
PASSED_VARS = (
    "PATH",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "USERPROFILE",
    "LANG",
    "LC_ALL",
    "SAF_AI_ENABLED",
    # The certificate authorities of this process. The connector ignores the proxies.
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
)
EXPECTED_TOOLS = frozenset({steps.READ, steps.KNOWLEDGE, steps.NOTE})


@dataclass(frozen=True)
class ServerLaunch:
    """How to start the MCP server. ``secrets`` holds values: never log or print it."""

    config: Path
    log: Path
    secrets: Mapping[str, str] = field(default_factory=dict, repr=False)
    #: The server's own database: it has a row for every write tool call, written first.
    database: Path | None = None

    def command(self) -> list[str]:
        module = ["-m", "saf_mcp_server.server", "--transport", "stdio"]
        return [sys.executable, *module, "--config", str(self.config)]


def server_env(environ: Mapping[str, str], secrets: Mapping[str, str]) -> dict[str, str]:
    upper = {name.upper(): value for name, value in environ.items()}
    passed = {name: upper[name] for name in PASSED_VARS if name in upper}
    return {**passed, **secrets}


class McpClient:
    def __init__(self, proc: asyncio.subprocess.Process, secrets: Collection[str] = ()) -> None:
        self.proc = proc
        self._secrets = secrets
        self._last_id = 0

    async def _send(self, message: Mapping[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps({"jsonrpc": "2.0", **message}) + "\n").encode())
        await self.proc.stdin.drain()

    async def request(self, method: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        self._last_id += 1
        await self._send({"id": self._last_id, "method": method, "params": dict(params or {})})
        try:
            async with asyncio.timeout(TIMEOUT_SEC):
                reply = await self._reply(self._last_id)
        except TimeoutError:
            raise SmokeError(f"the MCP server did not answer {method} in time") from None
        if "error" in reply:
            raise SmokeError(f"the MCP server refused {method}")
        return dict(reply["result"])

    async def _reply(self, wanted: int) -> dict[str, Any]:
        assert self.proc.stdout is not None
        while line := await self.proc.stdout.readline():
            try:
                message = json.loads(line)
            except ValueError:
                raise SmokeError("the MCP server wrote something else than MCP to stdout") from None
            if message.get("id") == wanted:
                return dict(message)
        raise SmokeError("the MCP server ended before it answered (see its log)")

    async def initialize(self) -> str:
        """The server's name."""
        client = {"name": "saf-smoke", "version": "0"}
        params = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": client}
        result = await self.request("initialize", params)
        await self._send({"method": "notifications/initialized"})
        return str(result["serverInfo"]["name"])

    async def tools(self) -> set[str]:
        return {str(t["name"]) for t in (await self.request("tools/list"))["tools"]}

    async def call(self, step: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """``step``: a tool, or one part of it (``saf_testkit/steps.py``)."""
        name, given = steps.request(step, arguments)
        params = {"name": name, "arguments": given}
        result = await self.request("tools/call", params)
        if result.get("isError"):
            text = " ".join(str(c.get("text", "")) for c in result.get("content") or [])
            for secret in self._secrets:  # before the text is cut: half a key is a leak too
                text = text.replace(secret, "[secret removed]")
            raise SmokeError(f"{step} failed: {text[:200]}")
        return steps.answer(step, result["structuredContent"])

    async def stop(self) -> None:
        """Ends the session as a client does (stdin closed); the server must exit by itself."""
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.close()
        try:
            async with asyncio.timeout(TIMEOUT_SEC):
                # stdout ends only when every process that inherited it is gone: no orphan is left
                await self.proc.stdout.read()
                code = await self.proc.wait()
        except TimeoutError:
            raise SmokeError("the MCP server or a child process of it did not exit") from None
        if code != 0:
            raise SmokeError(f"the MCP server ended with exit code {code}")


@asynccontextmanager
async def mcp_server(launch: ServerLaunch) -> AsyncIterator[McpClient]:
    """The server process; whatever happens, it is gone when the block ends."""
    with launch.log.open("ab") as log:
        proc = await asyncio.create_subprocess_exec(
            *launch.command(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            env=server_env(os.environ, launch.secrets),
            limit=LINE_LIMIT,
            start_new_session=sys.platform != "win32",
        )
        try:
            yield McpClient(proc, launch.secrets.values())
        finally:
            if proc.returncode is None:
                await _kill_tree(proc)
            proc._transport.close()  # type: ignore[attr-defined]  # closes our ends of the pipes


async def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    """``python.exe`` of a Windows virtual environment starts the real interpreter as a child."""
    if sys.platform == "win32":
        killer = await asyncio.create_subprocess_exec(
            *("taskkill", "/T", "/F", "/PID", str(proc.pid)),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        await killer.wait()
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError):
        proc.kill()
    await proc.wait()
