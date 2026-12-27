"""Issue #24: after ``aclose()`` the emulator's database file can be deleted (also on Windows)."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from conftest import MINI_CRM, MINI_SUITE, wire

from saf_adapter_hs.adapter import create_adapter
from saf_adapter_hs.emulator.server import HubSpotEmulator


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[sqlite3.Connection]:
    """Every database the emulator opens. Linux deletes an open file, so the tests also ask the
    connection itself."""
    found: list[sqlite3.Connection] = []
    connect = sqlite3.connect

    def noted(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        found.append(connect(*args, **kwargs))
        return found[-1]

    monkeypatch.setattr(sqlite3, "connect", noted)
    return found


def is_closed(db: sqlite3.Connection) -> bool:
    try:
        db.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


def test_the_database_file_can_be_deleted_after_aclose(
    tmp_path: Path, opened: list[sqlite3.Connection]
) -> None:
    path = tmp_path / "emulator.sqlite"
    seeded = HubSpotEmulator(db_path=path)
    ticket = seeded.create("tickets", {"subject": "Synthetic"})
    seeded.db.close()

    async def use() -> None:
        adapter = create_adapter({"mode": "emulator", "emulator": {"data_db": str(path)}})
        try:
            assert (await adapter.get_ticket_bundle(str(ticket))).subject == "Synthetic"
            assert not is_closed(opened[-1])
        finally:
            await adapter.aclose()
        await adapter.aclose()  # a second call does no harm

    asyncio.run(use())
    assert [is_closed(db) for db in opened] == [True, True]
    path.unlink()


def test_an_adapter_that_was_never_used_closes_too(opened: list[sqlite3.Connection]) -> None:
    asyncio.run(create_adapter({"mode": "emulator"}).aclose())
    assert [is_closed(db) for db in opened] == [True]


def test_a_data_file_that_cannot_be_loaded_leaves_nothing_open(
    tmp_path: Path, opened: list[sqlite3.Connection]
) -> None:
    broken = tmp_path / "suite.jsonl"
    broken.write_text("{no json", encoding="utf-8")
    config = {"data_file": str(broken), "crm_file": str(MINI_CRM)}
    with pytest.raises(ValueError, match="Expecting"):
        create_adapter({"mode": "emulator", "emulator": config})
    assert [is_closed(db) for db in opened] == [True]


def test_an_emulator_of_the_caller_stays_open() -> None:
    w = wire(suite=MINI_SUITE)
    asyncio.run(w.adapter.aclose())
    assert w.emulator.db.execute("SELECT count(*) FROM objects").fetchone()[0] > 0
    w.emulator.db.close()
