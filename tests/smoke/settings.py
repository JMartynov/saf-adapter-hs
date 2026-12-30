"""Options, the guarded connection to HubSpot and the MCP server's configuration."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError
from saf_adapter_sdk import AdapterError

from saf_adapter_hs.config import SandboxConfig
from saf_adapter_hs.emulator.sim_backend import (
    EMULATOR_RATE_LIMIT,
    HubSpotSimBackend,
    SimSettings,
)

from .keys import PORTAL_VAR, Key, exported
from .manifest import Backend
from .mcp_client import ServerLaunch
from .portal import Portal, Retry
from .report import SmokeError, explain, http_refusal

ROOT = Path(__file__).resolve().parents[2]
KNOWLEDGE = ROOT.parent / "support-agent-core" / "fixtures" / "generic_knowledge_v1.jsonl"
RETRY: dict[Backend, Retry] = {
    "emulator": Retry(3, 0.0, quiet=2),
    "live": Retry(12, 5.0, quiet=3, watch=30.0),
}
#: What to change for each refusal of the guard that needs no network.
GUARD_SETTINGS = {
    "allowed_sandbox_portal_ids": "portal_guard.allowed_sandbox_portal_ids",
    "forbidden_prod_portal_ids": "portal_guard.forbidden_prod_portal_ids",
    "pipeline_mapping": "pipeline_mapping.default_pipeline_id and default_stage_id",
}


@dataclass(frozen=True)
class Options:
    backend: Backend
    state: Path
    work: Path  # temporary files of this process
    allow_live: bool = False
    allow_writes: bool = False
    env_file: Path | None = None
    key_variable: str | None = None
    config: Path | None = None
    knowledge: Path = KNOWLEDGE
    time_limit: float = 600.0

    @property
    def live(self) -> bool:
        return self.backend == "live"


# ------------------------------------------------------------------ the connection


def _fields(exc: ValidationError) -> str:
    """Names only: pydantic's own text repeats the values."""
    return ", ".join(".".join(str(p) for p in e["loc"]) or e["msg"] for e in exc.errors())


def load_sandbox(path: Path | None) -> SandboxConfig:
    if path is None:
        raise SmokeError("--config is missing: the sandbox configuration with the portal guard")
    try:
        return SandboxConfig.load(path)
    except ValidationError as exc:
        raise SmokeError(f"--config {path} has invalid settings: {_fields(exc)}") from None
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise SmokeError(f"cannot read --config {path} ({type(exc).__name__})") from None


def guard_advice(exc: AdapterError, options: Options) -> str:
    """Why the guard refused, and exactly which setting is missing. The guard is unchanged."""
    text = explain(exc)
    if http_refusal(exc) == 403:
        return (
            "the key may not read /account-info/v3/details (403), so the guard cannot tell which "
            "portal this is; nothing else was sent"
        )
    setting = next((s for word, s in GUARD_SETTINGS.items() if word in text), None)
    if setting is None:
        return text
    return f"{text}. Set {setting} in {options.config} to a real value; there is no bypass"


async def connect(options: Options, key: Key | None) -> Portal:
    """A portal the ``SandboxGuard`` accepted; on live also the one ``HUBSPOT_PORTAL_ID`` names."""
    settings = SimSettings(
        backend=options.backend,
        allow_live=options.allow_live,
        config_file=options.config if options.live else None,
        knowledge_file=options.knowledge,
        state_dir=options.state,
        emulator_db=None if options.live else options.work / "emulator.sqlite",
    )
    backend = HubSpotSimBackend(settings)
    if backend.emulator is not None:
        backend.emulator.companies_for_contacts = True  # as in the live test portal
    try:
        with exported(key.env if key is not None else {}):
            portal_id = await backend.guard()
        _same_portal(key, portal_id)
    except BaseException as exc:
        await close(backend)
        if isinstance(exc, AdapterError):
            raise SmokeError(guard_advice(exc, options)) from None
        raise
    return Portal(backend, portal_id, RETRY[options.backend])


def _same_portal(key: Key | None, portal_id: str) -> None:
    if key is not None and key.portal_id != portal_id:
        raise SmokeError(f"the key belongs to another portal than {PORTAL_VAR} says")


async def close(backend: HubSpotSimBackend) -> None:
    await backend.aclose()
    if backend.emulator is not None:
        backend.emulator.db.close()


# ------------------------------------------------------------------ the MCP server's configuration


def server_launch(
    options: Options, name: str, key: Key | None = None, tickets: Collection[str] | None = None
) -> ServerLaunch:
    """Writes ``saf.yaml`` for the MCP server. The key goes into its environment, not the file.
    ``tickets``: the server opens no others, none for an empty list; ``None``: no limit.
    The server reads the list at its start, so call this again when the tickets exist."""
    settings: dict[str, Any] = {
        "mode": options.backend,
        "knowledge_file": options.knowledge.resolve().as_posix(),
    }
    if options.live:
        assert key is not None and options.config is not None  # else there is no connection
        settings["token_env"] = key.variable
        settings["sandbox_config"] = options.config.resolve().as_posix()
    else:
        settings["rate_limit"] = EMULATOR_RATE_LIMIT.model_dump(mode="json")
        settings["emulator"] = {"data_db": (options.work / "emulator.sqlite").as_posix()}
    database = options.work / f"{name}_mcp.sqlite"
    config: dict[str, Any] = {
        "adapter": {"plugin": "hubspot", "settings": settings},
        "core": {"knowledge_visibility": "internal"},
        "mcp": {
            "tenant_id": "smoke",
            "acl_scopes": ["support", "all"],
            "staff_ref": "smoke_test",
            "database": database.name,
        },
    }
    if tickets is not None:
        config["mcp"]["test_ticket_allowlist"] = sorted(tickets)
    path = options.work / f"{name}_saf.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    log = options.work / f"{name}_server.log"
    return ServerLaunch(path, log, key.env if key else {}, database)
