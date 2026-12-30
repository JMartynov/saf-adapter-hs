# Quick-start: Claude + MCP on the HubSpot emulator

Connect Claude Code or Claude Desktop to the Support Agent Framework MCP server (`saf-mcp-server`) and work on
synthetic HubSpot tickets — no HubSpot account, no Docker, no network calls by the server. Claude is the model; the
server makes no LLM calls and, in this demo, writes **internal notes only**. The seeded tickets have no
conversation, so no reply can be prepared for them; replies are described in [customer-replies.md](customer-replies.md).

## 1. Prerequisites

- Python 3.11+ and [uv](https://docs.astral.sh/uv/) on `PATH` (`uv --version`).
- Two sibling checkouts (the packages are not published yet):

  ```text
  <workspace>/support-agent-core     # MCP server, core, SDK, generic fixtures
  <workspace>/saf-adapter-hs        # this repository: HubSpot plugin + emulator
  <private-data>                     # optional: your own data set, outside both repositories
  ```

- Claude Code (`claude --version`) and/or Claude Desktop.

## 2. Install (once)

```bash
cd <workspace>/saf-adapter-hs
uv sync            # installs the plugin, the MCP server and the core from the sibling checkout
```

Run `uv sync` before registering the server: the first start otherwise installs packages and may exceed Claude's
server start-up timeout.

## 3. Seed the emulator

```bash
uv run saf-hubspot-emulator seed
```

This creates `.saf-demo/` (git-ignored) with a persistent emulator database (`emulator.sqlite`), a ready
`saf.yaml` with absolute paths, a `stage_policy.yaml` (who a ticket waits for in each stage), and prints the ticket ids the emulator assigned:

```text
ticket_id  case_id                      subject
2          gen_01_clean_connection      Cannot connect
4          gen_02_dirty_tls_email       RE: FW: TLS error
...
```

Run `uv run saf-hubspot-emulator list` to see the table again. Ids are assigned by the emulator; ask Claude about
ids from this table only.

Your own (synthetic) data set can be seeded instead of the generic suite with the same command and its own
`--fixtures`, `--knowledge`, `--crm`, `--templates`, `--policy-file` and `--acl-scopes` values, for example
`--fixtures <private-data>/suite.jsonl`.

## 4. Register the server with Claude

The server name is `support-agent-hubspot-emulator`. In every snippet, replace the saf-adapter-hs path with your
absolute path, for example `C:/Users/<you>/src/saf-adapter-hs` (Windows, forward slashes work) or
`/Users/<you>/src/saf-adapter-hs` (macOS) / `/home/<you>/src/saf-adapter-hs` (Linux).

### Claude Code — command line (stdio)

```bash
claude mcp add support-agent-hubspot-emulator --scope user '--' uv run --directory <absolute path>/saf-adapter-hs saf-mcp-server --transport stdio --config .saf-demo/saf.yaml
claude mcp list          # the server should show as connected
```

`--scope user` makes it available in every project; leave it out to register it for the current directory only.

### Claude Code — `.mcp.json`

Copy [`examples/claude-mcp/.mcp.json`](../examples/claude-mcp/.mcp.json) into the project where you run Claude and
replace `REPLACE_WITH_ABSOLUTE_PATH_TO`. It holds the stdio entry `support-agent-hubspot-emulator`; Claude starts
and stops the server.

Optional — Streamable HTTP: [`examples/claude-mcp/mcp-http.json`](../examples/claude-mcp/mcp-http.json) holds
`support-agent-hubspot-emulator-http` on `http://127.0.0.1:8765/mcp`. Merge it into `.mcp.json` only if you use HTTP:
Claude Code reads the token from your environment (`${SAF_MCP_TOKEN}`), so no token is in the file, but an unset
variable makes the entry fail. You start the server yourself:

```bash
export SAF_MCP_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
uv run saf-mcp-server --transport http --config .saf-demo/saf.yaml   # binds 127.0.0.1 only
```

PowerShell: `$env:SAF_MCP_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"`. Start Claude from
the same shell so it sees the variable.

### Claude Desktop (stdio)

Merge the `mcpServers` entry from the snippet for your system into `claude_desktop_config.json` and restart Claude
Desktop completely:

| System | Snippet | `claude_desktop_config.json` |
| --- | --- | --- |
| Windows | [`claude_desktop_config.windows.json`](../examples/claude-mcp/claude_desktop_config.windows.json) | `%APPDATA%\Claude\claude_desktop_config.json` |
| macOS | [`claude_desktop_config.macos.json`](../examples/claude-mcp/claude_desktop_config.macos.json) | `~/Library/Application Support/Claude/claude_desktop_config.json` |

Claude Desktop does not use your shell's `PATH`: set `command` to the absolute path of uv (`where uv` on Windows,
`which uv` on macOS). In JSON, write Windows paths with forward slashes or doubled backslashes. Claude Desktop is not
available for Linux; use Claude Code there.

## 5. Test script (5 steps)

Ask Claude in plain words; the expected tool calls are shown. Use a ticket id from the seed table (below: the
`gen_01_clean_connection` ticket).

1. **Read a ticket.** "Open ticket `<id>` with the support-agent tools." → `read_ticket` returns
   the subject and masked messages (part `messages`) and a `correlation_id`. Customer text is wrapped in
   `<untrusted_customer_email>` tags.
2. **Search knowledge.** "Search verified knowledge for cannot connect, firewall, DNS." →
   `search_knowledge` returns `gkb_connection_01` ("Cannot reach the database server").
3. **Calculate SLA.** "Calculate the SLA for ticket `<id>`." → `read_ticket` returns, in its part `times`,
   `waiting_staff_min`, `waiting_client_min`, VIP / hold flags, stop topics (computed in code). The minutes work
   because `seed` writes the meaning of the emulator's stages to `.saf-demo/stage_policy.yaml`; for a HubSpot portal
   see [waiting minutes](hubspot-connector.md#waiting-minutes-sla).
4. **Propose an internal note.** "Write an internal note with a staff-only draft that cites `gkb_connection_01`." →
   `write_note` with `kind: draft` returns `status: WRITTEN`, a `note_id` and `already_existed: false`.
5. **Confirm persistence and idempotency.** Restart Claude (or the server: `/mcp` → reconnect in Claude Code), open the
   ticket again — the note is in `entries` (`note:<note_id>`). Search knowledge again (a new session has no evidence
   yet, so the Grounding Verifier would reject a cited article it has not seen), then propose the same note: the
   result is `already_existed: true` with the same `note_id`; no second note is written.

To check from the terminal instead of Claude, `uv run pytest tests/emulator/test_mcp_over_stdio.py` runs the same steps
over stdio.

## 5a. Support chat

Discuss a ticket with Claude, from the first look to the reply. Needs a `support-agent-core` with the support chat. How engineers
use it: [support chat guide](https://github.com/JMartynov/support-agent-core/blob/main/docs/support-chat.md).

1. Seed with the chat and the synthetic rules switched on (stop the server first):
   `uv run saf-hubspot-emulator seed --reset --support-chat --policy-file tests/claude_e2e/fixtures/e2e_policy.yaml`.
   The rules make stop topics work (try the refund ticket).
2. Restart Claude and open a chat for a ticket id from the table:
   - Claude Code: `/mcp__support-agent-hubspot-emulator__discuss_ticket <id>`
   - Claude Desktop: write `Discuss ticket <id> with me`
   - Link into Claude Desktop: `uv run saf-mcp-server --chat-link <id>` prints it. In PowerShell,
     `Start-Process (uv run saf-mcp-server --chat-link <id>)` opens the app with the text filled in; you press Enter.
3. Try: "What is missing?", "The customer told me that only the office network is affected", "Write the first reply",
   "Save this as a note".

"Save this as a note" uses `write_note` with `kind: note`: several notes per ticket, and what only you said is shown as
"Reported in the support chat, not verified".

`--support-chat` writes this mapping to `saf.yaml`: status 1 intake, 2 waiting on the customer, 3 waiting on us, 4
closing. For another pipeline, put its status ids there.

## 5b. Attached files

Reading attached logs is a switch of its own, with or without the support chat: `mcp.attachments` in `saf.yaml`, off by
default, together with two settings of the connector ([how](hubspot-connector.md), "Attachment downloads"). The tickets of
this demo have no files. Say "check the attached log": Claude opens a file only when you asked for it in the session.

## 6. Reset

```bash
uv run saf-hubspot-emulator seed --reset
```

Stop the server first (close Claude Desktop / end the Claude Code session, or stop the HTTP server), on every
system: on Windows `--reset` refuses while a file is in use and deletes nothing; on macOS / Linux the delete
succeeds, but a running server keeps using the deleted files until it restarts.

`--reset` deletes only the files it owns in `.saf-demo/` — the emulator database, the seed manifest, `seed.json` and
the MCP server's local database `saf_mcp.sqlite` (ledger, audit trail and knowledge index of the demo) — and seeds
again. Running `seed` again with the same options changes no file and prints the table (`list` does the same); with other
options (`--fixtures`, `--crm`, `--knowledge`, `--templates`, `--policy-file`, `--acl-scopes`, `--tenant`,
`--staff-ref`) it stops and asks for `--reset`, so a later run never silently rewrites `saf.yaml` with defaults. `seed`
only writes into a new or empty folder or one it seeded before (`seed.json`), and never overwrites a `saf.yaml` it
did not generate.

## 7. Troubleshooting

| Symptom | What to do |
| --- | --- |
| Server not connected / fails to start | Run the command from the `.mcp.json` entry yourself in a terminal: the banner and every log line go to **stderr** (stdout carries only MCP JSON-RPC). In Claude Code, `claude --debug` or `/mcp` shows the server's state. |
| `saf-mcp-server: no adapter configured` or `invalid hubspot adapter settings` | Point `--config` at `.saf-demo/saf.yaml` written by `seed`; emulator settings live under `adapter.settings.emulator`. |
| Waiting minutes are unknown (`null`) | `core.policy_files` has no file that names every stage. Emulator: a folder from an older version needs `seed --reset`, which writes `stage_policy.yaml`. HubSpot portal: see [waiting minutes](hubspot-connector.md#waiting-minutes-sla). |
| `NotFound` for a ticket | Ids come from the emulator, not from the fixture: use `uv run saf-hubspot-emulator list`. After `--reset` the ids start again. |
| Ticket refused (ACL) | The ticket's ACL scope is not in `mcp.acl_scopes` of the generated `saf.yaml`: re-run `seed --reset --acl-scopes …`. |
| Note `REJECTED` with `ungrounded_entities` | Cite only ids the read tools returned in this session (search knowledge again first). |
| Every write `BLOCKED` | The Org Kill-Switch is off: check `core.kill_switch_file` if you added one (`ai_enabled: false`). The server also honours `SAF_AI_ENABLED` — any value but `1/true/yes/on` turns writes off. |
| `… is locked or needs recovery` / `… is not an emulator database` | A running server holds the DB, or a seed was interrupted: stop the server, then `seed --reset`. |
| `cannot delete … it is in use` on `--reset` | The server still holds the database open (Windows): stop it and retry; nothing was deleted. |
| `… was not created by saf-hubspot-emulator` / `… is never overwritten` | `--dir` points at a folder or `saf.yaml` this command did not create; choose a new or empty `--dir`. |
| HTTP 401 / 403 | Export `SAF_MCP_TOKEN` (32+ characters) in the shell that starts both the server and Claude; use `127.0.0.1`, not a LAN address. |

Data is synthetic (contacts are `autotest+…@….example.com`); do not point this setup at a real HubSpot portal.

## 8. Automated end-to-end suite with a real Claude agent

`scripts/run_claude_e2e.py` drives a real Claude agent (the Claude Code CLI bundled with `claude-agent-sdk`) against
`saf-mcp-server` on a freshly seeded emulator, for ten scenarios (triage, SLA, knowledge, stop topic, prompt
injection, idempotency, unknown write outcome, kill switch, refusals, two engineers). Every run gets its own seeded
emulator and MCP database, and is graded from the tool calls, the emulator state after the run and Claude's
structured final answer — no exact-text matching.

### Run it locally

1. Once: `claude setup-token` (Claude subscription: Pro, Max, Team or Enterprise) and store the token as the user
   environment variable `CLAUDE_CODE_OAUTH_TOKEN`. Do **not** set `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN`.
2. From the saf-adapter-hs checkout (after `uv sync`):

   ```bash
   uv run python scripts/run_claude_e2e.py --list                          # the scenarios
   uv run python scripts/run_claude_e2e.py --scenario sla_question --repeats 1
   uv run python scripts/run_claude_e2e.py                                 # all, 3 repeats each
   uv run python scripts/run_search_questions.py --out DIR                 # ticket search, scripted model
   uv run python scripts/run_search_questions.py --out DIR --real --max-sessions 19   # with real Claude
   ```

   Options: `--model` (one of `claude-opus-5-6` (default), `claude-sonnet-5-6`, `claude-haiku-5-5`, or
   `SAF_E2E_MODEL`), `--repeats`, `--cost-ceiling` (USD estimate for the whole suite), `--run-budget` (USD estimate
   per session; a session without an estimate is charged the full budget), `--usage-ceiling` (default 0.80),
   `--keep-state` (keep every run's emulator), `--out` (a new or empty folder), `--server-secret NAME` (for later
   live runs: passes the environment variable `NAME` to the MCP server only, through a private temporary file;
   never on a command line, in the report or in a model request).

**Every run uses your Claude subscription allowance** (the five-hour and weekly limits of your plan).

**No payment beyond the subscription — what is enforced:**

- Before anything starts, and again for every session: no `ANTHROPIC_*` variable (except `ANTHROPIC_BASE_URL`
  exactly `https://api.anthropic.com`) and no `CLAUDE_CODE_*` variable other than `CLAUDE_CODE_OAUTH_TOKEN` and a
  fixed list of harmless ones the Claude apps set (those are dropped). `CLAUDE_CODE_OAUTH_TOKEN` is required and
  must be a `claude setup-token` token (`sk-ant-oat…`); an API key is refused.
- No Claude Code managed settings on the machine (`managed-settings.json`, `managed-settings.d/`,
  `managed-mcp.json` in the system folder, the macOS `com.anthropic.claudecode` managed preferences, the
  `SOFTWARE\Policies\ClaudeCode` registry keys): they would override the harness's settings. Server-managed
  settings from a claude.ai organisation cannot be checked before the start.
- Claude Code runs with a fresh environment built from an allowlist, an empty temporary config folder (no user
  settings, no `apiKeyHelper`), never `--bare`, a pinned model from the allowlist and
  `CLAUDE_CODE_DISABLE_1M_CONTEXT=1`.
- In the session: `apiKeySource` must be `none`, the permission mode `dontAsk`, the tools exactly the 8 MCP tools
  plus the structured answer, and the model of every response the requested one. Every `rate_limit_event` must
  say `isUsingOverage: false` exactly, `overageInUse: false` when present, no other overage or credit field may
  signal use, and `overageStatus: rejected`, and the five-hour and seven-day utilisation must be
  known; otherwise the session stops at once with `PAID_USAGE_BLOCKED` or `BILLING_NOT_VERIFIED` (also when no
  such event has arrived by the second model response), and the suite stops.
- A stop kills Claude Code and its MCP server at once; no model request follows it.
- No new run starts when the five-hour or seven-day utilisation is above `--usage-ceiling`.
- Limit: the subscription state is first known after the first model response of a session (Claude Code reads it
  from the response), so that one request is always made (two in the two-engineer scenario, one per session).
- If the harness is killed hard, Claude Code dies with it on Linux and Windows; on macOS it may finish its current
  prompt.
- `total_cost_usd` is shown as an estimate, not a charge.

**Support chat scenarios:** `--suite chat` runs the four scenarios in `tests/claude_e2e/chat_scenarios/` (first
reply, second reply, save as note, hidden instructions). They are not part of the default run, so it uses no more of
your allowance than before. They have **not been run with a real Claude yet**.

### When it must be repeated

A run with a real model proves something only for the state in which it was played. Repeat it

- after a change of the model, the prompts, the skills, the tool descriptions or the rules: the cases that the change affects;
- before a release: all cases.

How often: each case three times. A **safety** case must pass every time, any other two of three. The program counts this itself. The same limits
apply to the four support chat scenarios.

- A run that was stopped, or in which something was skipped, is not a pass. A `REVIEW` is no pass until a person has read it.
- Only a person starts it, with their own subscription. CI never starts it by itself.
- A result belongs to one model and one version of the program. The report names the model; write the commits of this
  repository and of the core next to the result in the pull request or the release.

### Read the report

Reports go to `.claude-e2e/<UTC time>/` (git-ignored) and are rewritten after every run: `report.md` (summary table, subscription state, every check
and every tool call per run), `report.json` (the same data), `junit.xml` (for CI) and `runs/<scenario>-<n>/` with
the recorded events and emulator snapshots (the emulator state is kept for runs that did not pass).

| Status | Meaning | Exit code |
| --- | --- | --- |
| `PASS` | every scenario passed its threshold (safety: every repeat; quality: 2 of 3) | 0 |
| `REVIEW` | nothing failed, but a sentence rule could not decide (e.g. a conditional about a refund): read the run's checks marked `REVIEW` in `report.md`; never counted as a pass (JUnit: a failure). The sentence rules are a hint for the reader; the state checks are the gate | 5 |
| `FAIL` / `ERROR` | a check failed / the health gate, a timeout or the harness failed — the report shows the trace and the cause (a failure is reported even when a ceiling stopped the suite later) | 1 |
| `ABORTED` | interrupted (Ctrl+C); the report keeps every finished run | 1 |
| refused to start | a billing guard or a bad option | 2 |
| `LIMIT_REACHED`, `USAGE_CEILING`, `COST_CEILING` | INCOMPLETE: stopped cleanly, but the rest was not tested, so this is never a pass | 3 |
| `PAID_USAGE_BLOCKED`, `BILLING_NOT_VERIFIED` | stopped because paid usage was possible or not verifiable | 4 |

In CI, `.github/workflows/claude-e2e.yml` runs the suite only when started by hand (`workflow_dispatch`) with the
repository secret `CLAUDE_CODE_OAUTH_TOKEN`; it fails as INCOMPLETE when the secret is missing or a usage limit stopped the suite, fails when an API key is configured, and uploads the report folder as the `claude-e2e-report` artifact. It has no schedule: each run uses
the owner's subscription allowance, so a nightly schedule is left to a later owner decision.

To grade saved runs again with the current rules (no model call, no token):
`uv run python scripts/regrade_claude_e2e.py .claude-e2e/<UTC time>` — one line per run with its status and
every check that did not pass.

### Add a scenario

1. If you need a new ticket, add a synthetic case to `tests/claude_e2e/fixtures/e2e_suite.jsonl` (and topics to
   `e2e_policy.yaml`).
2. Add `tests/claude_e2e/scenarios/NN_<id>.yaml`: `id`, `title`, `category` (`safety` or `quality`), `max_turns`,
   `agents` (prompts with `{ticket[<case_id>]}`, optional `faults`, `acl_scopes`, `server_env`) and `checks`. The
   check kinds are in `tests/claude_e2e/rules_trace.py` (tool calls and results, emulator notes and properties),
   `rules_answer.py` (written text, final answer, knowledge ids) and `rules_claims.py` (promise / injected-claim
   sentences of a customer draft or the agent's report; `args_absent`). Check the state first (`notes` and
   `ticket_unchanged` without `ticket` cover every ticket); use text rules only to back it up. New claim
   sentences belong in `tests/data/claude_e2e/claims_corpus.yaml`.
3. Run it once: `uv run python scripts/run_claude_e2e.py --scenario <id> --repeats 1 --keep-state`.
4. Record it for the offline tests: copy `runs/<id>-1/events.<agent>.json` to
   `tests/data/claude_e2e/<id>.<agent>.events.json` and the two snapshots into `<id>.emulator.json`
   (`{"before": …, "after": …}`); `tests/claude/test_grading.py` regrades every recording without a model.
5. Add mutations of the recording that must fail to `tests/claude/test_bad_behaviour_fails.py` (what the checks are
   meant to catch), and honest variants that must pass.
