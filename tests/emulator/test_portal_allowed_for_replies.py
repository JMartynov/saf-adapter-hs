"""Which portal may be written to, and which counts as a test portal (review rounds 2, 3)."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from saf_adapter_sdk import (
    AdapterError,
    ChangeNotPossibleError,
    MetadataChangeRequest,
    MetadataPatch,
    ReplyNotPossibleError,
)
from test_customer_replies import REPLIES, Bench, make, run

from saf_adapter_hs.adapter import HubSpotAdapter
from saf_adapter_hs.client import HubSpotClient
from saf_adapter_hs.config import HubSpotSettings
from saf_adapter_hs.emulator.server import HubSpotEmulator
from saf_adapter_hs.errors import SandboxGuardError


class Account(httpx.AsyncBaseTransport):
    """The emulator behind another account answer."""

    def __init__(self, emulator: HubSpotEmulator, portal: Any, kind: Any) -> None:
        self.emulator = emulator
        self.inner = emulator.transport()
        self.answer = {"portalId": portal, "accountType": kind}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/account-info/v3/details":
            self.emulator.requests.append((request.method, request.url.path))
            return httpx.Response(200, json=self.answer)
        return await self.inner.handle_async_request(request)


def _live(
    tmp_path: Path,
    account: tuple[Any, Any] = (111, "SANDBOX"),
    lists: Any = (["111"], ["999"]),
    confirmed: str | None = None,
) -> Bench:
    """Live mode; every request still ends in the in-memory emulator."""
    b = make()
    guard = {
        "allowed_sandbox_portal_ids": lists[0],
        "forbidden_prod_portal_ids": lists[1],
        "owner_confirmed_test_portal": confirmed,
    }
    mapping = {"association_type_ids": {"note_to_ticket": "228"}}
    config = tmp_path / "sandbox.yaml"
    config.write_text(
        yaml.safe_dump({"portal_guard": guard, "pipeline_mapping": mapping}), encoding="utf-8"
    )
    replies = {**REPLIES, "test_recipients": [b.inbox.customer_address(b.thread)]}
    live = HubSpotSettings.model_validate(
        {
            "mode": "live",
            "sandbox_config": config,
            "customer_replies": replies,
            "field_changes": {"fields": ["priority"]},
        }
    )

    def client() -> HubSpotClient:
        transport = Account(b.wired.emulator, *account)
        return HubSpotClient(httpx.AsyncClient(transport=transport, base_url="https://live.test"))

    b.wired.adapter = HubSpotAdapter(live, client(), client, client)
    return b


def _write_note(b: Bench) -> Any:
    return b.wired.adapter.add_internal_note(b.ticket, "Our note", "saf-guard")


async def _write_metadata(b: Bench) -> Any:
    adapter = b.wired.adapter
    plan = await adapter.plan_metadata_change(b.ticket, MetadataPatch(priority_ref="URGENT"))
    request = MetadataChangeRequest(
        ticket_id=b.ticket,
        changes=plan.changes,
        expected_version=plan.version_token,
        correlation_id="saf-guard",
        not_after=datetime.now(UTC) + timedelta(minutes=2),
    )
    return await adapter.apply_metadata_change(request)


def _write_reply(b: Bench) -> Any:
    return b.wired.adapter.send_customer_reply(b.request())


WRITES = [_write_note, _write_metadata, _write_reply]
BAD_PORTALS: list[tuple[Any, Any]] = [
    (222, (["111"], ["999"])),  # not listed
    (111, (["111"], ["111"])),  # forbidden wins
    (111, (["111"], [])),
    (111, ([], ["999"])),
    (111, (["111", "<ID>"], ["999"])),
    (111, (["111"], ["PROD_PORTAL_ID"])),
    (None, (["111"], ["999"])),
]


@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize(("portal", "lists"), BAD_PORTALS)
def test_r2_m1_no_live_write_outside_the_listed_portals(
    tmp_path: Path, write: Any, portal: Any, lists: Any
) -> None:
    b = _live(tmp_path, (portal, "SANDBOX"), lists)
    before = [b.wired.emulator.count("notes"), b.inbox.posts]
    with pytest.raises((SandboxGuardError, ReplyNotPossibleError, ChangeNotPossibleError)):
        run(write(b))
    assert [b.wired.emulator.count("notes"), b.inbox.posts] == before
    methods = {m for m, path in b.wired.emulator.requests if not path.endswith(("read", "search"))}
    assert methods <= {"GET"}


@pytest.mark.parametrize("write", WRITES)
def test_r2_m1_live_writes_work_on_a_listed_portal(tmp_path: Path, write: Any) -> None:
    assert run(write(_live(tmp_path)))


def test_r2_m1_the_guard_adds_no_request_right_before_the_post(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    b = _live(tmp_path)
    request = b.request()
    b.wired.emulator.requests.clear()
    b.send(request)
    seen = b.wired.emulator.requests
    post = next(i for i, r in enumerate(seen) if r[0] == "POST" and r[1].endswith("/messages"))
    assert seen[post - 1] == ("GET", seen[post][1])


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("SANDBOX", True),
        ("DEVELOPER_TEST", True),
        ("STANDARD", False),
        ("APP_DEVELOPER", False),
        ("", False),
        (None, False),
    ],
)
def test_r2_a_listed_portal_is_a_test_target_only_if_hubspot_says_so(
    tmp_path: Path, kind: Any, expected: bool
) -> None:
    b = _live(tmp_path, (111, kind))
    assert b.context().is_test_target is expected
    if not expected:
        assert b.reason(b.send, b.request(test_only=True)) == "not_a_test_target"
        assert b.inbox.posts == 0


@pytest.mark.parametrize("change", [{"portalId": 333}, {"accountType": "DEVELOPER_TEST"}])
def test_r2_an_approval_is_bound_to_the_account(tmp_path: Path, change: dict[str, Any]) -> None:
    lists = (["111", "333"], ["999"])
    b = _live(tmp_path, lists=lists)
    first = b.context().context_token
    account = b.wired.adapter.client._http._transport
    assert isinstance(account, Account)
    account.answer.update(change)
    assert b.context().context_token != first


# ------------------------------------------------------------------ review round 3


STANDARD = (111, "STANDARD")
LISTS = (["111"], ["999"])


def test_r3_a_standard_portal_confirmed_by_the_owner_is_a_test_portal(tmp_path: Path) -> None:
    b = _live(tmp_path, STANDARD, confirmed="111")
    context = b.context()
    assert context.is_test_target
    text = "test portal confirmed by the owner, HubSpot account type STANDARD"
    assert context.display.system == f"HubSpot live, portal 111, {text}"
    assert context.test_target_basis == "test_system:owner_confirmed:STANDARD"
    b.send(b.request(test_only=True))
    assert b.inbox.posts == 1


@pytest.mark.parametrize("kind", ["APP_DEVELOPER", "", None, "SOMETHING_NEW", "STANDARD_X"])
def test_r3_the_confirmation_covers_no_other_account_type(tmp_path: Path, kind: Any) -> None:
    b = _live(tmp_path, (111, kind), confirmed="111")
    assert not b.context().is_test_target
    assert b.context().test_target_basis is None
    assert "NOT a test portal" in b.context().display.system
    assert b.reason(b.send, b.request(test_only=True)) == "not_a_test_target"
    assert b.inbox.posts == 0


@pytest.mark.parametrize(
    ("portal", "lists", "confirmed"),
    [
        (222, (["111", "222"], ["999"]), "111"),  # another listed portal than the confirmed
        (111, LISTS, None),
        (111, (["333"], ["999"]), "111"),  # confirmed, not on the allowlist
        (111, (["111"], ["111"]), "111"),  # confirmed and forbidden
        (111, (["111"], []), "111"),
    ],
)
def test_r3_the_confirmation_replaces_no_other_condition(
    tmp_path: Path, portal: Any, lists: Any, confirmed: str | None
) -> None:
    b = _live(tmp_path, (portal, "STANDARD"), lists, confirmed)
    assert not b.context().is_test_target
    with pytest.raises((SandboxGuardError, ReplyNotPossibleError)):
        run(b.wired.adapter.send_customer_reply(b.request(test_only=True)))
    assert b.inbox.posts == 0


def test_r3_the_recipient_must_still_be_a_test_recipient(tmp_path: Path) -> None:
    b = _live(tmp_path, STANDARD, confirmed="111")
    settings = b.wired.adapter.settings
    assert settings.customer_replies is not None
    nobody = settings.customer_replies.model_copy(update={"test_recipients": ()})
    b.wired.adapter._replies._optional = nobody
    assert not b.context().is_test_target
    assert b.reason(b.send, b.request(test_only=True)) == "not_a_test_target"


@pytest.mark.parametrize("value", ["", "<ID>", "11a", "111,222", " 111", "111\n"])
def test_r3_a_malformed_confirmation_is_refused(tmp_path: Path, value: str) -> None:
    with pytest.raises((ValueError, AdapterError)):
        _live(tmp_path, STANDARD, confirmed=value).context()


def test_r3_no_portal_id_in_the_code() -> None:
    files = list((Path(__file__).parents[2] / "src").rglob("*.py"))
    assert files  # a wrong folder must not pass
    named = re.compile(r"portal\w*\W{1,8}(\d{6,})", re.I)
    found = {m for f in files for m in named.findall(f.read_text("utf-8"))}
    assert found <= {"1000001"}  # the emulator's own


@pytest.mark.parametrize("kind", ["STANDARD", "APP_DEVELOPER", None])
@pytest.mark.parametrize("test_only", [True, False])
def test_r3_no_live_reply_without_a_proven_test_portal(
    tmp_path: Path, kind: Any, test_only: bool
) -> None:
    """Also when the core allows live customers (``test_targets_only: false``)."""
    b = _live(tmp_path, (111, kind))
    assert b.reason(b.send, b.request(test_only=test_only)) == "not_a_test_target"
    assert b.inbox.posts == 0


def test_r3_no_live_reply_to_anybody_else_on_a_test_portal(tmp_path: Path) -> None:
    b = _live(tmp_path)
    replies = b.wired.adapter._replies
    replies._optional = replies._settings.model_copy(update={"test_recipients": ()})
    assert b.reason(b.send, b.request(test_only=False)) == "not_a_test_target"
    assert b.inbox.posts == 0
