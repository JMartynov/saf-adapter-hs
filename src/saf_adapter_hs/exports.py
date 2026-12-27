"""What the administrator supplies beside HubSpot: exported files and a context provider."""

from __future__ import annotations

import importlib
import json
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from saf_adapter_sdk import CanonicalKnowledgeItem, CanonicalTemplate, ValidationAdapterError

ContextProvider = Callable[[Mapping[str, Any]], Mapping[str, Any]]


def _load_jsonl(path: Path | None) -> list[dict[str, Any]]:
    if path is None:
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def load_provider(spec: str | None) -> ContextProvider | None:
    if not spec:
        return None
    module_name, _, func = spec.partition(":")
    provider = getattr(importlib.import_module(module_name), func or "build_context")
    if not callable(provider):
        raise ValidationAdapterError(f"context_provider {spec!r} is not callable")
    return provider  # type: ignore[no-any-return]


def knowledge_items(path: Path | None, since: datetime | None) -> list[CanonicalKnowledgeItem]:
    items: list[CanonicalKnowledgeItem] = []
    for raw in _load_jsonl(path):
        if raw.get("status") == "draft" or raw.get("source_type") == "closed_ticket":
            continue
        scope = raw.get("acl_scope")
        item = CanonicalKnowledgeItem.model_validate(
            {
                **raw,
                "body": raw.get("body") or raw.get("content", ""),
                "acl_scope": None if scope in (None, "all") else scope,
                "source_updated_at": raw.get("source_updated_at")
                or f"{raw.get('effective_from', '2000-01-01')}T00:00:00+00:00",
            }
        )
        if since is None or item.source_updated_at > since:
            items.append(item)
    return items


def templates(path: Path | None) -> list[CanonicalTemplate]:
    return [
        CanonicalTemplate.model_validate({**t, "template_id": t.get("template_id", t.get("id"))})
        for t in _load_jsonl(path)
        if t.get("enabled", True)
    ]
