"""PASS / FAIL / SKIP lines. Secrets are removed from every line before it is printed."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

from saf_adapter_sdk import AdapterError, AuthError, RateLimitError, WriteTimeoutUnknownOutcome

Status = Literal["PASS", "FAIL", "SKIP"]


class SmokeError(Exception):
    """A check failed; the text is shown to the user and never holds portal data or a secret."""


class Abort(Exception):
    """A step already reported its FAIL: the steps that depend on it do not run."""


@dataclass(frozen=True)
class Line:
    status: Status
    check: str
    name: str
    reason: str = ""


@dataclass
class Detail:
    """What a passing step wants to say."""

    text: str = ""


class Report:
    def __init__(self, out: Callable[[str], None] = print) -> None:
        self._out = out
        self._secrets: list[str] = []
        self.lines: list[Line] = []

    def hide(self, secret: str) -> None:
        if secret:
            self._secrets.append(secret)

    def redact(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "[secret removed]")
        return text

    def note(self, text: str) -> None:
        """Information only: not a check result."""
        self._out(self.redact(f"NOTE  {text}"))

    def add(self, line: Line) -> None:
        self.lines.append(line)
        reason = f": {line.reason}" if line.reason else ""
        self._out(self.redact(f"{line.status}  {line.check} / {line.name}{reason}"))

    def passed(self, check: str, name: str, reason: str = "") -> None:
        self.add(Line("PASS", check, name, reason))

    def failed(self, check: str, name: str, reason: str) -> None:
        self.add(Line("FAIL", check, name, reason))

    def skipped(self, check: str, name: str, reason: str) -> None:
        self.add(Line("SKIP", check, name, reason))

    @contextmanager
    def step(self, check: str, name: str, scope: str = "") -> Iterator[Detail]:
        """PASS when the block ends normally; else FAIL with the cause, and :class:`Abort`."""
        detail = Detail()
        try:
            yield detail
        except Exception as exc:
            self.failed(check, name, explain(exc, scope))
            raise Abort from None
        except BaseException:  # Ctrl+C or the time limit
            self.failed(check, name, "interrupted before it finished")
            raise
        self.passed(check, name, detail.text)

    def count(self, status: Status) -> int:
        return sum(line.status == status for line in self.lines)

    def finish(self) -> int:
        """Prints the summary; the exit code is 1 when anything failed."""
        failed, skipped = self.count("FAIL"), self.count("SKIP")
        self._out(f"{self.count('PASS')} passed, {failed} failed, {skipped} skipped")
        if skipped:
            self._out("Skipped checks were not tested; the reason is on each SKIP line.")
        return 1 if failed else 0


def http_refusal(exc: BaseException) -> int | None:
    """401 or 403 of the adapter client's ``AuthError`` (it carries the code in its text only)."""
    if not isinstance(exc, AuthError):
        return None
    return next((code for code in (401, 403) if f"({code})" in str(exc)), None)


def explain(exc: BaseException, scope: str = "") -> str:
    """One clear sentence. Unknown exception types show only their name: the text of a library
    error may quote a header or a response."""
    refusal = http_refusal(exc)
    if refusal == 401:
        return "HubSpot refused the key (401): it is wrong, expired or was rotated"
    if refusal == 403:
        wanted = scope or "unknown (see the key's log in HubSpot)"
        return f"HubSpot refused access (403); missing scope: {wanted}"
    if isinstance(exc, RateLimitError):
        return "HubSpot's rate limit was reached (429); wait and run again"
    if isinstance(exc, WriteTimeoutUnknownOutcome):
        return "no answer after the write was sent: outcome unknown, not sent again"
    if isinstance(exc, SmokeError | AdapterError):
        return str(exc)
    if isinstance(exc, TimeoutError):
        return "timed out"
    return f"unexpected {type(exc).__name__}"
