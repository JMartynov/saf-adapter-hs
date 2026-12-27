"""The stages of the ticket pipelines and which of them HubSpot calls open or closed (H-17)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from saf_adapter_sdk import CapabilityNotSupportedError, ValidationAdapterError
from saf_adapter_sdk.models import TicketState
from saf_adapter_sdk.search import TicketQuery

_STATES: dict[str, TicketState] = {"OPEN": "open", "CLOSED": "closed"}


def stage_states(pipelines: Iterable[Mapping[str, Any]]) -> dict[str, TicketState | None]:
    """Every stage in HubSpot's order; ``None``: HubSpot does not say."""
    stages = [stage for pipeline in pipelines for stage in pipeline.get("stages") or []]
    return {
        str(stage["id"]): _STATES.get(str((stage.get("metadata") or {}).get("ticketState")))
        for stage in stages
    }


def wanted_stages(query: TicketQuery, states: Mapping[str, TicketState | None]) -> list[str] | None:
    """The stages a ticket may be in; ``None``: any."""
    if unknown := set(query.status_refs) - states.keys():
        raise ValidationAdapterError(f"unknown status: {', '.join(sorted(unknown))}")
    if query.state is None:
        return list(dict.fromkeys(query.status_refs)) or None
    if query.state not in _STATES.values():
        raise CapabilityNotSupportedError("HubSpot's search does not find archived tickets")
    return _in_state(states, query.status_refs or tuple(states), query.state)


def _in_state(
    states: Mapping[str, TicketState | None], refs: Sequence[str], wanted: TicketState
) -> list[str]:
    asked = {ref: state for ref, state in states.items() if ref in refs}
    if None in asked.values():
        raise CapabilityNotSupportedError("HubSpot does not say which statuses are closed")
    return [ref for ref, state in asked.items() if state == wanted]
