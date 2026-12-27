"""H-03: companies that HubSpot or a person adds for the test contact."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from h03_support import (
    RUN_ID,
    LiveHubSpot,
    Output,
    Rule,
    on,
    on_create,
    only,
    run_domain,
    write_manifest,
)
from smoke import settings
from smoke.portal import Retry
from test_smoke_agents import live
from test_smoke_hubspot import assert_clean, hub, out

__all__ = ["hub", "live", "out"]  # fixtures


# ------------------------------------------------------------------ H2: companies of others


def test_company_and_email_have_a_domain_of_this_run_only(hub: LiveHubSpot, out: Output) -> None:
    assert hub.run("hubspot", "--allow-writes") == 0
    out.read()
    sent = [json.loads(r.content) for r in hub.requests if r.method == "POST"]
    made = [b["properties"] for b in sent if "associations" in b]
    domain = f"{hub.manifests()[0]['run_id']}.example.com"
    assert made[0]["domain"] == domain and made[1]["email"].endswith(f"@{domain}")


def test_the_source_of_an_added_company_is_printed(hub: LiveHubSpot, out: Output) -> None:
    async def add(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        response = live.emulator.handle(request)
        company = {"name": "x", "hs_object_source": "AUTO", "hs_object_source_label": "BY_DOMAIN"}
        contact = int(response.json()["id"])
        live.emulator.create("companies", company, [("contacts", contact)])
        return response

    hub.rules.append(on_create(2, add))
    assert hub.run("hubspot", "--allow-writes") == 1
    assert "source: AUTO / BY_DOMAIN" in out.read()


def test_the_contact_is_linked_to_our_own_company(hub: LiveHubSpot, out: Output) -> None:
    """The company is there first, so HubSpot has no reason to add one."""
    assert hub.run("hubspot", "--allow-writes") == 0
    assert "added by HubSpot" not in out.read()
    assert hub.manifests()[0]["others"] == []


Company = dict[str, str | None]


def add_company(change: Company, link: str = "") -> Rule:
    """What HubSpot does for a new contact, with a change; ``link``: also used by somebody."""

    async def add(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        response = live.emulator.handle(request)
        links = [("contacts", int(response.json()["id"]))]
        if link == "contacts":
            links.append((link, only(live, link)))
        elif link:
            links.append((link, live.emulator.create(link, {"subject": "of a person"})))
        automatic = {"domain": run_domain(live), "hs_object_source_label": "CRM_SETTING"}
        live.emulator.create("companies", {**automatic, **change}, links)
        return response

    return on_create(2, add)


def test_a_company_that_hubspot_itself_added_is_deleted(hub: LiveHubSpot, out: Output) -> None:
    hub.rules.append(add_company({}))
    assert hub.run("hubspot", "--allow-writes") == 0
    text = out.read()
    assert "added by HubSpot itself, deleted" in text and "6 objects deleted" in text
    assert "source: CRM_SETTING" in text
    assert_clean(hub)


def test_hubspots_company_stays_as_long_as_the_contact(hub: LiveHubSpot, out: Output) -> None:
    """HubSpot could add it again; the later cleanup removes both."""
    hub.rules += [add_company({}), on("DELETE", "/objects/contacts/", httpx.Response(503))]
    assert hub.run("hubspot", "--allow-writes") == 1
    assert "was not deleted: the test contact still exists" in out.read()
    assert {kind for kind, _ in hub.alive() - hub.foreign} == {"contacts", "companies"}
    hub.rules.clear()
    assert hub.run("cleanup", "--apply") == 0
    assert_clean(hub)


@pytest.mark.parametrize(
    ("change", "link", "reason"),
    [
        ({"name": "Real"}, "", "it has a name"),
        ({"domain": "example.com"}, "", "it does not have this run's domain"),
        ({"hs_object_source_label": "CRM_UI"}, "", "its source is not HubSpot's own setting"),
        ({"hs_object_source_label": None}, "", "its source is not HubSpot's own setting"),
        ({"hs_merged_object_ids": "5"}, "", "it was merged"),
        ({}, "contacts", "it is linked to contacts of others"),
        ({}, "tickets", "it is linked to tickets of others"),
        ({}, "deals", "it is linked to deals of others"),
        ({}, "notes", "it is linked to notes of others"),
        ({}, "emails", "it is linked to emails of others"),
        ({}, "calls", "it is linked to calls of others"),
        ({}, "tasks", "it is linked to tasks of others"),
        ({}, "meetings", "it is linked to meetings of others"),
    ],
)
def test_an_added_company_that_may_be_somebody_elses_is_kept(
    live: tuple[LiveHubSpot, Output], change: Company, link: str, reason: str
) -> None:
    hub, out = live
    hub.rules.append(add_company(change, link))
    assert hub.run("hubspot", "--allow-writes") == 1
    text = out.read()
    [company] = [i for kind, i in hub.alive() - hub.foreign if kind == "companies"]
    assert f"companies {company} was not deleted: {reason}" in text
    assert "check it by hand" in text and str(company) not in hub.deleted_ids()


def automatic_company(hub: LiveHubSpot) -> int:
    """HubSpot's own company of an earlier run whose contact is deleted; only that is left."""
    domain = {"domain": f"{RUN_ID}.example.com", "hs_object_source_label": "CRM_SETTING"}
    company = hub.emulator.create("companies", domain)
    contact: dict[str, object] = {"kind": "contacts", "id": "998", "deleted": True}
    contact["created_at"] = "2020-01-01T00:00:00Z"
    path = write_manifest(hub, [], others=[str(company)])
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, "objects": [contact]}), encoding="utf-8")
    return company


def test_a_company_that_answers_under_another_id_was_merged(hub: LiveHubSpot, out: Output) -> None:
    company = automatic_company(hub)

    async def merged(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        if request.method != "GET" or not request.url.path.endswith(f"/companies/{company}"):
            return None
        return httpx.Response(200, json={**live.emulator.handle(request).json(), "id": "77"})

    hub.rules.append(merged)
    assert hub.run("cleanup", "--apply") == 1
    assert "it was merged with another record" in out.read() and not hub.deleted_ids()
    hub.rules.clear()
    assert hub.run("cleanup", "--apply") == 0
    assert_clean(hub)


def test_the_company_is_read_last_before_the_delete(hub: LiveHubSpot, out: Output) -> None:
    """Somebody names it while its links are read."""
    company = automatic_company(hub)

    async def rename(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        if request.url.path.endswith("/associations/meetings"):
            live.emulator.update(company, {"name": "Real"}, "CRM_UI")
        return None

    hub.rules.append(rename)
    assert hub.run("cleanup", "--apply") == 1
    assert "it has a name" in out.read() and not hub.deleted_ids()


def test_links_that_cannot_be_read_keep_the_company(hub: LiveHubSpot, out: Output) -> None:
    automatic_company(hub)
    hub.rules.append(on("GET", "/associations/calls", httpx.Response(404)))
    assert hub.run("cleanup", "--apply") == 1
    assert "its links could not be read" in out.read() and not hub.deleted_ids()


def test_an_older_company_with_the_runs_domain_is_a_failure(hub: LiveHubSpot, out: Output) -> None:
    async def add(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        company = live.emulator.create("companies", {"domain": run_domain(live), "name": "x"})
        live.emulator.backdate(company, 1)
        return None

    hub.rules.append(on_create(2, add))
    assert hub.run("hubspot", "--allow-writes") == 1
    text = out.read()
    assert "was not deleted: its source is not HubSpot's own setting" in text
    assert "older than the test contact" not in text
    assert hub.manifests()[0]["others"] and not hub.manifests()[0]["clean"]


@pytest.mark.parametrize("age", ["older", "unknown"])
def test_an_added_company_must_be_newer_than_the_contact(
    hub: LiveHubSpot, out: Output, age: str
) -> None:
    """Listed in the manifest already, so the age is the only thing that is wrong."""
    domain = f"{RUN_ID}.example.com"
    automatic = {"domain": domain, "hs_object_source_label": "CRM_SETTING"}
    company = hub.emulator.create("companies", automatic)
    path = write_manifest(hub, [("contacts", 998)], others=[str(company)])
    data = json.loads(path.read_text(encoding="utf-8"))
    data["objects"][0]["created_at"] = "2999-01-01T00:00:00Z" if age == "older" else None
    path.write_text(json.dumps(data), encoding="utf-8")
    assert hub.run("cleanup", "--apply") == 1
    assert "it is not newer than the test contact" in out.read() and not hub.deleted_ids()


def test_companies_of_the_shared_domain_are_not_mentioned(hub: LiveHubSpot, out: Output) -> None:
    async def add(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        response = live.emulator.handle(request)
        made = live.emulator.create("companies", {"domain": "example.com", "name": "Real"})
        live.foreign.add(("companies", made))
        return response

    hub.rules.append(on_create(3, add))
    assert hub.run("hubspot", "--allow-writes") == 0
    assert "was not created by this test" not in out.read()
    assert_clean(hub)


# ------------------------------------------------------------------ H5: late companies, slow search


def test_a_company_linked_a_moment_later_is_seen(hub: LiveHubSpot, out: Output) -> None:
    """HubSpot adds it after the cleanup's first look at the contact's links."""
    looks: list[int] = []

    async def late(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        if live.deleted_ids() and request.url.path.endswith("/associations/companies"):
            looks.append(1)
            if len(looks) == 1:
                contact = int(request.url.path.split("/")[5])
                response = live.emulator.handle(request)
                live.emulator.create("companies", {"name": "x"}, [("contacts", contact)])
                return response
        return None

    hub.rules.append(late)
    assert hub.run("hubspot", "--allow-writes") == 1
    [(kind, left)] = hub.alive() - hub.foreign
    assert kind == "companies" and f"companies {left} was added" in out.read()


def test_a_company_that_the_search_shows_late_is_seen(hub: LiveHubSpot, out: Output) -> None:
    """Added when the contact is deleted; the first search does not show it yet."""
    searches: list[int] = []
    empty = httpx.Response(200, json={"total": 1, "results": []})

    async def late(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        if request.method == "DELETE" and "/contacts/" in request.url.path:
            live.emulator.create("companies", {"domain": run_domain(live), "name": "x"})
        if live.deleted_ids() and request.url.path.endswith("/companies/search"):
            searches.append(1)
            return empty if len(searches) == 1 else None
        return None

    hub.rules.append(late)
    assert hub.run("hubspot", "--allow-writes") == 1
    [(kind, left)] = hub.alive() - hub.foreign
    assert kind == "companies" and f"companies {left} was added" in out.read()


def test_the_contact_is_watched_until_hubspot_had_its_time(
    hub: LiveHubSpot, out: Output, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The company comes long after the first quiet looks, but within the time to watch."""
    monkeypatch.setitem(settings.RETRY, "live", Retry(60, 0.05, quiet=2, watch=1.5))
    looks: list[int] = []

    async def late(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        if live.deleted_ids() and request.url.path.endswith("/associations/companies"):
            looks.append(1)
            if len(looks) == 6:
                links = [("contacts", int(request.url.path.split("/")[5]))]
                automatic = {"domain": run_domain(live), "hs_object_source_label": "CRM_SETTING"}
                live.emulator.create("companies", automatic, links)
        return None

    hub.rules.append(late)
    assert hub.run("hubspot", "--allow-writes") == 0
    assert "added by HubSpot itself, deleted" in out.read()
    assert_clean(hub)


def test_the_output_says_what_cannot_be_excluded(hub: LiveHubSpot, out: Output) -> None:
    assert hub.run("hubspot", "--allow-writes") == 0
    assert "A company that HubSpot adds only after this cannot be excluded." in out.read()


def test_live_looks_are_spread_over_time() -> None:
    from smoke.settings import RETRY

    source = Path(settings.__file__).read_text(encoding="utf-8")
    assert '"live": Retry(12, 5.0, quiet=3, watch=30.0)' in source and RETRY["emulator"].delay == 0


def test_failed_company_lookup_keeps_the_contact(hub: LiveHubSpot, out: Output) -> None:
    async def add(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        response = live.emulator.handle(request)
        contact = int(response.json()["id"])
        live.emulator.create("companies", {"name": "x"}, [("contacts", contact)])
        live.rules.append(on("GET", "/associations/companies", httpx.Response(500)))
        return response

    hub.rules.append(on_create(2, add))
    assert hub.run("hubspot", "--allow-writes") == 1
    out.read()
    assert {kind for kind, _ in hub.alive() - hub.foreign} == {"contacts", "companies"}
    hub.rules.clear()
    assert hub.run("cleanup", "--apply") == 1
    [(kind, left)] = hub.alive() - hub.foreign
    assert kind == "companies" and f"companies {left} was added" in out.read()
