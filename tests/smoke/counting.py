"""More objects with the run's mark than the run can have made: somebody copied one."""

from __future__ import annotations

from collections.abc import Iterable

from .manifest import Kind, RunRecord
from .portal import NoteView, note_marker
from .report import SmokeError


def at_most(possible: int, kind: Kind, found: list[str]) -> None:
    """At least one is not the run's own, and none says which: all are left alone."""
    if len(found) > possible:
        raise SmokeError(
            f"{kind} {', '.join(found)} carry this run's mark, but only {possible} of them can "
            "be its own; none is deleted, check them by hand"
        )


def check_notes(record: RunRecord, notes: Iterable[NoteView]) -> None:
    """The MCP server writes at most one note per marker; a normal note and a warning note have
    different markers, so both can be the run's own."""
    by_marker: dict[str, set[str]] = {}
    for note in notes:
        by_marker.setdefault(note.correlation_id, set()).add(note.id)
    for marker, ids in by_marker.items():
        at_most(_possible(record, marker, ids), "notes", sorted(ids))


def _possible(record: RunRecord, marker: str, ids: set[str]) -> int:
    if marker != note_marker(record.run_id):
        return 1
    listed = sum(record.lists("notes", i) for i in ids)
    return listed + len(record.waits_for("notes"))
