# Smoke tests: HubSpot, MCP server, Claude, workflow

One command, one line per step: `PASS`, `FAIL` or `SKIP`, each with a reason. The exit code is 0 without a `FAIL`,
1 with one, 2 for a wrong command line and 130 after Ctrl+C. A `SKIP` was **not tested**, and the summary counts it
separately. `NOTE` lines are information only.

Needs the sibling `support-agent-core` checkout (see the [README](../README.md)). Run everything from the
`saf-adapter-hs` checkout.

## Emulator (no account, no key, no network)

```bash
uv run python scripts/smoke.py all --backend emulator --allow-writes
```

Replace `all` with `hubspot`, `mcp`, `claude` or `workflow` to run one check. Without `--allow-writes` only the
read-only steps run.

## Live test portal

`<private-config>` is the private folder or repository with your key file and sandbox configuration. First the
read-only run, then the one with writes:

```bash
uv run python scripts/smoke.py hubspot --backend live --allow-live-sandbox --env-file <private-config>/.env --config <private-config>/config/hubspot_sandbox.yaml
uv run python scripts/smoke.py all --backend live --allow-live-sandbox --allow-writes --env-file <private-config>/.env --config <private-config>/config/hubspot_sandbox.yaml
```

What must be set before (the run names whatever is missing):

| Where | Setting |
| --- | --- |
| `--env-file` | the key, in the variable that `auth.token_env_var` of the config names (default `HUBSPOT_SANDBOX_TOKEN`), and `HUBSPOT_PORTAL_ID` |
| `--config` | `portal_guard.allowed_sandbox_portal_ids`: the test portal |
| `--config` | `portal_guard.forbidden_prod_portal_ids`: the real id of the production portal. The guard refuses an empty list and anything but numbers in both lists, and there is no bypass |
| `--config` | `pipeline_mapping`: pipeline, stage and the association types ticket→contact, ticket→company, contact→company, note→ticket |

**What may a key do?** This sends two requests that HubSpot cannot carry out, so it needs no `--allow-writes`:

```bash
uv run python scripts/smoke.py rights --backend live --allow-live-sandbox --env-file <private-config>/.env --config <private-config>/config/hubspot_sandbox.yaml
```

Add `--key-variable NAME` for another key of the file. On the emulator the check is only skipped.

Only the two named variables are read from the file; without `--env-file` they come from the environment.

### With real Claude

Add `--allow-claude`. It uses your Claude subscription through the Claude driver of the end-to-end suite, so its requirements apply:
`CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token` and no `ANTHROPIC_*` key (see
[claude-mcp-quickstart.md](claude-mcp-quickstart.md)). Without the flag the token is not even looked up.

```bash
uv run python scripts/smoke.py all --backend emulator --allow-writes --allow-claude
uv run python scripts/smoke.py all --backend live --allow-live-sandbox --allow-writes --allow-claude --env-file <private-config>/.env --config <private-config>/config/hubspot_sandbox.yaml
```

| Command | Claude sessions |
| --- | --- |
| `claude` | 2: one very small, one that uses an MCP tool (always on a temporary emulator) |
| `workflow` | 1 |
| `all` | 3 |

A session has several model requests. Nothing is repeated, and a session ends after 2 to 7 minutes at the latest or at
the CLI's own estimate of $2 (an estimate, not a charge). `--claude-model` selects the model (default
`claude-opus-5-6`).

| Situation | Result |
| --- | --- |
| No sign-in, subscription limit reached, or usage above 80 % after a session | `SKIP` with the reason |
| An API key or a machine policy is set, wrong kind of token, paid extra usage possible, billing state not verified | `FAIL`, "BLOCKED by a guard" |

After such a stop no other session starts, and nothing is created in HubSpot for it.

When runs with a real model must be repeated: [the rule](claude-mcp-quickstart.md#when-it-must-be-repeated).

## What each check proves

| Check | Proves | Does not prove |
| --- | --- | --- |
| connection | The key is set and accepted, it belongs to the portal in `HUBSPOT_PORTAL_ID`, and the `SandboxGuard` accepts that portal. Nothing else is sent before that | |
| `hubspot` | Read access to tickets, contacts, companies, deals, emails, notes, owners and ticket pipelines, with one line per missing scope; the configured pipeline and stage exist. With `--allow-writes`: a company, a contact and a ticket are created and linked, the links are read back, a second ticket from the same email reuses the contact, an internal note is added and read back | Webhooks, conversations, writing emails, other pipelines |
| `mcp` | The real `saf-mcp-server` starts over stdio, lists exactly the 3 expected tools (`read_ticket`, `search_knowledge`, `write_note`) and ends by itself with no process left. With `--allow-writes`: it reads a ticket, writes one internal note, and HubSpot shows that note on an unchanged ticket | The HTTP transport, the other tools' results |
| `claude` | A very small Claude call, and one that must use an MCP tool. It runs on a temporary emulator, never on HubSpot. `SKIP` without `--allow-claude` | Quality of the answers (that is what the end-to-end runs show) |
| `rights` (only when named, never in `all`; live only) | Whether the key could send a reply or change a ticket. It sends two requests that HubSpot cannot carry out: a message without a text to a conversation that does not exist, and an unknown property on a ticket that does not exist. 403 is a `PASS` | Every other right. That a 403 comes from the rights and not, for example, from a proxy: compare it once with a key that has the right |
| `compare` (only when named, never in `all`; live only, needs `--allow-writes`) | The emulator gives the same answers as the test portal to seven groups of questions, see [the list](emulator.md#comparison-with-hubspot). To be run by hand before each release | Everything that is listed there as not compared |
| `workflow` | A ticket enters through the HubSpot API; the agent reads it, searches the knowledge base and records a note through the MCP server; HubSpot shows exactly one note and an unchanged ticket. The agent is Claude with `--allow-claude`. Without it, it is a **scripted stand-in, not Claude,** on the emulator, and the check is `SKIP` on live | The quality of the note (that is what the end-to-end runs show). Any reply to the customer: the smoke test has no such step yet and always shows it as `SKIP` |

"Unchanged" compares subject, text, pipeline, stage, priority and owner. The emulator changes the
modification date when a note is added; whether HubSpot does is not verified until `compare` has run.

## No garbage

- Every test record carries `[AUTOTEST:<run id>]` or the address
  `autotest+<run id>+customer@<run id>.example.com`. The test company has the same domain, which no other record has.
  `example.com` is reserved and has no mail service; HubSpot refuses addresses under `.test`.
- Before a create is sent the run's manifest (`state/smoke/smoke_manifest_<run id>.json`, git-ignored, no key in it)
  says so, with the time; the id is added right after the answer. A create is never sent twice.
- Cleanup runs after success, failure, the time limit (`--time-limit`, 600 s per write test) and Ctrl+C. A second
  Ctrl+C ends it; the manifest stays for the cleanup command. The MCP server and the agent have ended before it starts.
- **Proof before each delete attempt.** A manifest entry is not enough: the object is read first. It must answer under
  its own id, have no merged records, and carry this run's exact tag (ticket subject, company name), address (contact)
  or marker (note). A note must also hang on a proven ticket of the run and on no other; only the marker
  `smoke-<run id>` is enough by itself when the ticket was deleted by hand. Otherwise it is not deleted and is a `FAIL`
  with its id. After the delete the id is read again and must be gone.
- **Note markers.** Accepted are `smoke-<run id>` and the correlation id that the MCP server derives for this run's
  ticket, also with the server's suffix for a warning (`.warn`), a plan for a metadata change (`.plan`,
  `.plan.warn`) or a hand-over (`.hitl.<reason>`, with a
  hash of its text and `.part` when it shows only a part). It is written to the manifest before the note. A marker with a suffix counts only when the
  run's own MCP server database lists exactly this marker; the test reads it when the agent has ended. If the test is
  killed before that, such a note and its ticket stay, and you check them by hand.
  The server writes one note per marker, so two notes with the same marker are not deleted.
  Any other `saf-…` anchor is somebody else's note.
- **Lost answers.** The cleanup looks for the object by the run's tag, address or note marker, several times because
  HubSpot's search index lags; a failed search is repeated and never counts as "nothing". If more objects are found
  than creates are open, somebody made a copy: none is deleted, all are reported. If nothing is found, the run ends with
  a `FAIL` and the entry stays: only a later `cleanup --apply`, more than 10 minutes after that create, may conclude
  that it never happened.
- **Already gone** needs two "not found" answers some seconds apart. In the run that made the object it is a `FAIL`,
  because somebody else must have deleted it; in a later cleanup it is fine.
- **A ticket goes last.** It is kept while its notes could not be read, a note may still appear, one of its notes is
  not deleted, or somebody else wrote a note on it. If the ticket of a lost note is gone, the run stays unfinished:
  look for the note by hand.
- **Companies that HubSpot adds.** With the portal setting for it on, HubSpot adds a company for the domain of a new
  contact. The test creates its own company with that domain first. If HubSpot still adds one, it is deleted only if
  all of this holds: the run's exact domain, source `CRM_SETTING`, no name, not merged, newer than the test contact,
  which is deleted already, and no link to contacts, tickets, deals, notes, emails, calls, tasks or meetings of others.
  The links are read first and the company itself last, directly before the delete. Any other added company is a `FAIL`
  with its id and source until a person has removed it. Only a company that is older than the test contact and has
  another domain is just a `NOTE`.
- The contact's company links are read every 5 seconds, at least 3 times and until 30 seconds after the contact was
  created, before the contact is deleted. At the end 3 searches in a row, 5 seconds apart, must show nothing. A company
  that HubSpot adds only after that **cannot be excluded**; the output says so. Look at the portal's companies once
  after the first runs.
- The portal's totals before and after are compared as well. Other people may change the portal meanwhile, so a
  difference is a `SKIP` ("not conclusive"), not a `FAIL`.
- One writing run or `cleanup --apply` at a time per `--state-dir`; a second one stops with a `FAIL`. The lock ends with
  the process. It does not protect against a run with another state directory or on another machine.

Runs that did not finish their cleanup are listed at every start. A manifest that cannot be read, was renamed, or says
"clean" while something is left is a `FAIL` in every live run until a person has looked at it. The first command lists
what is left, the second one deletes it. Records of another portal are never touched and are a `FAIL` with `--apply`.

```bash
uv run python scripts/smoke.py cleanup --backend live --allow-live-sandbox --env-file <private-config>/.env --config <private-config>/config/hubspot_sandbox.yaml
uv run python scripts/smoke.py cleanup --apply --backend live --allow-live-sandbox --env-file <private-config>/.env --config <private-config>/config/hubspot_sandbox.yaml
```

**Limits.** "Deleted" means moved to HubSpot's recycle bin, from which records can be restored for a time (90 days for
CRM records, according to HubSpot's help pages). The tests create no conversation thread. HubSpot's API can archive
threads (`DELETE /conversations/v3/conversations/threads/{id}`, permanently removed after 30 days); a test that
creates threads has to add that to the manifest and the cleanup.

HubSpot may still work on a new ticket when the MCP check writes its note. The server then answers `STALE_CONTEXT` and
writes nothing; the check reads the ticket again and tries once more. A second time is a `FAIL`.

After a `FAIL` the MCP server's log is copied, without the key, to `logs/` in the state directory; a `NOTE` names it.
There is no such log for the server that Claude starts.
A `400` from HubSpot is shown with the refused property and error name, for example `email (INVALID_EMAIL)`, never with
a value.

## Safety

- The key is never printed or put on a command line. It is written to a file only for the live workflow with Claude: the
  Claude driver puts it into the session's private MCP configuration (readable by the current user only) and deletes that
  file once the server is connected.
- The MCP server's process gets a short list of variables plus the key, nothing else: system paths and language,
  `SAF_AI_ENABLED`, and the proxy and certificate settings that this process uses too (`HTTP_PROXY`, `HTTPS_PROXY`,
  `ALL_PROXY`, `NO_PROXY`, `SSL_CERT_FILE`, `SSL_CERT_DIR`). The connector itself uses no proxy. A proxy address with a password in it is therefore passed
  on as well. With Claude, the Claude Code process starts the server and decides what else it passes on.
- The smoke test's guard runs first. The MCP server gets the same key and configuration, and its adapter checks the portal
  id against both lists again before its first live write. It does not check before reading.
- Claude is only ever called through the Claude driver of the end-to-end suite and its paid-usage guards.

## HubSpot service keys

| Fact | Status |
| --- | --- |
| A service key is sent as a bearer token to the REST APIs; it cannot be used for webhooks | HubSpot documentation |
| `/account-info/v3/details`, tickets, contacts, companies, deals, notes, emails, owners and ticket pipelines can be read | Confirmed on the test portal, 2026-12-22 |
| Reading emails needs the scope `sales-email-read` | Confirmed on the test portal, 2026-12-22 |
| Creating and deleting notes: HubSpot lists `crm.objects.contacts.write` and `crm.objects.tickets.write`, among others, as accepted scopes | Documentation only; the live run with writes shows it |
| HubSpot refuses an email address under `<run id>.example.test` (400, `INVALID_EMAIL`) and accepts one under `<run id>.example.com` | Confirmed on the test portal, 2026-12-22 |
| For a contact with a new domain HubSpot adds a company within 8 seconds: that exact domain, no name, source label `CRM_SETTING` | Confirmed on the test portal, 2026-12-22 |
| HubSpot adds none when a company with that domain exists and is linked in the same request | Unknown until the next live run with writes; the cleanup handles both |

## How Claude is called

`GuardedClaude` in `tests/smoke/claude.py` is an adapter over `saf_testkit.driver.run_agent`; there is no second driver.
Environment, machine policy, model, token and usage are checked before each session, and before anything is created in
HubSpot. The driver returns only when Claude and its MCP server have ended, so the cleanup never runs next to them. If
no note is found, the server's own database decides whether one may have been sent: it has a row for every write call
whose ticket was opened, written before anything is sent.

After the agent has ended, the same database shows where it wrote. A write call for a ticket that is not of this run is
a `FAIL` with the ticket's id and the note's id. That note is **not** deleted, because the cleanup never touches other
people's tickets: remove it by hand. The run then expects as many notes on its own tickets as the server may have sent
there, so a ticket is kept while one of them has not appeared. More than one note, or a database that cannot be read
or does not show the note, is a `FAIL`. A customer reply on the run's own ticket is a `FAIL` too.
The server of these tests opens only the run's own tickets (`mcp.test_ticket_allowlist`). It
refuses any other ticket before it asks HubSpot, for reading too, and the test reports the attempt as `FAIL` with
`TICKET_NOT_IN_TEST_ALLOWLIST`. Texts of other tickets inside an allowed answer (`other_tickets`) are not covered.

If no note is found, the ticket is deleted at once only if every row says that nothing was sent (or there is no row);
otherwise it is kept for a later cleanup.
