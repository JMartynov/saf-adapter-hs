"""Shared helpers: an adapter wired straight to an in-memory emulator, plus fixture paths."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from saf_adapter_hs.adapter import HubSpotAdapter
from saf_adapter_hs.client import HubSpotClient
from saf_adapter_hs.config import HubSpotSettings
from saf_adapter_hs.emulator.fixtures import load_cases
from saf_adapter_hs.emulator.server import HubSpotEmulator
from saf_adapter_hs.pace import Pace, SearchPace

DATA = Path(__file__).parent / "data"
MINI_SUITE = DATA / "mini_suite.jsonl"
MINI_CRM = DATA / "mini_crm.jsonl"
ROOT = Path(__file__).resolve().parents[1]
CORE_FIXTURES = ROOT.parent / "support-agent-core" / "fixtures"


@dataclass
class Wired:
    adapter: HubSpotAdapter
    emulator: HubSpotEmulator
    ids: dict[str, int]
    sleeps: list[float]

    def ticket(self, case_id: str) -> str:
        return str(self.ids[case_id])


def wire(
    faults: Iterable[str] = (),
    *,
    suite: Path = MINI_SUITE,
    crm: Path | None = MINI_CRM,
    **settings: Any,
) -> Wired:
    emulator = HubSpotEmulator(faults=faults)
    ids = load_cases(emulator, suite, crm)
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    http = httpx.AsyncClient(transport=emulator.transport(), base_url="https://emulator.test")
    client = HubSpotClient(http, sleep=sleep, get_max_attempts=settings.pop("get_max_attempts", 3))
    adapter = HubSpotAdapter(HubSpotSettings(**settings), client)
    return Wired(adapter, emulator, ids, sleeps)


@pytest.fixture(autouse=True)
def _no_waiting_between_searches(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test talks to HubSpot, so its limits are not needed. The limits themselves are tested in
    ``emulator/test_ticket_search.py`` and ``emulator/test_request_pace.py``."""
    monkeypatch.setattr("saf_adapter_hs.client.RequestPace", lambda: Pace(100_000))
    monkeypatch.setattr("saf_adapter_hs.client.SearchPace", lambda *_: SearchPace(1000))


@pytest.fixture
def wired() -> Wired:
    return wire()
