"""A fake live HubSpot for the smoke tests: ``api.hubapi.com`` answered by the emulator.

``respx`` catches every request of this process, so nothing reaches the network. The portal
already holds records of other people, which no test may ever touch.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from smoke.runner import main

from saf_adapter_hs.emulator.server import HubSpotEmulator

FAKE_KEY = "pat-eu1-fake-0000-not-a-real-key"
PORTAL = "7000001"
#: Returns a response to answer instead of the emulator, or ``None``.
Rule = Callable[["LiveHubSpot", httpx.Request], Awaitable[httpx.Response | None]]
CONFIG = """
portal_guard:
  allowed_sandbox_portal_ids: ["{allowed}"]
  forbidden_prod_portal_ids: ["{forbidden}"]
auth: {{token_env_var: HUBSPOT_SANDBOX_TOKEN}}
pipeline_mapping:
  default_pipeline_id: "0"
  default_stage_id: "1"
  association_type_ids:
    {{ticket_to_contact: "16", ticket_to_company: "26", ticket_to_deal: "28",
     note_to_ticket: "228", contact_to_company: "1"}}
"""


def is_create(request: httpx.Request) -> bool:
    return request.method == "POST" and request.url.path.rsplit("/", 1)[0] == "/crm/v3/objects"


@dataclass
class LiveHubSpot:
    folder: Path
    emulator: HubSpotEmulator
    rules: list[Rule] = field(default_factory=list)
    requests: list[httpx.Request] = field(default_factory=list)
    foreign: set[tuple[str, int]] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.emulator.companies_for_contacts = True
        self.write_config()
        self.write_env()
        contact = self.emulator.create("contacts", {"email": "someone@customer.test"})
        company = self.emulator.create("companies", {"domain": "example.test", "name": "Real"})
        ticket = self.emulator.create(
            "tickets", {"subject": "A real ticket"}, [("contacts", contact)]
        )
        self.emulator.create("notes", {"hs_note_body": "by a person"}, [("tickets", ticket)])
        self.foreign = self.alive()
        assert ("companies", company) in self.foreign

    # -------------------------------------------------------------- files
    @property
    def state(self) -> Path:
        return self.folder / "state"

    def write_config(self, allowed: str = PORTAL, forbidden: str = "1") -> None:
        text = CONFIG.format(allowed=allowed, forbidden=forbidden)
        (self.folder / "sandbox.yaml").write_text(text, encoding="utf-8")

    def write_env(self, key: str = FAKE_KEY, portal: str = PORTAL) -> None:
        text = f"HUBSPOT_SANDBOX_TOKEN={key}\nHUBSPOT_PORTAL_ID={portal}\nOTHER_KEY=other-secret\n"
        (self.folder / "test.env").write_text(text, encoding="utf-8")

    # -------------------------------------------------------------- the server
    async def answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        for rule in list(self.rules):
            response = await rule(self, request)
            if response is not None:
                return response
        if request.headers.get("Authorization") != f"Bearer {FAKE_KEY}":
            return httpx.Response(401, json={"category": "INVALID_AUTHENTICATION"})
        return self.emulator.handle(request)

    def alive(self) -> set[tuple[str, int]]:
        rows = self.emulator.db.execute("SELECT type, id FROM objects WHERE archived = 0")
        return {(str(kind), int(i)) for kind, i in rows}

    def deleted_ids(self) -> set[str]:
        return {r.url.path.rsplit("/", 1)[1] for r in self.requests if r.method == "DELETE"}

    def creates(self) -> int:
        return sum(map(is_create, self.requests))

    def manifests(self) -> list[dict[str, object]]:
        files = sorted(self.state.glob("smoke_manifest_*.json"))
        return [json.loads(f.read_text(encoding="utf-8")) for f in files]

    # -------------------------------------------------------------- the command
    def run(self, what: str, *extra: str) -> int:
        return main(
            [
                *(what, "--backend", "live", "--allow-live-sandbox"),
                *("--env-file", str(self.folder / "test.env")),
                *("--config", str(self.folder / "sandbox.yaml")),
                *("--state-dir", str(self.state), *extra),
            ]
        )


class Output:
    def __init__(self, capsys: pytest.CaptureFixture[str]) -> None:
        self._capsys = capsys

    def read(self) -> str:
        """Everything printed since the last call; a secret in it fails the test."""
        captured = self._capsys.readouterr()
        text = captured.out + captured.err
        assert FAKE_KEY not in text and "other-secret" not in text
        return text


def on_create(number: int, action: Rule) -> Rule:
    """Runs ``action`` for the ``number``-th create request only."""

    async def rule(hub: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        if is_create(request) and hub.creates() == number:
            return await action(hub, request)
        return None

    return rule


def on(method: str, path: str, response: httpx.Response, times: int = 10_000) -> Rule:
    """Answers requests whose path contains ``path`` with ``response``, at most ``times``."""
    left = [times]

    async def rule(hub: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        matches = request.method == method and path in request.url.path
        if not matches or not left[0]:
            return None
        left[0] -= 1
        return response

    return rule


async def lost_answer(hub: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
    """HubSpot stores the object, but the answer never arrives."""
    assert hub.emulator.handle(request).status_code == 201
    raise httpx.ReadTimeout(f"no answer for {FAKE_KEY}", request=request)


async def server_error(hub: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
    return httpx.Response(500, json={"message": FAKE_KEY})


# ------------------------------------------------------------------ manifests of earlier runs

RUN_ID = "smoke20261222000000abcdef"
MARKER = f"saf-{'0' * 32}"
EMPTY = httpx.Response(200, json={"total": 0, "results": []})


def write_manifest(hub: LiveHubSpot, objects: list[tuple[str, int]], **changes: Any) -> Path:
    data = {
        "run_id": RUN_ID,
        "backend": "live",
        "portal_id": PORTAL,
        "started_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
        "objects": [{"kind": kind, "id": str(i)} for kind, i in objects],
        **changes,
    }
    hub.state.mkdir(exist_ok=True)
    path = hub.state / f"smoke_manifest_{RUN_ID}.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def run_domain(hub: LiveHubSpot) -> str:
    return f"{hub.manifests()[-1]['run_id']}.example.com"


def only(hub: LiveHubSpot, kind: str) -> int:
    [found] = [i for k, i in hub.foreign if k == kind]
    return found
