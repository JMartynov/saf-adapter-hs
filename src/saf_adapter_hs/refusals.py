"""What HubSpot refused, by name only: the property and the error, never a value.

HubSpot's error message quotes the refused values, so its text must not reach a log or a report.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from typing import Any

import httpx

_ERROR_NAME = re.compile(r"[A-Z][A-Z0-9_]{2,60}")


def refusal_names(response: httpx.Response) -> str:
    """``: email (INVALID_EMAIL)``; the error category alone if no property is named; or empty."""
    body = _json(response.content)
    if not isinstance(body, Mapping):
        return ""
    sent = _sent_properties(response)
    found = [f"{name} ({error})" for name, error in _details(body) if name in sent]
    text = ", ".join(dict.fromkeys(found)) or _error_name(body.get("category"))
    return f": {text}" if text else ""


def _json(content: bytes | str) -> Any:
    try:
        return json.loads(content)
    except ValueError:
        return None


def _sent_properties(response: httpx.Response) -> set[str]:
    body = _json(response.request.content)
    properties = body.get("properties") if isinstance(body, Mapping) else None
    return set(properties) if isinstance(properties, Mapping) else set()


def _details(body: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """Both forms: a JSON list inside ``message``, and ``errors`` with a ``context``."""
    message = str(body.get("message") or "")
    quoted = _json(message[message.find("[") :]) if "[" in message else None
    for item in _mappings(quoted):
        yield str(item.get("name")), _error_name(item.get("error")) or "refused"
    for item in _mappings(body.get("errors")):
        context = item.get("context")
        names = context.get("propertyName") if isinstance(context, Mapping) else None
        for name in names if isinstance(names, list) else []:
            yield str(name), _error_name(item.get("code")) or "refused"


def _mappings(items: Any) -> list[Mapping[str, Any]]:
    return [i for i in items if isinstance(i, Mapping)] if isinstance(items, list) else []


def _error_name(value: Any) -> str:
    return value if isinstance(value, str) and _ERROR_NAME.fullmatch(value) else ""
