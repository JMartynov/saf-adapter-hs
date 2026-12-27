"""H-17: the core's tools ``find_tickets`` and ``count_tickets`` over stdio, on the emulator."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from test_mcp_over_stdio import StdioMcp, pytestmark, seeded

__all__ = ["pytestmark"]


@pytest.fixture
def client(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Iterator[StdioMcp]:
    path, _ = seeded(tmp_path, capsys)
    config = yaml.safe_load(path.read_text("utf-8"))
    config["mcp"]["ticket_search"] = {"enabled": True}
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    server = StdioMcp(path, tmp_path / "server.log")
    server.initialize()
    yield server
    server.close()


def test_find_and_count_tickets(client: StdioMcp) -> None:
    counts = client.call("find_tickets:counts", {})
    everything = client.call("find_tickets:found", {"limit": 10})
    assert everything["total"] == counts["total"] > 1
    used = next(row for row in counts["statuses"] if row["count"])
    in_status = client.call("find_tickets:found", {"status": [used["status"]]})
    assert in_status["total"] == used["count"]
    assert {t["status"] for t in in_status["tickets"]} == {used["status"]}

    wanted = everything["tickets"][0]
    same = client.call("find_tickets:found", {"text": wanted["ticket_id"]})
    assert wanted["ticket_id"] in {t["ticket_id"] for t in same["tickets"]}
    nothing = client.call("find_tickets:found", {"text": "words that nobody wrote"})
    assert nothing["tickets"] == []
