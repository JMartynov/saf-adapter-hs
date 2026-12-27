"""H-04: ``saf-hubspot-emulator seed / list`` (H04-TC-01…10)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Coroutine
from pathlib import Path
from typing import Any, TypeVar

import pytest
import yaml
from conftest import MINI_SUITE
from saf_adapter_sdk import ValidationAdapterError

from saf_adapter_hs.adapter import create_adapter
from saf_adapter_hs.config import HubSpotSettings
from saf_adapter_hs.emulator import cli
from saf_adapter_hs.emulator.cli import main

DATA = Path(__file__).parents[1] / "data"
MINI_KNOWLEDGE = DATA / "mini_knowledge.jsonl"
CASES = [json.loads(x)["case_id"] for x in MINI_SUITE.read_text(encoding="utf-8").splitlines() if x]
T = TypeVar("T")


def run(coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def seed(state: Path, *extra: str) -> int:
    args = ["seed", "--dir", str(state), "--fixtures", str(MINI_SUITE)]
    return main([*args, "--knowledge", str(MINI_KNOWLEDGE), *extra])


def db_rows(state: Path, sql: str) -> list[tuple[Any, ...]]:
    con = sqlite3.connect(state / "emulator.sqlite")
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def json_rows(state: Path, capsys: pytest.CaptureFixture[str]) -> list[dict[str, str]]:
    capsys.readouterr()
    assert main(["list", "--dir", str(state), "--format", "json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert isinstance(rows, list)
    return rows


def test_h04_tc_01_seed_creates_db_manifest_and_table(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "demo"
    assert seed(state) == 0
    out = capsys.readouterr().out
    assert (state / "emulator.sqlite").is_file()
    assert (state / "run_manifest_claude-mcp.json").is_file()
    tickets = db_rows(state, "SELECT id, properties FROM objects WHERE type = 'tickets'")
    assert len(tickets) == len(CASES)
    for object_id, _props in tickets:
        assert any(line.split()[0] == str(object_id) for line in out.splitlines() if line.strip())
    for case_id in CASES:
        assert case_id in out
    assert "Synthetic mini_01_basic" in out
    assert "[AUTOTEST:" not in out
    assert "@" not in out  # no contact data in the table


def test_h04_tc_02_json_rows_match_the_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "demo"
    assert seed(state, "--format", "json") == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["case_id"] for r in rows] == CASES
    ids = {str(i) for (i,) in db_rows(state, "SELECT id FROM objects WHERE type = 'tickets'")}
    assert {r["ticket_id"] for r in rows} == ids
    assert all(set(r) == {"ticket_id", "case_id", "subject"} for r in rows)


def test_h04_tc_03_generated_config_is_valid_and_has_no_secret(tmp_path: Path) -> None:
    state = tmp_path / "demo"
    policy = tmp_path / "policy.yaml"
    policy.write_text("topics: {}\n", encoding="utf-8")
    assert seed(state, "--policy-file", str(policy), "--acl-scopes", "support,all") == 0
    text = (state / "saf.yaml").read_text(encoding="utf-8")
    config = yaml.safe_load(text)
    assert config["adapter"]["plugin"] == "hubspot"
    settings = HubSpotSettings.model_validate(config["adapter"]["settings"])
    assert settings.mode == "emulator"
    assert settings.acl_scope_property == "saf_acl_scope"
    assert settings.emulator.data_db is not None and settings.emulator.data_db.is_absolute()
    assert settings.emulator.data_db.resolve() == (state / "emulator.sqlite").resolve()
    assert settings.knowledge_file is not None and settings.knowledge_file.is_absolute()
    assert settings.knowledge_file.is_file()
    files = [state / "stage_policy.yaml", policy]  # the user's own file is last, so it wins (#8)
    assert [Path(p) for p in config["core"]["policy_files"]] == [f.resolve() for f in files]
    assert config["core"]["knowledge_visibility"] == "internal"
    mcp = config["mcp"]
    assert mcp["acl_scopes"] == ["support", "all"]
    assert mcp["database"] == "saf_mcp.sqlite"
    assert mcp["token_env"] == "SAF_MCP_TOKEN"  # noqa: S105 - variable name
    assert {"tenant_id", "staff_ref"} <= set(mcp)
    lowered = text.lower()
    assert "bearer" not in lowered and "password" not in lowered and "secret" not in lowered


def test_h04_tc_04_rerun_without_reset_is_idempotent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "demo"
    assert seed(state) == 0
    before = db_rows(state, "SELECT id, type FROM objects ORDER BY id")
    first = json_rows(state, capsys)
    assert seed(state) == 0
    captured = capsys.readouterr()
    assert "already seeded" in (captured.err + captured.out).lower()
    assert db_rows(state, "SELECT id, type FROM objects ORDER BY id") == before
    assert json_rows(state, capsys) == first


def test_h04_tc_05_other_fixtures_without_reset_fail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "demo"
    assert seed(state) == 0
    other = tmp_path / "other.jsonl"
    other.write_text(MINI_SUITE.read_text(encoding="utf-8").splitlines()[0] + "\n", "utf-8")
    capsys.readouterr()
    code = main(["seed", "--dir", str(state), "--fixtures", str(other)])
    assert code == 2
    assert "--reset" in capsys.readouterr().err


def test_h04_tc_06_reset_reseeds_and_removes_the_mcp_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "demo"
    assert seed(state) == 0
    con = sqlite3.connect(state / "emulator.sqlite")
    con.execute(
        "INSERT INTO objects (type, properties, created_ms, updated_ms) "
        "VALUES ('notes', '{}', 0, 0)"
    )
    con.commit()
    con.close()
    (state / "saf_mcp.sqlite").write_bytes(b"ledger")
    (state / "saf_mcp.sqlite-wal").write_bytes(b"wal")
    (state / "keep.txt").write_text("user file", encoding="utf-8")
    assert seed(state, "--reset") == 0
    assert not (state / "saf_mcp.sqlite").exists()
    assert not (state / "saf_mcp.sqlite-wal").exists()
    assert (state / "keep.txt").read_text(encoding="utf-8") == "user file"
    notes = db_rows(
        state, "SELECT COUNT(*) FROM objects WHERE type = 'notes' AND properties = '{}'"
    )
    assert notes == [(0,)]
    assert len(json_rows(state, capsys)) == len(CASES)


def test_h04_tc_07_a_foreign_database_needs_reset_which_replaces_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    alone = tmp_path / "alone"  # not ours: never touched
    alone.mkdir()
    make_foreign_db(alone / "emulator.sqlite")
    before = snapshot(alone)
    assert seed(alone, "--reset") == 2
    assert snapshot(alone) == before
    state = tmp_path / "demo"  # ours (seed.json): the DB name in it belongs to this command
    state.mkdir()
    (state / "seed.json").write_text('{"run_id": "claude-mcp"}', encoding="utf-8")
    make_foreign_db(state / "emulator.sqlite")
    capsys.readouterr()
    assert seed(state) == 2
    assert "not an emulator database" in capsys.readouterr().err
    assert seed(state, "--reset") == 0
    assert len(json_rows(state, capsys)) == len(CASES)


def make_foreign_db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE important (x TEXT)")
    con.commit()
    con.close()


def test_h04_tc_08_missing_fixtures_fail_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "demo"
    code = main(["seed", "--dir", str(state), "--fixtures", str(tmp_path / "nope.jsonl")])
    assert code == 2
    assert "--fixtures" in capsys.readouterr().err
    assert not (state / "emulator.sqlite").exists()
    missing_kb = ["--knowledge", str(tmp_path / "nope_kb.jsonl")]
    assert main(["seed", "--dir", str(state), "--fixtures", str(MINI_SUITE), *missing_kb]) == 2
    assert "--knowledge" in capsys.readouterr().err
    assert not (state / "emulator.sqlite").exists()


def test_h04_tc_09_list_prints_the_table_or_a_hint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "demo"
    assert main(["list", "--dir", str(state)]) == 2
    assert "seed" in capsys.readouterr().err
    assert seed(state) == 0
    capsys.readouterr()
    assert main(["list", "--dir", str(state)]) == 0
    out = capsys.readouterr().out
    for case_id in CASES:
        assert case_id in out


def test_h04_tc_10_knowledge_and_notes_persist_through_the_generated_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "demo"
    assert seed(state) == 0
    rows = json_rows(state, capsys)
    ticket_id = next(r["ticket_id"] for r in rows if r["case_id"] == "mini_02_plain")
    settings = yaml.safe_load((state / "saf.yaml").read_text(encoding="utf-8"))["adapter"]
    cid = "saf-h04tc10000000000000000000000000"

    async def write_then_read() -> tuple[int, str, str | None]:
        first = create_adapter(settings["settings"])
        knowledge = await first.list_knowledge()
        result = await first.add_internal_note(ticket_id, "Synthetic H-04 note.", cid)
        await first.aclose()
        second = create_adapter(settings["settings"])  # a "restarted server"
        found = await second.find_note_by_correlation_id(ticket_id, cid)
        await second.aclose()
        return len(knowledge), result.note_id or "", found.note_id if found else None

    count, note_id, found_id = run(write_then_read())
    assert count == 1  # the draft article is not listed
    assert note_id and found_id == note_id


def test_h04_tc_16_crm_graph_is_seeded(tmp_path: Path) -> None:
    state = tmp_path / "demo"
    assert seed(state, "--crm", str(DATA / "mini_crm.jsonl")) == 0
    kinds = dict(db_rows(state, "SELECT type, COUNT(*) FROM objects GROUP BY type"))
    assert kinds.get("companies", 0) >= 1
    assert kinds["tickets"] == len(CASES)
    missing = ["--fixtures", str(MINI_SUITE), "--crm", str(tmp_path / "no.jsonl")]
    assert main(["seed", "--dir", str(tmp_path / "x"), *missing]) == 2


SIDECARS = (
    "emulator.sqlite-journal",
    "emulator.sqlite-wal",
    "emulator.sqlite-shm",
    "saf_mcp.sqlite-wal",
    ".saf_mcp.sqlite.reset",
)


def snapshot(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}


def test_h04_tc_17_a_folder_this_command_did_not_create_is_never_touched(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "someone_else"
    state.mkdir()
    (state / "saf_mcp.sqlite").write_bytes(b"someone's ledger")
    (state / "seed.json").write_text('{"run_id": "other-run"}', encoding="utf-8")
    before = snapshot(state)
    for extra in ((), ("--reset",)):
        capsys.readouterr()
        assert seed(state, *extra) == 2
        assert "not created by saf-hubspot-emulator" in capsys.readouterr().err
        assert snapshot(state) == before


def test_h04_tc_18_a_hand_written_saf_yaml_is_never_overwritten(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    alone = tmp_path / "alone"
    alone.mkdir()
    (alone / "saf.yaml").write_bytes(b"adapter: {plugin: mine}\n")
    assert seed(alone) == 2  # not empty, not ours
    assert snapshot(alone) == {"saf.yaml": b"adapter: {plugin: mine}\n"}
    state = tmp_path / "demo"
    assert seed(state) == 0
    (state / "saf.yaml").write_text("# my own config\n", encoding="utf-8")
    before = snapshot(state)
    for extra in ((), ("--reset",)):
        capsys.readouterr()
        assert seed(state, *extra) == 2
        assert "never overwritten" in capsys.readouterr().err
        assert snapshot(state) == before


def test_h04_tc_19_reset_deletes_nothing_when_one_file_is_in_use(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "demo"
    assert seed(state) == 0
    (state / "saf_mcp.sqlite").write_bytes(b"ledger in use")
    before = snapshot(state)
    real_rename = Path.rename

    def rename(self: Path, target: Any) -> Path:
        if self.name == "saf_mcp.sqlite":  # what Windows does while the server holds the file
            raise PermissionError(13, "in use")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    capsys.readouterr()
    assert seed(state, "--reset") == 2
    assert "nothing was deleted" in capsys.readouterr().err
    assert snapshot(state) == before  # no partial delete, no leftovers


def test_h04_tc_20_other_crm_without_reset_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "demo"
    assert seed(state) == 0
    capsys.readouterr()
    assert seed(state, "--crm", str(DATA / "mini_crm.jsonl")) == 2
    assert "--reset" in capsys.readouterr().err
    assert seed(state, "--crm", str(DATA / "mini_crm.jsonl"), "--reset") == 0
    assert seed(state, "--crm", str(DATA / "mini_crm.jsonl")) == 0  # same inputs: idempotent


def test_h04_tc_21_an_unfinished_seed_asks_for_reset(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "demo"
    assert seed(state) == 0
    info = json.loads((state / "seed.json").read_text(encoding="utf-8"))
    (state / "seed.json").write_text(json.dumps({**info, "complete": False}), encoding="utf-8")
    capsys.readouterr()
    assert seed(state) == 2
    assert "did not finish" in capsys.readouterr().err
    assert seed(state, "--reset") == 0
    assert json.loads((state / "seed.json").read_text(encoding="utf-8"))["complete"] is True


def test_h04_tc_22_other_inputs_without_reset_fail_and_same_inputs_change_no_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "demo"
    policy = tmp_path / "policy.yaml"
    policy.write_text("topics: {}\n", encoding="utf-8")
    other_kb = tmp_path / "kb.jsonl"
    other_kb.write_bytes(MINI_KNOWLEDGE.read_bytes())
    inputs = ("--acl-scopes", "l1,all", "--tenant", "t1", "--staff-ref", "s1")
    assert seed(state, *inputs, "--policy-file", str(policy)) == 0
    before = snapshot(state)
    assert seed(state, *inputs, "--policy-file", str(policy)) == 0  # identical re-run
    assert snapshot(state) == before
    variants = {
        "--acl-scopes": ("--tenant", "t1", "--staff-ref", "s1", "--policy-file", str(policy)),
        "--tenant": ("--acl-scopes", "l1,all", "--staff-ref", "s1", "--policy-file", str(policy)),
        "--staff-ref": ("--acl-scopes", "l1,all", "--tenant", "t1", "--policy-file", str(policy)),
        "--policy-file": inputs,
        "--templates": (*inputs, "--policy-file", str(policy), "--templates", str(MINI_KNOWLEDGE)),
    }
    for option, args in variants.items():
        capsys.readouterr()
        assert seed(state, *args) == 2, option
        assert option in capsys.readouterr().err, option
        assert snapshot(state) == before, option
    base = ["seed", "--dir", str(state), "--fixtures", str(MINI_SUITE)]
    assert main([*base, "--knowledge", str(other_kb), *inputs, "--policy-file", str(policy)]) == 2
    assert "--knowledge" in capsys.readouterr().err
    config = yaml.safe_load((state / "saf.yaml").read_text(encoding="utf-8"))
    assert config["mcp"]["acl_scopes"] == ["l1", "all"]


def test_h04_tc_23_a_folder_owned_through_the_run_manifest_only(tmp_path: Path) -> None:
    state = tmp_path / "demo"
    assert seed(state) == 0
    (state / "seed.json").unlink()
    (state / "saf.yaml").unlink()
    (state / "notes.txt").write_text("x", encoding="utf-8")  # not empty
    assert seed(state) == 2  # no seed.json: the earlier seed counts as unfinished
    assert seed(state, "--reset") == 0
    assert (state / "notes.txt").is_file()


def test_h04_tc_24_an_interrupted_seed_stays_owned_and_reset_recovers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "demo"
    seen: dict[str, Any] = {}

    async def crash(request: cli.SeedRequest) -> None:
        seen.update(json.loads((request.state / "seed.json").read_text(encoding="utf-8")))
        request.db.write_bytes(b"")  # an empty, schema-less DB and the sidecars a crash leaves
        for name in SIDECARS:
            (state / name).write_bytes(b"left by a crash")
        raise ValidationAdapterError("synthetic crash")

    monkeypatch.setattr(cli, "_seed_emulator", crash)
    assert seed(state) == 2
    assert seen["complete"] is False and seen["run_id"] == "claude-mcp"
    monkeypatch.undo()
    capsys.readouterr()
    assert seed(state) == 2
    assert "--reset" in capsys.readouterr().err
    cli._remove_owned(state.resolve())  # the reset step alone, before a new seed could hide it
    assert not [n for n in SIDECARS if (state / n).exists()]
    assert not (state / "emulator.sqlite").exists()
    assert seed(state, "--reset") == 0
    assert len(json_rows(state, capsys)) == len(CASES)


def test_h04_tc_25_a_locked_or_broken_database_is_reported_without_reset(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "demo"
    assert seed(state) == 0

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(sqlite3, "connect", broken)
    capsys.readouterr()
    assert seed(state) == 2
    assert "locked or needs recovery" in capsys.readouterr().err


def test_h04_tc_26_seed_json_without_complete_is_unfinished(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "demo"
    assert seed(state) == 0
    info = json.loads((state / "seed.json").read_text(encoding="utf-8"))
    del info["complete"]
    (state / "seed.json").write_text(json.dumps(info), encoding="utf-8")
    capsys.readouterr()
    assert seed(state) == 2
    assert "did not finish" in capsys.readouterr().err


def test_h04_tc_27_stale_reset_leftovers_are_cleaned(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "demo"
    assert seed(state) == 0
    (state / ".emulator.sqlite.reset").write_bytes(b"left over by a killed reset")
    (state / ".seed.json.reset").write_bytes(b"{}")
    # no live file of this name: the leftover goes only through the cleanup, on every OS
    (state / ".saf_mcp.sqlite-wal.reset").write_bytes(b"stale")
    capsys.readouterr()
    assert seed(state, "--reset") == 0
    assert not [p.name for p in state.iterdir() if p.name.endswith(".reset")]


def test_h04_tc_28_delete_and_rollback_errors_are_clean_exits(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "demo"
    assert seed(state) == 0
    (state / "saf_mcp.sqlite").write_bytes(b"ledger")
    real_unlink = Path.unlink

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name == ".emulator.sqlite.reset":
            raise PermissionError(13, "denied")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    capsys.readouterr()
    assert seed(state, "--reset") == 2
    assert "delete it by hand" in capsys.readouterr().err
    monkeypatch.undo()
    real_rename = Path.rename

    def rename(self: Path, target: Any) -> Path:
        if self.name in ("saf_mcp.sqlite", ".emulator.sqlite.reset"):
            raise PermissionError(13, "in use")
        return real_rename(self, target)

    state2 = tmp_path / "demo2"
    assert seed(state2) == 0
    (state2 / "saf_mcp.sqlite").write_bytes(b"ledger")
    monkeypatch.setattr(Path, "rename", rename)
    capsys.readouterr()
    assert seed(state2, "--reset") == 2
    assert "rename it by hand" in capsys.readouterr().err


def test_h04_tc_29_header_must_be_at_the_start_and_bad_paths_exit_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "demo"
    assert seed(state) == 0
    generated = (state / "saf.yaml").read_text(encoding="utf-8")
    (state / "saf.yaml").write_text("# my edits\n" + generated, encoding="utf-8")
    assert seed(state, "--reset") == 2
    (state / "saf.yaml").write_bytes(b"\xff\xfe not utf-8")
    assert seed(state, "--reset") == 2
    assert "never overwritten" in capsys.readouterr().err
    a_file = tmp_path / "file.txt"
    a_file.write_text("x", encoding="utf-8")
    assert seed(a_file) == 2
    assert "is a file" in capsys.readouterr().err


def test_h04_tc_30_a_hand_damaged_seed_asks_for_reset(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "demo"
    assert seed(state) == 0
    (state / "emulator.sqlite").unlink()  # DB deleted by hand, manifest still there
    capsys.readouterr()
    assert seed(state) == 2
    err = capsys.readouterr().err
    assert "--reset" in err and "cleanup" not in err and "run id" not in err
    assert seed(state, "--reset") == 0
    con = sqlite3.connect(state / "emulator.sqlite")
    con.execute("DELETE FROM objects WHERE type = 'tickets'")  # DB no longer matches the seed
    con.commit()
    con.close()
    assert seed(state) == 2
    assert "no longer matches the seed" in capsys.readouterr().err


def test_h04_tc_31_tenant_staff_ref_and_scopes_are_validated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = (
        ("--tenant", ""),
        ("--tenant", "   "),
        ("--staff-ref", "jane doe@example.test"),
        ("--staff-ref", "x" * 129),
        ("--acl-scopes", " , ,"),
    )
    for option, value in bad:
        capsys.readouterr()
        assert seed(tmp_path / "demo", option, value) == 2, (option, value)
        assert option in capsys.readouterr().err
        assert not (tmp_path / "demo").exists()
    assert seed(tmp_path / "demo", "--staff-ref", "eng.1:a-b_c", "--tenant", "t") == 0


def test_h04_tc_32_a_missing_saf_yaml_is_written_again(tmp_path: Path) -> None:
    state = tmp_path / "demo"
    assert seed(state) == 0
    generated = (state / "saf.yaml").read_bytes()
    (state / "saf.yaml").unlink()
    assert seed(state) == 0  # same inputs, already seeded
    assert (state / "saf.yaml").read_bytes() == generated
