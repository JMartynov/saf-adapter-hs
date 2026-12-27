"""The record of what one run created in HubSpot: the only thing cleanup may delete from.

``pending`` is written before a create is sent and removed when its id is known (or HubSpot
clearly refused it), so a create with an unknown outcome is never forgotten.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from saf_adapter_hs.emulator.fixtures import autotest_prefix, tag

Backend = Literal["emulator", "live"]
Kind = Literal["notes", "tickets", "contacts", "companies"]
#: Reserved (RFC 2606) and without mail service. HubSpot refuses addresses under ``.test``.
TEST_DOMAIN = "example.com"
FILE_NAME = "smoke_manifest_{}.json"
#: A later cleanup may take a create this old as "never happened" when HubSpot shows nothing of it:
#: the request is long over and the search index has caught up.
SETTLED_AFTER = timedelta(minutes=10)


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Kind
    id: str = Field(pattern=r"^\d+$")
    created_at: datetime | None = None
    #: This computer's time when the id became known (``created_at`` is HubSpot's clock).
    recorded_at: datetime | None = None
    deleted: bool = False

    @property
    def label(self) -> str:
        return f"{self.kind} {self.id}"


class Pending(BaseModel):
    """A create that was sent (or is about to be) and whose outcome is not known."""

    model_config = ConfigDict(extra="forbid")

    kind: Kind
    since: datetime

    def settled(self) -> bool:
        return datetime.now(UTC) - self.since > SETTLED_AFTER


class RunRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Letters and digits only: HubSpot's search then sees the id as one word.
    run_id: str = Field(pattern=r"^smoke[0-9a-z]{8,40}$")
    backend: Backend
    portal_id: str
    started_at: datetime
    objects: list[Entry] = Field(default_factory=list)
    pending: list[Pending] = Field(default_factory=list)
    #: Correlation ids that the MCP server gives notes on this run's tickets.
    markers: list[Annotated[str, Field(pattern=r"^saf-[0-9a-f]{16,64}$")]] = Field(
        default_factory=list
    )
    #: Markers with a suffix, exactly as the run's own MCP server database lists them.
    server_markers: list[str] = Field(default_factory=list)
    #: Companies somebody else (HubSpot itself, a person) added for the test contact. Reported
    #: until they are gone; deleted only if ``Companies.objection`` finds none.
    others: list[Annotated[str, Field(pattern=r"^\d+$")]] = Field(default_factory=list)
    clean: bool = False

    @model_validator(mode="after")
    def _clean_means_empty(self) -> RunRecord:
        if self.clean and not self.nothing_left():
            raise ValueError("clean, but something is left")
        return self

    @property
    def tag(self) -> str:
        return tag(self.run_id)

    @property
    def email(self) -> str:
        return f"{autotest_prefix(self.run_id)}customer@{self.domain}"

    @property
    def domain(self) -> str:
        """This run's own domain: no other record in the portal has it."""
        return f"{self.run_id}.{TEST_DOMAIN}"

    def left(self, kind: Kind | None = None) -> list[Entry]:
        return [e for e in self.objects if not e.deleted and kind in (None, e.kind)]

    def lists(self, kind: Kind, object_id: str) -> bool:
        return any((e.kind, e.id) == (kind, object_id) for e in self.objects)

    def nothing_left(self) -> bool:
        return not any((self.left(), self.pending, self.others))

    def waits_for(self, kind: Kind) -> list[Pending]:
        return [p for p in self.pending if p.kind == kind]


class Run:
    """A :class:`RunRecord` and its file; every change is on disk before the next step."""

    def __init__(self, path: Path, record: RunRecord) -> None:
        self.path = path
        self.record = record

    @classmethod
    def start(cls, state: Path, backend: Backend, portal_id: str) -> Run:
        now = datetime.now(UTC)
        run_id = f"smoke{now:%Y%m%d%H%M%S}{secrets.token_hex(6)}"
        record = RunRecord(run_id=run_id, backend=backend, portal_id=portal_id, started_at=now)
        run = cls(state / FILE_NAME.format(run_id), record)
        run.save()
        return run

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(self.record.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def expect(self, kind: Kind) -> None:
        self.record.pending.append(Pending(kind=kind, since=datetime.now(UTC)))
        self.save()

    def not_created(self, kind: Kind) -> None:
        """One create of this kind is known not to have happened (or its id is known now)."""
        for waiting in self.record.waits_for(kind)[:1]:
            self.record.pending.remove(waiting)
        self.save()

    def created(self, kind: Kind, object_id: str, created_at: datetime | None = None) -> None:
        """Records a new object; one that is listed already changes nothing."""
        if self.record.lists(kind, object_id):
            return
        now = datetime.now(UTC)
        entry = Entry(kind=kind, id=object_id, created_at=created_at, recorded_at=now)
        self.record.objects.append(entry)
        self.not_created(kind)

    def expect_marker(self, correlation_id: str) -> None:
        if correlation_id not in self.record.markers:
            self.record.markers.append(correlation_id)
            self.save()

    def server_wrote(self, markers: Iterable[str]) -> None:
        self.record.server_markers = sorted({*self.record.server_markers, *markers})
        self.save()

    def not_added(self, company_id: str) -> None:
        """A company in ``others`` is gone."""
        self.record.others.remove(company_id)
        self.save()

    def added_by_others(self, company_id: str) -> None:
        if company_id not in self.record.others:
            self.record.others.append(company_id)
            self.save()

    def deleted(self, entry: Entry) -> None:
        entry.deleted = True
        self.save()


def unfinished_runs(state: Path) -> tuple[list[Run], list[Path]]:
    """Runs whose cleanup did not finish, and manifest files that cannot be read."""
    runs: list[Run] = []
    damaged: list[Path] = []
    for path in sorted(state.glob(FILE_NAME.format("*"))):
        try:
            record = RunRecord.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValidationError):
            damaged.append(path)
            continue
        if path.name != FILE_NAME.format(record.run_id):  # a copy or a renamed file
            damaged.append(path)
        elif not record.clean:
            runs.append(Run(path, record))
    return runs, damaged
