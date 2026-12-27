"""Which objects in HubSpot belong to a run, by its exact tag, address and note markers.

A manifest entry alone is never proof: the file may be damaged, edited or from somewhere else,
and HubSpot answers for a merged record under its old id.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from typing import Any

from .manifest import Entry, Kind, RunRecord
from .portal import Filter, NoteView, Portal, note_marker

TAGGED: tuple[Kind, ...] = ("tickets", "contacts", "companies")
#: The property that carries the proof, per kind.
PROOF: Mapping[Kind, str] = {
    "tickets": "subject",
    "contacts": "email",
    "companies": "name",
    "notes": "hs_note_body",
}
#: The MCP server's warning note, its plan for a metadata change (with a warning of its own) and its
#: hand-over to a human have a marker of their own; that of a hand-over ends in a hash of its text,
#: and in ``.part`` when the note does not show all of it. Only these exact forms: anything else is
#: somebody else's note and stays. The form alone is no proof either: see ``Ownership.wrote``.
#: The core exports no rule for them; ``test_smoke_server_markers`` compares with the real server.
SERVER_SUFFIX = re.compile(r"(\.warn|\.plan(\.warn)?|\.hitl\.[a-z-]+(\.[0-9a-f]{16}(\.part)?)?)$")
MERGED = "hs_merged_object_ids"


class Gone(Exception):
    """The object does not exist (any more)."""


class Ownership:
    def __init__(self, portal: Portal, record: RunRecord) -> None:
        self.portal = portal
        self.record = record

    # ------------------------------------------------------------------ is it ours
    def _carries_proof(self, kind: Kind, obj: Mapping[str, Any]) -> bool:
        value = str(obj["properties"].get(PROOF[kind]) or "")
        if kind == "contacts":
            return value == self.record.email
        if kind == "notes":
            return self.wrote(NoteView(str(obj["id"]), value))
        return value.startswith(self.record.tag)

    def wrote(self, note: NoteView) -> bool:
        """The run's own marker, or one that the MCP server gives a note on the run's tickets; with
        a suffix only if the server's own database listed exactly this marker (issue #40)."""
        marker, record = note.correlation_id, self.record
        if marker == note_marker(record.run_id) or marker in record.markers:
            return True
        return marker in record.server_markers and SERVER_SUFFIX.sub("", marker) in record.markers

    async def objection(self, entry: Entry, tickets: Collection[str] = ()) -> str | None:
        """Why an existing object must not be deleted; ``None`` when it is proven ours.

        ``tickets``: ids of the run's tickets that passed this check; a note must hang on them
        and on no other ticket. Raises ``Gone`` when the object does not exist.
        """
        obj = await self.portal.get(entry.kind, entry.id, (PROOF[entry.kind], MERGED))
        if obj is None:
            raise Gone(entry.label)
        if str(obj.get("id")) != entry.id or obj["properties"].get(MERGED):
            return "it was merged with another record"
        if not self._carries_proof(entry.kind, obj):
            return "it does not carry this run's tag"
        if entry.kind == "notes":
            note = NoteView(entry.id, str(obj["properties"][PROOF["notes"]]))
            return await self._ticket_objection(note, tickets)
        return None

    async def _ticket_objection(self, note: NoteView, tickets: Collection[str]) -> str | None:
        linked = set(await self.portal.linked("notes", note.id, "tickets"))
        if not linked and note.correlation_id == note_marker(self.record.run_id):
            return None  # its ticket was deleted by hand; nobody else writes this marker
        return None if linked and linked <= set(tickets) else "it is not on a ticket of this run"

    # ------------------------------------------------------------------ searches
    async def tagged(self, kind: Kind) -> list[dict[str, Any]]:
        """Objects that carry this run's tag or address, compared exactly."""
        prop = PROOF[kind]
        if kind == "contacts":
            where = Filter(prop, "EQ", (self.record.email,))
        else:
            # How HubSpot splits "[AUTOTEST:<id>]" into words is not documented: ask in three ways
            run_id = self.record.run_id
            where = Filter(prop, "CONTAINS_TOKEN", (run_id, f"*{run_id}*", self.record.tag))
        found = await self.portal.search(kind, where, (prop,))
        return [o for o in found if self._carries_proof(kind, o)]

    async def listed(self) -> list[tuple[Kind, str]]:
        """Every tagged object HubSpot's search still shows."""
        return [(kind, str(o["id"])) for kind in TAGGED for o in await self.tagged(kind)]
