"""scripts/check_unread_chat.py against a made-up HubSpot: right answers, no key in the output."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_unread_chat.py"
SPEC = importlib.util.spec_from_file_location("check_unread_chat", SCRIPT)
assert SPEC and SPEC.loader
check: Any = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)

KEY = "FAKE_" + "key_0123456789"
TICKETS = "crm.objects.tickets.read"


def env_file(portal: str | None = "11") -> str:
    """In the test's own folder. A key in the same file must not matter."""
    lines = [
        "HUBSPOT_SANDBOX_TOKEN=FAKE_other",
        *([f"{check.PORTAL_VAR}={portal}"] if portal else []),
    ]
    Path("test.env").write_text("\n".join(lines), encoding="utf-8")
    return "test.env"


@pytest.fixture(autouse=True)
def _own_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)


class Portal:
    def __init__(self) -> None:
        self.hub = 11
        self.scopes = [TICKETS, "oauth"]
        self.thread: str | None = "987654"
        self.types = [32, 278]
        self.association_status = 200
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path.endswith("access-token-info"):
            assert json.loads(request.content) == {"tokenKey": KEY}
            return httpx.Response(200, json={"hubId": self.hub, "scopes": self.scopes})
        if path.endswith("/associations/conversations"):
            types = [{"typeId": number} for number in self.types]
            body = {"results": [{"toObjectId": 987654, "associationTypes": types}]}
            return httpx.Response(self.association_status, json=body)
        if path.endswith("/404"):
            return httpx.Response(404, json={})
        return httpx.Response(200, json={"properties": {check.PROPERTY: self.thread}})


def run(portal: Portal, *tickets: str, key: str = KEY) -> int:
    transport = httpx.MockTransport(portal)
    argv = ["--env", env_file(), "--portal", "11", *(tickets or ("5",))]
    return int(check.main(argv, lambda _: key, transport))


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({}, "ticket 5: property: yes; association 32: yes; association 278: yes"),
        (
            {"thread": None, "types": [278]},
            "ticket 5: property: no; association 32: no; association 278: yes",
        ),
        (
            {"association_status": 403},
            "ticket 5: property: yes; association 32: no, refused; association 278: no, refused",
        ),
    ],
)
def test_yes_or_no(
    change: dict[str, object], expected: str, capsys: pytest.CaptureFixture[str]
) -> None:
    portal = Portal()
    vars(portal).update(change)
    assert run(portal) == 0
    out, err = capsys.readouterr()
    assert expected in out.splitlines() and "Delete the key in HubSpot" in out
    assert KEY not in out + err and "987654" not in out + err


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"hub": 12}, "does not belong"),
        ({"scopes": [TICKETS, "conversations.read"]}, "more rights"),
        ({"scopes": ["oauth"]}, "lacks"),
    ],
)
def test_a_wrong_key_reads_no_ticket(
    change: dict[str, object], why: str, capsys: pytest.CaptureFixture[str]
) -> None:
    portal = Portal()
    vars(portal).update(change)
    assert run(portal) == 1
    out, err = capsys.readouterr()
    assert why in err and KEY not in out + err and len(portal.requests) == 1


@pytest.mark.parametrize("configured", [None, "", "12"])
def test_another_portal_than_the_configured_one_is_refused(
    configured: str | None, capsys: pytest.CaptureFixture[str]
) -> None:
    """Also when the key belongs to the portal that was typed, for example production."""
    file = env_file(configured)

    def never(_: str) -> str:
        raise AssertionError("the key must not be asked for")

    portal = Portal()
    assert (
        check.main(["--env", file, "--portal", "11", "5"], never, httpx.MockTransport(portal)) == 1
    )
    assert check.PORTAL_VAR in capsys.readouterr().err and not portal.requests


def test_only_reads(capsys: pytest.CaptureFixture[str]) -> None:
    portal = Portal()
    run(portal, "5", "6")
    assert [r.method for r in portal.requests] == ["POST", "GET", "GET", "GET", "GET"]
    assert run(portal, "404") == 1 and "not found" in capsys.readouterr().err


def test_an_empty_key_asks_nobody(capsys: pytest.CaptureFixture[str]) -> None:
    portal = Portal()
    assert run(portal, key="") == 1 and not portal.requests
    with pytest.raises(SystemExit):
        run(portal, "../5")
