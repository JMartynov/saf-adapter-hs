"""Leaves no garbage and touches nothing else.

Only objects in the run's manifest are deleted, and each one only after it was read and proven to
be the run's own (``Ownership.objection``). Two things are added to the manifest first: an object
of a create with an unknown outcome, found by the run's exact tag or address, and a note with a
marker of the run on a proven ticket of the run. More finds than open creates are all left alone.

What could hide a leftover is kept until it is resolved: a ticket while its notes are not all
known and gone, a contact while its company links could not be read. A company that the run did
not create is deleted only if HubSpot surely added it for this run (``Companies.objection``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from .companies import AddedCompany, Companies
from .counting import at_most, check_notes
from .deleting import Deleter, Target
from .manifest import Entry, Kind, Run
from .ownership import TAGGED
from .portal import NoteView, Portal, created_at
from .report import SmokeError

LATER = "A company that HubSpot adds only after this cannot be excluded."
#: The notes of each ticket.
Notes = dict[str, list[NoteView]]


class Cleaner(Deleter):
    def __init__(self, portal: Portal, run: Run, *, later: bool = False) -> None:
        super().__init__(portal, run, later=later)
        self.companies = Companies(portal, run.record)

    async def clean(self) -> list[str]:
        """Problems that may leave something in HubSpot; empty when none was found."""
        record = self.run.record
        if any((record.objects, record.pending, record.others)):
            await self._clean_all()
        record.clean = not self.problems and record.nothing_left()
        self.run.save()
        return self.problems

    async def _clean_all(self) -> None:
        record = self.run.record
        await self.attempt("search for unconfirmed objects", self._find_unconfirmed)
        await self.attempt("tickets and notes", self._clean_tickets)
        for contact in record.left("contacts"):
            await self.attempt(f"delete {contact.label}", self._contact_cleaner(contact))
        for company in record.left("companies"):
            await self.attempt(f"delete {company.label}", self.deleter(company))
        await self.attempt("final search for the run's tag", self._final_search)
        await self.attempt("companies added by others", self._clean_others)
        self._report_pending()

    # ------------------------------------------------------------------ creates without an answer
    async def check_search(self) -> None:
        """The cleanup's search can see this run's tickets; else "nothing found" proves nothing."""
        wanted = {e.id for e in self.run.record.left("tickets")}
        async for _ in self.attempts():
            if wanted <= {str(o["id"]) for o in await self.owner.tagged("tickets")}:
                return
        raise SmokeError("HubSpot's search does not find this run's tickets by their tag")

    async def _find_unconfirmed(self) -> None:
        for kind in TAGGED:
            if self.run.record.waits_for(kind):
                await self.attempt(f"search for {kind}", self._finder(kind))

    def _finder(self, kind: Kind) -> Callable[[], Awaitable[None]]:
        async def find() -> None:
            found = await self._stable_search(kind)
            self._check_number(kind, list(found))
            for object_id, obj in found.items():
                self.run.created(kind, object_id, created_at(obj))
            self._settle(kind)

        return find

    async def _stable_search(self, kind: Kind) -> dict[str, dict[str, Any]]:
        """Unlisted objects with the run's tag, once several looks in a row show the same ones."""
        found: dict[str, dict[str, Any]] | None = None
        same = 0
        async for _ in self.attempts():
            seen = await self.look(kind, lambda: self._unlisted(kind))
            if seen is None:
                continue
            same = same + 1 if found is not None and seen.keys() == found.keys() else 1
            found = seen
            if found and same >= self.portal.retry.quiet:
                break
        if found is None:
            raise SmokeError("no search succeeded")
        return found

    async def _unlisted(self, kind: Kind) -> dict[str, dict[str, Any]]:
        tagged = {str(o["id"]): o for o in await self.owner.tagged(kind)}
        return {i: o for i, o in tagged.items() if not self.run.record.lists(kind, i)}

    def _check_number(self, kind: Kind, found: list[str]) -> None:
        at_most(len(self.run.record.waits_for(kind)), kind, found)

    def _settle(self, kind: Kind) -> None:
        """After complete lookups that found nothing. Never in the run that sent the create."""
        for waiting in self.run.record.waits_for(kind):
            if self.later and waiting.settled():
                self.run.not_created(kind)

    def _report_pending(self) -> None:
        for waiting in self.run.record.pending:
            text = f"a create of {waiting.kind} had no clear outcome and nothing was found"
            if waiting.kind == "notes" and not self.run.record.left("tickets"):
                text += "; its ticket is gone, so look for the note in HubSpot by hand"
            self.problems.append(text)

    # ------------------------------------------------------------------ tickets with their notes
    async def _clean_tickets(self) -> None:
        tickets = [e for e in self.run.record.left("tickets") if await self.proven(e)]
        ids = [e.id for e in tickets]
        foreign = await self._foreign_notes(ids) if ids else {}
        for note in self.run.record.left("notes"):
            await self.attempt(f"delete {note.label}", self.deleter(note, ids))
        for entry in tickets:
            reason = self._must_stay(foreign[entry.id])
            if reason is None:
                await self.attempt(f"delete {entry.label}", self.deleter(entry))
            else:
                self.problems.append(f"{entry.label} is kept: {reason}")

    def _must_stay(self, foreign: list[str]) -> str | None:
        """A ticket is the only way to its notes, so it goes last."""
        if foreign:
            return f"notes {', '.join(foreign)} on it were written by someone else"
        if self.run.record.waits_for("notes"):
            return "a note with an unknown outcome may still appear on it"
        return "not every note is deleted" if self.run.record.left("notes") else None

    async def _foreign_notes(self, tickets: list[str]) -> dict[str, list[str]]:
        """Other people's notes per ticket; the run's own ones are recorded on the way.

        Raises ``SmokeError`` when no look at all the tickets succeeded."""
        notes = await self._notes_on(tickets)
        check_notes(self.run.record, [n for f in notes.values() for n in f if self.owner.wrote(n)])
        for note_id in self._unlisted_own(notes):
            self.run.created("notes", note_id)
        if len(tickets) == sum(e.kind == "tickets" for e in self.run.record.objects):
            self._settle("notes")  # every ticket of the run was looked at
        return {t: [n.id for n in found if not self.owner.wrote(n)] for t, found in notes.items()}

    async def _notes_on(self, tickets: list[str]) -> Notes:
        async def read() -> Notes:
            return {ticket: await self.portal.notes(ticket) for ticket in tickets}

        notes: Notes | None = None
        async for _ in self.attempts():
            notes = await self.look("notes", read) or notes
            if notes is not None and self._as_expected(notes):
                break
        if notes is None:
            raise SmokeError("their notes could not be read, so the tickets are kept")
        return notes

    def _as_expected(self, notes: Notes) -> bool:
        return len(self._unlisted_own(notes)) >= len(self.run.record.waits_for("notes"))

    def _unlisted_own(self, notes: Notes) -> list[str]:
        own = {n.id for found in notes.values() for n in found if self.owner.wrote(n)}
        return sorted(i for i in own if not self.run.record.lists("notes", i))

    # ------------------------------------------------------------------ contacts and companies
    def _contact_cleaner(self, contact: Entry) -> Callable[[], Awaitable[None]]:
        async def clean() -> None:
            if not await self.proven(contact):
                return
            await self._watch_companies(contact)
            await self.deleter(contact)()

        return clean

    async def _watch_companies(self, contact: Entry) -> None:
        """HubSpot adds a company with a delay: several successful looks are needed, the last one
        at least ``watch`` seconds after the contact was created."""
        until = (contact.recorded_at or datetime.now(UTC)) + timedelta(
            seconds=self.portal.retry.watch
        )
        looks = 0
        async for _ in self.attempts():
            late = datetime.now(UTC) >= until
            found = await self.look("companies", lambda: self.companies.linked_to(contact))
            if found is None:
                continue
            self._note_companies(found)
            looks += 1
            if late and looks >= self.portal.retry.quiet:
                return
        raise SmokeError("its company links could not be read long enough, so it is kept")

    def _note_companies(self, found: list[AddedCompany]) -> None:
        for company in found:
            self._note_company(company)

    def _note_company(self, company: AddedCompany) -> None:
        text = f"companies {company.id} was not created by this test (source: {company.source})"
        if company.older and not company.run_domain:
            text += "; it is older than the test contact and is left alone"
        else:
            self.run.added_by_others(company.id)
        if text not in self.notes:
            self.notes.append(text)

    async def _clean_others(self) -> None:
        for company_id in list(self.run.record.others):
            await self.attempt(f"companies {company_id}", self._other_cleaner(company_id))

    def _other_cleaner(self, company_id: str) -> Callable[[], Awaitable[None]]:
        target = Target("companies", company_id, lambda: self.companies.objection(company_id))

        async def clean() -> None:
            outcome = await self.delete(target)
            if outcome == "kept":
                self.problems.append(
                    f"companies {company_id} was added for the test contact by HubSpot or a "
                    "person; check it by hand"
                )
                return
            self.run.not_added(company_id)
            if outcome == "deleted":
                self.removed += 1
                self.notes.append(f"companies {company_id}: added by HubSpot itself, deleted")

        return clean

    async def _final_search(self) -> None:
        """Several looks in a row must find nothing: one empty answer may be a lagging index."""
        quiet = 0
        shown: set[tuple[Kind, str]] | None = None
        async for _ in self.attempts():
            found = await self.look("leftovers", self._leftovers)
            if found is None:
                continue
            shown = found
            quiet = 0 if shown else quiet + 1
            if quiet == self.portal.retry.quiet:
                return
        if not shown:
            raise SmokeError("too few searches succeeded; run cleanup later")
        await self._report_shown(shown)

    async def _leftovers(self) -> set[tuple[Kind, str]]:
        self._note_companies(await self.companies.of_the_domain())
        return set(await self.owner.listed()) - {(e.kind, e.id) for e in self.run.record.left()}

    async def _report_shown(self, shown: set[tuple[Kind, str]]) -> None:
        alive = [f"{k} {i}" for k, i in sorted(shown) if await self.portal.get(k, i) is not None]
        if alive:
            self.problems.append(f"still in HubSpot after cleanup: {', '.join(alive)}")
        else:
            self.problems.append("HubSpot's search still lists deleted objects; run cleanup later")
