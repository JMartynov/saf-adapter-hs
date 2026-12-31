"""Ticket changes that a person approved: pipeline, stage, priority, owner.

Off by default. HubSpot has no conditional update: version and old values are read directly before
the one ``PATCH``, so a very small gap stays in which somebody else may write.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote

from saf_adapter_sdk import (
    AdapterError,
    AuthError,
    CapabilityNotSupportedError,
    ChangeDisplay,
    ChangeNotPossibleError,
    FieldChange,
    MetadataChangeRequest,
    MetadataField,
    MetadataPatch,
    MetadataPlan,
    SilentWriteFailureError,
    StaleContextError,
    StillAllowed,
    WriteResult,
    is_same_version,
)

from . import mapper
from .client import HubSpotClient, before_the_write
from .config import FieldChangeSettings
from .portal import Portal, TestBasis

if TYPE_CHECKING:
    from .adapter import HubSpotAdapter

log = logging.getLogger(__name__)
TICKETS = "/crm/v3/objects/tickets"
PROPERTIES: Mapping[MetadataField, str] = {
    "group_ref": "hs_pipeline",
    "status_ref": "hs_pipeline_stage",
    "priority_ref": "hs_ticket_priority",
    "assigned_staff_ref": "hubspot_owner_id",
}
SWITCHES: Mapping[str, MetadataField] = {
    "pipeline": "group_ref",
    "stage": "status_ref",
    "priority": "priority_ref",
    "owner": "assigned_staff_ref",
}
OWNER_PAGE = 100
MAX_PAGES = 20


class FieldChanges:
    def __init__(
        self,
        adapter: HubSpotAdapter,
        settings: FieldChangeSettings | None,
        changing_client: Callable[[], HubSpotClient],
    ) -> None:
        self._adapter = adapter
        self._changing = changing_client
        names = settings.fields if settings else ()
        self.fields: frozenset[MetadataField] = frozenset(SWITCHES[name] for name in names)

    # ------------------------------------------------------------------ look
    async def plan(self, ticket_id: str, patch: MetadataPatch) -> MetadataPlan:
        """Only reads; works while changing is off."""
        client = self._adapter.client
        wanted: dict[str, Any] = patch.model_dump(exclude_none=True)
        ticket = await _ticket(client, ticket_id)
        now = _values(ticket)
        refused = [f"field_not_enabled:{name}" for name in wanted if name not in self.fields]
        changes = tuple(
            FieldChange(field=name, old_value=now[name], new_value=wanted[name])
            for name in PROPERTIES
            if name in wanted and wanted[name] != now[name]
        )
        refused += await self._unknown_targets(now, changes)
        return MetadataPlan(
            ticket_id=ticket_id,
            version_token=mapper.version_of(ticket),
            changes=changes,
            refused=tuple(dict.fromkeys(refused)),
        )

    async def _unknown_targets(
        self, now: Mapping[MetadataField, str | None], changes: tuple[FieldChange, ...]
    ) -> list[str]:
        """The stage must belong to the pipeline that the ticket is in afterwards."""
        new = {c.field: c.new_value for c in changes}
        after = {**now, **new}
        known = {
            "status_ref": lambda: self._stages(after["group_ref"]),
            "priority_ref": self._priorities,
            "assigned_staff_ref": self._owner_ids,
        }
        asked = {"status_ref" if name == "group_ref" else name for name in new}
        found = [after[name] in await known[name]() for name in sorted(asked)]
        return [] if all(found) else ["target_not_available"]

    async def _stages(self, pipeline: str | None) -> set[str]:
        found = [p for p in await self._pipelines() if str(p["id"]) == pipeline]
        return {str(stage["id"]) for p in found for stage in p.get("stages", [])}

    async def _pipelines(self) -> list[dict[str, Any]]:
        data = await self._adapter.client.read("GET", "/crm/v3/pipelines/tickets") or {}
        return list(data.get("results", []))

    async def _priorities(self) -> set[str]:
        return {o["ref"] for o in await self._adapter.choices(PROPERTIES["priority_ref"])}

    async def _owner_ids(self) -> set[str]:
        return {str(owner["id"]) for owner in await _owners(self._adapter.client)}

    # ------------------------------------------------------------------ for the approver
    async def describe(self, changes: tuple[FieldChange, ...]) -> ChangeDisplay:
        client = await self._client()
        portal = await Portal.of(client)
        basis = self._basis(portal)
        why = basis.text if basis else f"NOT a test portal, account type {portal.account_type}"
        mode = self._adapter.settings.mode
        return ChangeDisplay(
            is_test_target=basis is not None,
            test_target_basis=basis.label if basis else None,
            system_id=portal.portal_id or None,
            status_states=await self._states(changes),
            system=f"HubSpot {mode}, portal {portal.portal_id}, {why}",
            staff_names=await self._names(client, changes),
        )

    async def _states(
        self, changes: tuple[FieldChange, ...]
    ) -> dict[str, Literal["open", "closed"]]:
        """Of every stage whose pipeline says it; the core shows any other one as not known."""
        if not any(change.field == "status_ref" for change in changes):
            return {}
        stages = [s for p in await self._pipelines() for s in p.get("stages", [])]
        found = [(str(stage["id"]), _state_of(stage)) for stage in stages]
        return {ref: state for ref, state in found if state is not None}

    @staticmethod
    async def _names(client: HubSpotClient, changes: tuple[FieldChange, ...]) -> dict[str, str]:
        pairs = [(c.old_value, c.new_value) for c in changes if c.field == "assigned_staff_ref"]
        people = {ref for pair in pairs for ref in pair if ref}
        if not people:
            return {}
        names = {
            str(o["id"]): " ".join(filter(None, (o.get("firstName"), o.get("lastName"))))
            for o in await _owners(client)
        }
        return {ref: names[ref] for ref in people if names.get(ref)}

    def _basis(self, portal: Portal) -> TestBasis | None:
        settings = self._adapter.settings
        if settings.mode == "emulator":
            return TestBasis("test_system:emulator", "test system")
        return portal.test_basis(settings.sandbox().portal_guard)

    async def _client(self) -> HubSpotClient:
        """The client with the token that may change tickets; it must belong to the portal that was
        read."""
        client, reading = self._changing(), self._adapter.client
        if client is not reading and await Portal.of(client) != await Portal.of(reading):
            raise AuthError("the token for changes belongs to another portal")
        return client

    # ------------------------------------------------------------------ change
    async def apply(
        self, request: MetadataChangeRequest, still_allowed: StillAllowed | None = None
    ) -> WriteResult:
        self._require_enabled(request)
        with before_the_write():
            client = await self._client()
            await self._check_test_target(client, request.test_only)
            # Both now, so that nothing stands between the last look and the PATCH: the check of
            # the portal and a wait for HubSpot's limit.
            await client.ensure_writable()
            await client.book_write()
            await self._last_look(client, request)
        if still_allowed is not None:
            still_allowed()
        await client.write_booked(  # exactly one request, never retried
            "PATCH",
            _path(request.ticket_id),
            json={"properties": {PROPERTIES[c.field]: c.new_value for c in request.changes}},
            correlation_id=request.correlation_id,
        )
        return await self._confirmed(request)

    def _require_enabled(self, request: MetadataChangeRequest) -> None:
        if not self.fields:
            raise CapabilityNotSupportedError("field changes are switched off")
        off = [c.field for c in request.changes if c.field not in self.fields]
        if off:
            raise ChangeNotPossibleError(*(f"field_not_enabled:{name}" for name in off))

    async def _check_test_target(self, client: HubSpotClient, test_only: bool) -> None:
        """A real portal is changed only if it is a test portal, whatever the core's settings say,
        until the owner decides otherwise."""
        checked = test_only or self._adapter.settings.mode != "emulator"
        if checked and self._basis(await Portal.of(client)) is None:
            raise ChangeNotPossibleError("not_a_test_target")

    async def _last_look(self, client: HubSpotClient, request: MetadataChangeRequest) -> None:
        ticket_id, expected = request.ticket_id, request.expected_version
        ticket = await _ticket(client, ticket_id)
        now = _values(ticket)
        if any(now[c.field] != c.old_value for c in request.changes):
            raise StaleContextError(expected, "another old value")
        if await self._unknown_targets(now, request.changes):
            raise ChangeNotPossibleError("target_not_available")
        version = mapper.version_of(await _ticket(client, ticket_id))
        if not await is_same_version(self._adapter, ticket_id, expected, version):
            raise StaleContextError(expected, version)
        if datetime.now(UTC) >= request.not_after:
            raise ChangeNotPossibleError("approval_expired")

    async def _confirmed(self, request: MetadataChangeRequest) -> WriteResult:
        cid = request.correlation_id
        try:
            ticket = await _ticket(self._adapter.client, request.ticket_id)
        except AdapterError as exc:
            raise SilentWriteFailureError(
                f"change sent but not confirmed: {type(exc).__name__} (correlation_id={cid})"
            ) from exc
        now = _values(ticket)
        if any(now[c.field] != c.new_value for c in request.changes):
            raise SilentWriteFailureError(
                f"change acknowledged but not visible (correlation_id={cid})"
            )
        log.info("hubspot ticket changed ticket=%s", request.ticket_id)
        return WriteResult(
            ok=True,
            ticket_id=request.ticket_id,
            correlation_id=cid,
            new_version=mapper.version_of(ticket),
        )


_STATES: Mapping[str, Literal["open", "closed"]] = {"OPEN": "open", "CLOSED": "closed"}


def _state_of(stage: Mapping[str, Any]) -> Literal["open", "closed"] | None:
    return _STATES.get(str((stage.get("metadata") or {}).get("ticketState") or "").upper())


def _path(ticket_id: str) -> str:
    return f"{TICKETS}/{quote(ticket_id, safe='')}"


async def _ticket(client: HubSpotClient, ticket_id: str) -> dict[str, Any]:
    names = ",".join(["hs_lastmodifieddate", *PROPERTIES.values()])
    return dict(await client.read("GET", _path(ticket_id), params={"properties": names}) or {})


def _values(ticket: Mapping[str, Any]) -> dict[MetadataField, str | None]:
    """HubSpot shows an empty property as ``null`` or as an empty text."""
    properties = ticket.get("properties") or {}
    return {field: str(properties.get(name) or "") or None for field, name in PROPERTIES.items()}


def _next_page(data: Mapping[str, Any]) -> Any:
    return ((data.get("paging") or {}).get("next") or {}).get("after")


async def _owners(client: HubSpotClient) -> list[dict[str, Any]]:
    """Active owners. More pages than ``MAX_PAGES`` are not read: the rest counts as unknown."""
    found: list[dict[str, Any]] = []
    params: dict[str, Any] = {"limit": OWNER_PAGE}
    for _ in range(MAX_PAGES):
        data = await client.read("GET", "/crm/v3/owners", params=params) or {}
        found += data.get("results") or []
        after = _next_page(data)
        if not after:
            break
        params["after"] = after
    return found
