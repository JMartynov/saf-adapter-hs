"""Deletes one object: read it, prove that it is the run's own, delete it, see that it is gone."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Collection
from dataclasses import dataclass
from typing import Literal, TypeVar

from saf_adapter_sdk import AdapterError, AuthError, ValidationAdapterError

from .manifest import Entry, Run
from .ownership import Gone, Ownership
from .portal import Portal
from .report import explain

DELETE_ATTEMPTS = 3
#: ``kept``: it is not proven ours, or it is still there. The problem is recorded.
Outcome = Literal["deleted", "gone", "kept"]
T = TypeVar("T")


@dataclass(frozen=True)
class Target:
    kind: str
    id: str
    #: Why it must not be deleted, ``None`` when it may. Raises ``Gone`` when it does not exist.
    objection: Callable[[], Awaitable[str | None]]

    @property
    def label(self) -> str:
        return f"{self.kind} {self.id}"


class Deleter:
    def __init__(self, portal: Portal, run: Run, *, later: bool = False) -> None:
        """``later``: a separate cleanup of an earlier run, not the run itself."""
        self.portal = portal
        self.run = run
        self.later = later
        self.owner = Ownership(portal, run.record)
        self.problems: list[str] = []
        self.notes: list[str] = []
        self.removed = 0
        self.gone = 0

    # ------------------------------------------------------------------ one step at a time
    async def attempt(self, what: str, action: Callable[[], Awaitable[None]]) -> None:
        """One failing part never stops the rest of the cleanup."""
        try:
            await action()
        except Exception as exc:
            self.problems.append(f"{what}: {explain(exc)}")

    async def attempts(self) -> AsyncIterator[int]:
        for attempt in range(self.portal.retry.attempts):
            if attempt:
                await self.pause()
            yield attempt

    async def pause(self) -> None:
        await asyncio.sleep(self.portal.retry.delay)

    async def look(self, what: str, action: Callable[[], Awaitable[T]]) -> T | None:
        """One of several looks; a failed one proves nothing and is only noted."""
        try:
            return await action()
        except Exception as exc:
            self.notes.append(f"looking for {what} again: {explain(exc)}")
            return None

    # ------------------------------------------------------------------ the run's own objects
    def target(self, entry: Entry, tickets: Collection[str] = ()) -> Target:
        return Target(entry.kind, entry.id, lambda: self.owner.objection(entry, tickets))

    async def proven(self, entry: Entry) -> bool:
        """The object exists and is the run's own; anything else is reported."""
        target = self.target(entry)
        try:
            return self._accepted(target, await self._objection(target))
        except Gone:
            self._was_gone(entry)
            return False

    def deleter(self, entry: Entry, tickets: Collection[str] = ()) -> Callable[[], Awaitable[None]]:
        async def delete() -> None:
            outcome = await self.delete(self.target(entry, tickets))
            if outcome == "deleted":
                self.run.deleted(entry)
                self.removed += 1
            elif outcome == "gone":
                self._was_gone(entry)

        return delete

    def _was_gone(self, entry: Entry) -> None:
        self.run.deleted(entry)
        self.gone += 1
        if not self.later:  # the run made it a moment ago
            self.problems.append(f"{entry.label} was gone before this cleanup deleted it")

    # ------------------------------------------------------------------ prove, delete, confirm
    def _accepted(self, target: Target, objection: str | None) -> bool:
        if objection is not None:
            self.problems.append(f"{target.label} was not deleted: {objection}")
        return objection is None

    async def _objection(self, target: Target) -> str | None:
        """A single "not found" may be a hiccup: only the second one, later, raises ``Gone``."""
        try:
            return await target.objection()
        except Gone:
            await self.pause()
            return await target.objection()

    async def delete(self, target: Target) -> Outcome:
        """The proof is repeated before each DELETE: the object may have changed meanwhile."""
        sent = False
        for attempt in range(1, DELETE_ATTEMPTS + 1):
            try:
                if not self._accepted(target, await self._objection(target)):
                    return "kept"
            except Gone:
                return "deleted" if sent else "gone"
            try:
                found = await self.portal.delete(target.kind, target.id)
                return await self._confirmed(target, "deleted" if found or sent else "gone")
            except AdapterError as exc:
                if (
                    isinstance(exc, AuthError | ValidationAdapterError)
                    or attempt == DELETE_ATTEMPTS
                ):
                    raise
            sent = True  # perhaps: its outcome is unknown
            await self.pause()
        raise AssertionError("unreachable")  # pragma: no cover

    async def _confirmed(self, target: Target, outcome: Outcome) -> Outcome:
        if outcome == "gone":
            await self.pause()  # the DELETE was the first "not found", the next look the second
        async for _ in self.attempts():
            if await self.portal.get(target.kind, target.id) is None:
                return outcome
        self.problems.append(f"{target.label} still exists after it was deleted")
        return "kept"
