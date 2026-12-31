"""What the setup program does with answers of HubSpot: the emulator, and faults on top."""

from __future__ import annotations

import socket
import ssl
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import certifi
import httpx
import pytest
from saf_adapter_sdk.setup import Access, Choice, HelpdeskError

from saf_adapter_hs.emulator.server import HubSpotEmulator
from saf_adapter_hs.rights import WRITE_TICKETS
from saf_adapter_hs.setup import KEY_ENV, NEEDED, PROBLEMS, Setup, read_key

#: Made here, so that no file holds something that looks like a key.
KEY, OTHER = ("pat-eu1-" + "-".join((c * 8, c * 4, c * 4, c * 4, c * 12)) for c in "ab")
RIGHTS = frozenset({*NEEDED, WRITE_TICKETS})
Handler = Callable[[httpx.Request], httpx.Response]


def access(key: str = KEY, **settings: Any) -> Access:
    return Access({"mode": "live", "token_env": KEY_ENV} | settings, {KEY_ENV: key})


@pytest.fixture
def hubspot() -> HubSpotEmulator:
    emulator = HubSpotEmulator("1000001")
    emulator.accepted_keys = {KEY}
    emulator.rights[KEY] = RIGHTS
    return emulator


def setup(handler: Handler, **options: Any) -> Setup:
    return Setup(httpx.MockTransport(handler), sleep=lambda _: None, **options)


def codes(handler: Handler, wanted: Access | None = None) -> list[str]:
    return [finding.code for finding in setup(handler).examine(wanted or access())]


def refuse(status: int, **body: Any) -> Handler:
    return lambda _: httpx.Response(status, json=body)


class Person:
    """Gives prepared answers."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.said: list[str] = []

    def say(self, text: str) -> None:
        self.said.append(text)

    def ask(self, question: str, default: str = "") -> str:
        return self.answers.pop(0) or default

    def secret(self, question: str) -> str:
        return self.answers.pop(0)

    def confirm(self, question: str, *, default: bool = False) -> bool:
        self.said.append(question)
        return self.answers.pop(0) == "y"

    def choose(self, question: str, choices: Sequence[Choice]) -> list[str]:
        self.offered = [choice.label for choice in choices]
        return self.answers


# ------------------------------------------------------------------ the key


def test_a_key_with_line_breaks_is_read() -> None:
    assert read_key(f" {KEY[:20]}\n{KEY[20:]} ") == KEY


@pytest.mark.parametrize("bad", ["", "hello", KEY[:-3], "saf1.abc", KEY + "0"])
def test_a_bad_key_is_refused_without_repeating_it(bad: str) -> None:
    with pytest.raises(ValueError, match="key") as refused:
        read_key(bad)
    assert not bad or bad not in str(refused.value)


def test_the_browser_opens_only_if_the_person_wants_it() -> None:
    opened: list[str] = []

    def open_page(url: str) -> bool:
        opened.append(url)
        return True

    program = Setup(open_page=open_page)

    program.access(Person("n", KEY))
    assert opened == []
    got = program.access(Person("y", KEY))

    assert opened == ["https://app.hubspot.com"]
    assert got.keys == {KEY_ENV: KEY} and KEY not in str(got.settings)


def test_the_person_is_told_every_right(hubspot: HubSpotEmulator) -> None:
    for right in RIGHTS:
        assert right in Setup.how_to_get_access


# ------------------------------------------------------------------ the account comes first


def test_a_test_account_with_the_right_key(hubspot: HubSpotEmulator) -> None:
    assert codes(hubspot.handle) == ["helpdesk", "no_replies", "key_can_change_tickets"]


def test_nothing_is_written_by_the_examination(hubspot: HubSpotEmulator) -> None:
    codes(hubspot.handle)

    assert hubspot.count("notes") == hubspot.count("tickets") == 0


@pytest.mark.parametrize(
    ("kind", "code"),
    [
        ("STANDARD", "real_account"),
        ("APP_DEVELOPER", "real_account"),
        ("SOMETHING_NEW", "account_kind_unknown"),
        ("", "account_kind_unknown"),
    ],
)
def test_any_other_account_is_asked_nothing_else(
    hubspot: HubSpotEmulator, kind: str, code: str
) -> None:
    hubspot.account_type = kind

    assert codes(hubspot.handle) == [code]
    assert hubspot.requests == [("GET", "/account-info/v3/details")]


def test_a_real_kind_needs_the_confirmation_of_the_owner(
    hubspot: HubSpotEmulator, tmp_path: Path
) -> None:
    hubspot.account_type = "STANDARD"
    file = tmp_path / "sandbox.yaml"
    file.write_text(
        "portal_guard:\n  allowed_sandbox_portal_ids: ['1000001']\n"
        "  forbidden_prod_portal_ids: ['1000002']\n  owner_confirmed_test_portal: '1000001'\n",
        encoding="utf-8",
    )
    confirmed = setup(hubspot.handle, sandbox_config=file)
    got = confirmed.access(Person("n", KEY))

    assert [f.code for f in confirmed.examine(got)][0] == "helpdesk"
    hubspot.portal_id = "1000003"
    assert [f.code for f in confirmed.examine(got)] == ["real_account"]


def test_the_key_of_another_account_is_refused_later(hubspot: HubSpotEmulator) -> None:
    program = setup(hubspot.handle)
    stored = program.settled(access())
    assert stored.settings["test_account_id"] == "1000001"

    hubspot.portal_id = "1000009"

    assert codes(hubspot.handle, stored) == ["other_helpdesk"]


# ------------------------------------------------------------------ rights


@pytest.mark.parametrize("right", sorted(RIGHTS))
def test_each_missing_right_is_named(hubspot: HubSpotEmulator, right: str) -> None:
    hubspot.rights[KEY] = RIGHTS - {right}

    [finding] = setup(hubspot.handle).examine(access())

    assert finding.code == "right_missing"
    assert finding.text.endswith(f": {right}")


def test_all_missing_rights_are_named_at_once(hubspot: HubSpotEmulator) -> None:
    hubspot.rights[KEY] = frozenset()

    [finding] = setup(hubspot.handle).examine(access())

    assert all(right in finding.text for right in RIGHTS)


def test_a_key_that_can_write_to_customers_is_refused(hubspot: HubSpotEmulator) -> None:
    hubspot.rights[KEY] = RIGHTS | {"conversations.write"}

    assert codes(hubspot.handle) == ["can_send"]


def test_a_right_that_was_added_in_hubspot_is_seen(hubspot: HubSpotEmulator) -> None:
    program = setup(hubspot.handle)
    again = program.repair(Person("y"), access(), "right_missing")

    assert again is not None and codes(hubspot.handle, again)[0] == "helpdesk"
    assert program.repair(Person("n"), access(), "right_missing") is None


# ------------------------------------------------------------------ faults


@pytest.mark.parametrize(
    ("handler", "code"),
    [
        (refuse(401, category="INVALID_AUTHENTICATION"), "key_unknown"),
        (refuse(429, policyName="DAILY"), "limit_day"),
        (refuse(429, policyName="TEN_SECONDLY_ROLLING"), "limit_short"),
        (refuse(500), "hubspot_error"),
        (refuse(502), "hubspot_error"),
        (lambda _: httpx.Response(200, text="<html>Blocked</html>"), "unexpected_answer"),
        (
            lambda _: httpx.Response(302, headers={"Location": "https://x.test"}),
            "unexpected_answer",
        ),
        (refuse(403, category="FORBIDDEN"), "strange_refusal"),
        (
            lambda _: httpx.Response(200, content=b"x", headers={"Content-Encoding": "gzip"}),
            "unexpected_answer",
        ),
    ],
)
def test_answers_that_are_explained(handler: Handler, code: str) -> None:
    [finding] = setup(handler).examine(access())

    assert finding.code == code
    assert finding.text and finding.advice


def raising(error: Exception) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    return handler


def caused(cause: Exception) -> httpx.ConnectError:
    error = httpx.ConnectError("FAKE")
    error.__cause__ = cause
    return error


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (httpx.ReadTimeout("FAKE"), "timeout"),
        (caused(socket.gaierror(11001, "FAKE")), "host_unknown"),
        (caused(ssl.SSLCertVerificationError(1, "FAKE")), "certificate"),
        (httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED]"), "certificate"),
        (caused(ssl.SSLEOFError(8, "FAKE cut off")), "no_connection"),
        (httpx.ConnectError("getaddrinfo failed"), "host_unknown"),
        (httpx.ConnectError("refused"), "no_connection"),
    ],
)
def test_connections_that_fail(error: Exception, code: str) -> None:
    assert codes(raising(error)) == [code]


@pytest.mark.parametrize(
    ("part", "status", "reason"),
    [
        ("/messages", 403, "403, FORBIDDEN"),
        ("/messages", 409, "409, FORBIDDEN"),
        ("/objects/notes", 403, "403, FORBIDDEN"),
        ("/objects/emails", 400, "400, FORBIDDEN"),
    ],
)
def test_a_refusal_for_another_reason_proves_nothing(
    hubspot: HubSpotEmulator, part: str, status: int, reason: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if part not in request.url.path or (part.endswith("notes") and request.method == "GET"):
            return hubspot.handle(request)
        return httpx.Response(status, json={"category": "FORBIDDEN", "message": "FAKE secret"})

    [finding] = setup(handler).examine(access())

    assert finding.code == "strange_refusal"
    assert reason in finding.text and "secret" not in finding.text


def test_a_note_that_was_accepted_is_no_success(hubspot: HubSpotEmulator) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/notes"):
            return httpx.Response(201, json={"id": "1"})
        return hubspot.handle(request)

    assert codes(handler) == ["unexpected_answer"]


def test_a_wrong_setting_names_the_field(hubspot: HubSpotEmulator) -> None:
    [finding] = setup(hubspot.handle).examine(access(tiemout_sec="FAKE value"))

    assert finding.code == "settings_wrong" and "tiemout_sec" in finding.text
    assert "FAKE value" not in finding.text
    assert hubspot.requests == []


def test_the_binding_names_the_real_reason() -> None:
    with pytest.raises(HelpdeskError) as refused:
        setup(refuse(500)).settled(access())
    assert refused.value.finding.code == "hubspot_error"


def test_the_short_limit_is_waited_for(hubspot: HubSpotEmulator) -> None:
    answers = [httpx.Response(429, json={"policyName": "SECONDLY"})]
    waited: list[float] = []
    program = Setup(
        httpx.MockTransport(lambda r: answers.pop() if answers else hubspot.handle(r)),
        sleep=waited.append,
    )

    assert program.examine(access())[0].code == "helpdesk"
    assert waited == [10.0]


@pytest.mark.parametrize("number", range(1, 11))
def test_a_fault_at_any_later_request_is_no_success(hubspot: HubSpotEmulator, number: int) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(500) if len(seen) == number else hubspot.handle(request)

    found = codes(handler)

    assert found == ["hubspot_error"], seen


def test_every_problem_has_a_next_step() -> None:
    for text, advice, _ in PROBLEMS.values():
        assert text.endswith((".", "{rights}")) and advice.endswith((".", "same."))


# ------------------------------------------------------------------ repairs


def test_a_new_key_is_asked_until_it_is_complete(hubspot: HubSpotEmulator) -> None:
    hubspot.accepted_keys = {OTHER}
    person = Person("y", "nonsense", OTHER)

    better = setup(hubspot.handle).repair(person, access(), "key_unknown")

    assert better is not None and better.keys == {KEY_ENV: OTHER}
    assert "nonsense" not in " ".join(person.said)


def test_a_deleted_key_is_asked_again(hubspot: HubSpotEmulator) -> None:
    gone = replace(access(), keys={})
    assert codes(hubspot.handle, gone) == ["key_missing"]
    assert hubspot.requests == []

    better = setup(hubspot.handle).repair(Person("y", KEY), gone, "key_missing")

    assert better is not None and codes(hubspot.handle, better)[0] == "helpdesk"


def test_a_new_key_keeps_the_account(hubspot: HubSpotEmulator) -> None:
    """A key of another account must not slip in with a repair."""
    old = access(test_account_id="1000009")

    better = setup(hubspot.handle).repair(Person("y", KEY), old, "key_unknown")

    assert better is not None
    assert codes(hubspot.handle, better) == ["other_helpdesk"]


def test_the_authority_of_a_company(tmp_path: Path) -> None:
    program = Setup()
    wrong = tmp_path / "wrong.pem"
    wrong.write_text("FAKE", encoding="utf-8")

    assert program.repair(Person(str(wrong)), access(), "certificate") is None
    assert program.repair(Person(""), access(), "certificate") is None
    better = program.repair(Person(f'"{certifi.where()}"'), access(), "certificate")

    assert better is not None
    assert better.settings["ca_file"] == str(Path(certifi.where()).resolve())
    gone = replace(access(), settings={"ca_file": str(tmp_path / "gone.pem")})
    assert codes(refuse(200), gone) == ["certificate"]


# ------------------------------------------------------------------ tickets and statuses


def test_the_newest_tickets(hubspot: HubSpotEmulator) -> None:
    first = hubspot.create("tickets", {"subject": "FAKE first"})
    second = hubspot.create("tickets", {"subject": "FAKE\x1b[2J second"})

    found = setup(hubspot.handle).tickets(access())

    assert [choice.value for choice in found] == [str(second), str(first)]
    assert "\x1b" not in found[0].label and "FAKE first" in found[1].label


def test_tickets_that_cannot_be_read_are_not_an_empty_list() -> None:
    with pytest.raises(HelpdeskError):
        setup(refuse(500)).tickets(access())
    with pytest.raises(HelpdeskError):
        setup(refuse(403)).tickets(access())


def test_the_statuses_are_proposed_by_their_names(hubspot: HubSpotEmulator) -> None:
    rules = setup(hubspot.handle).rules(Person("y"), access())

    assert rules == {
        "waiting_client_statuses": ["2"],
        "waiting_staff_statuses": ["1", "3"],
        "not_waiting_statuses": ["4"],
    }


def test_the_person_can_choose_other_statuses(hubspot: HubSpotEmulator) -> None:
    person = Person("n", "1")

    rules = setup(hubspot.handle).rules(person, access())

    assert rules["waiting_client_statuses"] == ["1"]
    assert rules["waiting_staff_statuses"] == ["2", "3"]
    assert not any("Closed" in label for label in person.offered)
