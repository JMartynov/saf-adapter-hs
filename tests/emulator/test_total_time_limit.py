"""The time limit counts for the whole answer, and the environment names no other way to HubSpot.
The slow server is a real one on this computer: only a real connection shows what ``httpx`` does."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from saf_adapter_sdk import TransientNetworkError, WriteTimeoutUnknownOutcome

from saf_adapter_hs.adapter import create_adapter
from saf_adapter_hs.client import TRANSFER_SEC, HubSpotClient
from saf_adapter_hs.connection import live_http

LIMIT = 0.4
HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 1000\r\n\r\n"


async def _dripping(use: Callable[[HubSpotClient, list[str]], Awaitable[None]]) -> None:
    """A server that sends one byte every 0.05 seconds: no single wait is long."""
    asked: list[str] = []

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        asked.append((await reader.readline()).decode().split(" ")[0])
        try:
            writer.write(HEAD)
            for _ in range(200):
                writer.write(b" ")
                await writer.drain()
                await asyncio.sleep(0.05)
        except ConnectionError:
            pass  # the client has gone
        finally:
            writer.close()

    async def no_wait(_seconds: float) -> None:
        return None

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    http = live_http(f"http://127.0.0.1:{port}", "fake", 5.0)
    client = HubSpotClient(http, get_max_attempts=2, sleep=no_wait, total_sec=LIMIT)
    try:
        await use(client, asked)
    finally:
        await client.aclose()
        server.close()


def test_a_slow_answer_ends_at_the_limit() -> None:
    async def use(client: HubSpotClient, asked: list[str]) -> None:
        started = time.monotonic()
        with pytest.raises(TransientNetworkError):
            await client.read("GET", "/crm/v3/objects/tickets/1")
        assert time.monotonic() - started < 4 * LIMIT
        assert asked == ["GET", "GET"]  # a read may be repeated
        with pytest.raises(TransientNetworkError):
            await client.read_once("/files/v3/files/1")

    asyncio.run(_dripping(use))


def test_a_slow_answer_to_a_write_is_unclear_and_the_write_is_sent_once() -> None:
    async def use(client: HubSpotClient, asked: list[str]) -> None:
        with pytest.raises(WriteTimeoutUnknownOutcome) as lost:
            await client.write("POST", "/crm/v3/objects/notes", json={}, correlation_id="saf-1")
        assert lost.value.correlation_id == "saf-1"
        assert asked == ["POST"] and client.write_requests == 1

    asyncio.run(_dripping(use))


def test_a_run_that_is_stopped_stays_stopped() -> None:
    async def use(client: HubSpotClient, _asked: list[str]) -> None:
        reading = asyncio.create_task(client.read("GET", "/x"))
        await asyncio.sleep(LIMIT / 4)
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading

    asyncio.run(_dripping(use))


SECTIONS: dict[str, Any] = {
    "customer_replies": {"sender_actor_id": "A-1", "hold_property": "hold"},
    "field_changes": {"fields": ["priority"]},
}


def test_every_live_client_has_the_limit_and_ignores_a_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://proxy.example.test:3128")
    for name in ("HUBSPOT_SANDBOX_TOKEN", "HUBSPOT_REPLY_TOKEN", "HUBSPOT_CHANGE_TOKEN"):
        monkeypatch.setenv(name, "fake")
    adapter = create_adapter({"mode": "live", "timeout_sec": 7, **SECTIONS})
    for client in (adapter.client, adapter._sending_client(), adapter._changing_client()):
        assert client._total_sec == 7 + TRANSFER_SEC
        assert not client._http._mounts and client._http.trust_env is False
    asyncio.run(adapter.aclose())


def test_the_certificates_of_the_environment_still_count(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", "missing-ca.pem")
    with pytest.raises(OSError):
        live_http("https://api.hubapi.com", "fake", 1.0)
