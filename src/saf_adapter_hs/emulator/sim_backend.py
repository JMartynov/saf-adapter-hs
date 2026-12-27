"""HubSpot ``SimBackend`` for ``ticket-sim`` (T-05 FR-05-05, FR-05-06; entry point ``hubspot``).

Two backends: ``emulator`` (offline, default) and ``live`` (a HubSpot Sandbox / Developer Test
Account, only with ``allow_live`` and a portal on the allow-list — fail-closed guard).
Every created object is appended to ``run_manifest_<run_id>.json`` (atomic ``.tmp`` + rename)
right after it is created, so an interrupted seed can still be cleaned up.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from saf_adapter_sdk import (
    AdapterError,
    CanonicalTimelineEntry,
    CleanupReport,
    RateLimitProfile,
    RunManifest,
    TicketSystemAdapter,
    ValidationAdapterError,
    VerifyReport,
)

from .. import SAF_SDK_API_MAJOR  # noqa: F401 - read by the plugin registry
from ..adapter import HubSpotAdapter
from ..client import HubSpotClient
from ..config import (
    HubSpotSettings,
    SandboxConfig,
    are_portal_ids,
    check_live_base_url,
    is_placeholder,
)
from ..errors import SandboxGuardError
from . import fixtures
from .added_companies import AddedCompanies
from .server import HubSpotEmulator

log = logging.getLogger(__name__)
#: The in-memory emulator has no API quota. It advertises a limit high enough that the core's
#: client-side token bucket (support-agent-core T-13) does not slow simulations down; the live
#: backend keeps the sandbox config's ``rate_limit``.
EMULATOR_RATE_LIMIT = RateLimitProfile(
    requests_per_window=10_000, window_sec=1, max_concurrent_requests=5
)
CLEANUP_ORDER = ("notes", "emails", "tickets", "deals", "contacts", "companies")
ASSOC_KEYS = {
    ("tickets", "contacts"): "ticket_to_contact",
    ("tickets", "companies"): "ticket_to_company",
    ("tickets", "deals"): "ticket_to_deal",
    ("notes", "tickets"): "note_to_ticket",
    ("emails", "tickets"): "email_to_ticket",
    ("contacts", "companies"): "contact_to_company",
    ("deals", "companies"): "deal_to_company",
}
EMULATOR_ACL_PROPERTY = "saf_acl_scope"
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class SimSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    backend: Literal["emulator", "live"] = "emulator"
    allow_live: bool = False
    config_file: Path | None = None
    crm_file: Path | None = None
    knowledge_file: Path | None = None
    templates_file: Path | None = None
    state_dir: Path = Path("state")
    gdpr_delete_contacts: bool = False
    token_env: str = "HUBSPOT_SANDBOX_TOKEN"  # noqa: S105 - variable name, not a secret
    base_url: str = "https://api.hubapi.com"
    emulator_db: Path | None = None
    faults: list[str] = Field(default_factory=list)
    context_provider: str | None = None
    #: Ticket property for the fixture ``acl_scope``. The emulator defaults to ``saf_acl_scope``;
    #: a live portal needs a custom ticket property, so live mode seeds none unless this is set.
    acl_scope_property: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,99}$")

    @model_validator(mode="after")
    def _live_base_url(self) -> SimSettings:
        if self.backend == "live":
            check_live_base_url(self.base_url)
        return self


def manifest_path(state_dir: Path, run_id: str) -> Path:
    if not _RUN_ID_RE.fullmatch(run_id):
        raise ValidationAdapterError("run_id must be 1-64 of [A-Za-z0-9_-]")
    return state_dir / f"run_manifest_{run_id}.json"


def write_manifest(path: Path, manifest: RunManifest) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    os.replace(tmp, path)


class HubSpotSimBackend:
    def __init__(self, settings: SimSettings) -> None:
        self.settings = settings
        self.sandbox = (
            SandboxConfig.load(settings.config_file) if settings.config_file else SandboxConfig()
        )
        self.emulator: HubSpotEmulator | None = None
        if settings.backend == "emulator":
            self.emulator = HubSpotEmulator(db_path=settings.emulator_db, faults=settings.faults)
            self._allowed = [self.emulator.portal_id]
            self._forbidden: list[str] = []
        else:
            self._allowed = list(self.sandbox.portal_guard.allowed_sandbox_portal_ids)
            self._forbidden = list(self.sandbox.portal_guard.forbidden_prod_portal_ids)
        self._client: HubSpotClient | None = None
        self._adapter: HubSpotAdapter | None = None
        self._portal = ""
        self._last_contact: float | None = None  # when this process seeded one on a live portal
        emulated = settings.backend == "emulator"
        self.acl_scope_property = settings.acl_scope_property or (
            EMULATOR_ACL_PROPERTY if emulated else None
        )
        if self.emulator is not None and self.acl_scope_property:
            self.emulator.custom_properties.add(self.acl_scope_property)

    # ------------------------------------------------------------------ wiring
    @property
    def _token_env(self) -> str:
        """``auth.token_env_var`` from the sandbox config wins over the setting's default."""
        return str(self.sandbox.auth.get("token_env_var") or self.settings.token_env)

    def _http(self) -> httpx.AsyncClient:
        if self.emulator is not None:
            return httpx.AsyncClient(
                transport=self.emulator.transport(), base_url="https://emulator.test", timeout=15.0
            )
        if not self.settings.allow_live:
            raise SandboxGuardError("live backend needs --allow-live-sandbox")
        token = os.environ.get(self._token_env, "")
        if not token:
            raise SandboxGuardError(f"environment variable {self._token_env} is not set")
        return httpx.AsyncClient(
            base_url=self.settings.base_url,
            timeout=15.0,
            headers={"Authorization": f"Bearer {token}"},
        )

    def client(self) -> HubSpotClient:
        """Every request through this client waits for the portal guard (FR-05-05): reads,
        writes, ``seed``, ``run``, ``verify`` and ``cleanup`` alike."""
        if self._client is None:
            self._precheck()
            self._client = HubSpotClient(self._http(), preflight=self._portal_check)
        return self._client

    def adapter(self) -> TicketSystemAdapter:
        if self._adapter is None:
            bot = self.sandbox.bot_actor_ref
            settings = HubSpotSettings(
                mode=self.settings.backend,
                sandbox_config=self.settings.config_file,
                knowledge_file=self.settings.knowledge_file,
                templates_file=self.settings.templates_file,
                context_provider=self.settings.context_provider,
                token_env=self._token_env,
                base_url=self.settings.base_url,
                bot_actor_ref=None if is_placeholder(bot) else bot,
                acl_scope_property=self.acl_scope_property,
                rate_limit=EMULATOR_RATE_LIMIT if self.settings.backend == "emulator" else None,
            )
            self._adapter = HubSpotAdapter(settings, self.client())
        return self._adapter

    def log_secrets(self) -> list[str]:
        """Values ticket-sim must never find in the logs (the API token)."""
        token = os.environ.get(self._token_env, "")
        return [token] if token else []

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
            self._adapter = None

    # ------------------------------------------------------------------ guard (FR-05-05)
    def _precheck(self) -> None:
        """Checks that need no network; run before any client is built."""
        if self.settings.backend == "emulator":
            return
        if not self.settings.allow_live:
            raise SandboxGuardError("live backend needs --allow-live-sandbox")
        if not are_portal_ids(self._allowed):
            raise SandboxGuardError("allowed_sandbox_portal_ids must hold numeric portal ids only")
        if not are_portal_ids(self._forbidden):
            raise SandboxGuardError("forbidden_prod_portal_ids must hold numeric portal ids only")
        mapping = self.sandbox.pipeline_mapping
        if is_placeholder(mapping.default_pipeline_id) or is_placeholder(mapping.default_stage_id):
            raise SandboxGuardError("pipeline_mapping holds placeholders")

    async def _portal_check(self, client: HubSpotClient) -> None:
        data = await client.unguarded_read("/account-info/v3/details")
        portal = str((data or {}).get("portalId", ""))
        if not portal or portal in self._forbidden or portal not in self._allowed:
            raise SandboxGuardError("portal is not an allowed sandbox; nothing was sent")
        self._portal = portal

    async def guard(self) -> str:
        """Fail closed before the first request that is not the portal check (EC-05-05)."""
        self._precheck()
        await self.client()._ensure_preflight()
        return self._portal

    async def _ensure_guard(self) -> None:
        await self.guard()

    # ------------------------------------------------------------------ seed
    async def seed(self, fixtures_file: Path, run_id: str) -> RunManifest:
        path = manifest_path(self.settings.state_dir, run_id)
        await self._ensure_guard()
        cases = fixtures.read_jsonl(fixtures_file)
        mapping = self.sandbox.pipeline_mapping
        options = fixtures.SeedOptions(
            (mapping.default_pipeline_id, mapping.default_stage_id), self.acl_scope_property
        )
        crm = fixtures.read_jsonl(self.settings.crm_file)
        plan = fixtures.plan_all(cases, crm, run_id, options=options)
        if path.exists() and load_manifest(path).created:
            raise ValidationAdapterError(
                f"run {run_id} still has seeded objects; run cleanup first or use a new run id"
            )
        for item in plan:  # placeholders fail before the first write (L8)
            for key in item.associations:
                self._association(item.kind, next(p.kind for p in plan if p.key == key), "0")
        manifest = RunManifest(run_id=run_id, backend=f"hubspot-{self.settings.backend}")
        write_manifest(path, manifest)
        ids: dict[str, tuple[str, str]] = {}
        by_case = {str(c["case_id"]): c for c in cases}
        for item in plan:
            associations = [self._association(item.kind, *ids[key]) for key in item.associations]
            created = await self.client().write(
                "POST",
                f"/crm/v3/objects/{item.kind}",
                json={"properties": item.properties, "associations": associations},
                correlation_id=f"seed-{run_id}",
            )
            object_id = str(created["id"])
            ids[item.key] = (item.kind, object_id)
            manifest = manifest.model_copy(
                update={
                    "created": [
                        *manifest.created,
                        {
                            "kind": item.kind,
                            "id": object_id,
                            "case_id": item.case_id,
                            "key": item.key,
                        },
                    ]
                }
            )
            write_manifest(path, manifest)
            self._seeded(item, object_id, by_case)
        log.info("seed run=%s objects=%d", run_id, len(manifest.created))
        return manifest

    def _seeded(
        self, item: fixtures.Planned, object_id: str, cases: Mapping[str, Mapping[str, Any]]
    ) -> None:
        if self.emulator is None:
            if item.kind == "contacts":
                self._last_contact = time.monotonic()
        elif item.kind == "tickets":
            case = cases[item.case_id]
            self._emulate_ticket(object_id, case, case.get("fault_injection"))

    def _emulate_ticket(self, object_id: str, case: Mapping[str, Any], fault: Any) -> None:
        """Emulator only: back-dated property history and the case's fault injection."""
        assert self.emulator is not None
        oid = int(object_id)
        seeded = self.emulator.created_ms(oid)  # the seed time: offsets count from here
        self.emulator.backdate(oid, fixtures.plan_created_ms(case, seeded))
        for field, rows in fixtures.history_plan(case, seeded).items():
            self.emulator.replace_history(oid, field, rows, field not in fixtures.LABEL_FIELDS)
        if fault:
            self.emulator.ticket_faults.setdefault(object_id, []).append(str(fault))

    def _association(self, kind: str, to_kind: str, to_id: str) -> dict[str, Any]:
        key = ASSOC_KEYS.get((kind, to_kind))
        type_id = getattr(self.sandbox.pipeline_mapping.association_type_ids, key or "", None)
        if self.settings.backend == "live" and is_placeholder(type_id):
            raise ValidationAdapterError(f"association type id for {kind}->{to_kind} not set")
        return {
            "to": {"id": to_id},
            "types": [
                {"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": int(type_id or 0)}
            ],
        }

    # ------------------------------------------------------------------ verify
    async def verify(self, manifest: RunManifest, expectations: Mapping[str, Any]) -> VerifyReport:
        passed: list[str] = []
        failed: dict[str, str] = {}
        cases: Mapping[str, Any] = expectations.get("cases", {})
        tickets = {e["case_id"]: e["id"] for e in manifest.created if e["kind"] == "tickets"}
        await self._ensure_guard()  # a guard failure must stop verify, not count as a check
        adapter = self.adapter()
        for case_id, ticket_id in sorted(tickets.items()):
            spec = cases.get(case_id, {})
            try:
                bundle = await adapter.get_ticket_bundle(ticket_id)
            except AdapterError as exc:
                failed[f"{case_id}:exists"] = type(exc).__name__
                continue
            checks = {
                "tagged": bundle.subject.startswith(fixtures.tag(manifest.run_id)),
                "timeline": len([e for e in bundle.entries if _seeded_message(e)])
                + bundle.older_entries_omitted
                >= int(spec.get("thread_count", 0)),
            }
            max_posts = (spec.get("expect") or {}).get("max_write_posts")
            if max_posts is not None and self.emulator is not None:
                checks["max_write_posts"] = self.emulator.note_posts.get(ticket_id, 0) <= max_posts
            for name, ok in checks.items():
                (
                    passed.append(f"{case_id}:{name}")
                    if ok
                    else failed.__setitem__(f"{case_id}:{name}", "check failed")
                )
        emails_ok = await self._contacts_are_autotest(manifest)
        (
            passed.append("contacts:autotest_email")
            if emails_ok
            else failed.__setitem__("contacts:autotest_email", "non-test address")
        )
        return VerifyReport(run_id=manifest.run_id, passed=passed, failed=failed)

    async def _contacts_are_autotest(self, manifest: RunManifest) -> bool:
        ids = [e["id"] for e in manifest.created if e["kind"] == "contacts"]
        if not ids:
            return True
        data = await self.client().read(
            "POST",
            "/crm/v3/objects/contacts/batch/read",
            json={"inputs": [{"id": i} for i in ids], "properties": ["email"]},
        )
        prefix = f"autotest+{re.sub(r'[^a-z0-9]+', '-', manifest.run_id.lower())}+"
        return all(
            str(r["properties"].get("email", "")).startswith(prefix)
            and str(r["properties"]["email"]).endswith(f"@{fixtures.run_domain(manifest.run_id)}")
            for r in data.get("results", [])
        )

    # ------------------------------------------------------------------ cleanup
    async def cleanup(self, manifest: RunManifest) -> CleanupReport:
        await self._ensure_guard()
        warnings: list[str] = []
        by_kind: dict[str, list[str]] = {k: [] for k in CLEANUP_ORDER}
        for entry in manifest.created:
            by_kind.setdefault(entry["kind"], []).append(entry["id"])
        # Notes written during the run are not in the manifest: find them through the tickets'
        # associations (paged, v4), never through search (EC-05-02).
        hub = self.adapter()
        assert isinstance(hub, HubSpotAdapter)
        for ticket_id in by_kind["tickets"]:
            for kind in ("notes", "emails"):
                try:
                    found = await hub.associated_ids(ticket_id, kind)
                except AdapterError as exc:
                    warnings.append(f"ticket {ticket_id}: {kind} not listed ({type(exc).__name__})")
                    continue
                by_kind[kind].extend(i for i in found if i not in by_kind[kind])
        added = AddedCompanies(self.client(), manifest.run_id, by_kind["companies"])
        await added.look_at(by_kind["contacts"], self._last_contact)
        removed = 0
        for kind in CLEANUP_ORDER:
            ids = by_kind.get(kind, [])
            if kind == "contacts" and self.settings.gdpr_delete_contacts:
                for contact_id in ids:
                    await self.client().write(
                        "POST",
                        "/crm/v3/objects/contacts/gdpr-delete",
                        json={"objectId": contact_id},
                    )
                removed += len(ids)
                continue
            for start in range(0, len(ids), 100):
                chunk = ids[start : start + 100]
                await self.client().write(
                    "POST",
                    f"/crm/v3/objects/{kind}/batch/archive",
                    json={"inputs": [{"id": i} for i in chunk]},
                )
                removed += len(chunk)
        for kind, prop, value in (
            ("tickets", "subject", fixtures.tag(manifest.run_id)),
            ("companies", "name", fixtures.tag(manifest.run_id)),
            ("deals", "dealname", fixtures.tag(manifest.run_id)),
            ("contacts", "email", fixtures.autotest_prefix(manifest.run_id)),
        ):
            leftover = await self.client().read(
                "POST",
                f"/crm/v3/objects/{kind}/search",
                json={
                    "filterGroups": [
                        {
                            "filters": [
                                {"propertyName": prop, "operator": "CONTAINS_TOKEN", "value": value}
                            ]
                        }
                    ],
                    "limit": 1,
                },
            )
            if int((leftover or {}).get("total", 0)):
                warnings.append(
                    f"search still lists tagged {kind} (index lag or objects not in the manifest)"
                )
        path = manifest_path(self.settings.state_dir, manifest.run_id)
        if path.exists() and not warnings:  # with warnings, keep it for another cleanup
            write_manifest(path, manifest.model_copy(update={"created": []}))
        await added.search()  # needs only the run id, so a repeated cleanup still finds them
        warnings += added.warnings()
        log.info("cleanup run=%s removed=%d", manifest.run_id, removed)
        return CleanupReport(run_id=manifest.run_id, removed=removed, warnings=warnings)


def create_sim_backend(config: Mapping[str, Any]) -> HubSpotSimBackend:
    """Entry point ``saf.sim_backends: hubspot``."""
    try:
        settings = SimSettings.model_validate(dict(config))
    except ValidationError as exc:
        fields = ", ".join(".".join(str(p) for p in e["loc"]) for e in exc.errors())
        raise ValidationAdapterError(f"invalid hubspot sim settings: {fields}") from None
    return HubSpotSimBackend(settings)


def load_manifest(path: Path) -> RunManifest:
    return RunManifest.model_validate(json.loads(path.read_text(encoding="utf-8")))


def _seeded_message(entry: CanonicalTimelineEntry) -> bool:
    """A fixture thread message: not an agent action, not the synthetic ``ticket:<id>`` entry
    that carries the ticket's own description."""
    return not entry.is_agent_action and not entry.entry_id.startswith("ticket:")
