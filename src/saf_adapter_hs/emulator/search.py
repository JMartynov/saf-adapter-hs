"""HubSpot's search API in the emulator: filters, text, order, pages and the documented limits.

What HubSpot does not document is a guess here and has to be checked on a portal: each word
of ``query`` must be the beginning of a word in one of the searched properties.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence, Set
from datetime import UTC, datetime, timedelta
from typing import Any

from ..mapper import parse_time

MAX_GROUPS = 5
MAX_FILTERS_IN_GROUP = 6
MAX_FILTERS = 18
MAX_LIMIT = 200
MAX_RESULTS = 10_000
#: Measured on a test portal on 31 December 2026; HubSpot's documents say 3,000.
MAX_QUERY = 200
#: Built-in text properties; HubSpot compares them without regard to upper and lower case.
TEXTS = frozenset({"subject", "content", "name", "domain", "dealname", "email"})
TIMES = ("hs_lastmodifieddate", "createdate")
NUMBER = "hs_object_id"  # compared as a number: 9 comes before 10
#: The properties that ``query`` is compared with. Only tickets are searched by text here.
SEARCHED = ("subject", "content", "hs_pipeline_stage", "hs_ticket_category", "hs_object_id")

Object = Mapping[str, Any]


class SearchRefusedError(Exception):
    """HubSpot answers 400."""


def _epoch_ms(value: Any) -> int:
    text = str(value or 0)
    if text.isdigit():
        return int(text)
    return (parse_time(text) - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)


def _values(actual: Any, value: Any, name: str) -> tuple[Any, Any]:
    if name in TIMES:
        return _epoch_ms(actual), _epoch_ms(value)
    if name == NUMBER:
        return int(actual or 0), int(value)
    return str(actual or ""), str(value)


def _without_case(obj: Object, f: Mapping[str, Any]) -> tuple[Object, Mapping[str, Any]]:
    name = f["propertyName"]
    if any(str(v) != str(v).lower() for v in f.get("values", [])):
        raise SearchRefusedError("IN on a text property needs lower case")
    lower = {**obj["properties"], name: str(obj["properties"].get(name) or "").lower()}
    return {**obj, "properties": lower}, {**f, "value": str(f.get("value", "")).lower()}


_COMPARE: dict[str, Callable[[Any, Any], bool]] = {
    "EQ": lambda a, b: a == b,
    "GT": lambda a, b: a > b,
    "GTE": lambda a, b: a >= b,
    "LT": lambda a, b: a < b,
    "LTE": lambda a, b: a <= b,
    "CONTAINS_TOKEN": lambda a, b: b.lower() in a.lower(),
}


def _matches(obj: Object, f: Mapping[str, Any]) -> bool:
    name, op = str(f["propertyName"]), str(f.get("operator", "EQ"))
    actual = obj["properties"].get(name)
    if op in ("HAS_PROPERTY", "NOT_HAS_PROPERTY"):  # an empty value is no value
        return bool(actual) == (op == "HAS_PROPERTY")
    if op == "IN":
        return str(actual or "") in list(f["values"])
    if op == "BETWEEN":
        low, high = {**f, "operator": "GTE"}, {**f, "operator": "LTE", "value": f["highValue"]}
        return _matches(obj, low) and _matches(obj, high)
    if op not in _COMPARE:
        raise SearchRefusedError(f"operator {op}")
    return _COMPARE[op](*_values(actual, f.get("value"), name))


def _has_text(obj: Object, query: str) -> bool:
    text = " ".join(str(obj["properties"].get(name) or "") for name in SEARCHED)
    words = re.findall(r"\w+", text.casefold())
    return all(any(w.startswith(q) for w in words) for q in re.findall(r"\w+", query.casefold()))


class _Request:
    """The body of a search with HubSpot's defaults."""

    def __init__(self, body: Mapping[str, Any]) -> None:
        full = {"filterGroups": [], "sorts": [], "query": "", "after": 0, "limit": 10, **body}
        self.groups = [group.get("filters", []) for group in full["filterGroups"]]
        self.sorts, self.query = full["sorts"], str(full["query"])
        self.start, self.limit = int(full["after"]), int(full["limit"])
        self.properties = body.get("properties")


def _check(asked: _Request, max_results: int) -> None:
    counts = [len(filters) for filters in asked.groups]
    checks = {
        "filter groups": len(counts) <= MAX_GROUPS,
        "filters": max(counts, default=0) <= MAX_FILTERS_IN_GROUP and sum(counts) <= MAX_FILTERS,
        "query": len(asked.query) <= MAX_QUERY,
        "sorts": len(asked.sorts) <= 1,
        "limit": 0 <= asked.limit <= MAX_LIMIT,
        "paging": 0 <= asked.start <= max_results - asked.limit,
    }
    if broken := [name for name, is_met in checks.items() if not is_met]:
        raise SearchRefusedError(", ".join(broken))


def _order(obj: Object, name: str) -> tuple[Any, int]:
    value = obj["properties"].get(name)
    if name == NUMBER:
        return int(value or 0), int(obj["id"])
    return (_epoch_ms(value) if name in TIMES else (value or ""), int(obj["id"]))


def _sorted(objects: list[Object], sorts: Sequence[Mapping[str, Any]]) -> list[Object]:
    if not sorts:
        return sorted(objects, key=lambda o: int(o["id"]))
    name, down = sorts[0]["propertyName"], sorts[0].get("direction") == "DESCENDING"
    return sorted(objects, key=lambda o: _order(o, name), reverse=down)


def _shown(obj: Object, wanted: Sequence[str] | None) -> Object:
    if not wanted:
        return obj
    keep = {*wanted, "hs_object_id"}
    return {**obj, "properties": {k: v for k, v in obj["properties"].items() if k in keep}}


def _passes(obj: Object, f: Mapping[str, Any], texts: Set[str]) -> bool:
    return _matches(*(_without_case(obj, f) if f["propertyName"] in texts else (obj, f)))


def _is_found(obj: Object, asked: _Request, texts: Set[str]) -> bool:
    in_group = (all(_passes(obj, f, texts) for f in filters) for filters in asked.groups)
    return (not asked.groups or any(in_group)) and _has_text(obj, asked.query)


def search(
    objects: Sequence[Object],
    body: Mapping[str, Any],
    max_results: int = MAX_RESULTS,
    texts: Set[str] = TEXTS,
) -> dict[str, Any]:
    """``texts``: the properties that hold text; every other one is compared exactly."""
    try:
        asked = _Request(body)
        _check(asked, max_results)
        kept = [o for o in objects if _is_found(o, asked, texts)]
    except (KeyError, ValueError) as exc:  # a part is missing or is no number
        raise SearchRefusedError(f"not valid: {type(exc).__name__}") from exc
    found = _sorted(kept, asked.sorts)
    end = asked.start + asked.limit
    page = [_shown(o, asked.properties) for o in found[asked.start : end]]
    out: dict[str, Any] = {"total": len(found), "results": page}
    if end < len(found):
        out["paging"] = {"next": {"after": str(end)}}
    return out
