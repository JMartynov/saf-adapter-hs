# Install the HubSpot connector

There is no release yet, so you run it from the source. That takes a few programs, two folders next to each other and one command.
[One table for all repositories](https://github.com/JMartynov/support-agent-core/blob/main/docs/installation.md) is in the core.

## 1. What you need

| Program | At least | Why | Check | Get it | Needed |
| --- | --- | --- | --- | --- | --- |
| Python | 3.11 | The connector is written in Python | `python --version` | [python.org](https://www.python.org/downloads/) | always. uv can also fetch it |
| uv | no minimum recorded; used here: 0.13.7 | Installs the exact versions of `uv.lock` | `uv --version` | [docs.astral.sh/uv](https://docs.astral.sh/uv/getting-started/installation/) | always |
| Git | no minimum recorded | Gets the source | `git --version` | [git-scm.com](https://git-scm.com/downloads) | always |
| Claude Code or Claude Desktop | no minimum recorded | Claude works on the tickets | `claude --version` | [claude.com](https://claude.com/product/claude-code) | to use it with Claude. Not for the emulator alone |

Only for development: **Docker** for the search for secrets that the automatic checks run (gitleaks, as an image). Nothing else needs it.

The Python packages come with `uv sync`. The direct ones are in [`pyproject.toml`](../pyproject.toml): `saf-adapter-sdk` (from the core),
`httpx`, `pydantic`, `pyyaml` and `truststore`.

## 2. Operating systems

| System | State |
| --- | --- |
| Windows with Python 3.13 | Tested by hand |
| Linux with Python 3.11 | Tested by the automatic checks ([`ci.yml`](../.github/workflows/ci.yml)), passed on 1 January 2027 |
| Windows with Python 3.11, Linux with Python 3.15 | Checks are prepared ([`other-systems.yml`](../.github/workflows/other-systems.yml)), but have not run for this repository yet |
| macOS | Not tested |

Claude Desktop does not exist for Linux. Use Claude Code there.

## 3. Accounts and keys

| You want to | You need | Who can give it |
| --- | --- | --- |
| Try it with made-up tickets | nothing | |
| Use it with Claude | An account for Claude Code or Claude Desktop | You, or the administrator of your organisation |
| Connect a HubSpot **test** account | A developer test account and a service key | A super admin of the account: the right to make keys is called "Developer tools access" |
| Send test replies or change tickets | A second and a third key | The same person. They belong to the person who approves, not to Claude |

Which rights to tick for each key: [keys and their rights](configuration.md#keys-and-their-rights). Use a test account, never one with real
customers. HubSpot ends a test account after 90 days without a request.

## 4. The folders

This repository uses the core from the folder next to it. The names of the folders must be exactly these:

```text
work/
  support-agent-core/     the MCP server, the rules, sample tickets
  saf-adapter-hs/         this repository
```

If the core is missing, `uv sync` stops with a message about the path `../support-agent-core/packages/...`.

## 5. Install

### Windows PowerShell

```powershell
mkdir C:\work; cd C:\work
git clone https://github.com/JMartynov/support-agent-core
git clone https://github.com/JMartynov/saf-adapter-hs
cd saf-adapter-hs
uv sync --frozen
uv run saf-hubspot-emulator --help
```

### bash (Linux, Git Bash)

```bash
mkdir -p ~/work && cd ~/work
git clone https://github.com/JMartynov/support-agent-core
git clone https://github.com/JMartynov/saf-adapter-hs
cd saf-adapter-hs
uv sync --frozen
uv run saf-hubspot-emulator --help
```

### What you should see

| After | Good | If not |
| --- | --- | --- |
| both `git clone` | `ls ..` shows `support-agent-core` and `saf-adapter-hs` | Check the address and your connection |
| `uv sync --frozen` | `Installed ... packages`, and a new folder `.venv` | [Installation problems](troubleshooting.md#installation) |
| `--help` | `usage: saf-hubspot-emulator ...` | The same |

`--frozen` takes exactly the versions in `uv.lock`. Next: [the quick start](claude-mcp-quickstart.md#3-seed-the-emulator).

There is also a program that connects a HubSpot test account step by step:
[HubSpot installer](https://github.com/JMartynov/support-agent-hubspot-installer).

## 6. Update, go back, remove

**Update.** Close Claude, so that the MCP server stops. Update both folders, because they belong together:

```bash
git -C ../support-agent-core pull
git pull
uv sync --frozen
```

If the demo then complains about its data: `uv run saf-hubspot-emulator seed --reset`.

**Go back.** Note the two commits before an update (`git log -1 --oneline` in each folder). To return, run `git checkout <commit>` in both,
then `uv sync --frozen`.

**Remove.**

1. Disconnect Claude Code: `claude mcp remove support-agent-hubspot-emulator`. In Claude Desktop, delete the entry from
   `claude_desktop_config.json`.
2. Delete the two folders. This also deletes `.venv` and the demo data in `.saf-demo`.
3. Delete the keys in HubSpot and the variables that held them.

**What stays:** uv keeps downloaded packages (`uv cache clean` deletes them), Claude keeps its own history of chats, and HubSpot keeps the
notes that the agent wrote. If you chose other places for the database or downloaded files, delete those too:
[what is stored](https://github.com/JMartynov/support-agent-core/blob/main/docs/stored-data.md).
