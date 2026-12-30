"""Asks a test portal and the emulator the same questions and compares the answers.

The emulator imitates HubSpot from documents and single observations. This check shows where it is
wrong. Asked for only by name. It works on two marked tickets and one note of its own, which the
usual cleanup deletes. Every question is answered with facts that do not depend on ids or times.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from typing import Any

from saf_adapter_sdk import NotFoundError, ValidationAdapterError

from saf_adapter_hs.mapper import parse_time

from .checks import Context, with_cleanup, writes_possible
from .manifest import Kind, Run
from .portal import Portal
from .report import Abort, SmokeError
from .settings import close, connect

CHECK = "compare"
NOBODY = "999999999999999"  # real ids are shorter; the emulator starts at 1
MODIFIED = "hs_lastmodifieddate"
NUMBER = "hs_object_id"
SUBJECTS = {
    "first": 'Database connection: size "100%" & <b>Größe</b> 😀',
    "second": "Invoice question",
}
TEXT = "Synthetic comparison.\n\nSecond paragraph,  two spaces: a < b && c > d 'x' äöü 漢字."
NOTE = f"{TEXT} https://example.com/?a=1&b=2"
MILLISECONDS = 1000

Facts = dict[str, object]


@dataclass(frozen=True)
class Difference:
    """A difference that is known and accepted: what HubSpot answers, and why it may stay."""

    hubspot: object
    reason: str


#: (question, fact) → the difference. Empty until the first run against a test portal. An entry that
#: is not true any more fails the check, so the list cannot go stale.
KNOWN: dict[tuple[str, str], Difference] = {}
#: Open points that this check cannot settle, each with its reason.
NOT_COMPARED = {
    "a message and the version of the ticket": "these tests create no conversation thread",
    "merged tickets": "a merge cannot be undone, and the cleanup never deletes a merged ticket",
    "how late the search shows a change": "a time, not an answer; the emulator has no delay",
}


@dataclass
class Side:
    """One helpdesk with this run's own tickets."""

    portal: Portal
    run: Run
    tickets: dict[str, str] = field(default_factory=dict)

    def names(self, objects: Sequence[Mapping[str, Any]]) -> list[str]:
        """The run's own tickets among the objects, by name. Others are not named, only counted."""
        name_of = {number: name for name, number in self.tickets.items()}
        return sorted(name_of.get(str(o["id"]), "of somebody else") for o in objects)

    async def look_again(self, done: Callable[[], Awaitable[bool]]) -> bool:
        """Until ``done``, but not for ever."""
        for attempt in range(self.portal.retry.attempts):
            if attempt:
                await asyncio.sleep(self.portal.retry.delay)
            if await done():
                return True
        return False

    async def found(
        self, more: Sequence[Mapping[str, str]] = (), **body: object
    ) -> list[dict[str, Any]]:
        """This run's tickets that also match ``more``. How HubSpot splits the tag into words is not
        documented, so it is asked in three ways, as in the cleanup."""
        run_id = self.run.record.run_id
        groups = [
            {"filters": [_filter("subject", "CONTAINS_TOKEN", word), *more]}
            for word in (run_id, f"*{run_id}*", self.run.record.tag)
        ]
        asked = {"filterGroups": groups, "properties": [MODIFIED], "limit": 10, **body}
        return list((await self._search(asked)).get("results") or [])

    async def _search(self, body: Mapping[str, object]) -> dict[str, Any]:
        path = "/crm/v3/objects/tickets/search"
        return dict(await self.portal.client.read("POST", path, json=body))

    async def is_refused(self, body: Mapping[str, object]) -> bool:
        try:
            await self._search(body)
        except ValidationAdapterError:
            return True
        return False


def _filter(name: str, operator: str, value: str) -> dict[str, str]:
    return {"propertyName": name, "operator": operator, "value": value}


# ------------------------------------------------------------------ the questions


async def _tickets(side: Side) -> Facts:
    """Creates the two tickets. All other questions need them."""
    mapping = side.portal.backend.sandbox.pipeline_mapping
    tag, facts = side.run.record.tag, Facts()
    for name, subject in SUBJECTS.items():
        sent = {"subject": f"{tag} {subject}", "content": TEXT, "hs_ticket_priority": "LOW"}
        stage = {
            "hs_pipeline": mapping.default_pipeline_id,
            "hs_pipeline_stage": mapping.default_stage_id,
        }
        number = await side.portal.create(side.run, "tickets", {**sent, **stage}, {})
        side.tickets[name] = number
        stored = await side.portal.get("tickets", number, tuple(sent))
        for field_name in sent:
            value = ((stored or {}).get("properties") or {}).get(field_name)
            facts[f"{field_name} of the {name}"] = _without_run(side, value)
    return facts


def _without_run(side: Side, value: object) -> object:
    return value.replace(side.run.record.run_id, "<run>") if isinstance(value, str) else value


async def _words(side: Side) -> Facts:
    async def both() -> bool:
        return side.names(await side.found()) == ["first", "second"]

    if not await side.look_again(both):
        raise SmokeError("the search does not show both tickets yet; run it again later")
    queries = {
        "two words": "database connection",
        "two words in another order": "connection database",
        "upper case": "DATABASE",
        "the beginning of a word": "datab",
        "the middle of a word": "tabase",
        "one of two words is missing": "database zebra",
        "a word with an umlaut": "größe",
        "special characters": 'database: "100%" & <b>',
        "a word of the description": "paragraph",
    }
    return {name: side.names(await side.found(query=text)) for name, text in queries.items()}


async def _order(side: Side) -> Facts:
    """What the list of changed tickets relies on: numbers are compared as numbers, and the exact
    millisecond of a change finds the ticket."""
    by_number = [{"propertyName": NUMBER, "direction": "ASCENDING"}]
    listed = [int(o["id"]) for o in await side.found(sorts=by_number)]
    low, high = min(listed), max(listed)
    after = await side.found([_filter(NUMBER, "GT", str(low))], sorts=by_number)

    async def exact() -> bool:
        """Again when the ticket changed between the two searches."""
        changed = (await side.found())[0]
        moment = round(parse_time(changed["properties"][MODIFIED]).timestamp() * MILLISECONDS)
        limits = [_filter(MODIFIED, operator, str(moment)) for operator in ("GTE", "LTE")]
        return changed["id"] in {o["id"] for o in await side.found(limits)}

    return {
        "sorted by number": listed == sorted(listed),
        "only higher numbers": [int(o["id"]) for o in after] == [high],
        "found by the moment of its change": await side.look_again(exact),
    }


async def _limits(side: Side) -> Facts:
    """Each pair: the highest allowed value and one more. No request can match a ticket."""

    def groups(*sizes: int) -> list[object]:
        numbers = iter(range(1, 100))
        return [
            {"filters": [_filter(NUMBER, "LT", str(next(numbers))) for _ in range(size)]}
            for size in sizes
        ]

    def body(*sizes: int, **more: object) -> dict[str, object]:
        return {"filterGroups": groups(*sizes), "properties": [NUMBER], "limit": 1, **more}

    sort = {"propertyName": "createdate", "direction": "ASCENDING"}
    asked = {
        "200 results": body(1, limit=200),
        "201 results": body(1, limit=201),
        "5 filter groups": body(1, 1, 1, 1, 1),
        "6 filter groups": body(1, 1, 1, 1, 1, 1),
        "6 filters in a group": body(6),
        "7 filters in a group": body(7),
        "18 filters": body(6, 6, 6),
        "19 filters": body(6, 6, 6, 1),
        "2 sort rules": body(1, sorts=[sort, {**sort, "propertyName": NUMBER}]),
        "result 10,000": body(1, after="9999"),
        "result 10,001": body(1, after="10000"),
        "3,000 characters": body(1, query="z" * 3000),
        "3,001 characters": body(1, query="z" * 3001),
        "an unknown operator": {
            **body(1),
            "filterGroups": [{"filters": [_filter(NUMBER, "NO_SUCH", "1")]}],
        },
    }
    return {
        name: "refused" if await side.is_refused(sent) else "answered"
        for name, sent in asked.items()
    }


async def _missing(side: Side) -> Facts:
    """A ticket that does not exist, alone and in a list, and an unknown property."""
    client, first = side.portal.client, side.tickets["first"]
    many = {"inputs": [{"id": first}, {"id": NOBODY}], "properties": ["subject"]}
    listed = await client.read("POST", "/crm/v3/objects/tickets/batch/read", json=many)
    unknown = "saf_no_such_property"
    shown = await side.portal.get("tickets", first, ("subject", unknown))
    try:
        await client.read("GET", f"/crm/v3/objects/tickets/{NOBODY}")
        alone = "answered"
    except NotFoundError:
        alone = "not found"
    except ValidationAdapterError:
        alone = "refused"
    return {
        "a ticket that does not exist": alone,
        "the same in a list": side.names(listed.get("results") or []),
        "an unknown property is named": unknown in ((shown or {}).get("properties") or {}),
    }


async def _refused(side: Side) -> Facts:
    """Records that HubSpot should refuse. One that it takes is in the manifest like any other."""
    record = side.run.record
    mapping = side.portal.backend.sandbox.pipeline_mapping
    ticket = {"subject": f"{record.tag} Refused", "hs_pipeline": mapping.default_pipeline_id}
    staged = {**ticket, "hs_pipeline_stage": mapping.default_stage_id}
    address = record.email.removesuffix(".com") + ".test"
    asked: dict[str, tuple[Kind, dict[str, str]]] = {
        "a ticket without a stage": ("tickets", ticket),
        "a ticket with an unknown property": ("tickets", {**staged, "saf_no_such_property": "x"}),
        "an address under .test": ("contacts", {"email": address}),
    }
    facts = Facts()
    for name, (kind, properties) in asked.items():
        try:
            await side.portal.create(side.run, kind, properties, {})
            facts[name] = "accepted"
        except ValidationAdapterError as exc:
            is_named = "INVALID_EMAIL" in str(exc)
            facts[name] = "refused, INVALID_EMAIL" if is_named else "refused"
    return facts


async def _note(side: Side) -> Facts:
    """The check before each write relies on the first fact: a note changes the version."""
    ticket = side.tickets["first"]
    before = await _settled_version(side, ticket)
    note = await side.portal.add_note(side.run, ticket, NOTE)

    async def changed() -> bool:
        return await side.portal.adapter.get_ticket_version(ticket) != before

    has_changed = await side.look_again(changed)
    stored = await side.portal.get("notes", note, ("hs_note_body",))
    body = ((stored or {}).get("properties") or {}).get("hs_note_body")
    return {
        "it changes the version of the ticket": has_changed,
        "text as stored": _without_run(side, body),
        "the ticket names it": note in await side.portal.linked("tickets", ticket, "notes"),
    }


async def _settled_version(side: Side, ticket: str) -> str:
    """HubSpot may still work on a new ticket. Its change must not be taken for that of the note."""
    seen: list[str] = []
    quiet = side.portal.retry.quiet

    async def is_quiet() -> bool:
        seen.append(await side.portal.adapter.get_ticket_version(ticket))
        return len(seen) >= quiet and len(set(seen[-quiet:])) == 1

    if not await side.look_again(is_quiet):
        raise SmokeError("the new ticket keeps changing, so the effect of a note is not visible")
    return seen[-1]


Question = Callable[[Side], Awaitable[Facts]]
#: In this order: the note comes last, because it changes a ticket.
QUESTIONS: dict[str, Question] = {
    "ticket as stored": _tickets,
    "search with words": _words,
    "search by number and time": _order,
    "limits of the search": _limits,
    "what does not exist": _missing,
    "refused records": _refused,
    "internal note": _note,
}


# ------------------------------------------------------------------ the comparison


async def check_compare(ctx: Context) -> None:
    if not ctx.options.live:
        ctx.report.skipped(CHECK, "all questions", "needs a test portal: --backend live")
        return
    for name, reason in NOT_COMPARED.items():
        ctx.report.skipped(CHECK, name, reason)
    if not await writes_possible(ctx, CHECK, "all questions"):
        return
    with suppress(Abort):
        with ctx.report.step(CHECK, "answers of the emulator"):
            expected = await emulator_answers(ctx)
        await with_cleanup(ctx, CHECK, lambda run: _compare(ctx, run, expected))


async def connect_emulator(ctx: Context) -> Portal:
    """A new, empty emulator, not a database that another check uses."""
    work = ctx.options.work / "compare"
    work.mkdir()
    options = replace(ctx.options, backend="emulator", work=work, state=work / "state")
    return await connect(options, None)


async def emulator_answers(ctx: Context) -> dict[str, Facts]:
    portal = await connect_emulator(ctx)
    try:
        run = Run.start(ctx.options.work / "compare" / "state", "emulator", portal.portal_id)
        side = Side(portal, run)
        return {name: await question(side) for name, question in QUESTIONS.items()}
    finally:
        await close(portal.backend)


async def _compare(ctx: Context, run: Run, expected: Mapping[str, Facts]) -> None:
    side = Side(ctx.portal, run)
    for name, question in QUESTIONS.items():
        try:
            with ctx.report.step(CHECK, name) as detail:
                detail.text = judge(name, await question(side), expected[name])
        except Abort:
            if len(side.tickets) < len(SUBJECTS):
                raise  # without the tickets nothing else can be asked


def judge(name: str, hubspot: Facts, emulator: Facts) -> str:
    """The text for a PASS; raises when the emulator is wrong or the list of differences is."""
    problems, accepted = [], []
    for fact, answer in hubspot.items():
        known = KNOWN.get((name, fact))
        if answer == emulator[fact]:
            if known is not None:
                problems.append(f"{fact}: no longer different, remove it from KNOWN")
        elif known is not None and answer == known.hubspot:
            accepted.append(f"{fact} ({known.reason})")
        else:
            problems.append(f"{fact}: {_two(answer, emulator[fact])}")
    if problems:
        raise SmokeError("; ".join(problems))
    text = f"{len(hubspot) - len(accepted)} answers are the same"
    return f"{text}; known differences: {', '.join(accepted)}" if accepted else text


def _two(hubspot: object, emulator: object) -> str:
    """Both answers; long texts only from shortly before the first difference."""
    texts = [str(hubspot), str(emulator)]
    pairs = enumerate(zip(*texts, strict=False))
    start = next((i for i, (a, b) in pairs if a != b), min(map(len, texts)))
    cut = max(0, start - 20)
    left, right = (repr(text[cut : cut + 80]) for text in texts)
    return f"HubSpot {left}, emulator {right}"
