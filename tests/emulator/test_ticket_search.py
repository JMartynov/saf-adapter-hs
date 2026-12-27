"""H-17: ticket search on HubSpot's search API, on the emulator (``TicketSearch``, CONF-26)."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Callable
from datetime import timedelta
from functools import partial
from typing import Any

import httpx
import pytest
from conftest import Wired, wire
from saf_adapter_sdk import (
    AuthError,
    CapabilityNotSupportedError,
    RateLimitError,
    ValidationAdapterError,
)
from saf_adapter_sdk.conformance import ConformanceTarget, run_check
from saf_adapter_sdk.conformance_api13 import SearchExample
from saf_adapter_sdk.search import StatusCount, TicketPage, TicketQuery

from saf_adapter_hs import search
from saf_adapter_hs.client import HubSpotClient
from saf_adapter_hs.emulator.server import PIPELINES, HubSpotEmulator
from saf_adapter_hs.mapper import parse_time
from saf_adapter_hs.pace import SearchPace

SCOPE = "saf_scope"
SEARCH_PATH = "/crm/v3/objects/tickets/search"
#: subject, description, stage, owner, scope
TICKETS = {
    "proxy": ("Proxy error", "The proxy refuses the connection.", "1", "201", "l1"),
    "export": ("Export stops", "The export stops behind a proxy.", "3", None, "l1"),
    "closed": ("Licence key", "The key was entered twice.", "4", "202", "l1"),
    "open_to_all": ("Slow start", "The start takes a minute.", "3", None, None),
    "hidden": ("Proxy contract", "The proxy contract ends.", "1", None, "billing"),
}


def run(coro: Any) -> Any:
    return asyncio.run(coro)


class Portal:
    def __init__(self, **settings: Any) -> None:
        self.wired: Wired = wire(**{"acl_scope_property": SCOPE, **settings})
        for row in self.wired.ids.values():  # the shared fixtures are not part of these tests
            self.emulator.db.execute("DELETE FROM objects WHERE id = ?", (row,))
        self.ids = {name: self._create(*values) for name, values in TICKETS.items()}
        self.emulator.requests.clear()

    @property
    def emulator(self) -> HubSpotEmulator:
        return self.wired.emulator

    def _create(self, *values: str | None) -> str:
        names = ("subject", "content", "hs_pipeline_stage", "hubspot_owner_id", SCOPE)
        return str(self.emulator.create("tickets", dict(zip(names, values, strict=True))))

    def page(self, scopes: tuple[str, ...] = ("l1",), **query: Any) -> TicketPage:
        found = run(self.wired.adapter.search_tickets(TicketQuery(acl_scopes=scopes, **query)))
        assert isinstance(found, TicketPage)
        return found

    def names(self, scopes: tuple[str, ...] = ("l1",), **query: Any) -> list[str]:
        by_id = {ticket_id: name for name, ticket_id in self.ids.items()}
        return [by_id[t.ticket_id] for t in self.page(scopes, **query).items]

    def counts(self, scopes: tuple[str, ...] = ("l1",), **query: Any) -> dict[str, StatusCount]:
        asked = TicketQuery(acl_scopes=scopes, **query)
        return {c.status_ref: c for c in run(self.wired.adapter.count_tickets_by_status(asked))}

    def updated(self, name: str) -> Any:
        return parse_time(
            self.emulator.db.execute(
                "SELECT updated_ms FROM objects WHERE id = ?", (int(self.ids[name]),)
            ).fetchone()[0]
        )


@pytest.fixture
def portal() -> Portal:
    return Portal()


def test_conf_26_passes_with_scopes() -> None:
    ids = Portal().ids

    async def check() -> Any:
        target = ConformanceTarget(
            factory=lambda _: Portal().wired.adapter,
            config={},
            ticket_id=ids["proxy"],
            search=SearchExample(
                acl_scopes=("l1",),
                text="proxy",
                ticket_id=ids["proxy"],
                hidden_ticket_id=ids["hidden"],
            ),
        )
        return await run_check("CONF-26", target)

    result = run(check())
    assert (result.status, result.detail or "") == ("passed", ""), result


def test_words_are_found_in_subject_and_description(portal: Portal) -> None:
    assert portal.names(text="proxy") == ["export", "proxy"]
    assert portal.names(text="PROXY export") == ["export"]
    assert portal.names(text="nothing like this") == []
    page = portal.page(text="licence")
    assert page.items[0].excerpt == "The key was entered twice."
    assert {"subject", "description"} <= set(page.searched_fields) and page.may_lag


def test_a_ticket_is_found_by_its_id(portal: Portal) -> None:
    assert portal.names(text=portal.ids["closed"]) == ["closed"]
    assert portal.names(text=portal.ids["hidden"]) == []


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ({}, ["open_to_all", "closed", "export", "proxy"]),
        ({"sort": "updated_asc"}, ["proxy", "export", "closed", "open_to_all"]),
        ({"status_refs": ("1", "4")}, ["closed", "proxy"]),
        ({"state": "closed"}, ["closed"]),
        ({"state": "open", "status_refs": ("4", "3")}, ["open_to_all", "export"]),
        ({"state": "open", "status_refs": ("4",)}, []),
        ({"assigned_staff_ref": "201"}, ["proxy"]),
        ({"unassigned": True}, ["open_to_all", "export"]),
        ({"unassigned": True, "text": "proxy", "status_refs": ("3",)}, ["export"]),
    ],
)
def test_filters_and_order(portal: Portal, query: dict[str, Any], expected: list[str]) -> None:
    assert portal.names(**query) == expected


def test_times_include_after_and_exclude_before(portal: Portal) -> None:
    first, last = portal.updated("export"), portal.updated("closed")
    assert portal.names(updated_after=first, updated_before=last) == ["export"]
    assert portal.names(updated_after=last) == ["open_to_all", "closed"]
    assert portal.names(updated_before=first) == ["proxy"]
    tiny = timedelta(microseconds=1)  # HubSpot knows milliseconds only
    assert portal.names(updated_after=first + tiny, updated_before=last + tiny) == ["closed"]
    assert portal.names(updated_after=last, updated_before=last) == []


def test_a_hidden_ticket_is_in_no_list_total_or_count(portal: Portal) -> None:
    assert portal.page(text="proxy").total == 2
    assert portal.page(("l1", "billing"), text="proxy").total == 3
    assert portal.page((), text=None).total == 1  # only the ticket without a scope
    assert {ref: c.count for ref, c in portal.counts().items()} == {"1": 1, "2": 0, "3": 2, "4": 1}
    assert portal.counts(("billing",))["1"].count == 1


def test_a_ticket_that_hubspot_should_have_left_out_is_dropped(
    portal: Portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search, "filter_groups", lambda *_: [])
    page = portal.page()
    assert len(page.items) == 4 and page.total is None  # the number would tell of the fifth
    assert portal.counts()["1"].count is None


@pytest.mark.parametrize("sort", ["updated_desc", "updated_asc"])
def test_no_number_when_hubspot_mixes_scopes_that_differ_only_in_case(
    portal: Portal, sort: str
) -> None:
    portal.emulator.text_properties.add(SCOPE)
    portal.ids["other"] = portal._create("Other scope", "Somebody else's.", "3", None, "L1")
    cursor, totals, names = None, set(), []
    for _ in range(3):
        page = portal.page(limit=2, sort=sort, cursor=cursor)
        totals.add(page.total)
        names += [t.ticket_id for t in page.items]
        cursor = page.next_cursor
    assert cursor is None and totals == {None}
    assert len(names) == 4 and portal.ids["other"] not in names
    assert {c.count for c in portal.counts().values()} == {None}
    assert portal.counts(state="closed")["1"].count == 0  # excluded by the filter itself


def test_no_number_when_the_type_of_the_scope_cannot_be_read(portal: Portal) -> None:
    client = portal.wired.adapter.client
    read = client.read

    async def refused(method: str, path: str, **more: Any) -> Any:
        if "/properties/" in path:
            raise AuthError("no permission")
        return await read(method, path, **more)

    client.read = refused  # type: ignore[method-assign]
    page = portal.page()
    assert len(page.items) == 4 and page.total is None
    assert portal.counts()["1"].count is None


def test_the_limit_is_said_even_if_hubspot_names_no_next_page(
    portal: Portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search, "MAX_RESULTS", 3)
    monkeypatch.setitem(portal.emulator.__dict__, "handle", without_paging(portal.emulator.handle))
    portal.wired.adapter.client._http = httpx.AsyncClient(
        transport=portal.emulator.transport(), base_url="https://emulator.test"
    )
    last = portal.page(limit=3)
    assert (len(last.items), last.total) == (3, 4) and last.next_cursor is not None
    with pytest.raises(CapabilityNotSupportedError, match="use more filters"):
        portal.page(limit=3, cursor=last.next_cursor)


def without_paging(
    handle: Callable[[httpx.Request], httpx.Response],
) -> Callable[[httpx.Request], httpx.Response]:
    def answer(request: httpx.Request) -> httpx.Response:
        body = handle(request).json()
        return httpx.Response(200, json={k: v for k, v in body.items() if k != "paging"})

    return answer


def test_without_a_scope_property_every_ticket_is_visible() -> None:
    portal = Portal(acl_scope_property=None)
    assert portal.page(()).total == len(TICKETS)


def test_pages_belong_to_their_search(portal: Portal) -> None:
    first = portal.page(limit=3)
    assert (len(first.items), first.total) == (3, 4)
    rest = portal.page(limit=3, cursor=first.next_cursor)
    assert len(rest.items) == 1 and rest.next_cursor is None
    for scopes, more in ((("l1", "billing"), {}), (("l1",), {"text": "proxy"})):
        with pytest.raises(ValidationAdapterError, match="another search"):
            portal.page(scopes, cursor=first.next_cursor, **more)
    print_of = search._fingerprint(TicketQuery(acl_scopes=("l1",)))
    odd = [
        base64.urlsafe_b64encode(json.dumps([n, print_of]).encode()).decode() for n in ("-1", 1e999)
    ]
    for broken in ("x", "bm8=", "WzFd", *odd):
        with pytest.raises(ValidationAdapterError, match="cursor"):
            portal.page(cursor=broken)


def test_the_limit_of_results_is_said_and_not_taken_for_the_end(
    portal: Portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search, "MAX_RESULTS", 3)
    portal.emulator.max_search_results = 3
    first = portal.page(limit=2)
    second = portal.page(limit=2, cursor=first.next_cursor)
    assert (len(second.items), first.total) == (1, 4)
    assert second.next_cursor is not None  # there are more, HubSpot does not list them
    with pytest.raises(CapabilityNotSupportedError, match="use more filters"):
        portal.page(limit=2, cursor=second.next_cursor)


def test_a_total_at_the_limit_is_not_known(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search, "MAX_RESULTS", 4)
    assert Portal().page().total is None


def test_counts_name_the_state_and_only_the_asked_statuses(portal: Portal) -> None:
    counts = portal.counts(status_refs=("4", "1"), text="proxy")
    assert {ref: (c.count, c.state) for ref, c in counts.items()} == {
        "4": (0, "closed"),
        "1": (1, "open"),
    }
    assert [c.count for c in portal.counts(state="closed").values()] == [0, 0, 0, 1]
    for call in (portal.counts, portal.page):
        with pytest.raises(ValidationAdapterError, match="unknown status"):
            call(status_refs=("99",))


def test_a_filter_that_cannot_be_applied_is_refused(
    portal: Portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(CapabilityNotSupportedError, match="archived"):
        portal.page(state="archived")
    with pytest.raises(CapabilityNotSupportedError, match="too many|this many"):
        portal.page(tuple(f"s{n}" for n in range(5)))
    unmarked = [{"id": "0", "label": "P", "stages": [{"id": "1", "label": "New"}]}]
    monkeypatch.setattr("saf_adapter_hs.emulator.server.PIPELINES", unmarked)
    with pytest.raises(CapabilityNotSupportedError, match="closed"):
        portal.page(state="open")
    assert portal.counts()["1"].state is None


def test_every_filter_together_stays_within_hubspots_limits(portal: Portal) -> None:
    moment = portal.updated("proxy")
    after, before = moment - timedelta(days=9), moment + timedelta(days=9)
    everything: dict[str, Any] = {
        "text": "proxy",
        "status_refs": ("1",),
        "state": "open",
        "assigned_staff_ref": "201",
        **{
            f"{kind}_{end}": at
            for kind in ("created", "updated")
            for end, at in (("after", after), ("before", before))
        },
    }
    assert portal.names(("l1", "l2"), **everything) == ["proxy"]


def test_a_search_reads_nothing_but_what_it_needs(portal: Portal) -> None:
    portal.page(text="proxy", state="open")
    portal.counts()
    pipelines = ("GET", "/crm/v3/pipelines/tickets")
    scope = ("GET", f"/crm/v3/properties/tickets/{SCOPE}")
    assert set(portal.emulator.requests) == {("POST", SEARCH_PATH), pipelines, scope}
    assert portal.emulator.requests.count(scope) == 1
    assert portal.wired.adapter.client.write_requests == 0


def test_a_new_ticket_can_be_missing_and_429_is_an_error(portal: Portal) -> None:
    portal.emulator.faults = ["search_index_lag"]
    assert portal.page().items == [] and portal.page().may_lag
    portal.emulator.faults = ["rate_limit"]
    for call in (portal.page, portal.counts):
        with pytest.raises(RateLimitError):
            call()


def test_a_client_sends_at_most_five_searches_in_any_second(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]
    paced = partial(SearchPace, clock=lambda: now[0])
    monkeypatch.setattr("saf_adapter_hs.client.SearchPace", paced)
    sent: list[float] = []

    async def sleep(seconds: float) -> None:
        now[0] += seconds

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(now[0])
        return httpx.Response(200, json={"total": 0, "results": []})

    async def search_often() -> None:
        http = httpx.AsyncClient(
            transport=httpx.MockTransport(answer), base_url="https://emulator.test"
        )
        async with http:
            client = HubSpotClient(http, sleep=sleep)
            for _ in range(17):
                await client.read("POST", SEARCH_PATH, json={})
                now[0] += 0.01

    run(search_often())
    assert all(sum(t <= s < t + 1 for s in sent) <= 5 for t in sent)


@pytest.mark.parametrize(
    "body",
    [
        {"limit": 201},
        {"limit": -1},
        {"after": "-3"},
        {"after": "x"},
        {"query": "x" * 3001},
        {"filterGroups": [{"filters": [{"propertyName": "subject", "operator": "IN"}]}]},
        {
            "filterGroups": [
                {"filters": [{"propertyName": "subject", "operator": "IN", "values": ["Proxy"]}]}
            ]
        },
        {"limit": 200, "after": "9900"},
        {"sorts": [{"propertyName": "subject"}] * 2},
        {"filterGroups": [{"filters": []}] * 6},
        {"filterGroups": [{"filters": [{"propertyName": "subject", "operator": "NO"}]}]},
        {"filterGroups": [{"filters": [{"propertyName": "a", "operator": "HAS_PROPERTY"}] * 7}]},
    ],
)
def test_the_emulator_refuses_what_hubspot_refuses(portal: Portal, body: dict[str, Any]) -> None:
    with pytest.raises(ValidationAdapterError):
        run(portal.wired.adapter.client.read("POST", SEARCH_PATH, json=body))


def test_the_emulator_names_the_state_of_each_stage() -> None:
    states = {s["id"]: s["metadata"]["ticketState"] for p in PIPELINES for s in p["stages"]}  # type: ignore[index]
    assert states == {"1": "OPEN", "2": "OPEN", "3": "OPEN", "4": "CLOSED"}


CALLS: list[Callable[[Portal], object]] = [lambda p: p.page(text="proxy"), lambda p: p.counts()]


@pytest.mark.parametrize("call", CALLS)
def test_the_search_text_is_not_logged(
    portal: Portal, call: Callable[[Portal], object], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    call(portal)
    assert "proxy" not in caplog.text.lower()
