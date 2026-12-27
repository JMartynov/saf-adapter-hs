"""H-03: the smoke test's HubSpot checks against a fake live portal (no network)."""

from __future__ import annotations

import asyncio
import json
import signal
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx
from h03_support import (
    FAKE_KEY,
    PORTAL,
    LiveHubSpot,
    Output,
    Rule,
    is_create,
    lost_answer,
    on,
    on_create,
    server_error,
)
from smoke import settings
from smoke.portal import Retry

from saf_adapter_hs.emulator.server import HubSpotEmulator

CREATES = {1: "company", 2: "contact", 3: "ticket", 4: "second ticket", 5: "note"}


@pytest.fixture
def out(capsys: pytest.CaptureFixture[str]) -> Output:
    return Output(capsys)


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[LiveHubSpot]:
    for name in ("HUBSPOT_SANDBOX_TOKEN", "HUBSPOT_PORTAL_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setitem(settings.RETRY, "live", Retry(4, 0.0, quiet=2))
    live = LiveHubSpot(tmp_path, HubSpotEmulator(portal_id=PORTAL))
    with respx.mock(assert_all_called=False) as router:
        router.route(host="api.hubapi.com").mock(side_effect=live.answer)
        yield live
    live.emulator.db.close()


# ------------------------------------------------------------------ connection


@pytest.mark.parametrize("key", ["REPLACE_ME", "", "<YOUR_KEY>", '"REPLACE_ME"'])
def test_placeholder_key_fails_without_a_request(hub: LiveHubSpot, out: Output, key: str) -> None:
    hub.write_env(key=key)
    assert hub.run("hubspot") == 1
    text = out.read()
    assert "HUBSPOT_SANDBOX_TOKEN is empty or still the placeholder" in text
    assert "SKIP  hubspot / all steps" in text and not hub.requests


def test_a_damaged_key_is_not_shown(hub: LiveHubSpot, capsys: pytest.CaptureFixture[str]) -> None:
    hub.write_env(key="pat-eu1-half second-half")
    assert hub.run("hubspot") == 1
    text = capsys.readouterr().out
    assert "does not look like a key" in text and "second-half" not in text and not hub.requests


@pytest.mark.parametrize(
    ("config", "advice"),
    [
        ({"forbidden": "<PROD_PORTAL_ID>"}, "portal_guard.forbidden_prod_portal_ids"),
        ({"forbidden": "REPLACE_ME"}, "portal_guard.forbidden_prod_portal_ids"),
        ({"forbidden": "\u0661"}, "portal_guard.forbidden_prod_portal_ids"),
        ({"allowed": f"{PORTAL} "}, "portal_guard.allowed_sandbox_portal_ids"),
        ({"allowed": "<SANDBOX>"}, "portal_guard.allowed_sandbox_portal_ids"),
    ],
)
def test_guard_names_the_missing_setting(
    hub: LiveHubSpot, out: Output, config: dict[str, str], advice: str
) -> None:
    hub.write_config(**config)
    assert hub.run("hubspot") == 1
    text = out.read()
    assert f"Set {advice} in" in text and "there is no bypass" in text and not hub.requests


@pytest.mark.parametrize("config", [{"allowed": "42"}, {"forbidden": PORTAL}])
def test_wrong_portal_sends_nothing_but_the_portal_check(
    hub: LiveHubSpot, out: Output, config: dict[str, str]
) -> None:
    hub.write_config(**config)
    assert hub.run("all", "--allow-writes") == 1
    assert "portal is not an allowed sandbox" in out.read()
    assert [r.url.path for r in hub.requests] == ["/account-info/v3/details"]


def test_portal_id_in_the_env_file_must_match(hub: LiveHubSpot, out: Output) -> None:
    hub.write_env(portal="7000002")
    assert hub.run("hubspot", "--allow-writes") == 1
    assert "another portal than HUBSPOT_PORTAL_ID" in out.read() and len(hub.requests) == 1


def test_live_needs_its_own_flag(hub: LiveHubSpot, out: Output) -> None:
    files = ["--env-file", str(hub.folder / "test.env")]
    files += ["--config", str(hub.folder / "sandbox.yaml"), "--state-dir", str(hub.state)]
    from smoke.runner import main

    assert main(["hubspot", "--backend", "live", *files]) == 1
    assert "--allow-live-sandbox" in out.read() and not hub.requests


@pytest.mark.parametrize(
    ("status", "message"), [(401, "refused the key (401)"), (403, "cannot tell which portal")]
)
def test_refused_portal_check(hub: LiveHubSpot, out: Output, status: int, message: str) -> None:
    hub.rules.append(on("GET", "/account-info", httpx.Response(status)))
    assert hub.run("hubspot") == 1
    assert message in out.read() and len(hub.requests) == 1


# ------------------------------------------------------------------ read access


@pytest.mark.parametrize(
    ("endpoint", "scope"),
    [
        (("POST", "/tickets/search"), "crm.objects.tickets.read"),
        (("POST", "/contacts/search"), "crm.objects.contacts.read"),
        (("POST", "/companies/search"), "crm.objects.companies.read"),
        (("POST", "/deals/search"), "crm.objects.deals.read"),
        (("POST", "/emails/search"), "sales-email-read"),
        (("GET", "/crm/v3/owners"), "crm.objects.owners.read"),
        (("GET", "/crm/v3/pipelines/tickets"), "crm.objects.tickets.read"),
    ],
)
def test_each_missing_scope_is_one_line(
    hub: LiveHubSpot, out: Output, endpoint: tuple[str, str], scope: str
) -> None:
    hub.rules.append(on(*endpoint, httpx.Response(403)))
    assert hub.run("hubspot") == 1
    failed = [line for line in out.read().splitlines() if line.startswith("FAIL")]
    assert len(failed) == 1 and f"missing scope: {scope}" in failed[0]


def test_no_write_when_cleanup_could_not_be_proven(hub: LiveHubSpot, out: Output) -> None:
    hub.rules.append(on("POST", "/contacts/search", httpx.Response(403)))
    assert hub.run("hubspot", "--allow-writes") == 1
    assert "cannot read contacts, so a cleanup could not be proven" in out.read()
    assert hub.creates() == 0


def test_rate_limit_is_reported(hub: LiveHubSpot, out: Output) -> None:
    limit = httpx.Response(429, headers={"Retry-After": "0"})
    hub.rules.append(on("POST", "/deals/search", limit))
    assert hub.run("hubspot") == 1
    assert "FAIL  hubspot / read deals: HubSpot's rate limit was reached (429)" in out.read()


def test_reads_only_without_allow_writes(hub: LiveHubSpot, out: Output) -> None:
    assert hub.run("hubspot") == 0
    text = out.read()
    assert "SKIP  hubspot / write, read back and delete: needs --allow-writes" in text
    assert "PASS  hubspot / write" not in text
    assert all(r.method == "GET" or r.url.path.endswith("/search") for r in hub.requests)


# ------------------------------------------------------------------ writes and cleanup


def later(hub: LiveHubSpot, minutes: int = 11) -> None:
    """As if ``minutes`` had passed since the run."""
    for path in hub.state.glob("smoke_manifest_*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        for waiting in data["pending"]:
            since = datetime.fromisoformat(waiting["since"]) - timedelta(minutes=minutes)
            waiting["since"] = since.isoformat()
        path.write_text(json.dumps(data), encoding="utf-8")


def assert_clean(hub: LiveHubSpot) -> None:
    assert hub.alive() == hub.foreign
    assert not hub.deleted_ids() & {str(i) for _, i in hub.foreign}


def test_customer_records_are_made_checked_and_removed(hub: LiveHubSpot, out: Output) -> None:
    assert hub.run("hubspot", "--allow-writes") == 0
    text = out.read()
    assert "a second ticket from the same email reuses the contact" in text
    assert "5 objects deleted, each confirmed gone" in text and "recycle bin" in text
    assert "was not created by this test" not in text  # an old company is not even mentioned
    assert_clean(hub)
    assert hub.creates() == 5
    [manifest] = hub.manifests()
    assert manifest["clean"] is True and FAKE_KEY not in str(manifest)


@pytest.mark.parametrize("number", CREATES, ids=CREATES.get)
@pytest.mark.parametrize("fault", [lost_answer, server_error], ids=["lost", "http_500"])
def test_failed_create_is_not_repeated_and_leaves_nothing(
    hub: LiveHubSpot, out: Output, number: int, fault: Rule
) -> None:
    hub.rules.append(on_create(number, fault))
    assert hub.run("hubspot", "--allow-writes") == 1
    text = out.read()
    assert hub.creates() == number  # no blind retry, and no later step
    if fault is server_error:  # nothing was stored, but this run cannot know that
        assert "FAIL  hubspot / cleanup" in text and "had no clear outcome" in text
        hub.rules.clear()
        assert hub.run("cleanup", "--apply") == 1  # too early to tell
        later(hub)
        assert hub.run("cleanup", "--apply") == 0
    assert_clean(hub)


@pytest.mark.parametrize("number", CREATES, ids=CREATES.get)
def test_ctrl_c_after_each_create_still_cleans_up(
    hub: LiveHubSpot, out: Output, number: int
) -> None:
    async def press_ctrl_c(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        response = live.emulator.handle(request)
        signal.raise_signal(signal.SIGINT)
        await asyncio.sleep(0)
        return response

    hub.rules.append(on_create(number, press_ctrl_c))
    assert hub.run("hubspot", "--allow-writes") == 130
    text = out.read()
    assert "interrupted" in text.lower() and "PASS  hubspot / cleanup" in text
    assert_clean(hub)


def test_ctrl_c_during_the_cleanup_does_not_stop_it(hub: LiveHubSpot, out: Output) -> None:
    pressed: list[bool] = []

    async def press_once(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        if request.method == "DELETE" and not pressed:
            pressed.append(True)
            signal.raise_signal(signal.SIGINT)
            await asyncio.sleep(0)
        return None

    hub.rules.append(press_once)
    assert hub.run("hubspot", "--allow-writes") == 130
    assert "PASS  hubspot / cleanup" in out.read()
    assert_clean(hub)


def test_time_limit_ends_the_test_and_cleans_up(hub: LiveHubSpot, out: Output) -> None:
    async def slow(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        live.emulator.handle(request)
        await asyncio.sleep(30)
        return None

    hub.rules.append(on_create(3, slow))
    assert hub.run("hubspot", "--allow-writes", "--time-limit", "0.5") == 1
    assert "FAIL  hubspot / time limit" in out.read()
    assert_clean(hub)


def test_lost_create_is_found_when_the_search_index_catches_up(
    hub: LiveHubSpot, out: Output
) -> None:
    async def lose(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        live.rules.append(on("POST", "/tickets/search", empty, times=2))
        return await lost_answer(live, request)

    empty = httpx.Response(200, json={"total": 0, "results": []})
    hub.rules.append(on_create(3, lose))
    assert hub.run("hubspot", "--allow-writes") == 1
    assert "PASS  hubspot / cleanup" in out.read()
    assert_clean(hub)


def test_unknown_create_stays_in_the_manifest_until_cleanup_finds_it(
    hub: LiveHubSpot, out: Output
) -> None:
    async def lose(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        live.rules.append(on("POST", "/tickets/search", empty))
        return await lost_answer(live, request)

    empty = httpx.Response(200, json={"total": 0, "results": []})
    hub.rules.append(on_create(3, lose))
    assert hub.run("hubspot", "--allow-writes") == 1
    assert "a create of tickets had no clear outcome and nothing was found" in out.read()
    [(kind, left)] = hub.alive() - hub.foreign
    assert kind == "tickets"

    hub.rules.clear()
    hub.requests.clear()
    assert hub.run("cleanup") == 0
    text = out.read()
    assert "dry run, would delete: tickets with unknown outcome" in text and not hub.requests
    assert hub.run("cleanup", "--apply") == 0
    assert "PASS  cleanup" in out.read()
    assert_clean(hub)
    assert hub.deleted_ids() == {str(left)}
    assert hub.run("cleanup", "--apply") == 0
    assert "no unfinished run" in out.read()


@pytest.mark.parametrize("status", [404, 500])
def test_delete_that_answers_404_or_one_5xx(hub: LiveHubSpot, out: Output, status: int) -> None:
    async def gone(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        if request.method != "DELETE" or live.deleted_ids() & seen:
            return None
        seen.add(request.url.path.rsplit("/", 1)[1])
        if status == 404:
            live.emulator.handle(request)  # somebody else deleted it a moment earlier
        return httpx.Response(status)

    seen: set[str] = set()
    hub.rules.append(gone)
    assert hub.run("hubspot", "--allow-writes") == int(status == 404)
    text = out.read()
    if status == 404:
        assert "4 objects deleted, each confirmed gone by its id; 1 were already gone" in text
        assert "was gone before this cleanup deleted it" in text  # who did that?
    else:
        assert "5 objects deleted, each confirmed gone" in text
    assert_clean(hub)


def test_delete_that_keeps_failing_lists_what_is_left(hub: LiveHubSpot, out: Output) -> None:
    hub.rules.append(on("DELETE", "/objects/tickets/", httpx.Response(503)))
    assert hub.run("hubspot", "--allow-writes") == 1
    text = out.read()
    left = hub.alive() - hub.foreign
    assert {kind for kind, _ in left} == {"tickets"} and len(left) == 2
    assert all(f"tickets {i}" in text for _, i in left) and "Manifest:" in text

    hub.rules.clear()
    assert hub.run("hubspot") == 0
    assert "is not cleaned up (or still runs): tickets" in out.read()
    assert hub.run("cleanup", "--apply") == 0
    assert_clean(hub)


def test_delete_that_only_claims_to_work_is_a_failure(hub: LiveHubSpot, out: Output) -> None:
    hub.rules.append(on("DELETE", "/objects/contacts/", httpx.Response(204)))
    assert hub.run("hubspot", "--allow-writes") == 1
    text = out.read()
    assert "still exists after it was deleted" in text and "Not confirmed gone: contacts" in text


# ------------------------------------------------------------------ whose object is it


def added_company(name: str, linked: bool) -> Rule:
    """HubSpot adds a company for the new contact's email domain."""

    async def add(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        response = live.emulator.handle(request)
        contact = int(response.json()["id"])
        links = [("contacts", contact)] if linked else []
        domain = f"{live.manifests()[-1]['run_id']}.example.com"
        live.emulator.create("companies", {"domain": domain, "name": name}, links)
        return response

    return on_create(2, add)


@pytest.mark.parametrize("name", ["Made by a colleague", "[AUTOTEST:other] x"])
@pytest.mark.parametrize("linked", [True, False])
def test_company_added_by_others_is_reported_and_never_deleted(
    hub: LiveHubSpot, out: Output, name: str, linked: bool
) -> None:
    hub.rules.append(added_company(name, linked=linked))
    assert hub.run("hubspot", "--allow-writes") == 1
    [(kind, left)] = hub.alive() - hub.foreign
    assert kind == "companies" and str(left) not in hub.deleted_ids()
    assert f"companies {left} was added for the test contact by HubSpot or a person" in out.read()

    assert hub.run("cleanup", "--apply") == 1  # reported until a person removed it
    assert f"companies {left}" in out.read() and str(left) not in hub.deleted_ids()
    hub.emulator.handle(_delete(f"companies/{left}"))
    assert hub.run("cleanup", "--apply") == 0


def _delete(path: str) -> httpx.Request:
    return httpx.Request("DELETE", f"https://api.hubapi.com/crm/v3/objects/{path}")


def test_older_company_linked_to_the_contact_is_kept(hub: LiveHubSpot, out: Output) -> None:
    async def link(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        response = live.emulator.handle(request)
        [company] = [i for kind, i in live.foreign if kind == "companies"]
        live.emulator.associate("contacts", int(response.json()["id"]), "companies", company)
        return response

    hub.rules.append(on_create(2, link))
    assert hub.run("hubspot", "--allow-writes") == 0
    out.read()
    assert_clean(hub)


def test_other_objects_are_reported_but_never_deleted(hub: LiveHubSpot, out: Output) -> None:
    """A person's note on the test ticket, and a tagged ticket this run did not create."""

    async def add(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        response = live.emulator.handle(request)
        ticket = response.json()
        note = {"hs_note_body": "by a person"}
        made.append(live.emulator.create("notes", note, [("tickets", int(ticket["id"]))]))
        subject = {"subject": ticket["properties"]["subject"]}
        made.append(live.emulator.create("tickets", subject))
        return response

    made: list[int] = []
    hub.rules.append(on_create(4, add))
    assert hub.run("hubspot", "--allow-writes") == 1
    text = out.read()
    [kept] = hub.alive() - hub.foreign - {("notes", made[0]), ("tickets", made[1])}
    assert kept[0] == "tickets" and f"tickets {kept[1]} is kept" in text  # it holds the note
    assert f"notes {made[0]} on it were written by someone else" in text
    assert f"still in HubSpot after cleanup: tickets {made[1]}" in text


def test_a_changed_total_is_not_a_pass(hub: LiveHubSpot, out: Output) -> None:
    async def other_person(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        live.emulator.create("deals", {"dealname": "someone else's"})
        return None

    hub.rules.append(on_create(1, other_person))
    assert hub.run("hubspot", "--allow-writes") == 0
    assert "SKIP  hubspot / same totals as before the test: not conclusive (deals 0 -> 1)" in (
        out.read()
    )


def test_a_blind_search_is_a_failure(hub: LiveHubSpot, out: Output) -> None:
    async def blind(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        if b"AUTOTEST" in request.content and request.url.path.endswith("/tickets/search"):
            return httpx.Response(200, json={"total": 0, "results": []})
        return None

    hub.rules.append(blind)
    assert hub.run("hubspot", "--allow-writes") == 1
    assert "search does not find this run's tickets by their tag" in out.read()
    assert_clean(hub)


# ------------------------------------------------------------------ the cleanup command


def test_cleanup_ignores_other_portals_and_refuses_damaged_manifests(
    hub: LiveHubSpot, out: Output
) -> None:
    hub.rules.append(on("DELETE", "/objects/", httpx.Response(503)))
    assert hub.run("hubspot", "--allow-writes") == 1
    [path] = hub.state.glob("smoke_manifest_*.json")
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace(PORTAL, "7000009"), encoding="utf-8")
    bad = hub.state / "smoke_manifest_bad.json"
    first_id = next(str(i) for _, i in hub.alive() - hub.foreign)
    bad.write_text(text.replace(f'"id": "{first_id}"', '"id": "../1"'), encoding="utf-8")
    hub.requests.clear()
    hub.rules.clear()
    out.read()
    assert hub.run("cleanup", "--apply") == 1
    text = out.read()
    assert (
        "not cleaned, it belongs to another portal: " in text and "smoke_manifest_bad.json" in text
    )
    assert not hub.deleted_ids()


def test_create_requests_are_recognised() -> None:
    url = "https://api.hubapi.com/crm/v3/objects/tickets"
    assert is_create(httpx.Request("POST", url))
    assert not is_create(httpx.Request("POST", f"{url}/search"))
