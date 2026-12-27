"""H-03: what the cleanup may delete, and when it may say that nothing is left.

Every test runs the real command against the fake live portal of ``h03_support``.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from h03_support import (
    EMPTY,
    MARKER,
    RUN_ID,
    LiveHubSpot,
    Output,
    lost_answer,
    on,
    on_create,
    only,
    write_manifest,
)
from smoke.manifest import Pending
from test_smoke_hubspot import assert_clean, hub, later, out

__all__ = ["hub", "out"]  # fixtures

HASH = "0123456789abcdef"
#: The hand-over notes of the MCP server: without a text, with one, and with a part of one.
HAND_OVERS = (
    ".hitl.ambiguous",
    f".hitl.hitl-pause.{HASH}",
    f".hitl.hitl-pause.{HASH}.part",
)


# ------------------------------------------------------------------ H1: proof before each delete


def test_a_manifest_that_names_foreign_objects_deletes_nothing(
    hub: LiveHubSpot, out: Output
) -> None:
    write_manifest(hub, sorted(hub.foreign))
    assert hub.run("cleanup", "--apply") == 1
    text = out.read()
    assert_clean(hub)
    assert not hub.deleted_ids()
    for kind in ("contacts", "companies", "tickets", "notes"):
        assert f"{kind} {only(hub, kind)} was not deleted: it " in text


def test_notes_on_a_foreign_ticket_are_not_adopted(hub: LiveHubSpot, out: Output) -> None:
    ticket = only(hub, "tickets")
    body = {"hs_note_body": "a real AI note [ref:saf-prod]"}
    note = hub.emulator.create("notes", body, [("tickets", ticket)])
    write_manifest(hub, [("tickets", ticket)])
    assert hub.run("cleanup", "--apply") == 1
    out.read()
    assert not hub.deleted_ids() and ("notes", note) in hub.alive()
    objects: Any = hub.manifests()[0]["objects"]
    assert [o["id"] for o in objects] == [str(ticket)]


@pytest.mark.parametrize("ours_too", [False, True])
def test_an_mcp_note_must_hang_on_tickets_of_the_run_only(
    hub: LiveHubSpot, out: Output, ours_too: bool
) -> None:
    ours = hub.emulator.create("tickets", {"subject": f"[AUTOTEST:{RUN_ID}] x"})
    links = [("tickets", only(hub, "tickets")), *([("tickets", ours)] if ours_too else [])]
    note = hub.emulator.create("notes", {"hs_note_body": f"AI note [ref:{MARKER}]"}, links)
    write_manifest(hub, [("tickets", ours), ("notes", note)], markers=[MARKER])
    assert hub.run("cleanup", "--apply") == 1
    assert f"notes {note} was not deleted: it is not on a ticket of this run" in out.read()
    assert not hub.deleted_ids()


@pytest.mark.parametrize("anchor", ["saf-abc", f"saf-{'1' * 32}", f"saf-{'0' * 32}1"])
def test_a_note_with_another_saf_marker_is_somebody_elses(
    hub: LiveHubSpot, out: Output, anchor: str
) -> None:
    """For example a person's remark that quotes the anchor of another AI note."""
    ours = hub.emulator.create("tickets", {"subject": f"[AUTOTEST:{RUN_ID}] x"})
    body = {"hs_note_body": f"My remark, quoting [ref:{anchor}]"}
    note = hub.emulator.create("notes", body, [("tickets", ours)])
    write_manifest(hub, [("tickets", ours)], markers=[MARKER])
    assert hub.run("cleanup", "--apply") == 1
    assert f"notes {note} on it were written by someone else" in out.read()
    assert not hub.deleted_ids()


@pytest.mark.parametrize("suffix", [".warn", ".plan", ".plan.warn", *HAND_OVERS])
def test_a_note_of_the_mcp_server_with_a_suffix_is_ours(
    hub: LiveHubSpot, out: Output, suffix: str
) -> None:
    ours = hub.emulator.create("tickets", {"subject": f"[AUTOTEST:{RUN_ID}] x"})
    body = {"hs_note_body": f"for a human [ref:{MARKER}{suffix}]"}
    hub.emulator.create("notes", body, [("tickets", ours)])
    since = Pending(kind="notes", since=datetime.now(UTC)).model_dump(mode="json")
    sent = [f"{MARKER}{suffix}"]
    write_manifest(hub, [("tickets", ours)], markers=[MARKER], server_markers=sent, pending=[since])
    assert hub.run("cleanup", "--apply") == 0
    out.read()
    assert_clean(hub)


@pytest.mark.parametrize("suffix", [".warn", ".plan", ".plan.warn", *HAND_OVERS])
def test_a_suffix_that_the_servers_database_did_not_show_is_somebody_elses(
    hub: LiveHubSpot, out: Output, suffix: str
) -> None:
    """Issue #40: the form alone is no proof, a person can type it."""
    ours = hub.emulator.create("tickets", {"subject": f"[AUTOTEST:{RUN_ID}] x"})
    body = {"hs_note_body": f"x [ref:{MARKER}{suffix}]"}
    note = hub.emulator.create("notes", body, [("tickets", ours)])
    other = [f"{MARKER}.hitl.other-reason"]
    write_manifest(hub, [("tickets", ours)], markers=[MARKER], server_markers=other)
    assert hub.run("cleanup", "--apply") == 1
    assert f"notes {note} on it were written by someone else" in out.read()
    assert not hub.deleted_ids()


@pytest.mark.parametrize(
    "marker",
    [
        f"{MARKER}.planned",
        f"{MARKER}.plan.other",
        f"{MARKER}.warn.plan",
        f"{MARKER}.plan.plan",
        f"{MARKER}.plan.hitl.ambiguous",  # the server never writes this one
        f"{MARKER}.hitl.hitl-pause.{HASH[:-1]}",
        f"{MARKER}.hitl.hitl-pause.{HASH}0",
        f"{MARKER}.hitl.hitl-pause.{HASH.upper()}",
        f"{MARKER}.hitl.hitl-pause.{HASH}.other",
        f"{MARKER}.hitl.hitl-pause.{HASH}.part.part",
        f"{MARKER}.hitl.hitl-pause.part",  # only a text can be shown in part
        f"{MARKER}.part",
        f"saf-{'1' * 32}.hitl.hitl-pause.{HASH}",
        f"saf-{'1' * 32}.plan",
        f"smoke-{RUN_ID}.plan",
    ],
)
@pytest.mark.parametrize("listed", [False, True])
def test_a_marker_that_only_looks_like_the_servers_is_somebody_elses(
    hub: LiveHubSpot, out: Output, marker: str, listed: bool
) -> None:
    """Also when the database lists it: its form or its ticket context is not of this run."""
    ours = hub.emulator.create("tickets", {"subject": f"[AUTOTEST:{RUN_ID}] x"})
    note = hub.emulator.create("notes", {"hs_note_body": f"x [ref:{marker}]"}, [("tickets", ours)])
    objects = [("tickets", ours), ("notes", note)]
    write_manifest(hub, objects, markers=[MARKER], server_markers=[marker] * listed)
    assert hub.run("cleanup", "--apply") == 1
    assert f"notes {note} on it were written by someone else" in out.read()
    assert not hub.deleted_ids()


@pytest.mark.parametrize("suffix", [".plan", *HAND_OVERS])
def test_a_server_note_on_somebody_elses_ticket_is_not_deleted(
    hub: LiveHubSpot, out: Output, suffix: str
) -> None:
    links, marker = [("tickets", only(hub, "tickets"))], MARKER + suffix
    note = hub.emulator.create("notes", {"hs_note_body": f"x [ref:{marker}]"}, links)
    write_manifest(hub, [("notes", note)], markers=[MARKER], server_markers=[marker])
    assert hub.run("cleanup", "--apply") == 1
    assert f"notes {note} was not deleted: it is not on a ticket of this run" in out.read()
    assert not hub.deleted_ids()


def test_two_notes_with_one_plan_marker_are_both_kept(hub: LiveHubSpot, out: Output) -> None:
    """One of them is a copy that a person made."""
    ours = hub.emulator.create("tickets", {"subject": f"[AUTOTEST:{RUN_ID}] x"})
    body = {"hs_note_body": f"x [ref:{MARKER}.plan]"}
    for _ in range(2):
        hub.emulator.create("notes", body, [("tickets", ours)])
    write_manifest(hub, [("tickets", ours)], markers=[MARKER], server_markers=[f"{MARKER}.plan"])
    assert hub.run("cleanup", "--apply") == 1
    assert "carry this run's mark, but only 1" in out.read()
    assert not hub.deleted_ids()


def test_our_exact_marker_is_enough_when_the_ticket_was_deleted_by_hand(
    hub: LiveHubSpot, out: Output
) -> None:
    ticket = hub.emulator.create("tickets", {"subject": f"[AUTOTEST:{RUN_ID}] x"})
    link = [("tickets", ticket)]
    note = hub.emulator.create("notes", {"hs_note_body": f"x [ref:smoke-{RUN_ID}]"}, link)
    other = hub.emulator.create("notes", {"hs_note_body": f"x [ref:{MARKER}]"}, link)
    hub.emulator._archive("tickets", ticket)
    listed = [("tickets", ticket), ("notes", note), ("notes", other)]
    write_manifest(hub, listed, markers=[MARKER])
    assert hub.run("cleanup", "--apply") == 1
    assert f"notes {other} was not deleted" in out.read()
    assert hub.deleted_ids() == {str(note)}


def test_the_proof_is_repeated_before_each_delete_attempt(hub: LiveHubSpot, out: Output) -> None:
    ticket = hub.emulator.create("tickets", {"subject": f"[AUTOTEST:{RUN_ID}] x"})

    async def changed(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        if request.method != "DELETE":
            return None
        live.emulator.update(ticket, {"subject": "now a real ticket"}, "CRM_UI")
        return httpx.Response(503)

    hub.rules.append(changed)
    write_manifest(hub, [("tickets", ticket)])
    assert hub.run("cleanup", "--apply") == 1
    assert "it does not carry this run's tag" in out.read()
    assert sum(r.method == "DELETE" for r in hub.requests) == 1


def test_one_404_does_not_mean_gone(hub: LiveHubSpot, out: Output) -> None:
    ticket = hub.emulator.create("tickets", {"subject": f"[AUTOTEST:{RUN_ID}] x"})
    hub.rules.append(on("GET", f"/objects/tickets/{ticket}", httpx.Response(404), times=1))
    hub.rules.append(on("POST", "/tickets/search", EMPTY))
    write_manifest(hub, [("tickets", ticket)])
    assert hub.run("cleanup", "--apply") == 0
    assert "1 objects deleted" in out.read()
    assert_clean(hub)


def test_already_gone_is_a_problem_in_the_run_that_made_it(hub: LiveHubSpot, out: Output) -> None:
    async def vanish(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        if request.method == "DELETE" and "/notes/" in request.url.path:
            [ticket, _] = sorted(i for k, i in live.alive() - live.foreign if k == "tickets")
            live.emulator._archive("tickets", ticket)
        return None

    hub.rules.append(vanish)
    assert hub.run("hubspot", "--allow-writes") == 1
    assert "was gone before this cleanup deleted it" in out.read()
    assert hub.run("cleanup", "--apply") == 0


@pytest.mark.parametrize("kind", ["tickets", "notes"])
def test_more_finds_than_open_creates_are_all_left_alone(
    hub: LiveHubSpot, out: Output, kind: str
) -> None:
    """A lost create, and a copy of the object that a person made."""
    made: list[int] = []

    async def lose(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        body = json.loads(request.content)
        links = [("tickets", int(a["to"]["id"])) for a in body["associations"]]
        links = links if kind == "notes" else []
        made.append(live.emulator.create(kind, body["properties"], links))
        return await lost_answer(live, request)

    hub.rules.append(on_create(5 if kind == "notes" else 3, lose))
    assert hub.run("hubspot", "--allow-writes") == 1
    text = out.read()
    ids = sorted(str(i) for k, i in hub.alive() - hub.foreign if k == kind)
    assert f"{kind} {', '.join(ids)} carry this run's mark, but only 1" in text
    assert not hub.deleted_ids() & set(ids) and len(ids) == 2
    hub.emulator._archive(kind, made[0])  # a person sorts it out
    assert hub.run("cleanup", "--apply") == 0
    assert_clean(hub)


@pytest.mark.parametrize(
    ("kind", "properties"),
    [
        ("tickets", {"subject": "[AUTOTEST:smoke20261222000000abcdeX] x"}),
        ("tickets", {"subject": f"Re: [AUTOTEST:{RUN_ID}] x"}),
        ("companies", {"name": f"{RUN_ID} company", "domain": "example.test"}),
        ("contacts", {"email": f"autotest+{RUN_ID}+other@{RUN_ID}.example.com"}),
        ("contacts", {"email": f"autotest+{RUN_ID}+customer@example.com"}),
    ],
)
def test_a_similar_tag_or_address_is_not_ours(
    hub: LiveHubSpot, out: Output, kind: str, properties: dict[str, str]
) -> None:
    made = hub.emulator.create(kind, properties)
    write_manifest(hub, [(kind, made)])
    assert hub.run("cleanup", "--apply") == 1
    assert "it does not carry this run's tag" in out.read() and not hub.deleted_ids()


@pytest.mark.parametrize("body", ["ours? smoke-RUN", "[ref:smoke-other]", "[ref:xsaf-1]"])
def test_a_note_needs_the_exact_marker(hub: LiveHubSpot, out: Output, body: str) -> None:
    ticket = hub.emulator.create("tickets", {"subject": f"[AUTOTEST:{RUN_ID}] x"})
    text = {"hs_note_body": body.replace("RUN", RUN_ID)}
    note = hub.emulator.create("notes", text, [("tickets", ticket)])
    write_manifest(hub, [("tickets", ticket), ("notes", note)])
    assert hub.run("cleanup", "--apply") == 1
    assert "it does not carry this run's tag" in out.read() and not hub.deleted_ids()


@pytest.mark.parametrize("sign", ["other_id", "merged_ids"])
def test_a_merged_record_is_not_deleted(hub: LiveHubSpot, out: Output, sign: str) -> None:
    email = {"email": f"autotest+{RUN_ID}+customer@{RUN_ID}.example.com"}
    real = hub.emulator.create("contacts", email)

    async def merged(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        if not re.fullmatch(r"/crm/v3/objects/contacts/\d+", request.url.path):
            return None
        url = f"https://api.hubapi.com/crm/v3/objects/contacts/{real}?{request.url.query.decode()}"
        answer = live.emulator.handle(httpx.Request(request.method, url)).json()
        if sign == "merged_ids":
            answer["properties"]["hs_merged_object_ids"] = "5;6"
        return httpx.Response(200, json=answer)

    hub.rules.append(merged)
    listed = real if sign == "merged_ids" else 999
    write_manifest(hub, [("contacts", listed)])
    assert hub.run("cleanup", "--apply") == 1
    assert f"contacts {listed} was not deleted: it was merged" in out.read()
    assert not hub.deleted_ids()


def test_a_damaged_answer_does_not_mean_gone(hub: LiveHubSpot, out: Output) -> None:
    write_manifest(hub, [("tickets", 5)])
    hub.rules.append(on("GET", "/objects/tickets/5", httpx.Response(200, json={"id": "5"})))
    assert hub.run("cleanup", "--apply") == 1
    assert "Not confirmed gone: tickets 5" in out.read() and not hub.deleted_ids()


def test_a_copy_that_the_search_shows_first_is_not_adopted(hub: LiveHubSpot, out: Output) -> None:
    """The index lags: the first look shows a person's copy only, the next one both tickets."""

    async def lose(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        subject = json.loads(request.content)["properties"]["subject"]
        copy = {"id": str(live.emulator.create("tickets", {"subject": subject}))}
        first = {"total": 1, "results": [{**copy, "properties": {"subject": subject}}]}
        live.rules.append(on("POST", "/tickets/search", httpx.Response(200, json=first), times=1))
        return await lost_answer(live, request)

    hub.rules.append(on_create(3, lose))
    assert hub.run("hubspot", "--allow-writes") == 1
    assert "carry this run's mark, but only 1" in out.read()
    tickets = {str(i) for k, i in hub.alive() - hub.foreign if k == "tickets"}
    assert len(tickets) == 2 and not hub.deleted_ids() & tickets


# ------------------------------------------------------------------ H3: lost notes


def lose_note(hub: LiveHubSpot, times: int) -> None:
    async def lose(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        live.rules.append(on("GET", "/associations/notes", httpx.Response(500), times=times))
        return await lost_answer(live, request)

    hub.rules.append(on_create(5, lose))


def test_failed_note_lookups_keep_the_ticket(hub: LiveHubSpot, out: Output) -> None:
    lose_note(hub, times=10_000)
    assert hub.run("hubspot", "--allow-writes") == 1
    assert "their notes could not be read, so the tickets are kept" in out.read()
    kinds = sorted(kind for kind, _ in hub.alive() - hub.foreign)
    assert kinds == ["notes", "tickets", "tickets"]
    hub.rules.clear()
    assert hub.run("cleanup", "--apply") == 0
    assert_clean(hub)


@pytest.mark.parametrize("times", [1, 3])
def test_note_lookup_is_repeated(hub: LiveHubSpot, out: Output, times: int) -> None:
    lose_note(hub, times)
    assert hub.run("hubspot", "--allow-writes") == 1  # the lost answer itself
    text = out.read()
    assert "PASS  hubspot / cleanup" in text, text
    assert_clean(hub)


def test_a_lost_note_without_its_ticket_stays_a_problem(hub: LiveHubSpot, out: Output) -> None:
    old = Pending(kind="notes", since=datetime.now(UTC) - timedelta(days=1))
    write_manifest(hub, [("tickets", 998)], pending=[old.model_dump(mode="json")])
    for _ in range(2):
        assert hub.run("cleanup", "--apply") == 1
        assert "its ticket is gone, so look for the note in HubSpot by hand" in out.read()


def test_a_lost_note_needs_a_look_at_every_ticket(hub: LiveHubSpot, out: Output) -> None:
    """One ticket is gone, so nobody can say that the note was not on it."""
    ours = hub.emulator.create("tickets", {"subject": f"[AUTOTEST:{RUN_ID}] x"})
    old = Pending(kind="notes", since=datetime.now(UTC) - timedelta(days=1))
    pending = [old.model_dump(mode="json")]
    write_manifest(hub, [("tickets", ours), ("tickets", 998)], pending=pending)
    assert hub.run("cleanup", "--apply") == 1
    assert "a note with an unknown outcome" in out.read() and not hub.deleted_ids()


# ------------------------------------------------------------------ H4: when a create is settled


def test_a_create_lost_at_the_end_of_a_long_run_is_not_settled(
    hub: LiveHubSpot, out: Output, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even an old entry is not settled by the run itself: here every entry looks old."""

    async def lose(live: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        live.rules.append(on("POST", "/tickets/search", EMPTY))
        return await lost_answer(live, request)

    hub.rules.append(on_create(3, lose))
    monkeypatch.setattr(Pending, "settled", lambda _: True)
    assert hub.run("hubspot", "--allow-writes") == 1
    assert "a create of tickets had no clear outcome" in out.read()
    assert hub.manifests()[0]["clean"] is False
    hub.rules.clear()
    assert hub.run("cleanup", "--apply") == 0
    assert_clean(hub)


def test_a_later_cleanup_settles_by_the_age_of_the_create(hub: LiveHubSpot, out: Output) -> None:
    recent = Pending(kind="tickets", since=datetime.now(UTC)).model_dump(mode="json")
    write_manifest(hub, [], pending=[recent])  # the run started an hour ago
    assert hub.run("cleanup", "--apply") == 1
    later(hub, minutes=9)
    assert hub.run("cleanup", "--apply") == 1
    later(hub, minutes=2)
    assert hub.run("cleanup", "--apply") == 0
    out.read()
