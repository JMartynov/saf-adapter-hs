"""The check of what the normal key may do, against a fake live portal (no network)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import respx
from h03_support import FAKE_KEY, PORTAL, LiveHubSpot, Output
from smoke.runner import main

from saf_adapter_hs.emulator.server import HubSpotEmulator


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[LiveHubSpot]:
    for name in ("HUBSPOT_SANDBOX_TOKEN", "HUBSPOT_PORTAL_ID"):
        monkeypatch.delenv(name, raising=False)
    live = LiveHubSpot(tmp_path, HubSpotEmulator(portal_id=PORTAL))
    with respx.mock(assert_all_called=False) as router:
        router.route(host="api.hubapi.com").mock(side_effect=live.answer)
        yield live
    live.emulator.db.close()


def answer_writes(hub: LiveHubSpot, *codes: int) -> None:
    left = list(codes)

    async def rule(_: LiveHubSpot, request: httpx.Request) -> httpx.Response | None:
        return None if request.method == "GET" else httpx.Response(left.pop(0), json={})

    hub.rules.append(rule)


@pytest.fixture
def out(capsys: pytest.CaptureFixture[str]) -> Output:
    return Output(capsys)


def test_a_key_without_the_rights_passes(hub: LiveHubSpot, out: Output) -> None:
    answer_writes(hub, 403, 403)
    assert hub.run("rights") == 0
    assert out.read().count("refused because of the rights (403)") == 2


@pytest.mark.parametrize("code", [200, 400, 404, 500])
def test_any_other_answer_is_no_pass(hub: LiveHubSpot, out: Output, code: int) -> None:
    answer_writes(hub, 403, code)
    assert hub.run("rights") == 1
    text = out.read()
    assert "PASS  rights / send a reply" in text
    assert "FAIL  rights / change a ticket" in text


def test_the_requests_can_change_nothing(hub: LiveHubSpot) -> None:
    before = hub.alive()
    hub.run("rights")
    send, change = [r for r in hub.requests if r.method != "GET"]
    assert json.loads(send.content) == {}
    assert list(json.loads(change.content)["properties"]) == ["saf_no_such_property"]
    assert {r.url.path.split("/")[-1] for r in (change,)} == {"1"}
    assert hub.alive() == before


def test_it_runs_only_when_asked_for(hub: LiveHubSpot, out: Output) -> None:
    hub.run("all")
    assert "rights /" not in out.read()


def test_another_key_can_be_checked(hub: LiveHubSpot, out: Output) -> None:
    env = f"HUBSPOT_SANDBOX_TOKEN=pat-eu1-the-usual-one\nOTHER={FAKE_KEY}\n"
    (hub.folder / "test.env").write_text(env + f"HUBSPOT_PORTAL_ID={PORTAL}\n", encoding="utf-8")
    answer_writes(hub, 403, 403)
    assert hub.run("rights", "--key-variable", "OTHER") == 0
    assert "2 skipped" not in out.read()


def test_a_wrong_portal_ends_before_the_attempts(hub: LiveHubSpot) -> None:
    hub.write_config(allowed="7000002")
    assert hub.run("rights") == 1
    assert not [r for r in hub.requests if r.method != "GET"]


def test_the_emulator_says_that_it_cannot_tell(out: Output) -> None:
    assert main(["rights", "--backend", "emulator"]) == 0
    assert out.read().count("SKIP  rights /") == 2


def test_the_key_instead_of_its_name_is_not_shown(
    hub: LiveHubSpot, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        hub.run("rights", "--key-variable", FAKE_KEY)
    assert FAKE_KEY not in "".join(capsys.readouterr())
    assert not hub.requests


@pytest.mark.parametrize("what", ["all", "mcp", "hubspot", "cleanup"])
def test_another_key_goes_to_no_other_check(hub: LiveHubSpot, what: str) -> None:
    with pytest.raises(SystemExit):
        hub.run(what, "--key-variable", "OTHER")
    assert not hub.requests
