"""Deterministic in-process HubSpot CRM v3 emulator.

Served through ``httpx.MockTransport``: the adapter's own HTTP code runs unchanged. State lives in
SQLite (``:memory:`` or a file given as ``data_db``), so a run can be inspected afterwards.
Only the endpoints the adapter and the sim backend use are implemented.

Faults (run-wide or per ticket): ``write_timeout_after_commit``, ``silent_200_no_persist``,
``occ_version_bump`` (a human edit right before the next
note write), ``rate_limit`` / ``rate_limit_429`` (persistent 429), ``server_error_5xx``
(one 503 on reads), ``search_index_lag`` (search sees nothing), ``write_error_500`` (writes fail
with 500, used for partial-seed tests; ``write_error_500_after:<n>`` fails from the n-th create).
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx

from ..config import EmulatorSettings
from ..connection import EmulatorTransport
from ..mapper import HISTORY_FIELDS
from ..recalculated import CALCULATED, TOPICS
from ..rights import missing_right
from .conversations import Conversations
from .search import MAX_RESULTS, TEXTS, SearchRefusedError, search

OBJECT_TYPES = ("tickets", "notes", "emails", "contacts", "companies", "deals")
_ROUTES: list[tuple[str, re.Pattern[str]]] = [
    ("account", re.compile(r"^/account-info/v3/details$")),
    ("pipelines", re.compile(r"^/crm/v3/pipelines/tickets$")),
    ("properties", re.compile(r"^/crm/v3/properties/tickets$")),
    ("property", re.compile(r"^/crm/v3/properties/tickets/(?P<id>[a-z0-9_]+)$")),
    ("owners", re.compile(r"^/crm/v3/owners/?$")),
    ("threads", re.compile(r"^/conversations/v3/conversations/threads$")),
    ("actor", re.compile(r"^/conversations/v3/conversations/actors/(?P<id>[^/]+)$")),
    ("messages", re.compile(r"^/conversations/v3/conversations/threads/(?P<id>[^/]+)/messages$")),
    ("file", re.compile(r"^/files/v3/files/(?P<id>\d+)$")),
    ("download", re.compile(r"^/files/v3/files/(?P<id>\d+)/download$")),
    ("hosted", re.compile(r"^/hubfs/(?P<id>\d+)$")),
    (
        "original",
        re.compile(
            r"^/conversations/v3/conversations/threads/(?P<id>[^/]+)"
            r"/messages/(?P<message>[^/]+)/original-content$"
        ),
    ),
    ("gdpr", re.compile(r"^/crm/v3/objects/contacts/gdpr-delete$")),
    (
        "associations",
        re.compile(r"^/crm/objects/2026-09/(?P<type>\w+)/(?P<id>\d+)/associations/(?P<to>\w+)$"),
    ),
    ("search", re.compile(r"^/crm/v3/objects/(?P<type>\w+)/search$")),
    ("batch_read", re.compile(r"^/crm/v3/objects/(?P<type>\w+)/batch/read$")),
    ("batch_archive", re.compile(r"^/crm/v3/objects/(?P<type>\w+)/batch/archive$")),
    ("object", re.compile(r"^/crm/v3/objects/(?P<type>\w+)/(?P<id>\d+)$")),
    ("collection", re.compile(r"^/crm/v3/objects/(?P<type>\w+)$")),
]
_SCHEMA = """
CREATE TABLE IF NOT EXISTS objects (
    id INTEGER PRIMARY KEY AUTOINCREMENT, type TEXT NOT NULL, properties TEXT NOT NULL,
    created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL, archived INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS assoc (
    from_type TEXT, from_id INTEGER, to_type TEXT, to_id INTEGER,
    PRIMARY KEY (from_type, from_id, to_type, to_id));
CREATE TABLE IF NOT EXISTS history (
    object_id INTEGER, property TEXT, value TEXT, ts_ms INTEGER, source_id TEXT);
CREATE TABLE IF NOT EXISTS messages (thread_id TEXT, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS file_contents (file_id INTEGER PRIMARY KEY, content BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""
PIPELINES = [
    {
        "id": "0",
        "label": "Support Pipeline",
        "stages": [
            {"id": "1", "label": "New", "metadata": {"ticketState": "OPEN"}},
            {"id": "2", "label": "Waiting on contact", "metadata": {"ticketState": "OPEN"}},
            {"id": "3", "label": "Waiting on us", "metadata": {"ticketState": "OPEN"}},
            {"id": "4", "label": "Closed", "metadata": {"ticketState": "CLOSED"}},
        ],
    }
]
OPTIONS = {
    "hs_ticket_priority": {"LOW": "Low", "MEDIUM": "Medium", "HIGH": "High", "URGENT": "Urgent"},
    "hs_ticket_category": {
        "PRODUCT_ISSUE": "Product issue",
        "BILLING_ISSUE": "Billing issue",
        "FEATURE_REQUEST": "Feature request",
        "GENERAL_INQUIRY": "General inquiry",
    },
}
OWNERS = [
    {"id": "saf_bot", "teams": []},
    {
        "id": "201",
        "firstName": "Test Agent",
        "lastName": "One",
        "teams": [{"id": "t_l1", "name": "L1"}],
    },
    {
        "id": "202",
        "firstName": "Test Agent",
        "lastName": "Two",
        "teams": [{"id": "t_l2", "name": "L2"}],
    },
]


def iso(ms: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ms / 1000)) + f".{ms % 1000:03d}Z"


def _refused_email(email: str) -> httpx.Response | None:
    """HubSpot refuses an address under a top-level domain that does not exist."""
    if not email.endswith(".test"):
        return None
    detail = {
        "isValid": False,
        "message": f"Email address {email} is invalid",
        "error": "INVALID_EMAIL",
        "name": "email",
    }
    message = f"Property values were not valid: {json.dumps([detail])}"
    body = {"status": "error", "message": message, "category": "VALIDATION_ERROR"}
    return httpx.Response(400, json=body)


LAST_UPDATED = "hs_notes_last_updated"  # moves with every note, e-mail and message
VERSION_ONLY = "hs_lastmodifieddate"  # the OCC version check reads only this property


def _is_read(request: httpx.Request, path: str) -> bool:
    return request.method == "GET" or path.endswith(("/search", "/batch/read"))


class HubSpotEmulator:
    """Stateful fake of the HubSpot endpoints used by the plugin."""

    def __init__(
        self, portal_id: str = "1000001", db_path: Path | None = None, faults: Iterable[str] = ()
    ) -> None:
        self.portal_id = portal_id
        #: Contact -> the merged one that took its place.
        self.merged: dict[int, int] = {}
        self.db = sqlite3.connect(
            str(db_path) if db_path else ":memory:", isolation_level=None, check_same_thread=False
        )
        self.db.executescript(_SCHEMA)
        row = self.db.execute("SELECT value FROM meta WHERE key = 'clock'").fetchone()
        self._clock = int(row[0]) if row else int(time.time() // 60 * 60_000)
        self.faults: list[str] = list(faults)
        self.ticket_faults: dict[str, list[str]] = {}
        #: Custom properties defined in this emulated portal (HubSpot rejects undefined ones).
        self.custom_properties: set[str] = set()
        self.note_posts: dict[str, int] = {}  # ticket id -> POST /notes attempts
        self.requests: list[tuple[str, str]] = []
        #: The keys that the portal accepts, for a change of keys. ``None``: no key is asked for.
        self.accepted_keys: set[str] | None = None
        #: Key -> its rights, by the names of HubSpot. A key without an entry may do everything.
        self.rights: dict[str, frozenset[str]] = {}
        self.account_type = "SANDBOX"
        #: Where ``/download`` redirects to (``{id}`` is the file id); ``None``: it sends the file.
        self.download_location: str | None = None
        #: HubSpot lists no more results than this for one search.
        self.max_search_results = MAX_RESULTS
        #: Properties that hold text; every other one is a list, a number or a time.
        self.text_properties: set[str] = set(TEXTS)
        self._creates = 0
        self.conversations = Conversations(self)  # Threads and customer replies
        #: ``note_read_lag``: note batch reads still to answer empty (read-after-write lag)
        self._note_read_lag = 0
        #: HubSpot's portal setting "create and associate companies with contacts": a contact
        #: created through the API is linked to the company of its email domain, which HubSpot
        #: adds when there is none. Live it takes some seconds, here it is done at once.
        self.companies_for_contacts = False
        #: Like HubSpot: a batch read answers in another order than asked, and not always in the
        #: same one. Here the order changes with every read.
        self.changes_batch_order = False
        self._batch_reads = 0

    # ------------------------------------------------------------------ state helpers
    def tick(self) -> int:
        row = self.db.execute("SELECT value FROM meta WHERE key = 'clock'").fetchone()
        stored = int(row[0]) if row else 0  # another process may use the same database file
        self._clock = max(self._clock, stored) + 1000
        self.db.execute("INSERT OR REPLACE INTO meta VALUES ('clock', ?)", (str(self._clock),))
        return self._clock

    def create(
        self, kind: str, properties: Mapping[str, Any], associations: Iterable[tuple[str, int]] = ()
    ) -> int:
        now = self.tick()
        props = {str(k): None if v is None else str(v) for k, v in properties.items()}
        if kind == "tickets":
            props.setdefault("hs_pipeline", "0")
            props.setdefault("hs_pipeline_stage", "1")
        if kind == "deals":  # computed by HubSpot, read-only for clients
            props["hs_is_closed"] = str(
                props.get("dealstage") in ("closedwon", "closedlost")
            ).lower()
        cur = self.db.execute(
            "INSERT INTO objects (type, properties, created_ms, updated_ms) VALUES (?, ?, ?, ?)",
            (kind, json.dumps(props), now, now),
        )
        object_id = int(cur.lastrowid or 0)
        if kind == "tickets":
            for field in HISTORY_FIELDS:
                if props.get(field) is not None:
                    self._history(object_id, field, props[field], now, "CRM_UI")
        for to_type, to_id in associations:
            self.associate(kind, object_id, to_type, to_id)
        return object_id

    def associate(self, from_type: str, from_id: int, to_type: str, to_id: int) -> None:
        for a, b, c, d in (
            (from_type, from_id, to_type, to_id),
            (to_type, to_id, from_type, from_id),
        ):
            self.db.execute("INSERT OR IGNORE INTO assoc VALUES (?, ?, ?, ?)", (a, b, c, d))
        if from_type in ("notes", "emails") and to_type == "tickets":
            self.touch(to_id)

    def touch(self, ticket_id: int, source: str = "INTEGRATION") -> None:
        now = self.tick()
        self.db.execute("UPDATE objects SET updated_ms = ? WHERE id = ?", (now, ticket_id))
        self._history(ticket_id, LAST_UPDATED, iso(now), now, source)

    def update(self, object_id: int, properties: Mapping[str, Any], source: str) -> None:
        row = self._row(object_id)
        props = json.loads(row[2]) | {
            k: None if v is None else str(v) for k, v in properties.items()
        }
        now = self.tick()
        self.db.execute(
            "UPDATE objects SET properties = ?, updated_ms = ? WHERE id = ?",
            (json.dumps(props), now, object_id),
        )
        for field in properties:
            self._history(object_id, field, props[field], now, source)

    def recalculate_topics(self, ticket_id: int) -> None:
        """What HubSpot does by itself about 40 seconds after a ticket was created."""
        topics = {"hs_all_topics_mentioned": "Connection", "hs_primary_topic": "Connection"}
        self.update(ticket_id, topics, CALCULATED)

    def _history(self, object_id: int, field: str, value: Any, ts: int, source: str) -> None:
        self.db.execute(
            "INSERT INTO history VALUES (?, ?, ?, ?, ?)", (object_id, field, value, ts, source)
        )

    def add_history(self, object_id: int, field: str, value: str, ts_ms: int, source: str) -> None:
        """Back-dated property change, for fixtures with past audit events."""
        self._history(object_id, field, value, ts_ms, source)

    def replace_history(
        self,
        object_id: int,
        field: str,
        rows: Sequence[tuple[str, int, str]],
        set_current: bool = True,
    ) -> None:
        """Seed helper: replace a property's history; with ``set_current`` the current value
        becomes the last row (not for fields whose rows are labels instead of portal ids).

        ``updated_ms`` is left alone, so the version token of the ticket does not move.
        """
        if not rows:
            return
        self.db.execute(
            "DELETE FROM history WHERE object_id = ? AND property = ?", (object_id, field)
        )
        for value, ts_ms, source in rows:
            self._history(object_id, field, value, ts_ms, source)
        if set_current:
            props = json.loads(self._row(object_id)[2]) | {field: rows[-1][0]}
            self.db.execute(
                "UPDATE objects SET properties = ? WHERE id = ?", (json.dumps(props), object_id)
            )

    def backdate(self, object_id: int, created_ms: int) -> None:
        """Seed helper: move an object's creation (``createdate`` and the history rows written
        at creation) to ``created_ms``. ``updated_ms`` and the version token stay."""
        old = self.created_ms(object_id)
        self.db.execute("UPDATE objects SET created_ms = ? WHERE id = ?", (created_ms, object_id))
        self.db.execute(
            "UPDATE history SET ts_ms = ? WHERE object_id = ? AND ts_ms = ?",
            (created_ms, object_id, old),
        )

    def created_ms(self, object_id: int) -> int:
        return int(self._row(object_id)[3])

    def add_message(self, thread_id: str, message: Mapping[str, Any]) -> None:
        self.db.execute("INSERT INTO messages VALUES (?, ?)", (thread_id, json.dumps(message)))

    def _row(self, object_id: int, kind: str | None = None) -> tuple[Any, ...]:
        row = self.db.execute(
            "SELECT id, type, properties, created_ms, updated_ms, archived FROM objects "
            "WHERE id = ?",
            (self.merged.get(object_id, object_id),),
        ).fetchone()
        if row is None or row[5] or (kind is not None and row[1] != kind):
            raise KeyError(object_id)
        return tuple(row)

    def merge_contacts(self, first: int, second: int) -> int:
        """Like HubSpot (seen on a test portal, 2026-12-28): the merged contact gets a new id, the
        tickets name it, and the old ids lead to it. Conversations keep the old id."""
        merged = self.create("contacts", self._properties(second) | self._properties(first))
        for old in (first, second):
            self.merged[old] = merged
            for side in ("from", "to"):
                self.db.execute(
                    f"UPDATE OR IGNORE assoc SET {side}_id = ? "  # noqa: S608 - fixed names
                    f"WHERE {side}_id = ? AND {side}_type = 'contacts'",
                    (merged, old),
                )
        return merged

    def exists(self, kind: str, object_id: int) -> bool:
        try:
            self._row(object_id, kind)
        except KeyError:
            return False
        return True

    def count(self, kind: str) -> int:
        return int(
            self.db.execute(
                "SELECT COUNT(*) FROM objects WHERE type = ? AND archived = 0", (kind,)
            ).fetchone()[0]
        )

    def _object(
        self,
        row: tuple[Any, ...],
        properties: list[str] | None,
        history: list[str] | None = None,
        associations: list[str] | None = None,
    ) -> dict[str, Any]:
        object_id, kind, raw, created, updated, _ = row
        props = json.loads(raw)
        if kind == "tickets":
            props.setdefault("hs_merged_object_ids", None)  # like HubSpot: known, but empty
        props |= {
            "hs_object_id": str(object_id),
            "createdate": iso(created),
            "hs_lastmodifieddate": iso(updated),
        }
        if properties is not None:
            keep = set(properties) | {"hs_object_id", "createdate", "hs_lastmodifieddate"}
            props = {k: v for k, v in props.items() if k in keep}
        out: dict[str, Any] = {
            "id": str(object_id),
            "properties": props,
            "archived": False,
            "createdAt": iso(created),
            "updatedAt": iso(updated),
        }
        if history:
            out["propertiesWithHistory"] = {
                f: [
                    {
                        "value": v,
                        "timestamp": iso(ts),
                        "sourceType": src if src == CALCULATED else "CRM",
                        "sourceId": src,
                    }
                    for v, ts, src in self.db.execute(
                        "SELECT value, ts_ms, source_id FROM history WHERE object_id = ? "
                        "AND property = ? ORDER BY ts_ms DESC",
                        (object_id, f),
                    )
                ]
                for f in history
            }
        if associations:
            out["associations"] = {}
            for other in associations:
                ids = [
                    r[0]
                    for r in self.db.execute(
                        "SELECT a.to_id FROM assoc a JOIN objects o ON o.id = a.to_id "
                        "WHERE a.from_type = ? AND a.from_id = ? AND a.to_type = ? "
                        "AND o.archived = 0 "
                        "ORDER BY a.to_id",
                        (kind, object_id, other),
                    )
                ]
                if ids:
                    out["associations"][other] = {
                        "results": [
                            {"id": str(i), "type": f"{kind[:-1]}_to_{other[:-1]}"} for i in ids
                        ]
                    }
        return out

    # ------------------------------------------------------------------ faults
    def _fault(self, name: str, ticket_id: str | None = None, *, consume: bool = True) -> bool:
        pools = [self.faults] + ([self.ticket_faults.get(ticket_id, [])] if ticket_id else [])
        for pool in pools:
            if name in pool:
                if consume:
                    pool.remove(name)
                return True
        return False

    def _write_error(self) -> bool:
        self._creates += 1
        for fault in self.faults:
            if fault == "write_error_500":
                return True
            if fault.startswith("write_error_500_after:"):
                return self._creates >= int(fault.split(":", 1)[1])
        return False

    # ------------------------------------------------------------------ HTTP
    def transport(self, *, owned: bool = False) -> EmulatorTransport:
        """``owned``: closing the HTTP client also closes the database."""
        return EmulatorTransport(self.handle, self.db.close if owned else None)

    def handle(self, request: httpx.Request) -> httpx.Response:
        # Route on the raw (still percent-encoded) path, like a real server: an escaped "/" in an
        # id must not create new path segments.
        path = request.url.raw_path.decode("ascii").split("?", 1)[0]
        if not _is_read(request, path) and self._fault("write_not_sent"):
            raise httpx.ConnectError("emulated: no connection")
        self.requests.append((request.method, path))
        refused = self._refused_early(request, path)
        if refused is not None:
            return refused
        body = json.loads(request.content) if request.content else {}
        for name, pattern in _ROUTES:
            match = pattern.match(path)
            if match:
                try:
                    handler: Callable[..., httpx.Response] = getattr(self, f"_route_{name}")
                    params = {k: unquote(v) for k, v in match.groupdict().items()}
                    return handler(request, body, **params)
                except KeyError:
                    return httpx.Response(404, json={"status": "error", "message": "not found"})
        return httpx.Response(404, json={"status": "error", "message": "unknown endpoint"})

    def _refused_early(self, request: httpx.Request, path: str) -> httpx.Response | None:
        """What stops a request before its body is read: the key, the rate limit, a fault."""
        if not self._key_accepted(request, path):
            return httpx.Response(401, json={"status": "error"})
        if (refused := missing_right(request, path, self.rights)) is not None:
            return refused
        if not _is_read(request, path):
            return None
        if any(self._fault(name, consume=False) for name in ("rate_limit", "rate_limit_429")):
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"status": "error"})
        if self._fault("server_error_5xx"):
            return httpx.Response(503, json={"status": "error"})
        return None

    def _key_accepted(self, request: httpx.Request, path: str) -> bool:
        if self.accepted_keys is None or path.startswith("/hubfs/"):  # the file host needs none
            return True
        sent = request.headers.get("Authorization", "")
        return sent in {f"Bearer {key}" for key in self.accepted_keys}

    def _route_account(self, request: httpx.Request, body: Any) -> httpx.Response:
        return httpx.Response(
            200, json={"portalId": int(self.portal_id), "accountType": self.account_type}
        )

    def _route_pipelines(self, request: httpx.Request, body: Any) -> httpx.Response:
        return httpx.Response(200, json={"results": PIPELINES})

    def _route_properties(self, request: httpx.Request, body: Any) -> httpx.Response:
        """The definitions of all ticket properties that were ever written here."""
        rows = self.db.execute("SELECT DISTINCT property FROM history ORDER BY property")
        found = [
            {"name": name, "modificationMetadata": {"readOnlyValue": name.startswith(TOPICS)}}
            for (name,) in rows
        ]
        return httpx.Response(200, json={"results": found})

    def _route_property(self, request: httpx.Request, body: Any, id: str) -> httpx.Response:
        """The definition of a ticket property; here every name exists."""
        kind = "string" if id in self.text_properties else "enumeration"
        options = [
            {"value": v, "label": n, "hidden": False} for v, n in OPTIONS.get(id, {}).items()
        ]
        return httpx.Response(200, json={"name": id, "type": kind, "options": options})

    def _route_owners(self, request: httpx.Request, body: Any) -> httpx.Response:
        return httpx.Response(200, json={"results": OWNERS})

    def _route_messages(self, request: httpx.Request, body: Any, id: str) -> httpx.Response:
        if request.method == "POST":
            return self.conversations.send(body, id)
        return self.conversations.list_messages(request, id)

    def _route_threads(self, request: httpx.Request, body: Any) -> httpx.Response:
        return self.conversations.list_threads(request)

    def _route_actor(self, request: httpx.Request, body: Any, id: str) -> httpx.Response:
        return self.conversations.actor(id)

    def _route_original(
        self, request: httpx.Request, body: Any, id: str, message: str
    ) -> httpx.Response:
        return self.conversations.original_content(id, message)

    def _route_file(self, request: httpx.Request, body: Any, id: str) -> httpx.Response:
        """File details; a test creates the file with ``create("files", {...})``."""
        if request.method != "GET":
            return httpx.Response(405)
        self._row(int(id), "files")
        return httpx.Response(200, json={"id": id, **self._properties(int(id))})

    def add_file(self, name: str, content: bytes) -> int:
        """A private file, as a customer attached it; the id goes into ``hs_attachment_ids``."""
        stem, _, extension = name.rpartition(".")
        details = {"name": stem, "extension": extension, "size": len(content), "access": "PRIVATE"}
        file_id = self.create("files", details)
        self.db.execute("INSERT INTO file_contents VALUES (?, ?)", (file_id, content))
        return file_id

    def _route_download(self, request: httpx.Request, body: Any, id: str) -> httpx.Response:
        """HubSpot does not document whether the file or a redirect comes back; both can be had."""
        content = self._content(id)
        if self.download_location is None:
            return httpx.Response(200, content=content)
        return httpx.Response(302, headers={"Location": self.download_location.format(id=id)})

    def _route_hosted(self, request: httpx.Request, body: Any, id: str) -> httpx.Response:
        """The file host. It is a public server that must never see the key."""
        if "Authorization" in request.headers:
            return httpx.Response(400)
        return httpx.Response(200, content=self._content(id))

    def _content(self, id: str) -> bytes:
        self._row(int(id), "files")
        query = "SELECT content FROM file_contents WHERE file_id = ?"
        row = self.db.execute(query, (int(id),)).fetchone()
        if row is None:
            raise KeyError(id)
        return bytes(row[0])

    def _route_object(
        self, request: httpx.Request, body: Any, type: str, id: str
    ) -> httpx.Response:
        if request.method == "GET":
            return self._get_object(request, type, id)
        if request.method == "PATCH":
            return self._patch_object(body, type, int(id))
        if request.method == "DELETE":
            self._row(int(id), type)
            self._archive(type, int(id))
            return httpx.Response(204)
        return httpx.Response(405)

    def _archive(self, type: str, object_id: int) -> None:
        self.db.execute(
            "UPDATE objects SET archived = 1 WHERE id = ? AND type = ?", (object_id, type)
        )

    def _get_object(self, request: httpx.Request, type: str, id: str) -> httpx.Response:
        params = request.url.params
        props = params.get("properties")
        if self._version_check_bump(type, props, id):
            # A human edits the ticket between the agent's read and its write: the bump lands on
            # the version check that precedes every note write, however often the ticket was
            # read before.
            self.update(int(id), {"hs_ticket_priority": "HIGH"}, "CRM_UI")
        row = self._row(int(id), type)
        hist, assoc = params.get("propertiesWithHistory"), params.get("associations")
        return httpx.Response(
            200, json=self._object(row, _split(props), _split(hist), _split(assoc))
        )

    def _version_check_bump(self, type: str, props: str | None, id: str) -> bool:
        """The ``occ_version_bump`` fault fires on a version-only ticket read."""
        is_version_check = type == "tickets" and props == VERSION_ONLY
        return is_version_check and self._fault("occ_version_bump", id)

    def _patch_object(self, body: Any, type: str, object_id: int) -> httpx.Response:
        self._row(object_id, type)
        if self._write_error():
            return httpx.Response(500, json={"status": "error"})
        self.update(object_id, body.get("properties") or {}, "INTEGRATION")
        return httpx.Response(200, json=self._object(self._row(object_id), None))

    def _invalid_properties(self, type: str, props: Mapping[str, Any]) -> bool:
        """Like HubSpot: custom properties must exist, tickets need a pipeline and stage."""
        unknown = [
            k for k in props if str(k).startswith("saf_") and k not in self.custom_properties
        ]
        pipeline = bool(props.get("hs_pipeline") and props.get("hs_pipeline_stage"))
        return bool(unknown) or (type == "tickets" and not pipeline)

    def _route_collection(self, request: httpx.Request, body: Any, type: str) -> httpx.Response:
        if request.method == "GET":
            rows = self.db.execute(
                "SELECT id, type, properties, created_ms, updated_ms, archived FROM objects "
                "WHERE type = ? AND archived = 0 ORDER BY id LIMIT ?",
                (type, int(request.url.params.get("limit", "10"))),
            ).fetchall()
            return httpx.Response(200, json={"results": [self._object(tuple(r), []) for r in rows]})
        props = body.get("properties") or {}
        rejected = self._reject_post(request.method, type, props)
        if rejected is not None:
            return rejected
        targets = [(str(a["to"]["id"])) for a in body.get("associations") or []]
        ticket = self._count_note_post(type, targets)
        refused = self._refuse_write(type, ticket)
        if refused is not None:
            return refused
        assoc_targets = self._association_targets(targets)
        if assoc_targets is None:
            return httpx.Response(400, json={"status": "error", "message": "bad association"})
        object_id = self.create(type, props, assoc_targets)
        self._after_create(type, object_id, ticket)
        return httpx.Response(201, json=self._object(self._row(object_id), None))

    def _after_create(self, type: str, object_id: int, ticket: str | None) -> None:
        if type == "contacts" and self.companies_for_contacts:
            self._add_company_for(object_id)
        if type == "notes":
            self._after_note_commit(ticket)

    def _add_company_for(self, contact_id: int) -> None:
        email = str(self._properties(contact_id).get("email") or "")
        domain = email.rpartition("@")[2]
        if not domain:
            return
        row = self.db.execute(
            "SELECT id FROM objects WHERE type = 'companies' AND archived = 0 "
            "AND json_extract(properties, '$.domain') = ? ORDER BY id LIMIT 1",
            (domain,),
        ).fetchone()
        added = {"domain": domain, "hs_object_source_label": "CRM_SETTING"}
        company_id = int(row[0]) if row else self.create("companies", added)
        self.associate("contacts", contact_id, "companies", company_id)

    def _properties(self, object_id: int) -> dict[str, Any]:
        return dict(json.loads(self._row(object_id)[2]))

    def _after_note_commit(self, ticket: str | None) -> None:
        """Faults that act after a note is stored: read-back lag, then a lost response."""
        if self._fault("note_read_lag", ticket):
            self._note_read_lag = 1  # the next note batch read does not see the new note yet
        if self._fault("write_timeout_after_commit", ticket):
            raise httpx.ReadTimeout("emulated timeout after commit")

    def _reject_post(
        self, method: str, type: str, props: Mapping[str, Any]
    ) -> httpx.Response | None:
        if method != "POST" or type not in OBJECT_TYPES:
            return httpx.Response(405)
        if self._invalid_properties(type, props):
            return httpx.Response(400, json={"status": "error", "category": "VALIDATION_ERROR"})
        return _refused_email(str(props.get("email") or "")) if type == "contacts" else None

    def _count_note_post(self, type: str, targets: Sequence[str]) -> str | None:
        """The associated ticket of a note POST (counted per ticket), else ``None``."""
        ticket = next((t for t in targets if self.exists("tickets", int(t))), None)
        if type == "notes" and ticket is not None:
            self.note_posts[ticket] = self.note_posts.get(ticket, 0) + 1
        return ticket

    def _refuse_write(self, type: str, ticket: str | None) -> httpx.Response | None:
        """Injected write faults that answer before anything is stored."""
        if self._write_error():
            return httpx.Response(500, json={"status": "error"})
        if type == "notes" and self._fault("silent_200_no_persist", ticket):
            return httpx.Response(201, json={"id": "999999999", "properties": {}})
        return None

    def _association_targets(self, targets: Sequence[str]) -> list[tuple[str, int]] | None:
        out = []
        for target in targets:
            to_type = self._type_of(int(target))
            if to_type is None:
                return None
            out.append((to_type, int(target)))
        return out

    def _type_of(self, object_id: int) -> str | None:
        row = self.db.execute(
            "SELECT type FROM objects WHERE id = ? AND archived = 0", (object_id,)
        ).fetchone()
        return str(row[0]) if row else None

    def _route_associations(
        self, request: httpx.Request, body: Any, type: str, id: str, to: str
    ) -> httpx.Response:
        self._row(int(id), type)
        limit = min(int(request.url.params.get("limit", "500")), 500)
        after = int(request.url.params.get("after", "0") or 0)
        if (type, to) == ("tickets", "conversations"):
            return self.conversations.associated(id)
        rows = self.db.execute(
            "SELECT a.to_id FROM assoc a JOIN objects o ON o.id = a.to_id "
            "WHERE a.from_type = ? AND a.from_id = ? AND a.to_type = ? AND o.archived = 0 "
            "AND a.to_id > ? ORDER BY a.to_id LIMIT ?",
            (type, int(id), to, after, limit + 1),
        ).fetchall()
        page = rows[:limit]
        data: dict[str, Any] = {"results": [{"toObjectId": r[0]} for r in page]}
        if len(rows) > limit:
            data["paging"] = {"next": {"after": str(page[-1][0])}}
        return httpx.Response(200, json=data)

    def _route_batch_read(self, request: httpx.Request, body: Any, type: str) -> httpx.Response:
        props, history = body.get("properties"), body.get("propertiesWithHistory")
        results: list[dict[str, Any]] = []
        if type == "notes" and self._note_read_lag:
            self._note_read_lag -= 1
            return httpx.Response(200, json={"status": "COMPLETE", "results": results})
        for item in body.get("inputs") or []:
            try:
                results.append(self._object(self._row(int(item["id"]), type), props, history))
            except KeyError:
                continue
        if self.changes_batch_order and results:
            self._batch_reads += 1
            start = self._batch_reads % len(results)
            results = results[start:] + results[:start]
        return httpx.Response(200, json={"status": "COMPLETE", "results": results})

    def _route_batch_archive(self, request: httpx.Request, body: Any, type: str) -> httpx.Response:
        for item in body.get("inputs") or []:
            self._archive(type, int(item["id"]))
        return httpx.Response(204)

    def _route_gdpr(self, request: httpx.Request, body: Any) -> httpx.Response:
        object_id = int(body["objectId"])
        self.db.execute("DELETE FROM objects WHERE id = ? AND type = 'contacts'", (object_id,))
        self.db.execute("DELETE FROM assoc WHERE from_id = ? OR to_id = ?", (object_id, object_id))
        return httpx.Response(204)

    def _route_search(self, request: httpx.Request, body: Any, type: str) -> httpx.Response:
        if self._fault("search_index_lag", consume=False):
            return httpx.Response(200, json={"total": 0, "results": []})
        rows = self.db.execute(
            "SELECT id, type, properties, created_ms, updated_ms, archived FROM objects "
            "WHERE type = ? AND archived = 0",
            (type,),
        ).fetchall()
        objects = [self._object(tuple(r), None) for r in rows]
        try:
            return httpx.Response(
                200, json=search(objects, body, self.max_search_results, self.text_properties)
            )
        except SearchRefusedError as exc:
            error = {"status": "error", "category": "VALIDATION_ERROR", "message": str(exc)}
            return httpx.Response(400, json=error)


def emulator_from_settings(settings: EmulatorSettings) -> HubSpotEmulator:
    emulator = HubSpotEmulator(settings.portal_id, settings.data_db, settings.faults)
    if settings.data_file is not None:
        from .fixtures import load_cases

        try:
            load_cases(emulator, settings.data_file, settings.crm_file)
        except BaseException:
            emulator.db.close()
            raise
    return emulator


def _split(value: str | None) -> list[str] | None:
    return value.split(",") if value else None
