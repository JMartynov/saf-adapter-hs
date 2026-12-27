"""Issue #8: the waiting minutes of a seeded emulator ticket, with the generated ``saf.yaml``."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import MINI_SUITE
from saf_core.config import load_config, load_core_settings
from saf_core.guardrails.sla_math import SlaInput, SlaRules, calculate_sla_and_rules

from saf_adapter_hs.adapter import create_adapter
from saf_adapter_hs.emulator import cli
from saf_adapter_hs.emulator.server import PIPELINES, HubSpotEmulator

KNOWLEDGE = Path(__file__).parents[1] / "data" / "mini_knowledge.jsonl"
POLICY = "stage_policy.yaml"


def suite(folder: Path, events: list[dict[str, Any]]) -> Path:
    """One synthetic ticket, three hours old."""
    case = json.loads(MINI_SUITE.read_text(encoding="utf-8").splitlines()[0])
    created = {"event_type": "created", "from_value": None, "to_value": "new"}
    case["ticket"]["created_offset_hours"] = -3
    case["audit_events"] = [{**created, "offset_hours": -3, "actor_role": "system"}, *events]
    path = folder / "suite.jsonl"
    path.write_text(json.dumps(case) + "\n", encoding="utf-8")
    return path


def seed(folder: Path, *extra: str, events: list[dict[str, Any]] | None = None) -> int:
    data = ("--fixtures", str(suite(folder, events or [])), "--knowledge", str(KNOWLEDGE))
    return cli.main(["seed", "--dir", str(folder / "demo"), *data, *extra])


def waiting(folder: Path, later: timedelta = timedelta()) -> tuple[int | None, int | None]:
    """(staff, client) as the MCP server computes them, ``later`` than now; ``None``: unknown."""
    path = folder / "demo" / "saf.yaml"
    config = load_config(path, env={})
    rules = load_core_settings(config).sla_rules()

    async def read() -> Any:
        adapter = create_adapter(config.adapter.settings)
        ticket = cli.list_rows(path.parent)[0]["ticket_id"]
        try:
            return await adapter.get_ticket_bundle(ticket), await adapter.list_audit_events(ticket)
        finally:
            await adapter.aclose()

    bundle, events = asyncio.run(read())
    at = datetime.now(UTC) + later
    facts = calculate_sla_and_rules(SlaInput(bundle, events, None, None, "", at), rules)
    return facts.waiting_staff_min, facts.waiting_client_min


def minutes(folder: Path, later: timedelta = timedelta()) -> tuple[int, int]:
    staff, client = waiting(folder, later)
    assert staff is not None and client is not None
    return staff, client


def move(folder: Path, stage: str) -> None:
    emulator = HubSpotEmulator(db_path=folder / "demo" / "emulator.sqlite")
    ticket = cli.list_rows(folder / "demo")[0]["ticket_id"]
    emulator.update(int(ticket), {"hs_pipeline_stage": stage}, "CRM_UI")
    emulator.db.close()


def test_a_new_ticket_waits_for_the_staff_and_the_time_grows(tmp_path: Path) -> None:
    assert seed(tmp_path) == 0
    staff, client = minutes(tmp_path)
    assert 179 <= staff <= 182 and client == 0
    later, _ = minutes(tmp_path, timedelta(hours=2))
    assert 119 <= later - staff <= 122


@pytest.mark.parametrize(("stage", "grows"), [("2", (0, 60)), ("3", (60, 0)), ("4", (0, 0))])
def test_every_stage_counts_for_the_side_it_waits_for(
    tmp_path: Path, stage: str, grows: tuple[int, int]
) -> None:
    assert seed(tmp_path) == 0
    move(tmp_path, stage)
    first, then = (minutes(tmp_path, timedelta(hours=h)) for h in (1, 2))
    assert [b - a for a, b in zip(first, then, strict=True)] == pytest.approx(grows, abs=1)


def test_status_words_of_a_fixture_still_count(tmp_path: Path) -> None:
    """The seed puts the words of the fixture into the history, not the ids of the stages. The
    current stage is the last word: otherwise a change would seem to be lost."""
    change = {"event_type": "status_change", "actor_role": "l1"}
    events = [
        {**change, "from_value": "open", "to_value": "waiting_on_customer", "offset_hours": -2},
        {
            **change,
            "from_value": "waiting_on_customer",
            "to_value": "waiting_on_l2",
            "offset_hours": -1,
        },
    ]
    assert seed(tmp_path, events=events) == 0
    assert list(minutes(tmp_path)) == pytest.approx([60, 60], abs=1)


def test_the_policy_keeps_the_words_of_the_core_and_knows_only_real_stages(tmp_path: Path) -> None:
    assert seed(tmp_path) == 0
    rules = load_core_settings(load_config(tmp_path / "demo" / "saf.yaml", env={})).sla_rules()
    core, stages = SlaRules(), {stage["id"] for stage in PIPELINES[0]["stages"]}  # type: ignore[index]
    assert rules.waiting_staff_statuses - stages == core.waiting_staff_statuses
    assert rules.waiting_client_statuses - stages == core.waiting_client_statuses
    assert rules.waiting_staff_statuses & stages == {"1", "3"}
    assert rules.waiting_client_statuses & stages == {"2"}
    assert rules.not_waiting_statuses & stages == {"4"}
    assert rules.not_waiting_statuses - stages == core.not_waiting_statuses | {"new", "open"}


def test_a_policy_file_of_the_user_wins(tmp_path: Path) -> None:
    own = tmp_path / "own.yaml"
    own.write_text('waiting_staff_statuses: ["3"]\n', encoding="utf-8")
    assert seed(tmp_path, "--policy-file", str(own)) == 0
    assert waiting(tmp_path) == (None, None)  # now no list names the stage "New"


def test_a_folder_from_before_gets_the_policy_with_a_reset_only(tmp_path: Path) -> None:
    """A second run promises to change no file, and ``saf.yaml`` may have been edited."""
    assert seed(tmp_path) == 0
    demo = tmp_path / "demo"
    (demo / POLICY).unlink()
    config = yaml.safe_load((demo / "saf.yaml").read_text(encoding="utf-8"))
    del config["core"]["policy_files"]
    old = cli.CONFIG_HEADER + yaml.safe_dump(config)
    (demo / "saf.yaml").write_text(old, encoding="utf-8")
    assert seed(tmp_path) == 0
    assert (demo / "saf.yaml").read_text(encoding="utf-8") == old
    assert waiting(tmp_path) == (None, None)
    assert not (demo / POLICY).exists()
    assert seed(tmp_path, "--reset") == 0
    assert minutes(tmp_path)[0] >= 179


def test_a_missing_policy_that_the_config_names_is_written_again(tmp_path: Path) -> None:
    """Issue #40: else the server does not start, and the seed says that all is well."""
    assert seed(tmp_path) == 0
    policy = tmp_path / "demo" / POLICY
    written, config = policy.read_bytes(), (tmp_path / "demo" / "saf.yaml").read_bytes()
    policy.unlink()
    assert seed(tmp_path) == 0
    assert policy.read_bytes() == written
    assert (tmp_path / "demo" / "saf.yaml").read_bytes() == config


def test_a_policy_that_somebody_changed_is_never_overwritten(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert seed(tmp_path) == 0
    policy = tmp_path / "demo" / POLICY
    policy.write_text("# mine\n", encoding="utf-8")
    for extra in ((), ("--reset",)):
        assert seed(tmp_path, *extra) == 2
        assert "never overwritten" in capsys.readouterr().err
        assert policy.read_text(encoding="utf-8") == "# mine\n"
