"""The HubSpot key: read from ``--env-file`` or the environment, kept out of every output."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from saf_adapter_hs.config import is_placeholder

from .report import Report, SmokeError

PORTAL_VAR = "HUBSPOT_PORTAL_ID"
_KEY_RE = re.compile(r"[!-~]{8,}")
_ENV_LINE = re.compile(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*")


def read_env_file(path: Path, wanted: Iterable[str]) -> dict[str, str]:
    """Only the ``wanted`` variables: other secrets in the file are not kept in memory."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise SmokeError(f"cannot read --env-file {path} ({type(exc).__name__})") from None
    names, found = set(wanted), {}
    for line in text.splitlines():
        match = _ENV_LINE.fullmatch(line)
        if match and match[1] in names:
            found[match[1]] = _unquoted(match[2])
    return found


def _unquoted(value: str) -> str:
    quoted = re.fullmatch(r"""(["'])(.*)\1""", value)
    return quoted[2] if quoted else re.sub(r"\s+#.*", "", value)


def _filled(name: str, value: str | None) -> str:
    if value is None:
        raise SmokeError(f"{name} is not set (in --env-file or the environment)")
    if is_placeholder(value) or value.strip() == "REPLACE_ME":
        raise SmokeError(f"{name} is empty or still the placeholder: put the real value there")
    return value


@dataclass(frozen=True)
class Key:
    """The HubSpot key, by the variable name the sandbox configuration gives it."""

    variable: str
    portal_id: str
    env: Mapping[str, str] = field(repr=False)


def read_key(env_file: Path | None, variable: str, report: Report) -> Key:
    wanted = (variable, PORTAL_VAR)
    values = {name: os.environ[name] for name in wanted if name in os.environ}
    if env_file is not None:
        values |= read_env_file(env_file, wanted)
    token = values.get(variable) or ""
    report.hide(token)  # before anything can fail with it in a message
    if not _KEY_RE.fullmatch(_filled(variable, values.get(variable))):
        raise SmokeError(f"{variable} does not look like a key: it holds spaces or is too short")
    return Key(variable, _filled(PORTAL_VAR, values.get(PORTAL_VAR)), {variable: token})


@contextmanager
def exported(values: Mapping[str, str]) -> Iterator[None]:
    """The sim backend reads the key from this process's environment; restored afterwards."""
    before = {name: os.environ.get(name) for name in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for name, value in before.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
