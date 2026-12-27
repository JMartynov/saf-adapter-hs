"""The run's connection to the HubSpot emulator, its manifests and what it asks of the emulator.

Every HubSpot call goes through the guarded sim backend of ``tests/smoke``, so the portal guard
runs first and every create is in a manifest before it is sent. One manifest per customer: the
cleanup proves each object by that customer's own tag and address.

The repository that starts the run gives its knowledge, policies and rules in ``Content``.
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar, Protocol

import yaml
from pydantic import Field

from . import customer_files, portal_state
from .customer_files import CustomerFile
from .reply_settings import HOLD_PROPERTY, NO_HOLD

Config = dict[str, Any]

#: The run id of one customer: the id of the run, its scenario and the number of the customer.
CUSTOMER_RUN_ID = "^accept[0-9a-z]{8,40}$"
MANIFEST = "acceptance_manifest_{}.json"
KINDS = ("tickets", "contacts", "companies", "notes")
#: Notes one agent session may write: the draft or request, a link note and the state plan.
NOTES_PER_SESSION = 4
#: The suffix of the MCP server's marker for a dry-run plan note.
PLAN_SUFFIX = ".plan"
EMAIL_CHANNEL = "1002"
CHAT_CHANNEL = "1000"
#: Stages in which nobody waits, when the adapter's stage policy names none (before adapter #43).
NOT_WAITING = (customer_files.CLOSED_STAGE, "closed", "resolved", "archived")
#: The only environment the reply commands get (no token, key or other secret of this process).
CHILD_ENV = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE", "LANG")


def record_class(base: Any) -> Any:
    """The manifest's run record for one customer: its own id, tag and address."""

    class CustomerRecord(base):  # type: ignore[misc]
        run_id: str = Field(pattern=CUSTOMER_RUN_ID)
        address: str

        @property
        def email(self) -> str:
            return self.address

        @property
        def domain(self) -> str:
            return self.address.rsplit("@", 1)[1]

    return CustomerRecord


class Customer(Protocol):
    """A customer of the run, made up by the repository that starts it."""

    @property
    def run_id(self) -> str: ...  # fits ``CUSTOMER_RUN_ID``

    @property
    def email(self) -> str: ...

    @property
    def tag(self) -> str: ...  # "[AUTOTEST:<run id>]", in front of subjects and names


@dataclass(frozen=True)
class Content:
    """What the MCP server of the run gets from the repository that starts the run."""

    knowledge: Path
    #: After the emulator's own stage policy; a later file wins.
    policies: tuple[Path, ...]
    acl_scopes: tuple[str, ...]
    #: The working rules of the support chat.
    company_rules: Callable[[], list[dict[str, Any]]]
    #: ``saf.yaml`` with customer replies on, from: ``saf.yaml``, the recipients, the work folder.
    #: The caller must limit the recipients to test addresses: the run does not check them.
    with_replies: Callable[[Config, Sequence[str], Path], Config]
    #: ``saf.yaml`` with the attachment tools on, from: ``saf.yaml`` (without the support chat),
    #: the work folder. Used for both configurations of the run.
    with_files: Callable[[Config, Path], Config]


@dataclass
class HubSpotEmulatorRun:
    #: The modules the run uses, by name: ``settings``, ``writes``, ``manifest``, ``cleanup`` and
    #: ``portal`` of ``tests/smoke``; ``hubspot_adapter`` and ``chat_stages`` of the connector;
    #: ``service`` of the MCP server.
    bridge: Any
    work: Path
    run_id: str
    portal: Any = None
    records: dict[str, Any] = field(default_factory=dict)  # customer run id -> smoke Run
    config: Path | None = None
    #: The same server with the support chat on.
    chat_config: Path | None = None
    #: The emulator's inbox, when customer replies are on.
    inbox: Any = None
    emulator: Any = None
    #: Every reply this run approved and checked, in the order sent (all scenarios).
    expected_out: list[portal_state.Sent] = field(default_factory=list)
    server_adapter: Any = None
    server_emulator: Any = None
    #: The attachment tools are on, with and without the support chat.
    attachments: bool = False
    #: The customer's e-mails and files this run added (deleted by ``remove_files``).
    attached: list[tuple[str, str]] = field(default_factory=list)

    #: The channel the customers write in: e-mail, or the chat window of a website.
    channel: str = EMAIL_CHANNEL

    #: Set by the subclass of the repository that starts the run.
    content: ClassVar[Content]

    @property
    def by_chat(self) -> bool:
        return self.channel == CHAT_CHANNEL

    @property
    def state(self) -> Path:
        return self.work / "state"

    @property
    def db_file(self) -> Path:
        return self.work / "emulator.sqlite"

    def snapshot(self) -> portal_state.Snapshot:
        """Every object and link in the emulated portal, from its database file."""
        return portal_state.snapshot(self.db_file)

    def outgoing(self) -> list[portal_state.Sent]:
        """Every message sent in any conversation, from the emulator's database file."""
        return portal_state.outgoing(self.db_file)

    # ------------------------------------------------------------------ connection
    async def open(self, recipients: tuple[str, ...] = (), parts: Any = None) -> str:
        """Connects; with ``parts`` (the emulator's server module first) customer replies are on."""
        settings = self.bridge.settings
        options = settings.Options(
            backend="emulator",
            state=self.state,
            work=self.work,
            knowledge=self.content.knowledge,
        )
        self.portal = await settings.connect(options, None)
        self.config = self._mcp_config(options, recipients if parts else ())
        if parts is not None:
            server, _ = parts
            self.emulator = server.HubSpotEmulator(db_path=self.db_file)
            self.inbox = self.emulator.conversations
        return str(self.portal.portal_id)

    def _stage_policy(self) -> Path:
        """Who a ticket waits for in each stage of the emulator's pipeline, as the seed CLI of
        saf-adapter-hs writes it (its ``STAGE_POLICY``), first in the list so that the policies
        after it win. Without it no stage is named, and core #114 says "unknown" for every
        waiting time. An adapter before #43 has no stage in which nobody waits: then the closed
        stage and the core's defaults are added."""
        policy = dict(self.bridge.chat_stages.STAGE_POLICY)
        policy.setdefault("not_waiting_statuses", [*NOT_WAITING])
        path = self.work / "emulator_stage_policy.yaml"
        path.write_text(yaml.safe_dump(policy, sort_keys=False), encoding="utf-8")
        return path

    def _mcp_config(self, options: Any, recipients: tuple[str, ...]) -> Path:
        launch = self.bridge.settings.server_launch(options, "engineer")
        config = yaml.safe_load(launch.config.read_text(encoding="utf-8"))
        stages = self._stage_policy()
        config["core"]["policy_files"] = [p.as_posix() for p in (stages, *self.content.policies)]
        config["mcp"]["acl_scopes"] = list(self.content.acl_scopes)
        if recipients:
            config = self.content.with_replies(config, recipients, self.work)
        if self.attachments:
            config = self.content.with_files(config, self.work)
        config["mcp"]["company_rules"] = self.content.company_rules()  # with and without the chat
        launch.config.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
        config["mcp"]["support_chat"] = {"stages": dict(self.bridge.chat_stages.CHAT_STAGES)}
        self.chat_config = launch.config.with_name("engineer_chat_saf.yaml")
        self.chat_config.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
        return Path(launch.config)

    def allow_only(self, tickets: Iterable[str]) -> None:
        """The servers that start from now on open only these tickets (core #66): both
        configurations get the list. Call it before every session, when the tickets exist."""
        for path in (self.config, self.chat_config):
            assert path is not None
            config = yaml.safe_load(path.read_text(encoding="utf-8"))
            config["mcp"]["test_ticket_allowlist"] = sorted(tickets)
            path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

    @property
    def mcp_db(self) -> Path:
        """The MCP server's own database (both configurations name the same file)."""
        assert self.config is not None
        config = yaml.safe_load(self.config.read_text(encoding="utf-8"))
        return self.work / str(config["mcp"]["database"])

    def server_writes(self) -> Any:
        """What the server was asked to write, from its database (read after a session ended)."""
        return self.bridge.writes.read_writes(self.mcp_db)

    def _server_adapter(self) -> Any:
        """An adapter built from the MCP server's own configuration file, around an emulator the
        run owns: the adapter's ``aclose`` leaves an emulator's database file open."""
        if self.server_adapter is None:
            assert self.config is not None
            config = yaml.safe_load(self.config.read_text(encoding="utf-8"))
            mod = self.bridge.hubspot_adapter
            settings = mod.parse_settings(config["adapter"]["settings"])
            if settings.mode != "emulator":
                raise RuntimeError("the acceptance run serves the MCP server an emulator only")
            server = importlib.import_module("saf_adapter_hs.emulator.server")
            self.server_emulator = server.emulator_from_settings(settings.emulator)
            http = mod.httpx.AsyncClient(
                transport=self.server_emulator.transport(), base_url="https://emulator.test"
            )
            client = mod.HubSpotClient(
                http,
                get_max_attempts=settings.get_max_attempts,
                max_retry_wait_sec=settings.max_retry_wait_sec,
            )
            self.server_adapter = mod.HubSpotAdapter(settings, client)
        return self.server_adapter

    async def close(self) -> None:
        """Closes both connections to the emulator's database file and the server's adapter."""
        if self.server_adapter is not None:
            await self.server_adapter.aclose()
            self.server_adapter = None
        if self.server_emulator is not None:
            self.server_emulator.db.close()
            self.server_emulator = None
        if self.emulator is not None:
            self.emulator.db.close()
            self.emulator = self.inbox = None
        if self.portal is not None:
            await self.bridge.settings.close(self.portal.backend)
            self.portal = None

    # ------------------------------------------------------------------ manifests
    def record(self, customer: Customer) -> Any:
        """The manifest of one customer, on disk before anything is created for it."""
        if customer.run_id not in self.records:
            manifest = self.bridge.manifest
            data = record_class(manifest.RunRecord)(
                run_id=customer.run_id,
                backend="emulator",
                portal_id=self.portal.portal_id,
                started_at=datetime.now(UTC),
                address=customer.email,
            )
            path = self.state / MANIFEST.format(customer.run_id)
            run = manifest.Run(path, data)
            run.save()
            self.records[customer.run_id] = run
        return self.records[customer.run_id]

    def unfinished(self) -> tuple[list[str], list[str]]:
        """Unfinished customer runs of earlier acceptance runs, and damaged manifest files."""
        record = record_class(self.bridge.manifest.RunRecord)
        runs, damaged = [], []
        for path in sorted(self.state.glob(MANIFEST.format("*"))):
            try:
                found = record.model_validate_json(path.read_text(encoding="utf-8"))
            except ValueError:
                damaged.append(path.name)
                continue
            if not found.clean and found.run_id not in self.records:
                runs.append(found.run_id)
        return runs, damaged

    # ------------------------------------------------------------------ reads and writes
    async def counts(self) -> dict[str, int]:
        return {kind: await self.portal.total(kind) for kind in KINDS}

    async def create(
        self, customer: Customer, kind: str, props: dict[str, str], links: dict[str, str]
    ) -> str:
        return str(await self.portal.create(self.record(customer), kind, props, links))

    async def find(self, kind: str, prop: str, value: str) -> list[str]:
        where = self.bridge.portal.Filter(prop, "EQ", (value,))
        return [str(o["id"]) for o in await self.portal.search(kind, where, (prop,))]

    async def find_tagged(self, kind: str, customer: Customer) -> list[str]:
        where = self.bridge.portal.Filter("subject", "CONTAINS_TOKEN", (customer.run_id,))
        found = await self.portal.search(kind, where, ("subject",))
        return [
            str(o["id"])
            for o in found
            if str(o["properties"].get("subject", "")).startswith(customer.tag)
        ]

    async def linked(self, kind: str, object_id: str, to: str) -> list[str]:
        return [str(i) for i in await self.portal.linked(kind, object_id, to)]

    def pipeline(self) -> tuple[str, str]:
        mapping = self.portal.backend.sandbox.pipeline_mapping
        return str(mapping.default_pipeline_id), str(mapping.default_stage_id)

    # ------------------------------------------------------------------ conversations
    def open_thread(self, ticket_id: str, text: str) -> str:
        """The customer's message arrives as a conversation of the ticket; no hold."""
        thread_id = str(self.inbox.open_thread(ticket_id, text, self.channel))
        if self.by_chat:  # a visitor has no address before the chat exists
            self._allow_visitor(self.recipient(thread_id))
        self.emulator.update(int(ticket_id), {HOLD_PROPERTY: NO_HOLD}, "CRM_UI")
        return thread_id

    def _allow_visitor(self, visitor: str) -> None:
        """The servers and commands that start from now on may also reply to this chat visitor."""
        for path in (self.config, self.chat_config):
            assert path is not None
            config = yaml.safe_load(path.read_text(encoding="utf-8"))
            allowed = config["adapter"]["settings"]["customer_replies"]["test_recipients"]
            if visitor not in allowed:
                allowed.append(visitor)
            path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

    def recipient(self, thread_id: str) -> str:
        return str(self.inbox.customer_address(thread_id))

    def customer_writes(self, thread_id: str, text: str) -> None:
        self.inbox.receive(thread_id, text)

    def attach(
        self, ticket_id: str, thread_id: str, text: str, sent: Sequence[CustomerFile]
    ) -> dict[str, str]:
        """The customer's files, by e-mail or in the chat; key of the file -> file id."""
        if self.by_chat:
            ids: dict[str, str] = self._with_emulator(
                customer_files.attach_in_chat, thread_id, sent
            )
            self.attached += [("files", f) for f in ids.values()]
            return ids
        where = (ticket_id, thread_id)
        found: dict[str, str] = self._with_emulator(customer_files.attach, where, text, sent)
        email = found.pop(customer_files.EMAIL)
        self.attached += [("emails", email), *(("files", f) for f in found.values())]
        return found

    def remove_files(self) -> int:
        """Deletes the customer's e-mails and files of this run."""
        mine = list(self.attached)
        done = self._with_emulator(customer_files.remove, mine) if mine else 0
        self.attached = []
        return int(done)

    def _with_emulator(self, action: Any, *args: Any) -> Any:
        if self.emulator is not None:
            return action(self.emulator, *args)
        server = importlib.import_module("saf_adapter_hs.emulator.server")
        emulator = server.HubSpotEmulator(db_path=self.db_file)
        try:
            return action(emulator, *args)
        finally:
            emulator.db.close()

    def received(self, thread_id: str) -> list[str]:
        """What the customer wrote in the conversation, as the emulator stored it."""
        return list(self.inbox.texts(thread_id, "INCOMING"))

    def reply_command(self, *args: str) -> tuple[int, dict[str, Any]]:
        """``saf-cli reply …`` of the core, as the approver runs it: JSON on stdout or stderr."""
        assert self.config is not None
        command = [sys.executable, "-m", "saf_core.reliability.cli", "reply", *args]
        done = subprocess.run(  # noqa: S603 - this interpreter, fixed sub-command
            [*command, "--config", str(self.config)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            stdin=subprocess.DEVNULL,
            env={k: v for k, v in os.environ.items() if k.upper() in CHILD_ENV},
            cwd=self.work,
            check=False,
            timeout=120,
        )
        return done.returncode, json_or_empty(done.stdout or done.stderr)

    # ------------------------------------------------------------------ notes of the agent
    async def announce(self, customer: Customer, ticket_id: str) -> None:
        """Before a session: the marker of the server's notes on this ticket, and room for up to
        ``NOTES_PER_SESSION`` notes, so the cleanup knows them as the run's own. The marker is
        computed from the ticket as the MCP server reads it (with replies on, the server also
        reads the conversation, so the newest message and the marker differ)."""
        service = self.bridge.service
        bundle = await self._server_adapter().get_ticket_bundle(ticket_id)
        marker = service.correlation_id_for_ticket(ticket_id, service.last_message_hash(bundle))
        run = self.record(customer)
        run.expect_marker(marker)
        # the plan note of write_note:second_level has a marker of its own (adapter smoke
        # ownership strips only .warn and .hitl.*)
        run.expect_marker(f"{marker}{PLAN_SUFFIX}")
        for _ in range(NOTES_PER_SESSION):
            run.expect("notes")

    def settle(self, customer: Customer, view: Any, known: Sequence[str] = ()) -> list[str]:
        """After a session (``view``: its writes and trace, ``None`` without one): its new notes
        become the run's objects, each once (a reply and a request to a person can both name the
        same note; ``known``: the ticket's notes so far); the rest of the room is released only
        when the session ended cleanly (else the cleanup keeps looking for them)."""
        run = self.record(customer)
        found = [w.note_id for w in view.writes if w.note_id] if view is not None else []
        notes = [n for n in dict.fromkeys(found) if n not in known]
        for note_id in notes:
            run.created("notes", note_id)
        self._server_wrote(run)
        if view is not None and view.trace.failure is None:
            while run.record.waits_for("notes"):
                run.not_created("notes")
        return notes

    def settle_interrupted(self, customer: Customer, ticket_id: str, known: list[str]) -> list[str]:
        """After a session that was cancelled (Ctrl+C): the driver has killed the CLI and its
        MCP server, so no note can appear any more. The notes now on the ticket that the run
        does not know yet are the session's; the rest of the room is released."""
        run = self.record(customer)
        on_ticket = portal_state.linked(self.snapshot(), "tickets", ticket_id, "notes")
        notes = [n for n in on_ticket if n not in known]
        for note_id in notes:
            run.created("notes", note_id)
        self._server_wrote(run)
        while run.record.waits_for("notes"):
            run.not_created("notes")
        return notes

    def _server_wrote(self, run: Any) -> None:
        """Tells the cleanup which notes the MCP server wrote (their markers, from its database),
        after the note ids are in the manifest: without them a note the agent wrote is not
        proven as the run's own and is kept. A server database that cannot be read keeps those
        notes (the cleanup reports them); an adapter before #43 cannot be told."""
        tell = getattr(run, "server_wrote", None)
        if tell is None:
            return
        try:
            markers = [note.marker for note in self.server_writes().notes]
        except self.bridge.writes.SmokeError as exc:
            print(f"warning: the cleanup may keep this session's notes: {exc}", file=sys.stderr)
            return
        tell(markers)

    # ------------------------------------------------------------------ cleanup
    async def clean(self, customer: Customer) -> tuple[list[str], bool]:
        """The cleanup of one customer: its problems, and whether nothing is left."""
        run = self.records.get(customer.run_id)
        if run is None:
            return [], True
        problems = list(await self.bridge.cleanup.Cleaner(self.portal, run).clean())
        return problems, bool(run.record.clean)


def json_or_empty(text: str) -> dict[str, Any]:
    """The answer of a command. On stderr, lines of the log can stand before it."""
    for candidate in (text, *text.strip().splitlines()[-1:]):
        try:
            found = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        return found if isinstance(found, dict) else {}
    return {}
