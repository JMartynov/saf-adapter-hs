"""What the setup program (``saf-setup``) needs to know about HubSpot.

Order matters: first HubSpot says which account the key belongs to. Only for a test account the
rights are tried and tickets are listed. Nothing is written: whether a key *could* write is found
out with two requests that HubSpot cannot carry out, whatever the rights are.
"""

from __future__ import annotations

import re
import socket
import ssl
import time
import webbrowser
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import httpx
from saf_adapter_sdk import ValidationAdapterError
from saf_adapter_sdk.setup import Access, Choice, Dialog, Finding, HelpdeskError

from .certificates import trusted
from .config import DEFAULT_BASE_URL, PortalGuard, parse_settings
from .portal import ACCOUNT, Portal
from .rights import READING, SEND, WRITE_TICKETS

KEY_ENV = "HUBSPOT_SANDBOX_TOKEN"
KEY = re.compile(r"pat-[a-z0-9]{2,8}-[0-9a-fA-F-]{36}")
HUBSPOT = "https://app.hubspot.com"
TIMEOUT_SEC = 20.0
#: HubSpot's short limit counts ten seconds.
SHORT_WAIT_SEC = 10.0
NEWEST = 15
#: Seen on a test portal: 400 for a note, 400 or 404 for a message.
CONTENT_REFUSED = (400, 404)
NOBODY = "1"  # real ids are much longer
NO_SUCH_PROPERTY = {"properties": {"saf_no_such_property": "x"}}
KINDS = {
    "STANDARD": "a real account",
    "APP_DEVELOPER": "an account for app developers, which has no tickets",
}
#: Right -> a request that needs it.
NEEDED: Mapping[str, str] = {right: start for start, right in reversed(READING)} | {
    "conversations.read": "/conversations/v3/conversations/threads"
}
RIGHTS = "\n".join(f"  {right}" for right in (*NEEDED, WRITE_TICKETS))

#: Code -> (text, advice, whether ``repair`` can help).
PROBLEMS: Mapping[str, tuple[str, str, bool]] = {
    "key_missing": (
        "The key is not on this computer any more.",
        "Type it again. HubSpot shows it at any time: Development > Keys > Service keys.",
        True,
    ),
    "key_unknown": (
        "HubSpot does not know this key.",
        "Copy it again, or make a new one: Development > Keys > Service keys.\n"
        "A test account that nobody used for 90 days ends; then renew it first:\n"
        "Development > Testing > Test accounts.",
        True,
    ),
    "real_account": (
        "This key belongs to {kind}. No ticket was read.",
        "Choose your test account at the top of HubSpot, and make the key there.",
        True,
    ),
    "account_kind_unknown": (
        "HubSpot does not name the kind of account. No ticket was read.",
        "This program does not guess. Use a test account, and report this as an error.",
        False,
    ),
    "right_missing": (
        "The key lacks these rights: {rights}",
        "In HubSpot: Development > Keys > Service keys, open the key, choose Edit, tick them and\n"
        "save. The key stays the same.",
        True,
    ),
    "strange_refusal": (
        "HubSpot refuses a request for a reason that this program does not know: {reason}.",
        "Look whether you can open the test account in HubSpot. Then wait a minute and try again.\n"
        "If it stays, report it with this reason. Nothing was changed.",
        True,
    ),
    "settings_wrong": (
        "saf.yaml holds a value that does not fit: {fields}.",
        "Correct it, or run the setup: it writes the file again and keeps yours next to it.",
        False,
    ),
    "can_send": (
        "This key can write to customers.",
        "The agent must not be able to do that. Take the right '" + SEND + "' away: open the\n"
        "key in HubSpot, choose Edit. The key stays the same.",
        True,
    ),
    "limit_day": (
        "HubSpot accepts no more requests today: the limit of the account is reached.",
        "Try again tomorrow. Another program with a key of this account uses it up.",
        False,
    ),
    "limit_short": (
        "HubSpot asks to wait: too many requests in ten seconds.",
        "Wait a minute. Another program may be using this account.",
        True,
    ),
    "hubspot_error": (
        "HubSpot reports an internal error.",
        "Look at https://status.hubspot.com and try again later. Nothing was changed.",
        True,
    ),
    "unexpected_answer": (
        "The answer does not come from HubSpot.",
        "A proxy or a filter in your network may stand between. Ask your IT to allow\n"
        "api.hubapi.com.",
        True,
    ),
    "host_unknown": (
        "The address api.hubapi.com was not found.",
        "Check whether this computer is online, and whether your network allows it.",
        True,
    ),
    "no_connection": (
        "HubSpot cannot be reached.",
        "Check the internet connection. A company firewall must allow api.hubapi.com.\n"
        "The key is never sent through a proxy (HTTPS_PROXY is not used).",
        True,
    ),
    "timeout": ("HubSpot took too long to answer.", "Try again in a minute.", True),
    "certificate": (
        "The certificate of the connection is not trusted by this computer.",
        "Your company may read HTTPS traffic. Ask your IT for the file of its authority\n"
        "(.pem or .crt). Never switch the check off.",
        True,
    ),
}


@dataclass(frozen=True)
class _Answer:
    status: int = 0
    data: Any = None
    problem: str = ""

    @property
    def lacks_right(self) -> bool:
        """HubSpot also refuses with 403 for other reasons, such as a blocked account."""
        return self.status == 403 and self.data.get("category") == "MISSING_SCOPES"


class Setup:
    """Entry point ``saf.setups: hubspot``."""

    title = "HubSpot"
    how_to_get_access = (
        "Make a key in your HubSpot TEST account:\n"
        f"1. Open {HUBSPOT} and choose the test account at the top.\n"
        "2. Development > Keys > Service keys > Create service key. If the menu is missing, a\n"
        "   super admin has to give you the right 'Developer tools access'.\n"
        "3. Any name, for example support-agent. Tick exactly these rights:\n"
        + RIGHTS.replace("  ", "     ")
        + f"\n   Never tick {SEND}: the agent must not write to customers.\n"
        "4. Create it, choose Show, and copy the key. It starts with 'pat-'."
    )
    how_to_take_back = (
        "In HubSpot: Development > Keys > Service keys, open the key and delete it. From then on\n"
        "nobody can use it."
    )
    acl_scopes: Sequence[str] = ("support", "all")
    #: HubSpot shows a service key at any time, so a refused one is never stored.
    shows_keys_again = True
    account_setting = "test_account_id"

    def __init__(
        self,
        transport: httpx.BaseTransport | None = None,
        *,
        sandbox_config: Path | None = None,
        sleep: Callable[[float], None] = time.sleep,
        open_page: Callable[[str], bool] = webbrowser.open,
    ) -> None:
        """``sandbox_config``: for live tests on an account that HubSpot reports as STANDARD and its
        owner confirmed as a test account (``portal_guard``). The setup program never sets it."""
        self._transport = transport
        self._sandbox_config = sandbox_config
        self._sleep = sleep
        self._open_page = open_page

    # ------------------------------------------------------------------ access

    def access(self, dialog: Dialog) -> Access:
        dialog.say("  " + self.how_to_get_access.replace("\n", "\n  "))
        if dialog.confirm("  Open HubSpot in your browser?"):
            self._open_page(HUBSPOT)
        settings: dict[str, Any] = {"mode": "live", "token_env": KEY_ENV}
        if self._sandbox_config is not None:
            settings["sandbox_config"] = str(self._sandbox_config)
        return Access(settings, {KEY_ENV: read_key(dialog.secret("  Key"))})

    def examine(self, access: Access) -> Sequence[Finding]:
        try:
            parse_settings(access.settings)
        except ValidationAdapterError as error:  # names fields, never values
            return [_problem("settings_wrong", fields=str(error).partition(": ")[2])]
        answer = self._ask(access, "GET", ACCOUNT)
        if answer.status != 200:
            return [_not_as_expected(answer)]
        portal = Portal.from_details(answer.data)
        if refused := self._refused_account(access, portal):
            return [refused]
        text = f"HubSpot test account {portal.portal_id} is connected."
        found = [Finding("ok", "helpdesk", text)]
        return self._rights(access) or [
            *found,
            Finding("ok", "no_replies", "The key cannot answer customers in conversations."),
            Finding(
                "warning",
                "key_can_change_tickets",
                "The key could change tickets. No smaller right for writing notes is known.",
                "The agent has no tool for it. Use the key for nothing else, and delete it after\n"
                "the test.",
            ),
        ]

    @staticmethod
    def _refused_account(access: Access, portal: Portal) -> Finding | None:
        pinned = access.settings.get("test_account_id")
        if pinned and portal.portal_id != pinned:
            text = "This key belongs to another HubSpot account than before. No ticket was read."
            return Finding(
                "problem", "other_helpdesk", text, "If this is right, run: support-agent setup"
            )
        if portal.is_test_account(_guard(access)):
            return None
        if portal.account_type in KINDS:
            return _problem("real_account", kind=KINDS[portal.account_type])
        return _problem("account_kind_unknown")

    def _rights(self, access: Access) -> list[Finding]:
        """Nothing, or the one problem that has to be solved first."""
        missing = []
        for right, path in NEEDED.items():
            answer = self._ask(access, "GET", f"{path}?limit=1")
            if answer.lacks_right:
                missing.append(right)
            elif answer.status != 200:
                return [_not_as_expected(answer)]
        note = self._ask(access, "POST", "/crm/v3/objects/notes", NO_SUCH_PROPERTY)
        path = f"/conversations/v3/conversations/threads/{NOBODY}/messages"
        reply = self._ask(access, "POST", path, {})
        if reply.status in CONTENT_REFUSED:  # HubSpot looked at the content: the right is there
            return [_problem("can_send")]
        if not reply.lacks_right:
            return [_not_as_expected(reply)]
        if note.lacks_right:
            missing.append(WRITE_TICKETS)
        elif note.status not in CONTENT_REFUSED:
            return [_not_as_expected(note)]
        return [_problem("right_missing", rights=", ".join(missing))] if missing else []

    def repair(self, dialog: Dialog, access: Access, code: str) -> Access | None:
        if code == "certificate":
            return _with_authority(dialog, access)
        if code in ("key_missing", "key_unknown", "real_account"):
            if not dialog.confirm("  Type another key now?", default=True):
                return None
            while True:
                try:
                    return replace(access, keys={KEY_ENV: read_key(dialog.secret("  New key"))})
                except ValueError as error:
                    dialog.say(f"  {error}")
        question = "  Try again now?"
        if code in ("right_missing", "can_send"):
            question = "  Saved in HubSpot? Then look again now?"
        return replace(access) if dialog.confirm(question, default=True) else None

    def settled(self, access: Access) -> Access:
        """From now on the connector asks for the account before its first request of any kind."""
        answer = self._ask(access, "GET", ACCOUNT)
        portal = Portal.from_details(answer.data)
        if answer.status != 200 or not portal.portal_id:
            raise HelpdeskError(_not_as_expected(answer))
        return replace(access, settings={**access.settings, "test_account_id": portal.portal_id})

    # ------------------------------------------------------------------ tickets and rules

    def tickets(self, access: Access) -> Sequence[Choice]:
        body = {
            "limit": NEWEST,
            "properties": ["subject"],
            "sorts": [{"propertyName": "createdate", "direction": "DESCENDING"}],
        }
        found = self._results(self._ask(access, "POST", "/crm/v3/objects/tickets/search", body))
        return [
            Choice(str(item["id"]), f"#{item['id']}  {_line(item['properties'].get('subject'))}")
            for item in found
        ]

    def rules(self, dialog: Dialog, access: Access) -> Mapping[str, Any]:
        """HubSpot says of a status only whether it is open or closed. For whom a ticket waits is
        proposed by its name, and the person decides."""
        closed: list[Choice] = []
        opened: list[Choice] = []
        for pipeline in self._results(self._ask(access, "GET", "/crm/v3/pipelines/tickets")):
            for stage in pipeline["stages"]:
                is_closed = (stage.get("metadata") or {}).get("ticketState") == "CLOSED"
                label = f"{_line(stage['label'])}  ({_line(pipeline['label'])})"
                (closed if is_closed else opened).append(Choice(str(stage["id"]), label))
        dialog.say("  In which statuses do you wait for the CUSTOMER?")
        proposed = [stage for stage in opened if _WAITING.search(stage.label)]
        if proposed:
            names = ", ".join(stage.label for stage in proposed)
            if dialog.confirm(f"  Only in: {names}?", default=True):
                return _rules(proposed, opened, closed)
        chosen = dialog.choose("  Statuses, or Enter for none", opened)
        return _rules([stage for stage in opened if stage.value in chosen], opened, closed)

    @staticmethod
    def _results(answer: _Answer) -> list[Any]:
        results = answer.data.get("results") if answer.status == 200 else None
        if not isinstance(results, list):
            raise HelpdeskError(_not_as_expected(answer))
        return results

    # ------------------------------------------------------------------ requests

    def _ask(self, access: Access, method: str, path: str, body: Any = None) -> _Answer:
        """HubSpot's short limit is waited for once; the person need not do anything."""
        answer = self._ask_once(access, method, path, body)
        if answer.problem != "limit_short":
            return answer
        self._sleep(SHORT_WAIT_SEC)
        return self._ask_once(access, method, path, body)

    def _ask_once(self, access: Access, method: str, path: str, body: Any) -> _Answer:
        settings = access.settings
        if not access.keys.get(KEY_ENV):  # deleted in the password store
            return _Answer(problem="key_missing")
        try:
            certificates = trusted(Path(settings["ca_file"]) if settings.get("ca_file") else None)
        except (OSError, ValueError):  # the file of the authority is gone or damaged
            return _Answer(problem="certificate")
        try:
            with httpx.Client(
                base_url=DEFAULT_BASE_URL,  # the key goes nowhere else
                headers={"Authorization": f"Bearer {access.keys[KEY_ENV]}"},
                timeout=TIMEOUT_SEC,
                follow_redirects=False,
                trust_env=False,
                verify=certificates,
                transport=self._transport,
            ) as client:
                return _answer_of(client.request(method, path, json=body))
        except httpx.TimeoutException:
            return _Answer(problem="timeout")
        except httpx.TransportError as error:
            return _Answer(problem=_reason(error))
        except httpx.RequestError:  # for example an answer that cannot be unpacked
            return _Answer(problem="unexpected_answer")


#: Names of statuses that usually mean "we wait for the customer".
_WAITING = re.compile(
    r"(wait|pending|await)\w*\b.*\b(contact|customer|client|user)\b", re.IGNORECASE
)


def read_key(text: str) -> str:
    """The error never repeats what was typed."""
    key = "".join(text.split())
    if not key.startswith("pat-"):
        raise ValueError("This is no service key. It starts with 'pat-'.")
    if not KEY.fullmatch(key):
        raise ValueError("The key is not complete. Copy it again with the button in HubSpot.")
    return key


def _guard(access: Access) -> PortalGuard:
    return parse_settings(access.settings).sandbox().portal_guard


def _rules(
    waiting: Sequence[Choice], opened: Sequence[Choice], closed: Sequence[Choice]
) -> dict[str, Any]:
    ids = [stage.value for stage in waiting]
    return {
        "waiting_client_statuses": ids,
        "waiting_staff_statuses": [stage.value for stage in opened if stage.value not in ids],
        "not_waiting_statuses": [stage.value for stage in closed],
    }


def _with_authority(dialog: Dialog, access: Access) -> Access | None:
    file = dialog.ask("  File of your company's authority, or press Enter to stop here")
    if not file:
        return None
    path = Path(file.strip("\"' ")).expanduser().resolve()
    try:
        trusted(path)
    except (OSError, ValueError):  # ssl.SSLError is an OSError
        dialog.say(
            "  This file cannot be read, or holds no certificate as text. It has to begin with\n"
            "  -----BEGIN CERTIFICATE-----. Windows calls this form 'Base-64 encoded'."
        )
        return None
    return replace(access, settings={**access.settings, "ca_file": str(path)})


def _reason(error: httpx.TransportError) -> str:
    """The text of the error is neither shown nor logged."""
    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, ssl.SSLCertVerificationError):
            return "certificate"
        if isinstance(cause, socket.gaierror):
            return "host_unknown"
        cause = cause.__cause__ or cause.__context__
    text = str(error).lower()
    if "certificate_verify_failed" in text:
        return "certificate"
    if any(part in text for part in ("getaddrinfo", "name or service", "nodename", "resolution")):
        return "host_unknown"
    return "no_connection"


def _answer_of(response: httpx.Response) -> _Answer:
    try:
        data = response.json()
    except ValueError:
        data = None
    status = response.status_code
    if status >= 500:
        return _Answer(problem="hubspot_error")
    if not isinstance(data, Mapping):  # HubSpot answers every request with an object
        return _Answer(problem="unexpected_answer")
    if status == 401:
        return _Answer(problem="key_unknown")
    if status == 429:
        is_daily = "DAILY" in str(data.get("policyName")).upper()
        return _Answer(problem="limit_day" if is_daily else "limit_short")
    return _Answer(status, data)


def _not_as_expected(answer: _Answer) -> Finding:
    """HubSpot's category is one word in capitals; its message could hold a value."""
    if answer.problem:
        return _problem(answer.problem)
    if answer.status < 400:
        return _problem("unexpected_answer")
    category = str(answer.data.get("category") or "")
    known = category if re.fullmatch(r"[A-Z_]{1,40}", category) else "no category"
    return _problem("strange_refusal", reason=f"{answer.status}, {known}")


def _problem(code: str, **values: str) -> Finding:
    text, advice, repairable = PROBLEMS[code]
    return Finding("problem", code, text.format(**values), advice, repairable)


def _line(text: object) -> str:
    """A subject comes from a customer: no control characters in the terminal."""
    line = "".join(char if char.isprintable() else " " for char in str(text or ""))
    return line[:70]
