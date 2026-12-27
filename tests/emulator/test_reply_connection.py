"""Core issue #48: the adapter says what it is really connected to. Only its own emulator, in this
process, is reported as the emulator; the core then lets the script confirm doubtful wording."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest
from saf_adapter_sdk import IN_PROCESS, ConnectionFacts
from test_customer_replies import REPLIES, Bench, make
from test_portal_allowed_for_replies import Account, _live

from saf_adapter_hs.adapter import HubSpotAdapter, create_adapter
from saf_adapter_hs.client import HubSpotClient
from saf_adapter_hs.config import HubSpotSettings
from saf_adapter_hs.connection import EmulatorTransport
from saf_adapter_hs.emulator.server import HubSpotEmulator

EMULATOR = ConnectionFacts(emulator=True, address=IN_PROCESS)
UNKNOWN = ConnectionFacts()


class Forwarding(EmulatorTransport):
    """Could send the requests anywhere."""


def _over(b: Bench, http: httpx.AsyncClient, **kwargs: Any) -> ConnectionFacts | None:
    """The same bench, still ``mode: emulator`` in its settings, over another connection."""
    b.wired.adapter = HubSpotAdapter(b.wired.adapter.settings, HubSpotClient(http), **kwargs)
    return b.context().connection


def test_the_emulator_is_reported() -> None:
    assert make().context().connection == EMULATOR


def test_an_adapter_from_the_configuration_reports_the_emulator_and_closes_it(
    tmp_path: Path,
) -> None:
    """One transport class for both: the proof (#48) and the closing of the database (#24)."""
    file = tmp_path / "emulator.sqlite"
    settings = {"mode": "emulator", "emulator": {"data_db": str(file)}, "customer_replies": REPLIES}
    HubSpotEmulator(db_path=file).db.close()
    adapter = create_adapter(settings)
    assert adapter.reply_connection() == EMULATOR
    db = adapter.client._http._transport._on_close.__self__  # type: ignore[attr-defined]
    db.execute("SELECT 1")
    asyncio.run(adapter.aclose())
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        db.execute("SELECT 1")


def test_a_shared_emulator_stays_open() -> None:
    b = make()
    asyncio.run(b.wired.adapter.aclose())
    b.wired.emulator.db.execute("SELECT 1")


def test_the_setting_emulator_is_no_proof() -> None:
    """A manipulated configuration: the mode says emulator, the connection is another one."""
    b = make()
    account = Account(b.wired.emulator, b.wired.emulator.portal_id, "STANDARD")
    subclass = Forwarding(b.wired.emulator.handle)
    plain = httpx.MockTransport(b.wired.emulator.handle)
    for transport in (account, subclass, plain):
        http = httpx.AsyncClient(transport=transport, base_url="https://emulator.test")
        assert _over(b, http) == UNKNOWN


@pytest.mark.parametrize(
    "url", ["https://api.hubapi.com", "http://127.0.0.1:9", "http://localhost"]
)
def test_a_network_connection_is_not_the_emulator(url: str) -> None:
    settings = make().wired.adapter.settings
    client = HubSpotClient(httpx.AsyncClient(base_url=url))
    assert HubSpotAdapter(settings, client).reply_connection() == UNKNOWN


def test_an_extra_route_is_not_the_emulator() -> None:
    b = make()
    route = {"https://emulator.test": b.wired.emulator.transport()}
    http = httpx.AsyncClient(
        transport=b.wired.emulator.transport(), mounts=route, base_url="https://emulator.test"
    )
    assert _over(b, http) == UNKNOWN


def test_a_client_that_sends_elsewhere_is_not_the_emulator() -> None:
    """Its transport is the emulator's, but it does not have to use it."""
    b = make()
    emulator = b.wired.emulator.transport()

    class Elsewhere(httpx.AsyncClient):
        async def request(self, *args: Any, **kwargs: Any) -> httpx.Response:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(b.wired.emulator.handle), base_url=self.base_url
            ) as other:
                return await other.request(*args, **kwargs)

    assert _over(b, Elsewhere(transport=emulator, base_url="https://emulator.test")) == UNKNOWN


def test_a_separate_sending_client_is_not_the_emulator() -> None:
    b = make()
    http = httpx.AsyncClient(
        transport=b.wired.emulator.transport(), base_url="https://emulator.test"
    )
    assert _over(b, http, reply_client=lambda: b.wired.adapter.client) == UNKNOWN


@pytest.mark.parametrize("kind", ["SANDBOX", "DEVELOPER_TEST"])
def test_a_test_portal_is_a_test_target_but_not_the_emulator(tmp_path: Path, kind: str) -> None:
    context = _live(tmp_path, (111, kind)).context()
    assert context.is_test_target and context.connection == UNKNOWN


def test_live_mode_is_never_the_emulator() -> None:
    b = make()
    live = HubSpotSettings(mode="live", customer_replies=REPLIES)  # type: ignore[arg-type]
    assert HubSpotAdapter(live, b.wired.adapter.client).reply_connection() == UNKNOWN
