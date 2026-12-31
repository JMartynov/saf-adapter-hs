"""The comparison of HubSpot with the emulator. HubSpot is a second emulator here (no network)."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from h03_support import PORTAL, LiveHubSpot, Output, is_create
from smoke import compare, settings
from smoke.checks import Context
from smoke.portal import Portal, Retry
from smoke.report import SmokeError

from saf_adapter_hs.emulator.server import HubSpotEmulator

Alter = Callable[[HubSpotEmulator], None]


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


def _failures(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("FAIL")]


def _assert_clean(hub: LiveHubSpot) -> None:
    assert hub.alive() == hub.foreign
    assert all(manifest["clean"] is True for manifest in hub.manifests())


def test_two_equal_helpdesks(hub: LiveHubSpot, out: Output) -> None:
    assert hub.run("compare", "--allow-writes") == 0
    text = out.read()
    for name in compare.QUESTIONS:
        assert f"PASS  compare / {name}:" in text
    for name in compare.NOT_COMPARED:
        assert f"SKIP  compare / {name}:" in text
    assert "3 objects deleted, each confirmed gone" in text
    _assert_clean(hub)


# ------------------------------------------------------------------ a wrong emulator is noticed


def _no_new_version(emulator: HubSpotEmulator) -> None:
    emulator.touch = lambda *_args, **_kwargs: None  # type: ignore[method-assign]


def _answers(route: str, change: Callable[[Any, dict[str, Any]], httpx.Response | None]) -> Alter:
    """``change`` gets the request's body and the emulator's answer."""

    def alter(emulator: HubSpotEmulator) -> None:
        handler = getattr(emulator, route)

        def changed(request: httpx.Request, body: Any, **params: str) -> httpx.Response:
            answer: httpx.Response = handler(request, body, **params)
            data = answer.json() if answer.content else {}
            return change(body, data) or httpx.Response(answer.status_code, json=data)

        setattr(emulator, route, changed)

    return alter


def _finds_nothing_with_words(body: Any, data: dict[str, Any]) -> None:
    if body.get("query"):
        data["results"] = []


def _sorts_the_other_way(body: Any, data: dict[str, Any]) -> None:
    if body.get("sorts") and "results" in data:
        data["results"] = data["results"][::-1]


def _allows_more(_: Any, data: dict[str, Any]) -> httpx.Response | None:
    return None if "results" in data else httpx.Response(200, json={"results": []})


def _names_missing(body: Any, data: dict[str, Any]) -> None:
    data["results"] += [{"id": compare.NOBODY, "properties": {}}]


def _cleans_the_text(_: Any, data: dict[str, Any]) -> None:
    properties = data.get("properties", {})
    if properties.get("hs_note_body"):
        properties["hs_note_body"] = properties["hs_note_body"].replace("&lt;", "")


def _shortens(_: Any, data: dict[str, Any]) -> None:
    properties = data.get("properties", {})
    if properties.get("content"):
        properties["content"] = properties["content"][:10]


def _any_address(emulator: HubSpotEmulator) -> None:
    refuse = emulator._reject_post

    def only_others(method: str, type: str, props: Mapping[str, Any]) -> httpx.Response | None:
        return None if type == "contacts" else refuse(method, type, props)

    emulator._reject_post = only_others  # type: ignore[method-assign]


WRONG: list[tuple[str, str, Alter]] = [
    ("ticket as stored", "content of the first", _answers("_route_object", _shortens)),
    ("search with words", "two words", _answers("_route_search", _finds_nothing_with_words)),
    (
        "search by number and time",
        "sorted by number",
        _answers("_route_search", _sorts_the_other_way),
    ),
    ("limits of the search", "201 results", _answers("_route_search", _allows_more)),
    ("what does not exist", "the same in a list", _answers("_route_batch_read", _names_missing)),
    ("refused records", "an address under .test", _any_address),
    ("internal note", "it changes the version of the ticket", _no_new_version),
    ("internal note", "text as stored", _answers("_route_object", _cleans_the_text)),
]


@pytest.mark.parametrize(("question", "fact", "alter"), WRONG)
def test_an_altered_answer_of_the_emulator_fails(
    hub: LiveHubSpot,
    out: Output,
    monkeypatch: pytest.MonkeyPatch,
    question: str,
    fact: str,
    alter: Alter,
) -> None:
    connect = compare.connect_emulator

    async def altered(ctx: Context) -> Portal:
        portal = await connect(ctx)
        assert portal.backend.emulator is not None
        alter(portal.backend.emulator)
        return portal

    monkeypatch.setattr(compare, "connect_emulator", altered)
    assert hub.run("compare", "--allow-writes") == 1
    [failed] = _failures(out.read())
    assert failed.startswith(f"FAIL  compare / {question}: ") and f"{fact}: HubSpot " in failed
    _assert_clean(hub)


def test_every_question_can_fail() -> None:
    assert {question for question, _, _ in WRONG} == set(compare.QUESTIONS)


# ------------------------------------------------------------------ known differences


def test_a_known_difference_passes_with_its_reason(
    hub: LiveHubSpot, out: Output, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_new_version(hub.emulator)
    fact = ("internal note", "it changes the version of the ticket")
    monkeypatch.setitem(compare.KNOWN, fact, compare.Difference(False, "seen on a portal"))
    assert hub.run("compare", "--allow-writes") == 0
    assert f"known differences: {fact[1]} (seen on a portal)" in out.read()


@pytest.mark.parametrize("hubspot", [False, "another"])
def test_a_known_difference_that_is_wrong_fails(
    hub: LiveHubSpot, out: Output, monkeypatch: pytest.MonkeyPatch, hubspot: object
) -> None:
    fact = ("internal note", "it changes the version of the ticket")
    monkeypatch.setitem(compare.KNOWN, fact, compare.Difference(hubspot, "old"))
    assert hub.run("compare", "--allow-writes") == 1
    assert "no longer different, remove it from KNOWN" in out.read()


def test_a_known_difference_covers_only_the_named_answer() -> None:
    compare.KNOWN[("q", "f")] = compare.Difference("a", "why")
    try:
        assert "known differences: f (why)" in compare.judge("q", {"f": "a"}, {"f": "b"})
        with pytest.raises(SmokeError, match="HubSpot 'c', emulator 'b'"):
            compare.judge("q", {"f": "c"}, {"f": "b"})
    finally:
        del compare.KNOWN[("q", "f")]


# ------------------------------------------------------------------ guards


def test_nothing_is_written_without_the_permission(hub: LiveHubSpot, out: Output) -> None:
    assert hub.run("compare") == 0
    assert "SKIP  compare / all questions: needs --allow-writes" in out.read()
    assert hub.creates() == 0


def test_another_portal_is_refused_before_any_question(hub: LiveHubSpot, out: Output) -> None:
    hub.write_config(allowed="7000002")
    assert hub.run("compare", "--allow-writes") == 1
    assert "FAIL  connection / the portal guard accepts the portal: " in out.read()
    assert len(hub.requests) == 1 and hub.creates() == 0


def test_the_emulator_alone_has_nothing_to_compare(tmp_path: Path, out: Output) -> None:
    from smoke.runner import main

    assert main(["compare", "--allow-writes", "--state-dir", str(tmp_path)]) == 0
    assert "SKIP  compare / all questions: needs a test portal" in out.read()


def test_it_is_not_a_part_of_all() -> None:
    from smoke import runner

    assert "compare" in runner.EXTRA and "compare" not in runner.CHECKS


def test_every_created_record_is_marked(hub: LiveHubSpot, out: Output) -> None:
    assert hub.run("compare", "--allow-writes") == 0
    run_id = str(hub.manifests()[0]["run_id"])
    created = [r for r in hub.requests if is_create(r)]
    assert created and all(run_id in json.dumps(json.loads(r.content)) for r in created)
    out.read()


def test_a_record_that_hubspot_takes_against_expectation_is_removed(
    hub: LiveHubSpot, out: Output
) -> None:
    """A ticket without a stage: HubSpot may choose one itself."""
    emulator = hub.emulator
    emulator._invalid_properties = lambda *_: False  # type: ignore[method-assign]
    assert hub.run("compare", "--allow-writes") == 1
    [failed] = _failures(out.read())
    assert "a ticket without a stage: HubSpot 'accepted', emulator 'refused'" in failed
    _assert_clean(hub)


def test_no_text_of_other_people_is_shown(hub: LiveHubSpot, out: Output) -> None:
    """The search ignores the filter and returns the ticket of somebody else."""
    alter = _answers("_route_search", _with_foreign(hub))
    alter(hub.emulator)
    assert hub.run("compare", "--allow-writes") == 1
    text = out.read()
    assert "of somebody else" in text and "A real ticket" not in text
    assert hub.foreign <= hub.alive()


def _with_foreign(hub: LiveHubSpot) -> Callable[[Any, dict[str, Any]], None]:
    ticket = next(str(number) for kind, number in hub.foreign if kind == "tickets")

    def change(body: Any, data: dict[str, Any]) -> None:
        if body.get("query"):
            foreign = {"id": ticket, "properties": {"subject": "A real ticket"}}
            data["results"] = [*data.get("results", []), foreign]

    return change
