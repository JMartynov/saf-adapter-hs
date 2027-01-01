"""Settings of the HubSpot plugin, validated by the plugin itself (ADR-012 rule 4).

The core passes ``adapter.settings`` unchanged. Secrets are never part of the settings: live mode
names the environment variable that holds the Private App token (``token_env``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from saf_adapter_sdk import RateLimitProfile, ValidationAdapterError

from .pace import HUBSPOT_REQUESTS, is_too_fast

DEFAULT_BASE_URL = "https://api.hubapi.com"
PLACEHOLDER_PREFIX = "<"
#: What the core is told without the setting. The client then keeps to ``pace.REQUESTS``.
USUAL_RATE_LIMIT = RateLimitProfile(
    requests_per_window=50, window_sec=10, max_concurrent_requests=5
)


def _check_rate_limit(limit: RateLimitProfile | None) -> None:
    if limit is not None and is_too_fast(limit):
        raise ValueError(
            f"rate_limit allows more than HubSpot: {HUBSPOT_REQUESTS} requests in ten seconds"
        )


class PortalGuard(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    allowed_sandbox_portal_ids: list[str] = Field(default_factory=list)
    forbidden_prod_portal_ids: list[str] = Field(default_factory=list)
    #: The owner's statement that this one portal is a test portal although HubSpot reports it as
    #: STANDARD. It must be on the allowlist as well (core ADR-013 section 9).
    owner_confirmed_test_portal: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")


class AssociationTypeIds(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ticket_to_contact: str | None = None
    ticket_to_company: str | None = None
    ticket_to_deal: str | None = None
    #: HubSpot's own number, from its list "Association type ID values". The setup program asks for
    #: no numbers, and without this one no note could be written.
    note_to_ticket: str | None = "228"
    email_to_ticket: str | None = None
    contact_to_company: str | None = None
    deal_to_company: str | None = None


class PipelineMapping(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    default_pipeline_id: str = "0"
    default_stage_id: str = "1"
    association_type_ids: AssociationTypeIds = AssociationTypeIds()


class SandboxConfig(BaseModel):
    """``hubspot_sandbox.yaml`` (private, never in this repository)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    portal_guard: PortalGuard = PortalGuard()
    auth: dict[str, str] = Field(default_factory=lambda: {"token_env_var": "HUBSPOT_SANDBOX_TOKEN"})
    pipeline_mapping: PipelineMapping = PipelineMapping()
    rate_limit: RateLimitProfile | None = None
    bot_actor_ref: str | None = None

    @model_validator(mode="after")
    def _rate_limit_fits(self) -> SandboxConfig:
        _check_rate_limit(self.rate_limit)
        return self

    @classmethod
    def load(cls, path: Path) -> SandboxConfig:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        try:
            return cls.model_validate(data)
        except ValidationError as exc:
            raise _invalid("invalid hubspot sandbox file", exc) from None


class EmulatorSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    data_file: Path | None = None
    data_db: Path | None = None
    knowledge_file: Path | None = None
    crm_file: Path | None = None
    faults: list[str] = Field(default_factory=list)
    portal_id: str = "1000001"

    @model_validator(mode="after")
    def _one_source(self) -> EmulatorSettings:
        if self.data_file is not None and self.data_db is not None:
            raise ValueError("set data_file or data_db, not both")
        return self


CHANNEL_CHAT: Literal["1000"] = "1000"
CHANNEL_EMAIL: Literal["1002"] = "1002"
CHANNEL_FORMS = "1003"


REPLY_TOKEN_ENV = "HUBSPOT_REPLY_TOKEN"  # noqa: S105 - variable name, not a secret


class ReplySettings(BaseModel):
    """Customer replies. The section's presence turns the adapter capability on; the core
    has its own switches on top."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: HubSpot user the reply is sent as (``A-<user id>``); HubSpot accepts agent actors only.
    sender_actor_id: str = Field(pattern=r"^A-\d{1,20}$")
    #: Live mode: the variable with the token that may send. Set it only in the approver's
    #: environment, never where the MCP server or the model runs (core ADR-013).
    token_env: str = Field(default=REPLY_TOKEN_ENV, pattern=r"^[A-Z][A-Z0-9_]{0,63}$")
    channel_ids: tuple[Literal["1000", "1002"], ...] = (CHANNEL_CHAT, CHANNEL_EMAIL)
    #: The e-mail channel account (its id in HubSpot) that answers messages of a web form. A form
    #: cannot carry an answer, so the reply leaves as an e-mail to the address in the form.
    #: ``None``: a conversation that began with a form gets no reply.
    form_reply_account_id: str | None = Field(default=None, pattern=r"^\d{1,20}$")
    #: Ticket property that says "legal or billing hold". Required: without a way to mark such a
    #: ticket, replies cannot be enabled (core ADR-013, section 6).
    hold_property: str = Field(pattern=r"^[a-z][a-z0-9_]{0,99}$")
    #: Values that mean "no hold", besides an empty property. Every other value is a hold.
    no_hold_values: tuple[str, ...] = ("false",)
    #: Delivery identifiers (e-mail address or chat visitor id) of test recipients.
    test_recipients: tuple[str, ...] = ()


CHANGE_TOKEN_ENV = "HUBSPOT_CHANGE_TOKEN"  # noqa: S105 - variable name, not a secret


class FieldChangeSettings(BaseModel):
    """Ticket changes that a person approved. The section's presence turns the
    capability on; the core has its own switches on top."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    fields: tuple[Literal["pipeline", "stage", "priority", "owner"], ...] = Field(min_length=1)
    #: Live mode: the variable with the token that may change tickets. Set it only in the
    #: approver's environment, never where the MCP server or the model runs (core ADR-013).
    token_env: str = Field(default=CHANGE_TOKEN_ENV, pattern=r"^[A-Z][A-Z0-9_]{0,63}$")


PropertyName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,99}$")]
FieldLabel = Annotated[str, Field(pattern=r"^[^\W_][^\n\r<>:]{0,59}$")]


class HubSpotSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["emulator", "live"] = "emulator"
    base_url: str = DEFAULT_BASE_URL
    token_env: str = "HUBSPOT_SANDBOX_TOKEN"  # noqa: S105 - variable name, not a secret
    sandbox_config: Path | None = None
    #: The number of the only HubSpot account that may be used. Before the first request, also
    #: before a read, HubSpot is asked which account the key belongs to and whether it is a test
    #: account. ``None``: no check before reading. The setup program sets it.
    test_account_id: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    #: One more certificate authority, for a company that reads HTTPS traffic. A file (.pem).
    ca_file: Path | None = None
    emulator: EmulatorSettings = EmulatorSettings()
    #: Owner id of the Private App / bot user; ``None`` takes ``bot_actor_ref`` from the sandbox
    #: config. Echo suppression and the note owner use it.
    bot_actor_ref: str | None = None
    reconcile_window_sec: int = Field(default=180, gt=0)
    rate_limit: RateLimitProfile | None = None
    conversations_enabled: bool = False
    #: Ticket property that holds the Conversations thread id (verify in the portal). It is read
    #: also while conversations are not, to notice one.
    conversation_thread_property: str = "hs_conversations_originating_thread_id"
    #: Read name, type and size of attachments (one request per file). Off by default: the Private
    #: App needs a scope for files, which HubSpot's guide does not name (verify in the portal).
    attachment_names_enabled: bool = False
    #: Download attachments when the core asks for one. Off by default: the Private App
    #: needs a scope for files (docs/hubspot-connector.md).
    attachment_downloads_enabled: bool = False
    knowledge_file: Path | None = None
    templates_file: Path | None = None
    #: Ticket property holding the ACL scope (a custom property; HubSpot has none built in).
    #: ``None`` leaves ``CanonicalTicketBundle.acl_scope`` empty.
    acl_scope_property: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,99}$")
    #: Ticket properties that customers fill in, for example in a form: name -> label for the
    #: reader. They are read and shown as the customer's text. HubSpot does not tell who may see a
    #: property, so no other one is ever delivered. Name here no property that only staff see.
    customer_fields: dict[PropertyName, FieldLabel] = Field(default_factory=dict)
    #: ``module:function`` that turns the raw CRM graph into context facts (internal provider).
    context_provider: str | None = None
    #: ``None``: the adapter cannot send customer replies.
    customer_replies: ReplySettings | None = None
    #: ``None``: the adapter changes no ticket field.
    field_changes: FieldChangeSettings | None = None
    timeout_sec: float = Field(default=15.0, gt=0)
    get_max_attempts: int = Field(default=3, ge=1, le=10)
    max_retry_wait_sec: float = Field(default=10.0, ge=0)

    @model_validator(mode="after")
    def _live_base_url(self) -> HubSpotSettings:
        if self.mode == "live":
            check_live_base_url(self.base_url)
            _check_rate_limit(self.rate_limit)
        return self

    @model_validator(mode="after")
    def _separate_reply_token(self) -> HubSpotSettings:
        if self.token_env in (REPLY_TOKEN_ENV, CHANGE_TOKEN_ENV):
            raise ValueError("token_env must not be the variable of a token that sends or changes")
        for name in ("customer_replies", "field_changes"):
            section: ReplySettings | FieldChangeSettings | None = getattr(self, name)
            if section is not None and section.token_env == self.token_env:
                raise ValueError(f"{name}.token_env must differ from token_env")
        return self

    @model_validator(mode="after")
    def _customer_fields_are_not_internal(self) -> HubSpotSettings:
        internal = {
            "hubspot_owner_id",
            "hubspot_team_id",
            "hs_pipeline",
            "hs_pipeline_stage",
            "hs_conversations_originating_thread_id",
            self.conversation_thread_property,
            self.acl_scope_property,
            self.customer_replies.hold_property if self.customer_replies else None,
        }
        if internal & self.customer_fields.keys():
            raise ValueError("customer_fields names a property that the helpdesk or staff fill in")
        return self

    def extra_ticket_properties(self) -> list[str]:
        """Ticket properties to read on top of ``mapper.TICKET_PROPERTIES``."""
        replies = self.customer_replies
        optional = (
            (replies.hold_property if replies else None, True),
            (self.acl_scope_property, True),
            (self.conversation_thread_property, True),
        )
        return [*(name for name, wanted in optional if name and wanted), *self.customer_fields]

    def what_is_read(self) -> dict[str, Any]:
        """The settings that decide which data a run gets. Never a key, an address, a path or an
        id of the account: the hash of these values is stored with each run."""
        return {
            "ticket_properties": sorted(self.extra_ticket_properties()),
            "acl_scope_property": self.acl_scope_property,
            "customer_fields": self.customer_fields,
            "conversations": self.conversations_enabled,
            "conversation_thread_property": self.conversation_thread_property,
            "attachment_names": self.attachment_names_enabled,
            "attachment_downloads": self.attachment_downloads_enabled,
            "context_provider": self.context_provider,
            "knowledge_file": self.knowledge_file is not None,
            "templates_file": self.templates_file is not None,
        }

    def effective_rate_limit(self) -> RateLimitProfile | None:
        """``None``: nobody has set one."""
        return self.rate_limit or self.sandbox().rate_limit

    def sandbox(self) -> SandboxConfig:
        return SandboxConfig.load(self.sandbox_config) if self.sandbox_config else SandboxConfig()


def parse_settings(config: Mapping[str, Any]) -> HubSpotSettings:
    try:
        return HubSpotSettings.model_validate(dict(config))
    except ValidationError as exc:
        raise _invalid("invalid hubspot adapter settings", exc) from None


def _invalid(what: str, exc: ValidationError) -> ValidationAdapterError:
    """Names the fields only. A message without a place is one of ours and holds no value."""
    fields = ", ".join(".".join(str(p) for p in e["loc"]) or e["msg"] for e in exc.errors())
    return ValidationAdapterError(f"{what}: {fields}")


LIVE_API_HOST = "api.hubapi.com"


def check_live_base_url(url: str) -> None:
    """The bearer token goes only to HubSpot's API over HTTPS."""
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != LIVE_API_HOST:
        raise ValueError(f"base_url must be https://{LIVE_API_HOST}")


def are_portal_ids(values: Sequence[str]) -> bool:
    """At least one id, and nothing but numbers: a forgotten placeholder of any form is refused."""
    return bool(values) and all(re.fullmatch(r"[0-9]+", value) for value in values)


def is_placeholder(value: str | None) -> bool:
    return value is None or not value.strip() or value.strip().startswith(PLACEHOLDER_PREFIX)
