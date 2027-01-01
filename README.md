# saf-adapter-hs

[![tests](https://github.com/JMartynov/saf-adapter-hs/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/JMartynov/saf-adapter-hs/actions/workflows/ci.yml) [![licence: MIT](https://img.shields.io/badge/licence-MIT-blue)](LICENSE) [![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue)](docs/installation.md)

Connector for use with HubSpot Service Hub, a **plugin** for the Support Agent Framework: with it, Claude reads HubSpot tickets and writes
internal notes through [`support-agent-core`](https://github.com/JMartynov/support-agent-core). It brings an **emulator**, a made-up HubSpot
on your computer, so you can try everything without an account.

_Status: tested with the emulator and on a HubSpot test account with made-up tickets. Not used with a real helpdesk yet; replies to real
customers are blocked. There is no release yet: run it from the source._

## Which problem do you have?

| Problem | How this helps | Start here |
| --- | --- | --- |
| A new ticket is long and unclear | Claude reads it, says what is missing and looks for an article | [Quick start](docs/claude-mcp-quickstart.md#5-test-script-5-steps) |
| The next colleague has to read everything again | Claude writes an internal note with the facts, once and never twice | [How a note is written](docs/how-it-works.md#writing-a-note-step-by-step) |
| You are afraid that an AI writes to customers | It cannot. A person approves each reply in another program, with another key | [Customer replies](docs/customer-replies.md) |
| You must not test with real customers | The emulator, and a list of test accounts that is checked before each first write | `uv run saf-hubspot-emulator seed` |
| You do not know which rights the key needs | A list for each key, and a check that changes nothing | [Keys and rights](docs/configuration.md#keys-and-their-rights) |
| You want to open Claude directly from a ticket | A link in a field of the ticket | [Link in the ticket](docs/chat-link-in-the-ticket.md) |
| You develop with HubSpot and need errors on demand | The emulator imitates lost answers, limits and changed tickets | [Imitated errors](docs/emulator.md#fault-injection-spec) |

## Quick start

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/), Git, and Claude Code or Claude Desktop. No HubSpot account.
[All prerequisites and the same for PowerShell](docs/installation.md).

```bash
git clone https://github.com/JMartynov/support-agent-core
git clone https://github.com/JMartynov/saf-adapter-hs
cd saf-adapter-hs
uv sync --frozen
uv run saf-hubspot-emulator seed
```

The last command shows ten made-up tickets and a line that starts with `claude mcp add`. Run that line, start Claude and write:
"Open ticket 2 with the support-agent tools. What is missing?" [Step by step](docs/claude-mcp-quickstart.md).

## Most used commands

| You want to | Command |
| --- | --- |
| see the made-up tickets again | `uv run saf-hubspot-emulator list` |
| start again with fresh ones | `uv run saf-hubspot-emulator seed --reset` |
| check that everything works | `uv run python scripts/smoke.py all --backend emulator --allow-writes` |
| play a whole run and clean up | `uv run ticket-sim all --adapter hubspot --backend emulator --fixtures ../support-agent-core/fixtures/generic_suite_v1.jsonl` |
| connect a HubSpot test account step by step | `uv run support-agent setup` |

Every command and option: [commands](docs/cli.md). The settings are in a file `saf.yaml`; `seed` writes one for you:

```yaml
adapter:
  plugin: hubspot
  settings:
    mode: emulator                      # emulator | live (a HubSpot test account)
    emulator:
      data_db: .saf-demo/emulator.sqlite
```

Every setting: [configuration](docs/configuration.md). Keys stand only in environment variables, never in this file.

## Something does not work

| You see | Do this |
| --- | --- |
| `uv sync` names a path with `../support-agent-core` | Clone the core next to this folder, with exactly this name |
| Claude does not show the server as connected | Run the command of the server by hand in a terminal; it says why. Use absolute paths |
| A ticket is not found | Use a number from `uv run saf-hubspot-emulator list` |
| `cannot delete ... it is in use` | Close Claude first, then `seed --reset` |
| `refused the request (401)` or `(403)` | The key is wrong, or a right is missing: [rights](docs/configuration.md#keys-and-their-rights) |
| `writing to this portal is not allowed` | Protection, not a fault: the account is not on your list of test accounts |

More: [troubleshooting](docs/troubleshooting.md) and [all error messages](docs/errors.md). Not there?
[Report it](https://github.com/JMartynov/saf-adapter-hs/issues/new/choose), without keys and without text of real tickets.

## Documentation

| Page | Content |
| --- | --- |
| [Index](docs/README.md) | All documents |
| [Installation](docs/installation.md), [quick start](docs/claude-mcp-quickstart.md) | The first hour |
| [How it works](docs/how-it-works.md) | Parts, way of a ticket, what protects what |
| [Why it is built this way](docs/best-practices.md) | Practices behind the code |
| [Configuration](docs/configuration.md), [commands](docs/cli.md) | To look things up |
| [Connector](docs/hubspot-connector.md), [emulator](docs/emulator.md), [smoke tests](docs/smoke-tests.md) | For developers |
| [Not proven yet](docs/not-proven-yet.md) | What nobody has tried |

## Related repositories

| Repository | Why it matters here |
| --- | --- |
| [support-agent-core](https://github.com/JMartynov/support-agent-core) | Needed: MCP server, rules and approval ([commands](https://github.com/JMartynov/support-agent-core/blob/main/docs/cli.md)) |
| [support-agent-hubspot-installer](https://github.com/JMartynov/support-agent-hubspot-installer) | Connects a HubSpot test account step by step |
| [support-agent-hubspot-template](https://github.com/JMartynov/support-agent-hubspot-template) | Starting point for your own rules and settings |
| [adapter-osticket](https://github.com/JMartynov/adapter-osticket), [osticket-ai-bridge](https://github.com/JMartynov/osticket-ai-bridge) | The same for osTicket: connector and plugin |

## Tested systems and compliance

Windows with Python 3.13 by hand. The automatic checks on Linux with Python 3.11 passed on 1 January 2027. macOS is not tested.
[More](docs/installation.md#2-operating-systems).

A release is allowed only when the **Conformance Suite** of the core (CONF-01…CONF-31) passes against the emulator:
[how it works](docs/hubspot-connector.md#conformance-suite-in-ci).

## Security and privacy

- Use a HubSpot **test** account. What Claude reads goes to your AI provider; recognised personal data
  is masked first. Contents of attached files are not masked; reading them is off at first.
- The key for sending never belongs to the program that Claude uses.
- [Threats and protection](docs/threats.md),
  [what is stored](https://github.com/JMartynov/support-agent-core/blob/main/docs/stored-data.md), [report a vulnerability](SECURITY.md).
  Taking part: [CONTRIBUTING.md](CONTRIBUTING.md).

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
