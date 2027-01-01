# Commands of the HubSpot connector

Every command of this repository with its options, exit codes and an example. The output is from runs on 1 January 2027 with the emulator
and made-up tickets, shortened where you see `...`. The commands that belong to the core (`saf-mcp-server`, `saf-cli`, `support-agent`) are
in the [core: commands](https://github.com/JMartynov/support-agent-core/blob/main/docs/cli.md).

Run everything in the folder `saf-adapter-hs`, after the [installation](installation.md). `uv run` uses the Python environment of this
folder. Every command shows its options with `--help`.

| Command | What it is for |
| --- | --- |
| [`saf-hubspot-emulator`](#saf-hubspot-emulator) | Make a HubSpot account with made-up tickets on your computer |
| [`ticket-sim`](#ticket-sim-with-hubspot) | Make tickets, work on them, check and remove them, in one go |
| [`scripts/smoke.py`](#scriptssmokepy) | Does everything work? Connection, rights, MCP server, notes |
| [`scripts/chat_links.py`](#scriptschat_linkspy) | Put a link to the Claude app into tickets |
| [`scripts/check_unread_chat.py`](#scriptscheck_unread_chatpy) | Can a key without the right to read chats notice one? |
| [Development scripts](#development-scripts) | Tests with Claude, checks before a pull request |

## `saf-hubspot-emulator`

Makes a made-up HubSpot account in a folder, together with a ready `saf.yaml` for the MCP server.
`uv run python -m saf_adapter_hs.emulator` does the same. Source: [`emulator/cli.py`](../src/saf_adapter_hs/emulator/cli.py).

| Exit code | Meaning |
| --- | --- |
| 0 | Done |
| 2 | Refused or a wrong option; the message says why, and nothing was changed. Exception: after `seed failed: … run with --reset` a part of the demo data is there |

### `saf-hubspot-emulator seed`

```bash
uv run saf-hubspot-emulator seed
```

```text
ticket_id  case_id                      subject
2          gen_01_clean_connection      Cannot connect
4          gen_02_dirty_tls_email       RE: FW: TLS error
...
19         gen_10_occ_race              Editor loses changes
```

Below the table it prints the path of the configuration and the command that registers the server with Claude Code.

| Option | Default | Meaning |
| --- | --- | --- |
| `--dir` | `.saf-demo` | The folder. It must be new, empty or made by this command |
| `--format` | `table` | `table` or `json` |
| `--fixtures` | built-in samples | File with tickets, JSON lines |
| `--knowledge` | built-in samples | File with knowledge articles, JSON lines |
| `--crm` | none | File with contacts, companies and deals, JSON lines |
| `--templates` | none | File with reply templates, JSON lines |
| `--policy-file` | none | File with rules for the core, for example stop topics. Can be given several times |
| `--acl-scopes` | `support,all` | Groups whose tickets the server may open |
| `--tenant` | `demo` | Name of the helpdesk in the local database |
| `--staff-ref` | `engineer_1` | Who works with Claude. A short name, no real one |
| `--support-chat` | off | Switch on [discussing a ticket](claude-mcp-quickstart.md#5a-support-chat) |
| `--reset` | off | Delete the demo data, then make it again. **Your own changes in its `saf.yaml` are lost**: copy them first. Stop the MCP server first |

A second run with the same options changes nothing and shows the table. With other options it stops:
`... was seeded with other --tenant; run with --reset to re-seed`.

### `saf-hubspot-emulator list`

Shows the table again. It knows `--dir` and `--format`.

```bash
uv run saf-hubspot-emulator list --format json
```

Without a demo it ends with code 2 and `... is not seeded; run saf-hubspot-emulator seed --dir ...`.

## `ticket-sim` with HubSpot

The core's program. All options, steps and exit codes:
[core: commands](https://github.com/JMartynov/support-agent-core/blob/main/docs/cli.md). With `--adapter hubspot` it makes tickets, lets a
small test agent write a note on each, checks the result and removes everything.

```bash
uv run ticket-sim all --adapter hubspot --backend emulator --fixtures ../support-agent-core/fixtures/generic_suite_v1.jsonl
```

```text
  "run": {
    "gen_01_clean_connection": "SUCCEEDED",
    ...
    "gen_10_occ_race": "STALE_CONTEXT_ABORT"
  },
```

`STALE_CONTEXT_ABORT` is right here: in this case somebody else changes the ticket in between, so nothing may be written.

On a HubSpot **test** account it needs `--backend live`, `--allow-live-sandbox` and `--config` with the
[sandbox file](configuration.md#the-sandbox-file-hubspot_sandboxyaml). It makes real objects there and removes them again. Settings without
an option go in with `--set`: [list](configuration.md#settings-of-ticket-sim).

## `scripts/smoke.py`

Short checks, one line for each. What each one proves: [smoke tests](smoke-tests.md).

```bash
uv run python scripts/smoke.py all --backend emulator --allow-writes
```

```text
...
39 passed, 0 failed, 4 skipped
Skipped checks were not tested; the reason is on each SKIP line.
```

| First word | What is checked |
| --- | --- |
| `hubspot` | Connection, reading, and with `--allow-writes` notes |
| `mcp` | The MCP server and its tools |
| `claude` | A real Claude session, only with `--allow-claude` |
| `workflow` | One ticket from start to end |
| `rights` | What the key may do. Nothing is changed |
| `compare` | Does the emulator answer like HubSpot? Live only, needs `--allow-writes` |
| `all` | `hubspot`, `mcp`, `claude` and `workflow` |
| `cleanup` | Lists what an interrupted run has left; with `--apply` deletes it |

| Option | Default | Meaning |
| --- | --- | --- |
| `--backend` | `emulator` | `emulator` or `live` (a HubSpot test account) |
| `--allow-live-sandbox` | off | Needed for `live` |
| `--allow-writes` | off | Make test records and delete them again |
| `--allow-claude` | off | Start real Claude sessions on your subscription |
| `--claude-model` | `claude-opus-5-6` | or `claude-sonnet-5-6`, `claude-haiku-5-5` |
| `--env-file` | none | File with the key and `HUBSPOT_PORTAL_ID`. Without it they come from the environment |
| `--key-variable` | the one in `--config` | `rights` only: another variable with a key |
| `--config` | none | The [sandbox file](configuration.md#the-sandbox-file-hubspot_sandboxyaml), needed for `live` |
| `--state-dir` | `state/smoke` | Where the list of made objects is kept |
| `--knowledge` | the core's samples | Articles, JSON lines |
| `--time-limit` | `600` | Seconds for each test that writes |
| `--apply` | off | `cleanup` only: really delete. Without it the objects are only listed |

Exit code: 0 no failure, 1 a check failed, 2 wrong command line, 130 stopped with Ctrl+C.

## `scripts/chat_links.py`

Puts a link into a ticket that opens the Claude app. Before the first use: [set-up](chat-link-in-the-ticket.md).

```bash
uv run python scripts/chat_links.py --config .saf-demo/saf.yaml 2
```

```text
Stopped: mcp.support_chat is off in this configuration; the link needs it.
```

That is the answer for a demo without `--support-chat`.

| Argument | Meaning |
| --- | --- |
| `tickets` | One or more ticket ids |
| `--config` | Required. The `saf.yaml` of the connector |
| `--write` | Write the link. Without it you only see what would happen |

Exit code: 0 done, 1 stopped with a reason, 2 wrong command line.

## `scripts/check_unread_chat.py`

A question for a HubSpot test account, not for daily work: [what it checks](unread-chat-check.md). It only reads and asks for the key with
hidden input.

```bash
uv run python scripts/check_unread_chat.py --env C:/private/.env --portal 1000001 2
```

| Argument | Meaning |
| --- | --- |
| `tickets` | One or more ticket ids |
| `--portal` | Required. The number of the test account |
| `--env` | Required. A `.env` file whose `HUBSPOT_PORTAL_ID` names the same account |

If the two numbers differ, it stops with code 1 before it asks for the key.

## Development scripts

You need these only to change this repository. Setup: [CONTRIBUTING.md](../CONTRIBUTING.md).

| Command | What it does |
| --- | --- |
| `uv run python -m saf_testkit.affected --run` | Runs only the tests that your change affects |
| `uv run python -m saf_testkit.check` | These tests, style, types and the limits between the repositories |
| `uv run ruff check .` and `uv run mypy` | Style and types alone |

### `scripts/run_claude_e2e.py`

Plays test cases with **real Claude** on the emulator. It uses your Claude subscription. Requirements, protection against costs and how to
read the report: [end-to-end suite](claude-mcp-quickstart.md#8-automated-end-to-end-suite-with-a-real-claude-agent).

```bash
uv run python scripts/run_claude_e2e.py --list        # only shows the cases, starts nothing
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--scenario` | all | One case; can be given several times |
| `--suite` | `main` | `main` or `chat` |
| `--repeats` | `3` | How often each case is played |
| `--model` | `SAF_E2E_MODEL`, else `claude-opus-5-6` | The Claude model |
| `--out` | `.claude-e2e/<time>` | New folder for the report |
| `--cost-ceiling` | `30` | Stop when the estimate for all runs passes so many US dollars. An estimate, not a charge |
| `--run-budget` | `5` | The same for one session |
| `--usage-ceiling` | `0.80` | Start no new run above this share of your subscription's limit |
| `--keep-state` | off | Keep the emulator of every run |
| `--server-secret` | none | Name of a variable that only the MCP server gets; can be given several times |
| `--list` | off | Show the cases and stop |

Exit code: 0 passed, 1 failed, 2 refused to start, 3 not complete, 4 paid use was possible or could not be excluded, 5 a person has to look.

### `scripts/regrade_claude_e2e.py`

Judges saved runs again with the present rules, without Claude. It takes one or more report folders. Exit code: 0 all passed, 1 not.

```bash
uv run python scripts/regrade_claude_e2e.py .claude-e2e/20270101T120000Z
```

### `scripts/run_search_questions.py`

Asks 19 questions about finding tickets. Without `--real` a script plays the model, so it costs nothing.

```bash
uv run python scripts/run_search_questions.py --out artifacts/search
```

```text
...
PASS   what_next
PASS: ...\artifacts\search\report.md
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--out` | required | New folder for the report |
| `--real` | off | Real Claude on your subscription; needs `--max-sessions` |
| `--max-sessions` | none | One session for each question |
| `--usage-ceiling` | `0.80` | As above |
| `--model` | `claude-opus-5-6` | The Claude model |
| `--only` | all | Names of questions, for example `--only mine by_words` |
