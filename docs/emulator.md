# HubSpot emulator

_Status: implemented (`src/saf_adapter_hs/emulator/`). See "Implementation notes" at the end
for where the code differs from the original design._

## Purpose

A deterministic, offline stand-in for HubSpot that lets the **same adapter code** run in CI, in local development and
in `ticket-sim`, with no HubSpot account and no network.

## How it works

- Runs in the same process as a transport of the adapter's `httpx` client, exposing the
  CRM v3 and Conversations endpoints the live connector uses. The adapter does not know whether it talks to the
  emulator or to HubSpot.
- **Data sources** (one per run):
  - `data_file`: JSONL fixtures in the format of the core's suites (`generic_suite_v1.jsonl` or a private set of the
    same format).
  - `data_db`: a SQLite file with the same entities; writes made during the run are stored there and can be inspected.
- **As live:** a contact with an address under `.test` is refused (400, `INVALID_EMAIL`), so seeds use `example.com`.
  With `HubSpotEmulator.companies_for_contacts = True` (HubSpot's portal setting, off by default) a contact created
  through the API is linked to the company of its email domain, which is added when there is none.
  With `HubSpotEmulator.accepted_keys = {"…"}` (off by default) every other key is answered with 401.
  With `HubSpotEmulator.changes_batch_order = True` (off by default) a batch read answers in another order each time.
  HubSpot does this without any change of the objects (seen on the test portal, 2026-12-27).
- **Entities:** tickets, timeline (notes, emails, conversation messages), property history, knowledge articles,
  templates (snippets), owners / teams / pipelines (ACL), contacts, companies, deals and associations.
- **Determinism:** ids are given in sequence; times are ordered, but start from the present time.

## Fault injection [spec]

Configured per fixture case (`fault_injection`) or per run:

| Fault | Effect |
| --- | --- |
| `write_timeout_after_commit` | Note is stored, response times out → adapter must raise `WriteTimeoutUnknownOutcome` |
| `write_not_sent` | Once: no connection for a write of any kind (note, reply, ticket change) → `WriteNotSentError` |
| `occ_version_bump` | Ticket changes between read and write → `StaleContextError` |
| `silent_200_no_persist` | 200 returned but nothing stored → caught by before/after verify |
| `rate_limit`, `rate_limit_429` | 429 with `Retry-After` → `RateLimitError` |
| `server_error_5xx` | 5xx on reads → `TransientNetworkError` |
| `search_index_lag` | New objects appear in Search API only after a delay |
| `note_read_lag` | After the first note write, the next note batch read returns no notes (read-after-write lag; with `write_timeout_after_commit` the outcome stays unknown) |
| `write_error_500`, `write_error_500_after:<n>` | 500 on creates, all or from the n-th on |
| `duplicate_channel_message` | Not a switch: tests add the same message to a conversation themselves; the mapper keeps one entry |

Customer replies (`emulator/conversations.py`), each used once; the notes' faults do not affect replies:

| Fault | Effect |
| --- | --- |
| `reply_timeout_after_commit` | Message stored, response times out → `WriteTimeoutUnknownOutcome` |
| `reply_timeout_before_commit` | Nothing stored, response times out → `WriteTimeoutUnknownOutcome` |
| `reply_silent_200_no_persist` | Success answer, nothing stored → `SilentWriteFailureError` |
| `reply_rate_limit` / `reply_error_500` | 429 / 500 on the POST, nothing stored; never retried |
| `reply_delivery_failed` | Message stored with status `FAILED` |
| `reply_crossed` | The customer writes just before our message is stored → `ReplyRef.crossed` |
| `reply_text_changed` | A line is added to the stored text → `ReplyRef.text_changed` |
| `occ_version_bump` (existing) | Fires on the last version check before the POST → `StaleContextError` |

Test helpers on `HubSpotEmulator.conversations`: `open_thread`, `receive` (customer message), `comment`,
`update_thread`, `customer_address`, `texts`. A message also changes the ticket version by default
(`touch_ticket`); **whether live HubSpot does this is not verified.** The comparison below does not cover it, because it
creates no conversation thread.

## Sim backend

`create_sim_backend(config)` returns a `SimBackend`:

- `seed` — loads fixtures into the emulator (or, in live mode, creates objects in the sandbox and records them in
  `run_manifest_<run_id>.json`).
- `verify` — checks expected notes, audit events and absence of side effects.
- `cleanup` — removes everything in the manifest; live mode archives tickets and optionally GDPR-deletes test contacts.
- **Live guard [spec]:** live mode needs `--allow-live-sandbox`; the portal ID must be in `allowed_sandbox_portal_ids`
  and not in `forbidden_prod_portal_ids`, otherwise `SandboxGuardError` before the first write.

## Settings

Keys of `adapter.settings` (`HubSpotSettings`, unknown keys are refused). The emulator's own keys are nested under
`emulator:`.

| Key | Meaning |
| --- | --- |
| `mode` | `emulator` or `live` |
| `emulator.data_file` / `emulator.data_db` | Emulator data source (at most one). `data_file` loads JSONL fixtures into memory on every start (writes are lost on exit); `data_db` is a persistent SQLite file, e.g. one created by `saf-hubspot-emulator seed` |
| `emulator.crm_file` | CRM graph JSONL for `data_file` mode |
| `emulator.knowledge_file` | Knowledge articles of the emulated portal (JSONL) |
| `emulator.portal_id` | Portal id that the emulator reports, default `1000001` |
| `emulator.faults` | Run-wide fault list |
| `knowledge_file` / `templates_file` | Exported knowledge articles / snippets (JSONL) |
| `acl_scope_property` | Ticket property with the ACL scope; the emulator seed uses `saf_acl_scope` |
| `attachment_names_enabled` | Read name, type and size of attachments; default `false` ([connector notes](hubspot-connector.md)) |
| `attachment_downloads_enabled` | Download an attachment when the core asks for one; default `false` ([connector notes](hubspot-connector.md)) |
| `token_env` | Live only: name of the env var holding the Private App token |
| `sandbox_config` | Live only: path to `hubspot_sandbox.yaml` |
| `customer_replies` | Optional: turns the customer-reply capability on; see [customer-replies.md](customer-replies.md) |

Relative paths are resolved against the working directory of the process.

## Persistent emulator for Claude + MCP

`uv run saf-hubspot-emulator seed` seeds `.saf-demo/emulator.sqlite` through the sim backend (the same objects and
back-dated history as `ticket-sim seed`), writes `.saf-demo/saf.yaml` for `saf-mcp-server` and prints the ticket
ids. Per-ticket fixture faults are kept in memory by the sim backend only, so the persistent database has none.
See [claude-mcp-quickstart.md](claude-mcp-quickstart.md).

## Implementation notes

- **Transport:** `httpx.MockTransport` over a stateful in-memory (or file) SQLite store, not an ASGI app; no extra
  dependency. The adapter gets an ordinary `httpx.AsyncClient`, so the code path is the same as live. An adapter
  built by `create_adapter` owns its emulator: `aclose()` closes the database file. A caller who builds the emulator
  closes `emulator.db` itself.
- **Endpoints emulated:** account info (portal id), ticket pipelines, owners, CRM v3 objects (GET, PATCH, POST with
  associations), batch read, batch archive, search (see below), association lists of API version 2026-09 (paged, 500 per page), GDPR delete, Conversations
  thread messages. Routing uses the raw, percent-encoded path.
- **Search:** filters (EQ, IN, BETWEEN, GT/GTE/LT/LTE, HAS_PROPERTY, NOT_HAS_PROPERTY, CONTAINS_TOKEN as a
  substring match), `query`, one sort rule, paging and `total`. A request over a documented limit gets a 400: 5 filter
  groups, 6 filters in each and 18 in all, 200 results per page, 10,000 per search. So does an unknown operator, and a `query` with more than
  200 characters. As in HubSpot (compared on 31 December 2026), each word of `query` must be the beginning of a word in the subject, description, stage,
  category or ticket ID. The limit of 5 searches per second is kept by the client and not checked by the emulator.
- **Files:** `HubSpotEmulator.add_file(name, content)` stores a made-up file and returns its id for
  `hs_attachment_ids`. `download_location` makes `/download` answer with a redirect instead of the file; the emulated
  file host refuses a request that carries the key.
- **Clock and versions:** a logical clock (one-second steps); every change bumps `hs_lastmodifieddate`, which is the
  OCC version token. A note on a ticket also bumps the ticket; HubSpot does the same (compared on 31 December 2026).
- **Property history:** kept for `hs_pipeline_stage`, `hs_ticket_priority` and `hubspot_owner_id`, with `sourceId`
  so `list_audit_events` and echo suppression can be tested.
- **Back-dated seed (emulator only):** after a ticket is created, its `createdate` and the history rows written at
  creation move to the fixture's creation time (`created` event, else `ticket.created_offset_hours`); the fixture's
  audit events become property history at their exact offsets (so the SLA minutes of the fixture hold). Several
  changes of one property at the same offset keep only the last value (the states between them last zero time), and
  an initial value that would not precede the first change moves to 1 ms before it, with `createdate`; event ids
  (`ticket:field:timestamp`) stay distinct.
  Fixture values of `hs_pipeline` / `hs_pipeline_stage` are labels (`open`, `l2_engineering`). The current stage
  becomes the last label, because in HubSpot the current value is always the last one of the history and the core reads
  a difference as a lost change (waiting time "unknown"). A ticket without status changes keeps the portal's stage id,
  and the pipeline always keeps its id: its labels go into the history only. For a ticket whose
  current stage is such a label, the support chat takes its own stage from who wrote last. The live seed does not send
  `createdate`. HubSpot does accept one: on 2026-12-26 a ticket created on a test portal with a `createdate` of
  2025 showed that date in the property and in `createdAt`.
- **Ticket description:** the ticket's `content` is the first customer message of the bundle (entry
  `ticket:<id>`), dated no later than any other entry. It is left out when the earliest customer message already
  carries the same text, or contains it (at least 20 characters, e.g. an e-mail that adds a quote or signature). A
  longer description than that message is kept. The sim's `verify` timeline check does not count this entry.
- **Plain text:** every well-formed tag is removed (any element name, namespaced Office tags, comments,
  declarations, Word/Outlook conditional sections, CDATA; comment and CDATA blocks are removed by a linear scan,
  `<!-->` / `<!--->` are empty comments, and an unclosed opener is kept as text); customer text in angle brackets that is not tag syntax (`<<ignore …>>`, `<a few notes>`) is kept.
- **Note bodies:** kept as posted, that is as HTML (see "Note text is HTML in HubSpot" in
  [hubspot-connector.md](hubspot-connector.md)). HubSpot may clean or rewrite the HTML; the emulator does not. Code that
  reads the database itself uses `markup.note_text`.
  The emulator has no length limit and does not look at `[ref:…]` anchors; both rules are in the adapter.
- **Fault names:** run-wide (`faults`) or per ticket (seeded from the case's `fault_injection`):
  `write_timeout_after_commit`, `silent_200_no_persist`, `occ_version_bump` (on the second read of the ticket),
  `rate_limit` / `rate_limit_429` (every read), `server_error_5xx` (next read), `search_index_lag` (search returns
  nothing), `note_read_lag` (the next note batch read after the first note write is empty), `write_error_500` and `write_error_500_after:<n>` (creates from the n-th on). `duplicate_channel_message`
  is not a fault switch: tests add the same message to a Conversations thread directly.
- **CRM fields without a standard HubSpot property:** company tier and deal type are written into `description`
  (`saf_tier=…`, `saf_deal_type=…`); internal context providers read them from there.
- **Sim backend:** `ticket-sim --adapter hubspot`. Settings: `backend`, `allow_live`, `config_file`
  (`hubspot_sandbox.yaml`), `crm_file`, `knowledge_file`, `templates_file`, `state_dir`, `gdpr_delete_contacts`,
  `token_env`, `base_url`, `emulator_db`, `faults`, `context_provider`.
  - `seed` writes `run_manifest_<run_id>.json` after every created object, so an interrupted run can be cleaned.
  - `cleanup` uses only the manifest (never search), adds notes found through the tickets' associations (notes the
    agent wrote), archives in dependency order, optionally GDPR-deletes test contacts, warns if search still finds
    tagged objects, then clears the manifest.
  - Live guard: needs `--allow-live-sandbox`; placeholder or empty portal lists fail closed; the portal id from
    `/account-info/v3/details` must be allowed and not forbidden, before the first write.
- **Measured:** the generic suite (19 cases) runs `ticket-sim all` in about 0.5 s on a
  developer laptop.

## Comparison with HubSpot

The emulator imitates HubSpot from its documents and from single observations. One command asks a test portal and a new
emulator the same questions and fails when an answer differs:

```bash
uv run python scripts/smoke.py compare --backend live --allow-live-sandbox --allow-writes --env-file <private-config>/.env --config <private-config>/config/hubspot_sandbox.yaml
```

**First run against a test portal: 31 December 2026.** One of 41 answers differed: HubSpot refuses a search text with more than 200
characters, although its documents allow 3,000. The emulator now does the same, and a second run found no
difference. Run the comparison by hand before each release. It creates two marked tickets and one note and deletes them; guards and cleanup are those of the
[smoke tests](smoke-tests.md).

| Question | Compared |
| --- | --- |
| Ticket as stored | Subject, description and priority with special characters, umlauts, tags and an emoji |
| Search with words | Several words, another order, upper case, part of a word, a missing word, special characters |
| Search by number and time | Ticket numbers compared as numbers; the exact millisecond of a change. The list of changed tickets relies on both |
| Limits of the search | The highest allowed value and one more: results, filter groups, filters, sort rules, position, length of the text |
| What does not exist | A missing ticket alone and in a list, an unknown property |
| Refused records | A ticket without a stage, an unknown property, an address under `.test` |
| Internal note | Whether it changes the version of the ticket, and whether HubSpot changes its text |

**After a `FAIL`** correct the emulator, or, if the difference may stay, add it with its reason to `KNOWN` in
`tests/smoke/compare.py`. The list is empty: no known difference is left. An entry that is not true any more fails too.

**Not compared:** a message and the version of the ticket (the test creates no conversation thread), merged tickets (a merge
cannot be undone, and the cleanup never deletes a merged ticket), and how late the search shows a change (a time, not
an answer). These stay open guesses.

**Known, not compared by the command:** for the association list of an object that does not exist, HubSpot answers 200 with
an empty list, the emulator 404 (seen on 31 December 2026).

## Review round 1 changes

- Every request of a live run, reads included, waits for the portal check (`GET /account-info/v3/details`);
  a forbidden or unknown portal blocks the whole client. Empty portal lists and placeholder pipeline ids fail closed.
- Live `base_url` must be `https://api.hubapi.com`; `--set` cannot change harness-owned keys.
- Seeded tickets carry `hs_pipeline` and `hs_pipeline_stage` from `pipeline_mapping`; no custom properties are
  sent. The emulator now rejects tickets without a pipeline/stage and any `saf_*` property, like HubSpot does.
- Note lookups and cleanup read associations through the paged endpoint of API version 2026-09, so tickets with more than
  200 notes are handled; cleanup warns on tickets it could not list and runs control searches for tickets,
  companies, deals and contacts.
- `bot_actor_ref` comes from the sandbox config; only a numeric owner id is sent as `hubspot_owner_id`.
- Inbound customer messages are never marked as agent actions, even when they quote an anchor.
- Provider facts pass an allowlist (short flag-like keys and values) before they reach the context.

## Review round 2 changes

- Determinism: ids are sequential per emulator; the logical clock starts from wall time, so timestamps are
  ordered but not fixed across runs (the spec's "fixed clock per run_id" is not implemented).
- A refused portal check raises `SandboxGuardError`, which is an SDK `AuthError`: `ticket-sim` stops the whole
  run with exit code 3 instead of recording failed cases.
- `seed` refuses a run id whose manifest still lists objects (run `cleanup` first), and checks every
  association type id before the first write.
- `cleanup` keeps the state manifest when it reports warnings, so it can be run again.
- Outbound Conversations messages are agent actions only when the sender is the bot (or no bot is configured).
- Provider facts: booleans, numbers and single-token labels starting with a letter pass; text with spaces,
  `@` or a leading digit is dropped. A one-word label can still be a name, so providers must return only
  flags and labels.
