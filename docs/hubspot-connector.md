# HubSpot connector: requirements and safety rules

_What the connector must do, and how HubSpot behaves._

_Status: built. Sections 4 to 7 are the original requirements; where the code differs, see [Differences from the requirements](#differences-from-the-requirements) and the [implementation notes](#implementation-notes). Per ADR-012 the code lives in this repository; paths in the source that say `packages/saf-adapter-hs` mean this repo, and `mock_hubspot` / `hubspot_runner` mean `emulator/` and `emulator/sim_backend.py` here._

## 4. Functional and non-functional requirements

- **AdapterCapabilities for HubSpot:**
  - `supports_webhooks="full"`, `supports_incremental_cursor=True`, `supports_internal_notes=True`, `supports_structured_timeline=True`, `supports_customer_context=True`, `supports_knowledge_write=False` (v1), `supports_correlation_anchor=True`, `supports_optimistic_concurrency=True`, `supports_hard_abort_timeout=False` (by default HubSpot is treated conservatively: on a write timeout — RECONCILE, not a blind retry), `reconcile_window_sec=180`, `bot_actor_ref` (from config, the owner/app ID), `rate_limit_profile` (configurable from the portal's plan config — no hardcoding of someone else's quotas).
- **Reading and merging streams in `mapper.py`:**
  - Merges CRM Notes, Emails and (when the option is enabled) Conversations Inbox into a single chronological list of `CanonicalTimelineEntry` with deduplication by (`source_id`) and by the heuristic (`timestamp_sec`, `normalized_body_hash`) (protection against double-counting an email that appears in both Emails and Conversations).
  - `propertiesWithHistory` (`hs_pipeline_stage`, `hubspot_owner_id`, `hs_ticket_priority`) is normalized into `CanonicalAuditEvent` (with the `is_agent_action` flag by `bot_actor_ref` / `correlation_id`).
  - `get_customer_context` pulls Contact ↔ Company ↔ Open Deals (via an optional `context_provider` or the base projection) into a strict Allowlist DTO.
- **Safe write, Correlation ID, OCC and before/after verify:**
  - In `add_internal_note(ticket_id, body, correlation_id, expected_version=None)`:
    1. If `expected_version` is passed, first calls `get_ticket_version(ticket_id)` (`hs_lastmodifieddate`) → on mismatch raises `StaleContextError` (`STALE_CONTEXT_ABORT`) before sending the POST.
    2. Before the POST, calls `find_note_by_correlation_id(ticket_id, correlation_id)` — if the marker `[ref:<correlation_id>]` is already among the ticket's notes, returns the existing `WriteResult(already_existed=True)` without creating a duplicate!
    3. Appends the canonical anchor `[ref:<correlation_id>]` to the end of the note body (`hs_note_body`, HTML: the text is escaped once), performs exactly one `POST /crm/v3/objects/notes` with an association to the ticket.
    4. On timeout / connection loss, does not retry — immediately throws `WriteTimeoutUnknownOutcome(correlation_id=...)`!
    5. After 200/201, performs a control read (before/after verify) of the created note and checks for the presence of `correlation_id` — if the note is not found/not saved, returns the error `SilentWriteFailureError`!
- **Handling rate limits and HTTP errors in `client.py`:**
  - On 429, honours the `Retry-After` header (with jitter and a max-attempts limit — only for idempotent GET reads!).
  - On GET, a limited exponential backoff on 429/502/503/504 is allowed. On the note POST, automatic retry on timeout or 500/502/503/504 is strictly forbidden (ADR-005).
- **Absolute fuse against the production portal in ticket-sim:**
  - Without the `--allow-live-sandbox` flag, live HTTP to `api.hubapi.com` is blocked (only `--backend emulator` works).
  - With the `--allow-live-sandbox` flag: before any POST/DELETE, performs a GET of the portal metadata (or checks `HUBSPOT_PORTAL_ID`), verifies that it is present in `ALLOWED_SANDBOX_PORTAL_IDS` and absent from `FORBIDDEN_PROD_PORTAL_IDS` (fail-closed — if the lists are empty or do not match, immediate abort!).
  - All email addresses during seed are forcibly generated as `autotest+<run_id>+<slug>@<run_id>.example.com`, and ticket subjects are tagged with the prefix `[AUTOTEST:<run_id>]`.
- **Reliable seed → run → verify → cleanup cycle:**
  - **seed:** creates companies, contacts, deals, tickets, notes/emails (passing `hs_timestamp` in the past for activities), saves each created ID step by step into `state/run_manifest_<run_id>.json` (atomic write via `.tmp` + rename, so that if it fails midway, what was already created can still be cleaned up!).
  - For SLA scenarios (where HubSpot sets `createdate` to the current time), loads past events from the fixtures' audit events into the local `audit_events` table of the test `tenant_id`.
  - **run:** launches the supplied hook/runner (or the built-in dry-run smoke runner) over the list of tickets from the manifest.
  - **verify:** checks all `expect` rules of the fixture (including `fault_injection`: `write_timeout_after_commit`, `occ_version_bump`, `silent_200_no_persist`), a repeat run (idempotency of notes) and Zero-PII logs.
  - **cleanup:** deletes objects strictly according to `run_manifest_<run_id>.json` (first the associated notes/emails, then tickets, deals, contacts, companies via `/batch/archive`; for contacts — the optional flag `--gdpr-delete-contacts`), then performs a control check via the Search API by `[AUTOTEST:<run_id>]` (accounting for HubSpot indexing lag — logs a warning but does not fail if the manifest is already empty and everything is archived). Companies that HubSpot added for the run's contacts (linked to one, or with the domain `<run_id>.example.com`) are named in a warning and never deleted. Then cleans all 11 local SQLite tables of the test `tenant_id` (including a separate dev-only cleanup of `audit_trail_decisions`, allowed only when `SAF_TEST_MODE=1`) and the temporary Out-of-Band Blob Store directory.
- **Mock E2E speed:** a full run of `ticket-sim all --adapter hubspot --backend emulator` on a suite of 18 cases completes in ≤ 5 seconds without internet access.
- **Zero-PII logging:** neither saf-adapter-hs nor ticket-sim logs the value of the `Authorization` token, email bodies, email addresses or secrets — only `run_id`, `case_id`, `object_id`, HTTP status and `latency_ms`.

## 5. Contracts and schemas

_Source section title: "CLI contracts (ticket-sim) and HubSpot config"._

```bash
# 1. Fast local run (CI / default, 0 network)
uv run ticket-sim all --adapter hubspot --backend emulator \
  --fixtures <private-data>/suite.jsonl \
  --knowledge <private-data>/knowledge.jsonl \
  --crm <private-data>/crm_graph.jsonl \
  --audit <private-data>/audit_events.jsonl \
  --run-id run_local_01


# 2. Live run ONLY on a HubSpot Developer Test Account / Sandbox
uv run ticket-sim all --adapter hubspot --backend live --allow-live-sandbox \
  --config <private-config>/hubspot_sandbox.yaml \
  --fixtures <private-data>/suite.jsonl \
  --run-id run_sbx_20261221_01


# 3. Emergency cleanup after an interrupted run
uv run ticket-sim cleanup --adapter hubspot --backend live --allow-live-sandbox \
  --manifest <private-config>/state/run_manifest_run_sbx_20261221_01.json
```

Tried on a test portal on 2026-12-26 with three tickets of the synthetic suite and the built-in smoke note:

- **Not `all`, but `seed`, a pause, then `run`, `verify` and `cleanup`.** With `all` every note was stopped with
  `STALE_CONTEXT_ABORT`: the likely cause is that HubSpot still changes a new ticket shortly after its creation. With a
  pause of 60 seconds all three notes were written and all 7 checks passed.
- **HubSpot can add a company** for the e-mail domain of a new contact. The clean-up names it and leaves it. Delete it by
  hand if its domain begins with the run id.

Mandatory settings in `<private-config>/hubspot_sandbox.yaml` (all values below are placeholders):

```yaml
portal_guard:
  allowed_sandbox_portal_ids: ["<SANDBOX_PORTAL_ID>"]
  forbidden_prod_portal_ids: ["<PROD_PORTAL_ID_NEVER_TOUCH>"]
auth:
  token_env_var: "HUBSPOT_SANDBOX_TOKEN"
  # Rights of the normal token: docs/customer-replies.md, "Sending token for the live test".
  # Tests that create and delete records need more, on a test portal only:
  # crm.objects.tickets/contacts/companies/deals.write.
  # Attachments (off by default) need a right for files (verify).
pipeline_mapping:
  default_pipeline_id: "<HS_PIPELINE_ID>"
  default_stage_id: "<HS_STAGE_ID>"
  association_type_ids:
    ticket_to_contact: "<VERIFY_IN_PORTAL>"   # e.g. a standard HubSpot-defined ID
    ticket_to_company: "<VERIFY_IN_PORTAL>"
    ticket_to_deal: "<VERIFY_IN_PORTAL>"
    note_to_ticket: "<VERIFY_IN_PORTAL>"
rate_limit:
  requests_per_window: 50
  window_sec: 10
  max_concurrent_requests: 5
  daily_quota: null
bot_actor_ref: "<PRIVATE_APP_OWNER_OR_BOT_REF>"
```

## 6. Edge cases and failure modes

- seed fails on the 10th of 18 tickets (network/429) → the first 9 are already atomically recorded in `run_manifest_<run_id>.json`; the command `cleanup --manifest ...` correctly deletes exactly those.
- HubSpot Search API returns `total: 0` (indexing lag of 10–30 s) right after seed → cleanup still deletes all objects according to the manifest!
- `POST /crm/v3/objects/notes` returned 200 OK, but before/after verify does not see the note (`fault_injection="silent_200_no_persist"`) → `SilentWriteFailureError` is returned; the ledger status is not set to `SUCCEEDED`.
- The POST was cut off by a timeout after the actual commit (`fault_injection="write_timeout_after_commit"`) → the adapter throws `WriteTimeoutUnknownOutcome` without a repeat POST; a subsequent `find_note_by_correlation_id` finds the note and confirms `SUCCEEDED`.
- ticket-sim is run against a portal that is not in `allowed_sandbox_portal_ids` (or is in `forbidden_prod_portal_ids`) → `SandboxGuardError` before the first POST.
- The same message arrives simultaneously from Emails and Conversations → the mapper keeps exactly 1 `CanonicalTimelineEntry`.
- cleanup is run in production without `SAF_TEST_MODE=1` → the attempt to clean `audit_trail_decisions` is blocked (immutable table!).

## 7. Security, privacy, licensing and ADRs

- Strict fail-closed SandboxGuard (it must be impossible to accidentally pollute the production CRM).
- Real tokens only via env (`.env` in `.gitignore`).
- Zero PII in logs (httpx event hooks / logger redaction for the `Authorization` header and response bodies).
- Precise separation of the Private App Token (your own portal) vs OAuth (not needed until third-party portals).
- Compliance with ADR-002 (Allowlist DTO), ADR-005 (timeout ≠ error), ADR-008 (OCC, Echo Suppression).


## Differences from the requirements

| In sections 4 to 7 | Built |
| --- | --- |
| Capabilities | All as listed. Added later: `supports_ticket_search` and `supports_ticket_finder` (on), `supports_customer_replies` and `metadata_apply_fields` (off until configured) |
| `respx` or an ASGI app as the emulator | An `httpx` transport in the same process, see [emulator.md](emulator.md) |
| Loss of the connection always means an unknown outcome | The same once a write may have left. Without any connection it is `WriteNotSentError` (see the notes on the client below). An error while the stored note is confirmed is `SilentWriteFailureError`; a 5xx answer to the POST is `TransientNetworkError`. In both cases the core looks for the note |
| Knowledge from HubSpot | From exported files (`knowledge_file`, `templates_file`) |

## Settings

Keys of `adapter.settings` (`HubSpotSettings` in `config.py`). The names are final; an unknown name is refused.
[emulator.md](emulator.md#settings) explains mode, data, token and the switches. The others:

| Key | Default | Meaning |
| --- | --- | --- |
| `bot_actor_ref` | from `sandbox_config` | Owner id of the agent's notes, see "Changing `bot_actor_ref`" below |
| `conversations_enabled` | `false` | Read the messages of the ticket's conversations. While this and customer replies are off, a ticket **with** a conversation goes to a person, see "Incomplete tickets" below |
| `conversation_thread_property` | `hs_conversations_originating_thread_id` | Ticket property with the conversation's id. Verify it in the portal |
| `customer_fields` | empty | See [Form fields](#form-fields) |
| `field_changes` | off | See [Ticket changes after an approval](#ticket-changes-after-an-approval-off-by-default) |
| `context_provider` | none | `module:function` that adds facts about the customer |
| `rate_limit` | from `sandbox_config`, else 80 requests in 10 seconds | How many requests each client starts in a time window (`requests_per_window`, `window_sec`), and how many run at the same time (`max_concurrent_requests`). See "Pace of the requests" below |
| `reconcile_window_sec` | 180 | How long the core looks for a note whose outcome is unknown |
| `timeout_sec`, `get_max_attempts`, `max_retry_wait_sec` | 15, 3, 10 | Longest wait for the connection and for each piece of an answer; the whole request ends 40 seconds later at the latest. How often and after what longest wait a read is repeated. Writes are never repeated |
| `base_url` | `https://api.hubapi.com` | Live mode accepts no other address |
| `test_account_id` | none | The number of the only account that may be used. Before the first request of any kind, also a read, HubSpot has to confirm that the key belongs to it and that it is a test account. The setup program sets it |
| `ca_file` | none | A file (`.pem`) with one more certificate authority, for a company that reads HTTPS traffic |

## Versions of HubSpot's API

HubSpot replaces its numbered versions with dated ones. Read in HubSpot's documentation on 31 December 2026:

- **Association lists** use the dated version 2026-09: `GET /crm/objects/2026-09/{type}/{id}/associations/{to}`
  (`associations.py`). Before, it was `GET /crm/v4/objects/{type}/{id}/associations/{to}`. HubSpot's
  [guide](https://developers.hubspot.com/docs/api-reference/legacy/crm/associations/migration-guide) says that only the
  path changes. Its descriptions name the same answer (`results[].toObjectId`, `associationTypes`), the same paging
  (`paging.next.after`), at most 500 entries on a page, practically the same scopes and the same request limits.
  **Read once on a test account, 31 December 2026:** both paths gave the same answers. Type names in the plural and
  `conversations` are accepted, the usual key of the test account is enough, and a page larger than 500 is refused.
  **Not seen there**, because the account held no ticket: a ticket with links, and a second page.
- **Everything else** still uses v3 ([#24](https://github.com/JMartynov/saf-adapter-hs/issues/24)).
- **When v4 ends is unknown**, because HubSpot's pages disagree: the
  [changelog](https://developers.hubspot.com/changelog/deprecating-support-for-hubspot-v4-apis) says March 2027 (30 March), the
  [general migration guide](https://developers.hubspot.com/docs/api-reference/legacy/migration-guide) says September 2027
  for all numbered versions, v1 to v4. For v3 only September 2027 is named. Whether the old paths stop answering on
  that day is not stated.
- **The dated version ends too:** HubSpot supports each one for at least 18 months. 2026-09 was released on 8 September
  2026; HubSpot names no last day for it.

## Conformance Suite in CI

The checks CONF-01 to CONF-31 come from the core (`saf_adapter_sdk.conformance`); what each one proves is in
[adapter-plugins.md](https://github.com/JMartynov/support-agent-core/blob/main/docs/adapter-plugins.md).

1. The workflow `.github/workflows/ci.yml`, job `python`, runs on every pull request, on `main` and every night. It checks
   out the core next to this repository with the secret `CORE_READ_TOKEN` (branch: variable `CORE_REF`, default `main`).
2. `uv run pytest` runs `tests/emulator/test_adapter.py` against the emulator. The report is strict: a failed
   **or skipped** check fails the test, and so the job.
3. The variable `SAF_CONFORMANCE_REPORT` names the report file. The job uploads it as the artifact
   `saf-conformance-report`, also after a failed test: open the run on GitHub, section "Artifacts".

On your computer: `SAF_CONFORMANCE_REPORT=report.json uv run pytest tests/emulator/test_adapter.py`.

**State on 2026-12-30:** GitHub Actions is switched off for this repository. Until the owner switches it on, there is no
report from CI, and only local runs count.

## Which HubSpot field fills which field of the interface

| Field of the interface | In HubSpot |
| --- | --- |
| `status_ref` | `hs_pipeline_stage` |
| `priority_ref` | `hs_ticket_priority` |
| `group_ref` | `hs_pipeline` |
| `category_ref` | `hs_ticket_category` |
| `assigned_staff_ref` | `hubspot_owner_id` |
| `requester_ref` | The first contact of the ticket |
| `organization_ref` | The first company of the ticket |
| `open_sales_refs` | Deals of the contact that are not closed |

The names of priorities and categories come from the options of these two properties. If the key may not read them, the
tools show only the values; names of pipelines and stages are not affected.

## Form fields

HubSpot does not say who may see or fill a ticket property. So the connector reads no property as the customer's text
until its setting `customer_fields` names it, with a readable label:

```yaml
customer_fields:
  hs_ticket_category: Category
```

`read_ticket` then shows the filled ones as untrusted customer text, masked and shortened, and a reply or note may repeat
them. Name only properties that customers fill in, for example in a web form.
Owner, team, pipeline, stage, conversation, access scope and hold are refused. HubSpot changes a property without saying
so if a colleague edits it later. The default is empty: nothing is shown.

## Ticket changes after an approval (off by default)

`adapter.settings.field_changes` lets a person approve a change that Claude proposed
([core: ticket changes](https://github.com/JMartynov/support-agent-core/blob/main/docs/ticket-changes.md)).

| Key | Meaning |
| --- | --- |
| `fields` | Required. Any of `pipeline`, `stage`, `priority`, `owner`. The core has its own list on top |
| `token_env` | Live: variable with the token that may change tickets, default `HUBSPOT_CHANGE_TOKEN`; must differ from `settings.token_env`, which can be neither this default name nor `HUBSPOT_REPLY_TOKEN`. Set it only in the approver's terminal: the MCP server refuses to start with it |

- This is the only way to change a field. The older method `update_metadata` changes nothing: it refuses `mode="apply"`
  before any request, because it knows no approval. Its dry run compares the version and stays.
- A real portal is changed only if it is a test portal (as for customer replies), whatever the core's settings say.
- The stage must belong to the pipeline of the ticket after the change. A move to another pipeline needs its stage in the
  same proposal. Teams cannot be changed.
- The owner's name is read for the approval screen only. An owner without a first and last name cannot be assigned.
- HubSpot has no conditional update. Version and old values are read directly before the one request, so a very small gap
  stays in which somebody else may write.
- **The separation of the tokens holds only if the normal token cannot change tickets.** On the test portal it can
  (checked on 2026-12-30, [table](customer-replies.md#sending-token-for-the-live-test)): the MCP server's process technically
  could; no tool does.
- **Tested on the emulator only.** To check on a portal: which scopes the change token needs, and what HubSpot answers when
  a workflow or a required property blocks the change.

## Waiting minutes (SLA)

The part `times` of `read_ticket` adds up the time a ticket spent in stages that wait for the staff or for the customer. The
adapter reports each stage by its **id**. HubSpot says only whether a stage is open or closed, not who has to act, and
labels can be renamed, so the adapter does not guess. The core learns it from a policy file (`core.policy_files`):

```yaml
waiting_staff_statuses: ["1", "3"]    # New, Waiting on us
waiting_client_statuses: ["2"]        # Waiting on contact
not_waiting_statuses: ["4"]           # Closed: nobody waits
```

- These are the ids of the emulator's pipeline. Yours are in `GET /crm/v3/pipelines/tickets`. List every stage of
  every ticket pipeline in use.
- Write the ids in quotes: `"1"`, not `1`. The core does not accept a number.
- Set all three lists. A list that is missing keeps the core's own words, which match no stage id. A list in a later
  policy file replaces the same list of an earlier one.

If a ticket spent time in a stage that no list names, both numbers are **unknown**: `null` in the tool result, "unknown"
in a note. That does not mean that nobody waited.

For the emulator, `saf-hubspot-emulator seed` writes the file itself (`stage_policy.yaml`), and writes it again when it
is missing and `saf.yaml` names it. Do not edit it: `seed --reset` writes it anew. Put your own rules into another file
and pass it with `--policy-file`.

## Implementation notes

- **Client (`client.py`):** reads (GET, search, batch read) retry 429/502/503/504 and transport errors up to
  `get_max_attempts`, honouring `Retry-After` (capped by `max_retry_wait_sec`); writes are sent once. A write that
  times out raises `WriteTimeoutUnknownOutcome`; the caller reconciles with `find_note_by_correlation_id`.
  `WriteNotSentError` (adapter API 2.5) says that nothing left: the connection was refused or timed out while it was being
  opened, none was free, or a read before the write got no answer. **Every other error is unclear**, also an error while
  sending, a broken answer and the total time limit. Before 2026-12-30 an error while sending counted as "not sent".
  A 5xx answer to a write stays `TransientNetworkError`, which says nothing about the outcome. Logs hold
  only method, path template, status and latency.
- **List of changed tickets (`changes.py`, 2026-12-30):** `pull_changes` continues from the time of the last change, never
  from a position, because a changed ticket moves to the end and the others move up. HubSpot sorts by one property only, so
  if one moment fills a page, its tickets are read by their number. A new round goes back by one minute [proposed], because
  HubSpot's search shows a change late (10 to 30 seconds were seen after a seed; the delay is not measured). A ticket may come
  twice; the caller ignores what it knows. No program uses the list yet.
- **Time limit of a whole request (2026-12-30):** `timeout_sec` counts for each piece of an answer, so a slow answer could
  take for ever. A request, from the connection to the last byte, therefore ends after `timeout_sec` + 40 seconds
  [proposed, the same as in the osTicket connector]. A read may then be repeated; a write has an unclear outcome and is not.
  The waits for HubSpot's limits do not count. The download of a file has the time limit of the core instead.
- **Pace of the requests (2026-12-30):** `rate_limit` really limits the client; before, it was only reported to the core.
  - It counts for each key: the normal one, the one for replies and the one for changes. Another program with the same key
    is not seen, so choose a lower value then.
  - More than 100 requests in ten seconds is refused at the start: that is what HubSpot allows every account. Professional
    and Enterprise accounts may send 190; the connector does not make use of that. With a window longer than ten seconds
    the same 100 count, because all of them may start at once.
  - Whoever would wait longer than 30 seconds in the queue gets a `RateLimitError` at once, and so does whoever waited 30 seconds
    for a free place (`max_concurrent_requests`). So avoid a long window with few requests.
  - A write does not wait for a free place (`max_concurrent_requests`), because nothing may stand between the last look
    and the write. The download of a file is not counted. `daily_quota` is only passed on to the core.
  - Without the setting nothing changes: the client keeps to 80 requests in 10 seconds and the core is told 50. The
    emulator in the same process is not slowed down.
- **No proxy (2026-12-30):** proxies named in the environment (`HTTPS_PROXY`, `ALL_PROXY`) are not used, because every
  request carries the key. The osTicket connector does the same. If your computer reaches HubSpot only through such a
  proxy, the connector gets no connection: open an issue, a proxy could then become a setting. The certificate
  authorities of the operating system count, or only those from `SSL_CERT_FILE` or `SSL_CERT_DIR` if one of them is set.
- **Notes:** `add_internal_note` checks the version (OCC), looks for an existing note with the `[ref:<correlation_id>]`
  anchor, posts once, then reads it back; a missing note raises `SilentWriteFailureError`. Any other error
  after the POST was sent (read-back 429, auth, not found, version read) is also raised as `SilentWriteFailureError`
  (cause attached), so the caller reconciles instead of recording a failure (ADR-005).
- **The customer's other tickets (`customer_tickets.py`):** the part `other_tickets` of `read_ticket`. The
  contact of the ticket is the customer, the company of the ticket the organisation. Read-only, usually six requests:
  the ticket with its associations, `GET /crm/objects/2026-09/{contacts|companies}/{id}/associations/tickets`, a
  `POST /crm/v3/objects/tickets/batch/read` for each of the two, and the pipelines (open or closed). No name or address is read.
  - **Not guessed:** a ticket with several contacts is refused ("not clear whose tickets"). With several companies only the
    contact's own tickets are listed, without a contact only those of the company.
  - **Access:** the scope of each ticket (`acl_scope_property`) is compared after every batch of 100, before the list is
    cut. Batches are read until enough visible tickets are found.
  - **Limits:** at most 2,000 associations and 500 tickets are read for the contact, and the same for the company. Then the
    answer says that there may be more and newer ones, also when enough were found. The highest ids are read first; that these are the newest is an assumption, not a
    promise by HubSpot.
  - **Scopes:** no new ones expected: reading tickets, contacts and companies. HubSpot's pages for associations list many
    accepted scopes, not the minimum.
  - **To check on the portal:** these scopes, and that a merged or archived ticket is not listed.
- **Ticket search (`search.py`):** `search_tickets` and `count_tickets_by_status` on `POST
  /crm/v3/objects/tickets/search`. The core offers them as `find_tickets` when `mcp.ticket_search` is
  on. Statuses come from the ticket pipelines, so filtering by pipeline means naming its statuses.
  - **Access:** HubSpot filters by `acl_scope_property`, and every result is checked again. Without that setting every
    ticket is visible, as when it is opened by its id. A search can use up to 4 scopes; more, or 3 and more together with
    many filters, exceed HubSpot's limits and are refused. **Make the scope property a list** (dropdown), not a text:
    HubSpot compares a text without regard to upper and lower case, so its numbers could include a hidden ticket. With a
    text, or if the type cannot be read, the total and the numbers per status are therefore unknown. Lists are right in
    both cases.
  - **Text** is compared with the subject, description, status ID, category and ticket ID. E-mails, chats and notes are
    not searched.
  - **Open or closed** is taken from `ticketState` of each stage. If a stage does not have it, the filter is refused. A
    result itself names no state, because an opened ticket has none either.
  - **Limits:** each client sends at most 5 searches per second. Several processes with one account can still get a 429,
    which is repeated and then reported. HubSpot lists at most 10,000 tickets for one search; the page after that is
    refused with a message, so that the end of the list is not taken for the end of the tickets. A count needs one search
    per status.
  - **Known limit of the pages:** HubSpot counts pages by position. If a ticket changes while somebody reads on, another
    ticket can move to a page already read and be missed (oldest change first), or appear twice (newest first). For a list
    that must be complete, start again or use a filter that gives one page.
  - **To check on the portal:** the `/crm/v3` path, the scope for pipelines, how several words are combined, whether
    `ticketState` is returned, whether `total` is right above 10,000, whether HubSpot names a next page at
    that limit, whether EQ on the scope property works, what a property that does not exist gives, and which scope reading
    a property needs.
- **Note text is HTML in HubSpot:** `add_internal_note` takes plain text and escapes it exactly once (`markup.note_html`:
  `<`, `>` and `&`, a line break becomes `<br>`), so `<your-host>:27017` or an `<img …>` from a ticket is shown as text
  and never becomes markup. Callers must not escape. It is the only path that writes `hs_note_body` during work; the test
  seed uses the same function. Reading decodes once, so a customer's `&lt;b&gt;` stays as typed; the timeline joins the
  lines of a note with spaces as before, `markup.note_text` keeps them. Notes written before this change hold the text
  unescaped and still read as before. **Checked on the test
  portal (2026-12-23):** HubSpot stored and returned `hs_note_body` unchanged, with nothing after the last character;
  `hs_body_preview` holds the text with the entities decoded. Not confirmed yet: how the note looks on the HubSpot screen.
- **Note identity:** only the anchor `[ref:<correlation_id>]` at the very end of a note counts (markup and spaces may
  follow it). Notes quote ticket text, and a customer can write `[ref:…]` too (other ticket systems put such marks into
  their mails), so any other anchor is text. On writing, `[ref:` inside the text becomes `(ref:`. Notes written before
  this change are still found, because their own anchor is the last one. If a person adds text after the anchor in
  HubSpot, the note loses its identity: it is no longer recognised as the agent's, and a second computer with its own
  database (or a later retry) can write the same note again. E-mails and chat messages carry no anchor of the agent: one
  in them is a quote, and "written by the agent" is decided by the owner or sender alone.
- **Whose note it is:** the id in the anchor must be one of the framework: `saf-…` (runs, chat notes with `.warn`,
  `.hitl.<reason>[.<hash>[.part]]` and `.eng.<hash>`, `ticket-sim`), `conf-…` (conformance suite) or `smoke-…` (live smoke test). Other ids
  are refused on writing and are plain text on reading. With `bot_actor_ref` set, a note that belongs to another owner is
  never the agent's, so a pasted copy does not hide the real note. A note without an owner is judged by its anchor alone.
  If a person makes someone else the owner of an agent note, it loses its identity as well.
- **Changing `bot_actor_ref`:** the adapter writes a numeric reference as the owner of each note. After a change to another
  owner id, the notes with the old owner are no longer the agent's: they are not found by their id, not counted, and read as
  notes of a colleague. A repeated write can then create a second note. Notes without an owner keep their identity. So set
  the reference before the first use, and change it only when no write is open.
- **Set `bot_actor_ref` to a numeric owner id before the first real customer.** A note without the agent's mark at its end is
  recognised as the agent's own only if it belongs to this owner in HubSpot. Without the setting, with a value that is not a
  number, or for notes from before it was set, a note that somebody edited can be written a second time after a restore of
  the program's database.
- **A reference that is not a number** (such as `saf_bot`) is not sent, so notes have no owner and are recognised by their
  anchor. No owner id can equal it, so every note with an owner counts as someone else's. On the test portal (2026-12-23) a
  note posted with the private app key had no `hubspot_owner_id`, also not after 20 seconds; its `hs_object_source` was
  `INTEGRATION`.
- **Approved replies are `staff`:** a reply that the agent prepared and a person approved is read as a colleague's message,
  not as an action of the agent. Its sender is a user (`A-<user id>`), `bot_actor_ref` is an owner id, and a person took the
  decision. So that an unattended run (Mode A) still recognises it, each Conversations message has `message_ref`, the id
  that sending returned. A core with adapter API 2.2 finds it in its own ledger and starts no further run and no note, if
  replies and runs share one database (`tests/emulator/test_reply_echo.py`). A core with adapter API 2.0 or 2.1 ignores the
  field; there, each reply still causes one more run and one more internal note, and no loop.
- **Note length:** at most `MAX_NOTE_BODY` = 65,536 characters of escaped HTML [proposed: the real limit and its unit are
  not confirmed on a portal]. A longer note is refused before the POST with a `ValidationAdapterError` that names both
  lengths; it is never cut, because a cut would remove the anchor.
- **Note markers:** `list_note_correlation_ids` returns the `[ref:…]` anchor of every note on the ticket (associations, all
  pages). The MCP server counts saved chat notes with it.
- **Timeline:** emails, notes and (with `conversations_enabled`) Conversations messages; duplicates across streams are
  merged by id, or by the same second and the same normalised body. The first copy wins (e-mails before Conversations)
  and takes over the `message_ref` of the other one; if two different messages became one entry, it has none. An exception:
  a copy with an unknown direction gives way to one that support is known to have written; its attachments
  are kept. The checks for a customer reply leave out only such an unsure copy and see every other entry. Whether
  HubSpot gives both copies the same second is [unverified, check live]; if not, the unsure one counts as the
  customer's. The thread id property
  (`conversation_thread_property`, default `hs_conversations_originating_thread_id`) **must be verified in the
  portal.**
- **Incomplete tickets:** the connector sets `is_source_incomplete` (adapter API 1.5) when it could not read
  everything, and the core gives the ticket to a person (`ticket_incomplete`). It does so for
  - more than 200 e-mails or 200 notes (`MAX_TIMELINE_OBJECTS`, each kind on its own); the newest are read;
  - an e-mail or a note that HubSpot names for the ticket but does not return;
  - a thread with more than 2,000 messages, or a ticket with more than 100 threads;
  - an e-mail, a note or a message with neither a readable text nor a file; HubSpot may have kept the text back;
  - a thread that the thread property names and that no longer exists;
  - a conversation, while `conversations_enabled` and customer replies are both off (owner's decision of
    2026-12-26). The engineer sees at the top of the ticket that it was not read, and an automatic run stops. The thread
    property and the association show it with the right to read tickets alone (checked on the test portal on 2026-12-27
    with a ticket from a web form). This costs one more request each time a ticket without the property is read; the work list
    reads up to 20 tickets. If HubSpot refuses
    it, the ticket counts as incomplete too. **An e-mail from the connected inbox is a conversation as well**, even if
    its text was already read as an e-mail [unverified, check live]. So with such an inbox switch
    `conversations_enabled` on, else nearly every ticket goes to a person;
  - a message that HubSpot shortened (`truncationStatus`) when `original-content` gives no full text or is refused, and a
    message that has only formatted text.

  A passing error (rate limit, time-out, error 5xx) does not count: the ticket is read again later. If HubSpot answers one
  message with 5xx every time, the ticket cannot be opened at all.
  With `conversations_enabled` or customer replies, all threads of the ticket are read, and the one that the thread
  property names. A customer reply is refused (`message_not_readable`) when an e-mail or a note is missing or empty.
  **Not reported:** an e-mail or a note with a file and without a text, files beyond the ten newest, comments in a thread, archived messages, threads marked as spam, the
  subject of a single e-mail, and other records of a ticket: calls, meetings, tasks, postal mail, and logged SMS, WhatsApp
  or LinkedIn messages (`communications`).
  [unverified, check live]: the values of `truncationStatus` (a missing one counts as full text), whether `original-content` works without the permission to
  send replies, and whether HubSpot always returns every e-mail and note that it names.
- **E-mail direction:** only `hs_email_direction` = `EMAIL` (sent from the CRM, or sent and logged with the BCC address)
  counts as written by support. `INCOMING_EMAIL` (a reply to a logged e-mail), `FORWARDED_EMAIL` (forwarded to the CRM)
  and a missing or unknown value count as the customer's, so that every stop-topic rule sees them. These are the three
  values in HubSpot's [guide for e-mails](https://developers.hubspot.com/docs/api-reference/latest/crm/activities/emails/guide), read on
  2026-12-23; its list says "include", so more may exist. Which values a real portal holds is [unverified, check live].
  A colleague's mail that was forwarded to the CRM therefore also counts as the customer's and can stop a ticket.
- **Message direction:** the same rule: only `direction` = `OUTGOING` counts as written by support. `INCOMING`, a missing
  and an unknown value count as the customer's.
- **Attachments:** the ids come from `hs_attachment_ids` of notes and emails
  ([notes](https://developers.hubspot.com/docs/api-reference/crm-notes-v3/guide),
  [emails](https://developers.hubspot.com/docs/api-reference/latest/crm/activities/emails/guide)). The bundle lists the newest 10. With
  `attachment_names_enabled: true` the adapter also reads name, type and size of each file with
  [`GET /files/v3/files/{fileId}`](https://developers.hubspot.com/docs/api-reference/files-files-v3/guide); without it the
  bundle says "name and size not read". Reading a ticket downloads no file. Each file is asked for once; if the read is refused or the answer is not a JSON
  object, the ticket still opens. Names are shown as one line of at most 120 visible characters.
  **Unverified, not run against a portal:** the scope for this request (related endpoints name `files`), and that its answer
  holds `extension` and `size` (the guide names only `name`; the reference of a related endpoint lists all three). Size 0
  means unknown. Files of Conversations messages are read the same way, see "Files from web forms" below.
- **Attachment downloads, off by default:** with `attachment_downloads_enabled: true` the adapter answers
  `download_attachment_stream` with
  [`GET /files/v3/files/{fileId}/download`](https://developers.hubspot.com/docs/api-reference/files-files-v3/guide).
  The core calls it only for its attachment tools, which have their own switch, and limits size and time.
  The switch is `mcp.attachments.enabled` in `saf.yaml`; it works with and without the support chat:

  ```yaml
  adapter:
    settings:
      attachment_names_enabled: true
      attachment_downloads_enabled: true
  mcp:
    attachments:
      enabled: true
      closed_statuses: ["<id of the closed stage>"]   # the files of a closed ticket are deleted
  ```

  File contents go to Claude unmasked. All fields:
  [core documentation](https://github.com/JMartynov/support-agent-core/blob/main/docs/mcp-configs/README.md).
  - A file is asked for once, without a retry, and handed on piece by piece. A compressed answer is refused.
  - Redirects are followed by the adapter itself: at most 3, only HTTPS on the usual port, only to the configured API
    host or to `*.hubspotusercontent-<region>.net`. The key goes to the API host only.
  - The log holds the status and the time, never the address, the name or the contents.
  - **Seen on the test portal (region `eu1`, 2026-12-26):** the download answers with the file itself, without a redirect.
    **Unverified:** which scope is enough (the reference lists `files`, `files.read` or `files.ui_hidden.read`).
  - **Files from web forms:** HubSpot puts them on the form's message in the conversation, not on an e-mail or a
    note. They are read when `conversations_enabled` or the customer replies are on, with the same two file requests.
    The file name holds a number and the name of the form field before the customer's own name. Seen on the test
    portal on 2026-12-26 with a contact property of the type file.
  - **Files from the chat window of a website:** HubSpot puts them on the chat message, like files from a web form. Seen
    on the test portal on 2026-12-27 with a text file.
  - **Unverified:** forms with HubSpot's own ticket field "File upload" (it needs a paid plan).
- **Knowledge and templates:** read from exported files (`knowledge_file`, `templates_file`); the HubSpot KB API is not
  used in V1.
- **Customer context:** the base projection holds only references (contact, company, open deals); facts such as VIP,
  renewal risk or sales follow-up candidates come from an optional `context_provider` (`module:function`) that
  the installation supplies.
- **What was checked live:** single facts on the test portal since 2026-12-22, each named with its date here, in
  [smoke-tests.md](smoke-tests.md#hubspot-service-keys) and in [customer-replies.md](customer-replies.md). Everything marked
  "unverified" or "to check on the portal" is still open. No production portal was used.
