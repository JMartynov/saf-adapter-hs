"""The cursor of ``pull_changes``: opaque for the core."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from typing import Any

from saf_adapter_sdk import ValidationAdapterError


def encode_cursor(data: Mapping[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data, sort_keys=True).encode()).decode()


def decode_cursor(cursor: str | None) -> dict[str, Any]:
    if not cursor:
        return {"since": 0, "after": None}
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except (ValueError, json.JSONDecodeError) as exc:
        raise ValidationAdapterError("invalid pull_changes cursor") from exc
    if not isinstance(data, dict):
        raise ValidationAdapterError("invalid pull_changes cursor")
    return data
