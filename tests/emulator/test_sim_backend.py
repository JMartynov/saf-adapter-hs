"""Sim-backend tests: e2e via ticket-sim, sandbox guard,
search lag and partial seed."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import CORE_FIXTURES, MINI_CRM, MINI_SUITE
from saf_adapter_sdk import AdapterError, RunManifest, ValidationAdapterError
from saf_ticket_sim import cli

from saf_adapter_hs.client import HubSpotClient
from saf_adapter_hs.emulator.added_companies import AddedCompanies
from saf_adapter_hs.emulator.fixtures import autotest_email, load_cases, run_domain
from saf_adapter_hs.emulator.server import HubSpotEmulator
from saf_adapter_hs.emulator.sim_backend import (
    ASSOC_KEYS,
    EMULATOR_RATE_LIMIT,
    HubSpotSimBackend,
    SimSettings,
    load_manifest,
    manifest_path,
)
from saf_adapter_hs.errors import SandboxGuardError

#: Of the run id ``a`` * 64.
HASH_64A = "ffe054fe7ae0"


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# -------------------------------------------------------------------------

SUITES = {
    "mini": (MINI_SUITE, MINI_CRM, None),
    "generic": (
        CORE_FIXTURES / "generic_suite_v1.jsonl",
        None,
        CORE_FIXTURES / "generic_knowledge_v1.jsonl",
    ),
}


@pytest.mark.parametrize("name", list(SUITES))
def test_tc_05_02_ticket_sim_all_on_the_emulator(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SAF_TEST_MODE", "1")  # the local audit trail is cleaned too
    suite, crm, knowledge = SUITES[name]
    if not suite.exists():
        pytest.skip(f"{suite} is not checked out next to this repository")
    args = [
        "all",
        "--adapter",
        "hubspot",
        "--backend",
        "emulator",
        "--fixtures",
        str(suite),
        "--run-id",
        f"e2e_{name}",
        "--state-dir",
        str(tmp_path / "state"),
    ]
    if crm:
        args += ["--crm", str(crm)]
    if knowledge and knowledge.exists():
        args += ["--knowledge", str(knowledge)]
    started = time.perf_counter()
    code = cli.main(args)
    elapsed = time.perf_counter() - started
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    assert elapsed <= 5.0
    cases = sum(1 for line in suite.read_text(encoding="utf-8").splitlines() if line.strip())
    assert len(out["run"]) == cases
    # exactly the seeded objects plus one note per case that wrote one (found via associations)
    notes = sum(1 for outcome in out["run"].values() if outcome == "SUCCEEDED")
    assert out["cleanup"]["removed"] == out["seeded"] + notes
    assert not out["cleanup"]["warnings"]
    assert all(n == 0 for n in _local_rows(tmp_path / "state" / "sim.db").values())
    manifest = load_manifest(manifest_path(tmp_path / "state", f"e2e_{name}"))
    assert manifest.created == []  # cleared after a clean cleanup


def _local_rows(db: Path) -> dict[str, int]:
    import sqlite3

    from saf_storage_sqlite import TABLES

    conn = sqlite3.connect(db)
    try:
        return {
            t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: S608
            for t in TABLES
        }
    finally:
        conn.close()


def test_silent_write_is_failed_in_the_ledger(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(
        [
            "all",
            "--adapter",
            "hubspot",
            "--fixtures",
            str(MINI_SUITE),
            "--crm",
            str(MINI_CRM),
            "--run-id",
            "silent",
            "--state-dir",
            str(tmp_path / "s"),
        ]
    )
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    assert out["run"]["mini_06_silent"] == "FAILED"
    assert out["run"]["mini_04_timeout"] == "SUCCEEDED"  # reconciled, not retried


# -------------------------------------------------------------------------


def _sandbox_yaml(tmp_path: Path, allowed: str, forbidden: str) -> Path:
    path = tmp_path / "hubspot_sandbox.yaml"
    path.write_text(
        "portal_guard:\n"
        f"  allowed_sandbox_portal_ids: ['{allowed}']\n"
        f"  forbidden_prod_portal_ids: ['{forbidden}']\n",
        encoding="utf-8",
    )
    return path


def _live_backend(tmp_path: Path, emulator: HubSpotEmulator, **settings: Any) -> HubSpotSimBackend:
    backend = HubSpotSimBackend(SimSettings(backend="live", state_dir=tmp_path / "s", **settings))
    backend._http = lambda: httpx.AsyncClient(  # type: ignore[method-assign]
        transport=emulator.transport(), base_url="https://live.test"
    )
    return backend


def _mutations(emulator: HubSpotEmulator) -> list[tuple[str, str]]:
    return [r for r in emulator.requests if r[0] != "GET" and not r[1].endswith("/search")]


def test_tc_05_03_live_needs_the_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUBSPOT_SANDBOX_TOKEN", "pat-na1-FAKE-0000")
    emulator = HubSpotEmulator(portal_id="2000002")
    cfg = _sandbox_yaml(tmp_path, allowed="2000002", forbidden="9000009")
    backend = _live_backend(tmp_path, emulator, config_file=cfg, allow_live=False)
    with pytest.raises(SandboxGuardError):
        run(backend.seed(MINI_SUITE, "g1"))
    assert emulator.requests == []


@pytest.mark.parametrize(
    ("allowed", "forbidden"),
    [("2000002", "9000009"), ("9000009", "9000009"), ("2000002", "7000007")],
    ids=["forbidden", "forbidden although allowed", "in no list"],
)
def test_tc_05_03_production_portal_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allowed: str, forbidden: str
) -> None:
    monkeypatch.setenv("HUBSPOT_SANDBOX_TOKEN", "pat-na1-FAKE-0000")
    emulator = HubSpotEmulator(portal_id="9000009")  # the token points at production
    cfg = _sandbox_yaml(tmp_path, allowed, forbidden)
    backend = _live_backend(tmp_path, emulator, config_file=cfg, allow_live=True)
    with pytest.raises(SandboxGuardError):
        run(backend.seed(MINI_SUITE, "g2"))
    assert _mutations(emulator) == []


def test_tc_05_03_placeholder_portal_ids_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HUBSPOT_SANDBOX_TOKEN", "pat-na1-FAKE-0000")
    emulator = HubSpotEmulator(portal_id="2000002")
    cfg = _sandbox_yaml(tmp_path, allowed="<SANDBOX_PORTAL_ID>", forbidden="9000009")
    backend = _live_backend(tmp_path, emulator, config_file=cfg, allow_live=True)
    with pytest.raises(SandboxGuardError):
        run(backend.seed(MINI_SUITE, "g3"))
    assert emulator.requests == []


# -------------------------------------------------------------------------


def test_tc_05_04_cleanup_uses_the_manifest_not_search(tmp_path: Path) -> None:
    backend = HubSpotSimBackend(
        SimSettings(state_dir=tmp_path, faults=["search_index_lag"], crm_file=MINI_CRM)
    )
    emulator = backend.emulator
    assert emulator is not None

    async def scenario() -> Any:
        manifest = await backend.seed(MINI_SUITE, "lag")
        emulator.faults.append("search_index_lag")
        report = await backend.cleanup(manifest)
        await backend.aclose()
        return manifest, report

    manifest, report = run(scenario())
    assert report.removed == len(manifest.created) > 0
    assert all(not emulator.exists(e["kind"], int(e["id"])) for e in manifest.created)


# -------------------------------------------------------------------------


def _plain_suite(tmp_path: Path, count: int) -> Path:
    template = MINI_SUITE.read_text(encoding="utf-8").splitlines()[1]
    rows = [json.loads(template) for _ in range(count)]
    for i, row in enumerate(rows, start=1):
        row["case_id"], row["contact_ref"] = f"p_{i:02d}", f"contact_p{i}"
    path = tmp_path / "plain.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return path


def test_tc_05_05_partial_seed_is_cleaned_from_the_manifest(tmp_path: Path) -> None:
    suite = _plain_suite(tmp_path, 8)  # per case: contact, then ticket
    faults = ["write_error_500_after:12"]  # the 6th ticket is the 12th create
    backend = HubSpotSimBackend(SimSettings(state_dir=tmp_path, faults=faults))
    emulator = backend.emulator
    assert emulator is not None
    with pytest.raises(AdapterError):
        run(backend.seed(suite, "partial"))
    manifest = load_manifest(manifest_path(tmp_path, "partial"))
    tickets = [e for e in manifest.created if e["kind"] == "tickets"]
    contacts = [e for e in manifest.created if e["kind"] == "contacts"]
    assert len(tickets) == 5 and len(contacts) == 6
    emulator.faults.clear()

    async def cleanup() -> Any:
        report = await backend.cleanup(manifest)
        await backend.aclose()
        return report

    report = run(cleanup())
    assert report.removed == len(manifest.created)
    assert all(not emulator.exists(e["kind"], int(e["id"])) for e in manifest.created)
    assert load_manifest(manifest_path(tmp_path, "partial")).created == []


def _allowed_backend(
    tmp_path: Path, portal: str, monkeypatch: pytest.MonkeyPatch, **extra: Any
) -> tuple[HubSpotSimBackend, HubSpotEmulator]:
    monkeypatch.setenv("HUBSPOT_SANDBOX_TOKEN", "pat-na1-FAKE-0000")
    emulator = HubSpotEmulator(portal_id=portal)
    load_cases(emulator, MINI_SUITE, MINI_CRM)
    cfg = _sandbox_yaml(tmp_path, allowed="2000002", forbidden="9000009")
    return _live_backend(tmp_path, emulator, config_file=cfg, allow_live=True, **extra), emulator


@pytest.mark.parametrize("step", ["run", "verify", "cleanup"])
def test_tc_05_03_every_step_checks_the_portal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """A production token must not get a single request past the portal check (H1)."""
    backend, emulator = _allowed_backend(tmp_path, "9000009", monkeypatch)
    manifest = RunManifest(
        run_id="g4",
        backend="hubspot-live",
        created=[{"kind": "tickets", "id": "1", "case_id": "c1"}],
    )

    async def scenario() -> None:
        if step == "run":
            await backend.adapter().add_internal_note("1", "Synthetic note.", "saf-g4-c1")
        elif step == "verify":
            await backend.verify(manifest, {"cases": {}})
        else:
            await backend.cleanup(manifest)

    with pytest.raises(SandboxGuardError):
        run(scenario())
    assert emulator.requests == [("GET", "/account-info/v3/details")]
    with pytest.raises(SandboxGuardError):  # still blocked on the next call
        run(backend.adapter().get_ticket_bundle("1"))
    assert _mutations(emulator) == []


def test_tc_05_03_allowed_sandbox_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUBSPOT_SANDBOX_TOKEN", "pat-na1-FAKE-0000")
    emulator = HubSpotEmulator(portal_id="2000002")
    ids = load_cases(emulator, MINI_SUITE, MINI_CRM)
    cfg = _sandbox_yaml(tmp_path, allowed="2000002", forbidden="9000009")
    backend = _live_backend(tmp_path, emulator, config_file=cfg, allow_live=True)
    bundle = run(backend.adapter().get_ticket_bundle(str(ids["mini_02_plain"])))
    assert bundle.ticket_id == str(ids["mini_02_plain"])
    assert emulator.requests[0] == ("GET", "/account-info/v3/details")


@pytest.mark.parametrize(
    ("allowed", "forbidden", "pipeline"),
    [("2000002", "", "0"), ("2000002", "9000009", "<HS_PIPELINE_ID>")],
)
def test_tc_05_03_incomplete_config_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allowed: str, forbidden: str, pipeline: str
) -> None:
    monkeypatch.setenv("HUBSPOT_SANDBOX_TOKEN", "pat-na1-FAKE-0000")
    emulator = HubSpotEmulator(portal_id="2000002")
    cfg = tmp_path / "s.yaml"
    forbidden_list = f"['{forbidden}']" if forbidden else "[]"
    cfg.write_text(
        f"portal_guard:\n  allowed_sandbox_portal_ids: ['{allowed}']\n"
        f"  forbidden_prod_portal_ids: {forbidden_list}\n"
        f"pipeline_mapping:\n  default_pipeline_id: '{pipeline}'\n",
        encoding="utf-8",
    )
    backend = _live_backend(tmp_path, emulator, config_file=cfg, allow_live=True)
    with pytest.raises(SandboxGuardError):
        run(backend.seed(MINI_SUITE, "g5"))
    assert emulator.requests == []


def test_live_sim_settings_refuse_other_hosts() -> None:
    from saf_adapter_sdk import ValidationAdapterError

    from saf_adapter_hs.emulator.sim_backend import create_sim_backend

    with pytest.raises(ValidationAdapterError):
        create_sim_backend({"backend": "live", "base_url": "http://api.hubapi.com"})


def test_emulator_rejects_tickets_without_pipeline_and_custom_properties() -> None:
    emulator = HubSpotEmulator()

    async def post(props: dict[str, str]) -> int:
        async with httpx.AsyncClient(
            transport=emulator.transport(), base_url="https://e.test"
        ) as c:
            r = await c.post("/crm/v3/objects/tickets", json={"properties": props})
            return r.status_code

    assert run(post({"subject": "x"})) == 400
    assert (
        run(
            post(
                {
                    "subject": "x",
                    "hs_pipeline": "0",
                    "hs_pipeline_stage": "1",
                    "saf_case_created_at": "x",
                }
            )
        )
        == 400
    )
    assert run(post({"subject": "x", "hs_pipeline": "0", "hs_pipeline_stage": "1"})) == 201


# ------------------------------------------------------------------------- review round 2


def test_reseeding_a_run_with_objects_is_refused(tmp_path: Path) -> None:
    """N-2: the first seed's objects must stay in the manifest, not be orphaned."""
    backend = HubSpotSimBackend(SimSettings(state_dir=tmp_path / "s", crm_file=MINI_CRM))
    first = run(backend.seed(MINI_SUITE, "again"))
    with pytest.raises(ValidationAdapterError, match="cleanup first"):
        run(backend.seed(MINI_SUITE, "again"))
    on_disk = json.loads(manifest_path(tmp_path / "s", "again").read_text(encoding="utf-8"))
    assert len(on_disk["created"]) == len(first.created)
    report = run(backend.cleanup(first))
    assert not report.warnings
    run(backend.seed(MINI_SUITE, "again"))  # allowed again once cleaned


def test_cleanup_warnings_keep_the_state_manifest(tmp_path: Path) -> None:
    """N-3 / M7: a ticket whose associations fail to list is reported; the manifest stays."""
    backend = HubSpotSimBackend(SimSettings(state_dir=tmp_path / "s", crm_file=MINI_CRM))
    manifest = run(backend.seed(MINI_SUITE, "warn"))
    gone = {"kind": "tickets", "id": "999999", "case_id": "ghost", "key": "ghost"}
    broken = manifest.model_copy(update={"created": [*manifest.created, gone]})
    report = run(backend.cleanup(broken))
    assert any("999999" in w for w in report.warnings)
    kept = json.loads(manifest_path(tmp_path / "s", "warn").read_text(encoding="utf-8"))
    assert kept["created"]


def test_cleanup_control_search_finds_untracked_objects(tmp_path: Path) -> None:
    """M7: a tagged object that is not in the manifest is reported for every object kind."""
    backend = HubSpotSimBackend(SimSettings(state_dir=tmp_path / "s", crm_file=MINI_CRM))
    manifest = run(backend.seed(MINI_SUITE, "ctl"))
    assert backend.emulator is not None
    backend.emulator.create("companies", {"name": "[AUTOTEST:ctl] stray"})
    backend.emulator.create("contacts", {"email": "autotest+ctl+stray@ctl.example.com"})
    report = run(backend.cleanup(manifest))
    assert any("companies" in w for w in report.warnings)
    assert any("contacts" in w for w in report.warnings)


def test_live_seed_refuses_placeholder_association_ids_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """N-4 / L8: nothing is created when an association type id is a placeholder."""
    monkeypatch.setenv("HUBSPOT_SANDBOX_TOKEN", "pat-na1-FAKE-0000")
    emulator = HubSpotEmulator(portal_id="2000002")
    cfg = tmp_path / "s.yaml"
    cfg.write_text(
        "portal_guard:\n  allowed_sandbox_portal_ids: ['2000002']\n"
        "  forbidden_prod_portal_ids: ['9000009']\n"
        "pipeline_mapping:\n  default_pipeline_id: '77'\n  default_stage_id: '88'\n"
        "  association_type_ids:\n    ticket_to_contact: '<HS_ASSOC_ID>'\n",
        encoding="utf-8",
    )
    backend = _live_backend(tmp_path, emulator, config_file=cfg, allow_live=True, crm_file=MINI_CRM)
    with pytest.raises(ValidationAdapterError):
        run(backend.seed(MINI_SUITE, "ph"))
    assert _mutations(emulator) == []


def test_live_seed_uses_the_pipeline_mapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M9: seeded tickets carry the configured pipeline and stage."""
    monkeypatch.setenv("HUBSPOT_SANDBOX_TOKEN", "pat-na1-FAKE-0000")
    emulator = HubSpotEmulator(portal_id="2000002")
    cfg = tmp_path / "s.yaml"
    cfg.write_text(
        "portal_guard:\n  allowed_sandbox_portal_ids: ['2000002']\n"
        "  forbidden_prod_portal_ids: ['9000009']\n"
        "pipeline_mapping:\n  default_pipeline_id: '77'\n  default_stage_id: '88'\n"
        "  association_type_ids:\n"
        + "".join(f"    {k}: '{n}'\n" for n, k in enumerate(ASSOC_KEYS.values(), start=1)),
        encoding="utf-8",
    )
    backend = _live_backend(tmp_path, emulator, config_file=cfg, allow_live=True, crm_file=MINI_CRM)
    manifest = run(backend.seed(MINI_SUITE, "pipe"))
    ticket = next(e["id"] for e in manifest.created if e["kind"] == "tickets")
    props = json.loads(
        emulator.db.execute(
            "SELECT properties FROM objects WHERE id = ?", (int(ticket),)
        ).fetchone()[0]
    )
    assert (props["hs_pipeline"], props["hs_pipeline_stage"]) == ("77", "88")


def test_sim_backend_wires_bot_ref_and_live_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """M3 / M8: the sim backend passes the configured bot owner and builds a token-bearing
    client for live runs without logging the token."""
    import logging

    token = "pat-na1-FAKE-5555-6666"  # noqa: S105 - fake value
    monkeypatch.setenv("HUBSPOT_SANDBOX_TOKEN", token)
    caplog.set_level(logging.DEBUG)
    cfg = _sandbox_yaml(tmp_path, allowed="2000002", forbidden="9000009")
    cfg.write_text(cfg.read_text(encoding="utf-8") + "bot_actor_ref: '4242'\n", encoding="utf-8")
    backend = HubSpotSimBackend(
        SimSettings(backend="live", allow_live=True, config_file=cfg, state_dir=tmp_path / "s")
    )
    http = backend._http()
    assert http.headers["Authorization"] == f"Bearer {token}"
    assert str(http.base_url).startswith("https://api.hubapi.com")
    run(http.aclose())
    assert backend.log_secrets() == [token]
    caps = run(backend.adapter().get_capabilities())
    assert caps.bot_actor_ref == "4242"
    assert caps.rate_limit_profile.requests_per_window == 50  # live keeps the sandbox limit
    assert token not in caplog.text


def test_emulator_advertises_a_rate_limit_that_does_not_throttle_simulations(
    tmp_path: Path,
) -> None:
    """support-agent-core limits adapter calls by ``rate_limit_profile``; the emulator has
    no quota, so it must not slow a golden run down to the live portal's 5 requests/s."""
    backend = HubSpotSimBackend(SimSettings(state_dir=tmp_path / "s", crm_file=MINI_CRM))
    caps = run(backend.adapter().get_capabilities())
    assert caps.rate_limit_profile == EMULATOR_RATE_LIMIT
    assert caps.rate_limit_profile.requests_per_window / caps.rate_limit_profile.window_sec >= 1000


@pytest.mark.parametrize("run_id", ["../x", "a b", "ok\n", "x" * 65])
def test_plugin_rejects_bad_run_ids(tmp_path: Path, run_id: str) -> None:
    backend = HubSpotSimBackend(SimSettings(state_dir=tmp_path / "s", crm_file=MINI_CRM))
    with pytest.raises(ValidationAdapterError):
        run(backend.seed(MINI_SUITE, run_id))


# ------------------------------------------------------------------ companies that HubSpot adds


@pytest.mark.parametrize(
    ("run_id", "label"),
    [("Run_01", "run-01"), ("__", "run"), ("a" * 64, f"{'a' * 50}-{HASH_64A}")],
)
def test_every_run_has_a_valid_domain_of_its_own(run_id: str, label: str) -> None:
    assert run_domain(run_id) == f"{label}.example.com" and len(label) <= 63
    assert autotest_email(run_id, "x").endswith(f"+x@{label}.example.com")


def test_cleanup_names_companies_that_hubspot_added(tmp_path: Path) -> None:
    """One is linked, another only has the run's domain; one of another run is not mentioned."""
    backend = HubSpotSimBackend(SimSettings(state_dir=tmp_path / "s", crm_file=MINI_CRM))
    emulator = backend.emulator
    assert emulator is not None
    manifest = run(backend.seed(MINI_SUITE, "added"))
    assert run(backend.verify(manifest, {})).failed == {}
    contact = next(int(e["id"]) for e in manifest.created if e["kind"] == "contacts")
    linked = emulator.create("companies", {"domain": "x.test"}, [("contacts", contact)])
    domain = emulator.create("companies", {"domain": "added.example.com"})
    emulator.create("companies", {"domain": "other.example.com"})
    report = run(backend.cleanup(manifest))
    [warning] = [w for w in report.warnings if "were added" in w]
    assert f"companies {linked}, {domain} were added for this run's contacts" in warning
    assert emulator._type_of(linked) == emulator._type_of(domain) == "companies"  # still there
    path = manifest_path(tmp_path / "s", "added")
    assert load_manifest(path).created == []  # the run's own objects are gone
    [warning] = run(backend.cleanup(load_manifest(path))).warnings
    assert f"companies {domain} were added" in warning
    for company in (linked, domain):
        emulator._archive("companies", company)
    assert run(backend.cleanup(load_manifest(path))).warnings == []


def test_added_companies_that_cannot_be_read_are_reported() -> None:
    async def look() -> list[str]:
        transport = httpx.MockTransport(lambda _: httpx.Response(403))
        async with httpx.AsyncClient(transport=transport, base_url="https://hub.test") as http:
            added = AddedCompanies(HubSpotClient(http), "r1", [])
            await added.look_at(["5"], None)
            await added.search()
            return added.warnings()

    [warning] = run(look())
    assert "not checked for contact 5 (AuthError), domain r1.example.com (AuthError)" in warning


def test_a_new_live_contact_is_given_time(monkeypatch: pytest.MonkeyPatch) -> None:
    waited: list[float] = []

    async def sleep(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    added = AddedCompanies(HubSpotClient(httpx.AsyncClient()), "r1", [])
    for age in (10, 100):
        run(added.look_at([], time.monotonic() - age))
    assert 15 < waited[0] <= 20 and waited[1] == 0
