"""Functional tests for the HubSpot plugin."""

from __future__ import annotations

import asyncio
import itertools
import logging
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import MINI_CRM, MINI_SUITE, Wired, wire
from saf_adapter_sdk import (
    RateLimitError,
    SilentWriteFailureError,
    StaleContextError,
    TransientNetworkError,
    WriteTimeoutUnknownOutcome,
    conformance,
)
from saf_adapter_sdk.conformance import ConformanceTarget, run_conformance
from saf_adapter_sdk.conformance_api13 import SearchExample

from saf_adapter_hs import mapper
from saf_adapter_hs.adapter import HubSpotAdapter, create_adapter
from saf_adapter_hs.client import HubSpotClient
from saf_adapter_hs.config import parse_settings
from saf_adapter_hs.emulator.fixtures import load_cases
from saf_adapter_hs.emulator.server import HubSpotEmulator, emulator_from_settings

CID = "saf-test-0001"


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# -------------------------------------------------------------------------


def _emulator_config(faults: list[str] | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "mode": "emulator",
        "emulator": {
            "data_file": str(MINI_SUITE),
            "crm_file": str(MINI_CRM),
            "faults": faults or [],
        },
        **extra,
    }


async def _stored_note(adapter: Any, _ticket_id: str, note_id: str) -> Any:
    """HubSpot keeps ``hs_note_body`` as HTML and shows it as HTML."""
    query = {"properties": "hs_note_body"}
    note = await adapter.client.read("GET", f"/crm/v3/objects/notes/{note_id}", params=query)
    suite: Any = conformance  # an older core has no StoredNote
    return suite.StoredNote(note["properties"]["hs_note_body"], "html")


FILE_CONTENT = bytes(range(256)) * 1000


def _with_file(config: Any) -> HubSpotAdapter:
    """An emulator that also holds one file, to be downloaded by CONF-21."""
    settings = parse_settings(config)
    emulator = emulator_from_settings(settings.emulator)
    emulator.db.execute("INSERT INTO objects VALUES (777, 'files', '{}', 0, 0, 0)")
    emulator.db.execute("INSERT INTO file_contents VALUES (777, ?)", (FILE_CONTENT,))
    http = httpx.AsyncClient(transport=emulator.transport(), base_url="https://emulator.test")
    client = HubSpotClient(http, get_max_attempts=settings.get_max_attempts)
    return HubSpotAdapter(settings, client)


@pytest.mark.skipif(not hasattr(conformance, "conf_21"), reason="needs a core with CONF-21")
def test_h13_conformance_of_the_download() -> None:
    new: dict[str, Any] = {"attachment": ("777", FILE_CONTENT)}  # an older core has no such field
    target = ConformanceTarget(
        factory=_with_file,
        config=_emulator_config(attachment_downloads_enabled=True),
        ticket_id="1",
        **new,
    )
    assert run(vars(conformance)["conf_21"](target)) == "passed"


def _add_ticket_of_same_contact(data: HubSpotEmulator, ticket_id: int) -> str:
    """For CONF-25. The id is the same in every copy of the data."""
    ((contact,),) = data.db.execute(
        "SELECT to_id FROM assoc WHERE from_id = ? AND to_type = 'contacts'", (ticket_id,)
    )
    linked = [("contacts", contact)]
    same = str(data.create("tickets", {"subject": "Synthetic again"}, linked))
    data.create("tickets", {"subject": "Synthetic newer", "saf_scope": "billing"}, linked)
    return same


def _with_scopes(folder: Path, scopes: dict[str, str]) -> Callable[[Any], HubSpotAdapter]:
    """``create_adapter`` on a new copy of the data in which some tickets have an access scope."""
    prepared = folder / "scoped.sqlite"
    data = HubSpotEmulator(db_path=prepared)
    data.db.execute("BEGIN")  # one write to the disk instead of thousands
    load_cases(data, MINI_SUITE, MINI_CRM)
    for ticket_id, scope in scopes.items():
        data.update(int(ticket_id), {"saf_scope": scope}, "CRM_UI")
    _add_ticket_of_same_contact(data, int(next(iter(scopes))))
    data.db.execute("COMMIT")
    data.db.close()
    numbers = itertools.count()

    def make(config: Any) -> HubSpotAdapter:
        copy = shutil.copy(prepared, folder / f"scoped_{next(numbers)}.sqlite")
        emulator = {"data_db": copy, "faults": config["emulator"]["faults"]}
        return create_adapter({**config, "emulator": emulator, "acl_scope_property": "saf_scope"})

    return make


def test_tc_05_01_conformance_suite(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    # One less than the long ticket has; the real limit is in test_incomplete_tickets.py.
    monkeypatch.setattr("saf_adapter_hs.adapter.MAX_TIMELINE_OBJECTS", 79)
    probe = wire()
    monkeypatch.setattr("saf_adapter_hs.changes.CHANGES_LIMIT", 2)  # several pages for CONF-31
    extra: dict[str, Any] = {}
    if hasattr(conformance, "StoredNote"):  # a core with CONF-20
        extra["stored_note"] = _stored_note
    shown, hidden = probe.ticket("mini_01_basic"), probe.ticket("mini_02_plain")
    target = ConformanceTarget(
        factory=_with_scopes(tmp_path, {shown: "l1", hidden: "billing"}),
        config=_emulator_config(),
        ticket_id=shown,
        search=SearchExample(
            acl_scopes=("l1",), text="export", ticket_id=shown, hidden_ticket_id=hidden
        ),
        plugin_name="hubspot",
        fault_config=lambda f: _emulator_config([f], get_max_attempts=1),
        secrets=("pat-na1-FAKE-00000000",),
        same_customer_ticket_id=_add_ticket_of_same_contact(probe.emulator, int(shown)),
        large_ticket_id=probe.ticket("mini_03_long"),
        incomplete_ticket_id=probe.ticket("mini_03_long"),
        not_sent_config=_emulator_config(["write_not_sent"]),
        changes_config=_emulator_config(),
        **extra,
    )
    out = Path(os.environ.get("SAF_CONFORMANCE_REPORT") or tmp_path / "saf-conformance-report.json")
    report = run(run_conformance(target, out))  # CI uploads this file as an artifact
    failed = {r.check_id: r.detail for r in report.results if r.status != "passed"}
    assert report.compliant and not failed, failed


# -------------------------------------------------------------------------


def test_tc_05_06_idempotent_note(wired: Wired) -> None:
    ticket = wired.ticket("mini_02_plain")
    first = run(wired.adapter.add_internal_note(ticket, "Synthetic note.", CID))
    second = run(wired.adapter.add_internal_note(ticket, "Synthetic note.", CID))
    assert wired.emulator.note_posts[ticket] == 1
    assert first.already_existed is False and second.already_existed is True
    assert second.note_id == first.note_id


# -------------------------------------------------------------------------


def test_a_note_is_written_with_only_the_settings_of_the_setup_program(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The setup stores the mode, the name of the key and the account, and no numbers of links."""
    emulator, real = HubSpotEmulator(portal_id="1000001"), httpx.AsyncClient

    sent: list[str] = []

    async def keep(request: httpx.Request) -> None:
        sent.append(request.content.decode())

    def client(**given: Any) -> httpx.AsyncClient:
        hooks = {"request": [keep]}
        return real(**{"transport": emulator.transport(), "event_hooks": hooks, **given})

    monkeypatch.setattr("saf_adapter_hs.adapter.httpx.AsyncClient", client)
    monkeypatch.setenv("HUBSPOT_SANDBOX_TOKEN", "pat-eu1-fake-0000-not-a-real-key")
    ticket = str(emulator.create("tickets", {"subject": "No access"}))
    stored = {"mode": "live", "token_env": "HUBSPOT_SANDBOX_TOKEN", "test_account_id": "1000001"}

    async def write() -> Any:
        adapter = create_adapter(stored)
        written = await adapter.add_internal_note(ticket, "A note.", "saf-" + "a" * 32)
        return written, await adapter.find_note_by_correlation_id(ticket, "saf-" + "a" * 32)

    written, found = run(write())
    assert written.ok and found.note_id == written.note_id
    assert sum('"associationTypeId":228' in body.replace(" ", "") for body in sent) == 1


def test_tc_05_07_timeout_is_reconciled_not_retried() -> None:
    w = wire()
    ticket = w.ticket("mini_04_timeout")
    w.emulator.ticket_faults[ticket] = ["write_timeout_after_commit"]
    with pytest.raises(WriteTimeoutUnknownOutcome):
        run(w.adapter.add_internal_note(ticket, "Synthetic note.", CID))
    assert w.emulator.note_posts[ticket] == 1  # no blind retry
    found = run(w.adapter.find_note_by_correlation_id(ticket, CID))
    assert found is not None and found.correlation_id == CID


# -------------------------------------------------------------------------


def test_tc_05_08_silent_200_is_detected() -> None:
    w = wire()
    ticket = w.ticket("mini_02_plain")
    w.emulator.ticket_faults[ticket] = ["silent_200_no_persist"]
    with pytest.raises(SilentWriteFailureError):
        run(w.adapter.add_internal_note(ticket, "Synthetic note.", CID))


# -------------------------------------------------------------------------


def test_tc_05_09_occ_aborts_without_posting() -> None:
    w = wire()
    ticket = w.ticket("mini_05_occ")
    w.emulator.ticket_faults[ticket] = ["occ_version_bump"]
    old = run(w.adapter.get_ticket_bundle(ticket)).version_token
    with pytest.raises(StaleContextError):
        run(w.adapter.add_internal_note(ticket, "Synthetic note.", CID, expected_version=old))
    assert w.emulator.note_posts.get(ticket, 0) == 0


# -------------------------------------------------------------------------


def test_tc_05_10_echo_suppression(wired: Wired) -> None:
    ticket = wired.ticket("mini_02_plain")
    run(wired.adapter.add_internal_note(ticket, "Synthetic note.", CID))
    bundle = run(wired.adapter.get_ticket_bundle(ticket))
    ours = [e for e in bundle.entries if e.correlation_id == CID]
    assert ours and all(e.is_agent_action for e in ours)
    history = {
        "id": "7",
        "propertiesWithHistory": {
            "hs_pipeline_stage": [
                {"value": "2", "timestamp": "2026-12-01T10:00:00Z", "sourceId": "saf_bot"},
                {
                    "value": "3",
                    "timestamp": "2026-12-01T11:00:00Z",
                    "sourceId": "user-42",
                    "sourceLabel": "[ref:saf-run-1]",
                },
                {"value": "4", "timestamp": "2026-12-01T12:00:00Z", "sourceId": "user-42"},
            ]
        },
    }
    quoted = mapper.email_entry(
        {
            "id": "9",
            "properties": {
                "hs_email_direction": "INCOMING_EMAIL",
                "hs_email_text": "As you wrote: [ref:saf-r1-c1] it fails",
                "hs_timestamp": "2026-12-01T09:00:00Z",
            },
        },
        bot_actor_ref="saf_bot",
    )
    assert quoted.is_agent_action is False and quoted.correlation_id is None
    human_note = mapper.note_entry(
        {
            "id": "10",
            "properties": {
                "hs_note_body": "copied [ref:saf-r1-c1]",
                "hubspot_owner_id": "77",
                "hs_timestamp": "2026-12-01T09:00:00Z",
            },
        },
        bot_actor_ref="42",
    )
    assert human_note.is_agent_action is False
    events = mapper.audit_events(history, bot_actor_ref="saf_bot")
    assert [e.is_agent_action for e in events] == [True, True, False]
    assert events[1].correlation_id == "saf-run-1"


# -------------------------------------------------------------------------


def test_tc_05_11_email_and_conversation_are_merged() -> None:
    w = wire(conversations_enabled=True)
    ticket = w.ticket("mini_01_basic")
    w.emulator.update(int(ticket), {"hs_conversations_originating_thread_id": "th-1"}, "CRM_UI")
    before = run(w.adapter.get_ticket_bundle(ticket))
    email = next(e for e in before.entries if e.kind == "client")
    w.emulator.add_message(
        "th-1",
        {
            "id": "m-1",
            "type": "MESSAGE",
            "direction": "INCOMING",
            "channelAccountType": "EMAIL",
            "text": email.body,
            "createdAt": email.created_at.isoformat(),
        },
    )
    w.emulator.add_message(
        "th-1",
        {
            "id": "m-2",
            "type": "MESSAGE",
            "direction": "INCOMING",
            "channelAccountType": "CHAT",
            "text": "A chat-only follow-up from the customer.",
            "createdAt": email.created_at.isoformat(),
        },
    )
    calls_before = len(w.emulator.requests)
    after = run(w.adapter.get_ticket_bundle(ticket))
    conv = [r for r in w.emulator.requests[calls_before:] if r[1].startswith("/conversations/")]
    assert conv, "the Conversations thread was not read"
    assert sum(1 for e in after.entries if e.body == email.body) == 1  # duplicate merged
    assert any(e.channel == "chat" for e in after.entries)  # distinct chat message kept
    assert len(after.entries) == len(before.entries) + 1


# -------------------------------------------------------------------------


def test_tc_05_12_get_retries_post_does_not() -> None:
    calls: list[str] = []
    state = {"gets": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        if request.method == "GET":
            state["gets"] += 1
            if state["gets"] == 1:
                return httpx.Response(429, headers={"Retry-After": "1"})
            return httpx.Response(200, json={"id": "1"})
        return httpx.Response(503)

    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    async def scenario() -> None:
        client = HubSpotClient(
            httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://x.test"),
            sleep=sleep,
        )
        assert await client.read("GET", "/crm/v3/objects/tickets/1") == {"id": "1"}
        with pytest.raises((TransientNetworkError, WriteTimeoutUnknownOutcome)):
            await client.write("POST", "/crm/v3/objects/notes", json={}, correlation_id=CID)
        await client.aclose()

    run(scenario())
    assert calls == ["GET", "GET", "POST"]
    assert len(sleeps) == 1 and 1.0 <= sleeps[0] <= 1.25  # Retry-After plus jitter


def test_rate_limit_is_typed_when_attempts_run_out() -> None:
    w = wire(["rate_limit"], get_max_attempts=2)
    with pytest.raises(RateLimitError) as err:
        run(w.adapter.get_ticket_bundle(w.ticket("mini_02_plain")))
    assert err.value.retry_after_sec == 1


# -------------------------------------------------------------------------


def test_tc_05_13_crm_context_base_projection(wired: Wired) -> None:
    bundle = run(wired.adapter.get_ticket_bundle(wired.ticket("mini_01_basic")))
    ctx = run(wired.adapter.get_customer_context(bundle))
    assert ctx is not None
    assert ctx.organization_ref == str(wired.ids["company_m1"])
    assert ctx.open_sales_refs == [str(wired.ids["deal_m1"])]
    assert "example.test" not in ctx.model_dump_json()  # no e-mail or domain in the context


def _provider(graph: Any) -> dict[str, Any]:
    deals = graph["deals"]
    renewal = any(
        "saf_deal_type=renewal" in (d["properties"].get("description") or "") for d in deals
    )
    return {"sales_follow_up_candidate": renewal, "renewal_risk": "medium" if renewal else "none"}


def test_tc_05_13_context_provider_flags() -> None:
    w = wire(context_provider=f"{__name__}:_provider")
    bundle = run(w.adapter.get_ticket_bundle(w.ticket("mini_01_basic")))
    ctx = run(w.adapter.get_customer_context(bundle))
    assert ctx is not None
    assert ctx.facts["sales_follow_up_candidate"] == "true"
    assert ctx.renewal_risk == "medium"


# -------------------------------------------------------------------------


def test_tc_05_14_zero_pii_logs(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "pat-na1-FAKE-0000-0000-0000-000000000000"  # noqa: S105 - fake value
    monkeypatch.setenv("HUBSPOT_SANDBOX_TOKEN", token)
    caplog.set_level(logging.DEBUG)
    w = wire()
    ticket = w.ticket("mini_01_basic")
    body = "Customer wrote from jane.doe@example.test about invoice 12345"
    bundle = run(w.adapter.get_ticket_bundle(ticket))
    run(w.adapter.add_internal_note(ticket, body, CID, bundle.version_token))
    run(w.adapter.get_customer_context(bundle))
    text = caplog.text + "\n".join(str(r.args) for r in caplog.records)
    assert token not in text
    assert "@" not in text
    assert "invoice 12345" not in text and "nested array" not in text
    assert os.environ["HUBSPOT_SANDBOX_TOKEN"] == token


CONTEXT_PROVIDER = """
def build_context(raw):
    tier = raw["company"]["properties"]["description"]
    return {"is_vip": "enterprise" in tier, "sales_follow_up_candidate": len(raw["deals"]) == 1}
"""


def test_tc_05_13_facts_come_from_the_context_provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "neutral_crm_context.py").write_text(CONTEXT_PROVIDER, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    w = wire(context_provider="neutral_crm_context:build_context")
    bundle = run(w.adapter.get_ticket_bundle(w.ticket("mini_01_basic")))
    ctx = run(w.adapter.get_customer_context(bundle))
    assert ctx is not None and ctx.is_vip
    company, deal = str(w.ids["company_m1"]), str(w.ids["deal_m1"])
    assert ctx.organization_ref == company and ctx.open_sales_refs == [deal]
    assert ctx.facts["sales_follow_up_candidate"] == "true"


def test_note_lookup_reads_every_association() -> None:
    """More notes than the bundle window: the anchor is still found, no second POST (M5)."""
    w = wire()
    ticket = w.ticket("mini_02_plain")
    first = run(w.adapter.add_internal_note(ticket, "Synthetic note.", CID))
    for i in range(260):
        w.emulator.create("notes", {"hs_note_body": f"older note {i}"}, [("tickets", int(ticket))])
    again = run(w.adapter.add_internal_note(ticket, "Synthetic note.", CID))
    assert again.already_existed and again.note_id == first.note_id
    assert w.emulator.note_posts[ticket] == 1
    pages = [r for r in w.emulator.requests if "/crm/objects/2026-09/" in r[1]]
    assert pages


def test_bot_owner_comes_from_the_sandbox_config(tmp_path: Any) -> None:
    cfg = tmp_path / "sandbox.yaml"
    cfg.write_text("bot_actor_ref: '123456789'\n", encoding="utf-8")
    w = wire(sandbox_config=cfg)
    caps = run(w.adapter.get_capabilities())
    assert caps.bot_actor_ref == "123456789"
    ticket = w.ticket("mini_02_plain")
    run(w.adapter.add_internal_note(ticket, "Synthetic note.", CID))
    bundle = run(w.adapter.get_ticket_bundle(ticket))
    ours = [e for e in bundle.entries if e.correlation_id == CID]
    assert ours and ours[0].author_ref == "123456789" and ours[0].is_agent_action


def test_provider_output_is_filtered() -> None:
    ctx = mapper.customer_context(
        {"id": "1"},
        None,
        [],
        {"vip_flag": True, "owner_email": "jane@example.test", "Bad Key": "x", "note": "x" * 200},
    )
    assert ctx is not None and ctx.facts == {"vip_flag": "true"}


def test_live_settings_refuse_other_hosts() -> None:
    from saf_adapter_sdk import ValidationAdapterError

    for url in ("http://api.hubapi.com", "https://evil.example.test"):
        with pytest.raises(ValidationAdapterError):
            create_adapter({"mode": "live", "base_url": url})


def test_live_client_never_logs_the_token(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A live-shaped client (Authorization header set) over the emulator transport (M8)."""
    from saf_adapter_hs.adapter import HubSpotAdapter, build_http
    from saf_adapter_hs.config import HubSpotSettings

    token = "pat-na1-FAKE-1111-2222-3333-444444444444"  # noqa: S105 - fake value
    monkeypatch.setenv("HUBSPOT_SANDBOX_TOKEN", token)
    caplog.set_level(logging.DEBUG)
    live = build_http(HubSpotSettings(mode="live"))  # how the real client is built
    assert live.headers["Authorization"] == f"Bearer {token}"
    run(live.aclose())
    w = wire()
    http = httpx.AsyncClient(
        transport=w.emulator.transport(),
        base_url="https://api.hubapi.com",
        headers={"Authorization": f"Bearer {token}"},
    )
    adapter = HubSpotAdapter(w.adapter.settings, HubSpotClient(http))
    ticket = w.ticket("mini_01_basic")
    bundle = run(adapter.get_ticket_bundle(ticket))
    run(adapter.add_internal_note(ticket, "Synthetic note.", CID, bundle.version_token))
    run(adapter.aclose())
    text = caplog.text + "\n".join(str(r.args) for r in caplog.records)
    assert token not in text and "Bearer" not in text


# ------------------------------------------------------------------------- review round 2


def test_outbound_message_needs_the_bot_as_sender() -> None:
    """N-5: a human agent quoting the anchor in chat is not an agent action."""
    base = {
        "id": "m",
        "type": "MESSAGE",
        "direction": "OUTGOING",
        "channelAccountType": "CHAT",
        "text": "see [ref:saf-r1-c1]",
        "createdAt": "2026-12-01T09:00:00Z",
    }
    human = mapper.message_entry({**base, "senders": [{"actorId": "A-77"}]}, "A-42")
    bot = mapper.message_entry({**base, "senders": [{"actorId": "A-42"}]}, "A-42")
    inbound = mapper.message_entry({**base, "direction": "INCOMING"}, "A-42")
    assert (human.is_agent_action, bot.is_agent_action, inbound.is_agent_action) == (
        False,
        True,
        False,
    )


def test_provider_facts_keep_labels_and_numbers_but_drop_contact_data() -> None:
    """N-6 / L3."""
    ctx = mapper.customer_context(
        {"id": "1"},
        None,
        [],
        {
            "company_tier": "Enterprise",
            "renewal_risk": "medium",
            "seats": 25,
            "is_vip": False,
            "owner": "Jane Doe",
            "phone": "555-123-4567",
            "mail": "a@b.test",
        },
    )
    assert ctx is not None
    assert ctx.facts == {"company_tier": "Enterprise", "seats": "25"}
    assert ctx.renewal_risk == "medium" and ctx.is_vip is False


def test_thread_id_is_escaped_in_the_path() -> None:
    """N-8."""
    w = wire(conversations_enabled=True)
    ticket = w.ticket("mini_02_plain")
    w.emulator.update(int(ticket), {"hs_conversations_originating_thread_id": "a/../b"}, "CRM_UI")
    w.emulator.add_message(
        "a/../b",
        {
            "id": "m-9",
            "type": "MESSAGE",
            "direction": "INCOMING",
            "channelId": "1000",
            "text": "chat",
            "createdAt": "2026-12-01T09:00:00Z",
        },
    )
    bundle = run(w.adapter.get_ticket_bundle(ticket))
    conv = [r[1] for r in w.emulator.requests if r[1].endswith("/messages")]
    assert conv and all("a%2F..%2Fb" in path for path in conv)
    assert any(e.channel == "chat" for e in bundle.entries)


def test_retry_after_gets_jitter(monkeypatch: pytest.MonkeyPatch) -> None:
    """L5: the jitter is really added to Retry-After."""
    import random

    monkeypatch.setattr(random, "uniform", lambda a, b: b)
    c = HubSpotClient(httpx.AsyncClient(base_url="https://x.test"))
    assert c._backoff(1, "1") == pytest.approx(1.25)
    assert c._backoff(1, "0") == 0.0


def test_note_lookup_follows_association_pages() -> None:
    """M5: the anchored note is on the third page of associations (> 1000 notes)."""
    w = wire()
    ticket = w.ticket("mini_02_plain")
    first = run(w.adapter.add_internal_note(ticket, "Synthetic note.", CID))
    for i in range(1100):
        w.emulator.create("notes", {"hs_note_body": f"newer note {i}"}, [("tickets", int(ticket))])
    ids = run(w.adapter.associated_ids(ticket, "notes"))
    assert len(ids) == len(set(ids)) == 1101
    again = run(w.adapter.add_internal_note(ticket, "Synthetic note.", CID))
    assert again.already_existed and again.note_id == first.note_id
    assert sum(1 for r in w.emulator.requests if "/crm/objects/2026-09/" in r[1]) >= 3
