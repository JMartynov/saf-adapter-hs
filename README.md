# saf-adapter-hs

Connector for use with HubSpot Service Hub, a **plugin** for the Support Agent Framework. It connects the adapter-agnostic
[`support-agent-core`](https://github.com/JMartynov/support-agent-core) to HubSpot, and ships an
**emulator** so everything can be developed and tested without a HubSpot account.

_Status: tested with the emulator and on a HubSpot test account with made-up tickets. Not used with a real helpdesk yet;
replies to real customers are blocked. More to try, from a checkout: the
[Claude + MCP quick-start](docs/claude-mcp-quickstart.md)._

**Tested systems:** Windows with Python 3.13, by hand. Checks for Linux with Python 3.11, Windows with Python 3.11 and Linux
with Python 3.15 are ready, but have not run yet.

## Quick start

> **There is no release yet.** Until then, run it from the source: [Claude with the emulator](docs/claude-mcp-quickstart.md).

With a release: download the files of the newest [core release](https://github.com/JMartynov/support-agent-core/releases) and the `.whl` file
of this repository's [release](https://github.com/JMartynov/saf-adapter-hs/releases) into one new folder. Then follow the
[quick start of the core](https://github.com/JMartynov/support-agent-core#quick-start). It uses made-up tickets on your own
computer. Install only from these files: the package names are not on PyPI.

## What you can do with it

| You want to | Start here |
| --- | --- |
| Try everything without a HubSpot account | [Claude with the emulator](docs/claude-mcp-quickstart.md) |
| Connect a HubSpot **test** account | [Settings and rights](docs/hubspot-connector.md) |
| Prove that key, rights and notes work | [Smoke tests](docs/smoke-tests.md) |
| Understand an error | [All errors and what helps](docs/errors.md) |

Not there? [Report it](https://github.com/JMartynov/saf-adapter-hs/issues/new/choose), without keys and without text of real tickets.

## What it contains

| Part | Purpose |
| --- | --- |
| **Live connector** (`saf_adapter_hs`) | Implements `TicketSystemAdapter` against HubSpot CRM v3 + Conversations: Private App token, merge of Notes / Emails / Conversations with de-duplication, `propertiesWithHistory` → audit events, optimistic concurrency, correlation IDs, echo suppression, no blind retry of writes |
| **HubSpot emulator** (`saf_adapter_hs.emulator`) | Local stand-in that speaks the same CRM v3 API shape. Loads tickets, threads, notes, knowledge, templates, ACL and the Contact ↔ Company ↔ Deal graph from a **JSONL fixture file** or a **SQLite database**. Supports fault injection (write timeout after commit, OCC version bump, silent 200, 429 + `Retry-After`, 5xx, search-index lag) |
| **Sim backend** (`saf_adapter_hs.emulator.sim_backend`) | Seed / verify / cleanup for the generic `ticket-sim` CLI in the core, with the production-portal guard |

The core has **no knowledge** of this plugin. It is found through Python entry points and selected only by configuration.

## How it plugs in

```toml
# pyproject.toml of this repo
[project.entry-points."saf.adapters"]
hubspot = "saf_adapter_hs.adapter:create_adapter"

[project.entry-points."saf.sim_backends"]
hubspot = "saf_adapter_hs.emulator.sim_backend:create_sim_backend"
```

```yaml
# saf.yaml of a deployment
adapter:
  plugin: hubspot
  settings:
    mode: emulator                      # emulator | live
    knowledge_file: ../support-agent-core/fixtures/generic_knowledge_v1.jsonl
    emulator:                           # emulator data source: at most one of data_file / data_db
      data_file: ../support-agent-core/fixtures/generic_suite_v1.jsonl   # in memory, lost on exit
      # data_db: .saf-demo/emulator.sqlite   # persistent; `saf-hubspot-emulator seed` creates it
```

Paths in `adapter.settings` are resolved against the working directory of the process (the core resolves its own
paths against the directory of `saf.yaml`). `data_file` mode loads the fixtures into memory on every start, so
writes are lost on exit; for MCP use a `data_db` seeded with `saf-hubspot-emulator seed`.

Live mode reads the token from the environment variable named in `settings.token_env` and refuses to write to a
portal that is not on the sandbox allowlist (`settings.sandbox_config`). Keep your portal's settings in a private folder or repository outside
this one (`<private-config>` below).

```bash
uv run ticket-sim all --adapter hubspot --backend emulator --fixtures ../support-agent-core/fixtures/generic_suite_v1.jsonl
uv run ticket-sim all --adapter hubspot --backend live --allow-live-sandbox --config <private-config>/config/hubspot_sandbox.yaml
```

## Compliance

A release is allowed only when the **Conformance Suite** (CONF-01…CONF-31 from `saf-adapter-sdk`) passes against the
emulator in CI. The compliance report is uploaded as a CI artifact:
[how it works](docs/hubspot-connector.md#conformance-suite-in-ci).

## Documentation

| Document | What it covers |
| --- | --- |
| [docs/hubspot-connector.md](docs/hubspot-connector.md) | Requirements, contracts, edge cases and safety rules for the live connector |
| [docs/emulator.md](docs/emulator.md) | Emulator design: data sources (JSONL / SQLite), state, fault injection, sim backend |
| [docs/customer-replies.md](docs/customer-replies.md) | Customer replies (off by default): settings, what HubSpot documents, what is unverified, live check list |
| [docs/claude-app-check.md](docs/claude-app-check.md) | Ten-minute check by hand of the ticket chat in the Claude app |
| [docs/chat-link-in-the-ticket.md](docs/chat-link-in-the-ticket.md) | Open the Claude app from a HubSpot ticket; what is possible and what is not |
| [docs/unread-chat-check.md](docs/unread-chat-check.md) | Check with a temporary key: can an unread chat be noticed? |
| [docs/claude-mcp-quickstart.md](docs/claude-mcp-quickstart.md) | Claude Code / Claude Desktop + MCP server on a persistent emulator: seed, register, 5-step test, reset |
| [docs/smoke-tests.md](docs/smoke-tests.md) | Smoke tests of the HubSpot API, the MCP server, Claude and the workflow: commands for the emulator and a live test portal, what each check proves |
| [examples/claude-mcp/](examples/claude-mcp/) | Ready-to-copy `saf.yaml`, `.mcp.json` (stdio), `mcp-http.json` (HTTP) and Claude Desktop snippets |
| [Decision records](https://github.com/JMartynov/support-agent-core/blob/main/docs/adr/README.md) | Decisions for all repositories of the project; they are kept in the core |
| [docs/threats.md](docs/threats.md) | What can happen, what protects against it, which test proves it |
| [docs/not-proven-yet.md](docs/not-proven-yet.md) | What nobody has tried so far, who settles it and before which event |
| [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) | How to contribute, how to report a vulnerability |
| [Adapter interface](https://github.com/JMartynov/support-agent-core/blob/main/docs/adapter-interface.md) | The contract this plugin implements (in the core repo) |
| [ADR-012](https://github.com/JMartynov/support-agent-core/blob/main/docs/adapter-plugins.md) | Why adapters are plugins; config, compliance tests |

## Licence

MIT, like the core. See [LICENSE](LICENSE).

## Names and disclaimer

osTicket is a trademark of Enhancesoft; HubSpot is a trademark of HubSpot, Inc. Other names belong to their owners. They are
used only to say what this software works with. This is an independent project: it is not authorized, endorsed or sponsored
by these companies, nor affiliated with them.

This software is given away free of charge, as is and without warranty. The [licence](LICENSE) applies; this text does not limit
the rights that it grants. No support, updates or availability are promised.

The software is made for work with AI. Results can be wrong, incomplete or unsafe and need review by a person before use. It
is not designed for emergencies or for medical, legal, financial or other high-risk decisions. You choose which data goes to an
AI provider.
You are responsible for data protection, your accounts and the terms of the connected services.

Anyone may use, change and share it under the MIT licence, privately or in a company.
