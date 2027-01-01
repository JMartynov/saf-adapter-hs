# Something does not work

Find what you see, then follow the line. The meaning of each error message is in the [list of errors](errors.md). Problems of Claude and the
MCP server that have nothing to do with HubSpot:
[core: troubleshooting](https://github.com/JMartynov/support-agent-core/blob/main/docs/troubleshooting.md).

## First: which half is broken?

Run this in the folder `saf-adapter-hs`. It needs no account and no key:

```bash
uv run python scripts/smoke.py all --backend emulator --allow-writes
```

- **It ends with `0 failed`:** the program is fine. Look at [HubSpot](#connection-to-hubspot) or [Claude](#claude-and-the-mcp-server).
- **It fails:** the line with `FAIL` says what. Start with [Installation](#installation).

## Installation

| You see | Why | What to do | It works when |
| --- | --- | --- | --- |
| `uv` is not found | uv is not installed, or the window is older than the installation | [Install it](installation.md#1-what-you-need), open a new window | `uv --version` shows a number |
| A message about `../support-agent-core/packages/...` | The core is not next to this folder, or has another name | Clone it there: [folders](installation.md#4-the-folders) | `uv sync --frozen` ends without an error |
| `needs adapter API ...` or `adapter plugin 'hubspot' is not installed` | The two folders have different ages, or the command ran in another folder | Update both, then `uv sync --frozen` | `uv run saf-hubspot-emulator --help` answers |

## The demo

| You see | Why | What to do | It works when |
| --- | --- | --- | --- |
| `is not seeded` | There is no demo in this folder yet | `uv run saf-hubspot-emulator seed` | `list` shows ten tickets |
| `was seeded with other --...` | You gave other options than the first time | `seed --reset` with the new options, or `list` to keep the old ones | The table appears |
| `was not created by saf-hubspot-emulator` or `is never overwritten` | The folder holds other files | Choose a new or empty one with `--dir` | The same |
| `cannot delete ... it is in use` | The MCP server still uses the file (Windows) | Close Claude, then again | The same |
| `is locked or needs recovery`, `is not an emulator database` | The server is running, or `seed` was interrupted | Close Claude, then `seed --reset` | The same |
| "Ticket not found" for a number from the samples | The emulator gives its own numbers | Use the numbers of `uv run saf-hubspot-emulator list` | Claude opens the ticket |

## Claude and the MCP server

| You see | Why | What to do | It works when |
| --- | --- | --- | --- |
| The server is not connected | Mostly a wrong path, or packages were installed during the start | Run the command of your `.mcp.json` by hand in a terminal: the reason is shown there. Use absolute paths | `claude mcp list` says connected |
| Claude Desktop does not show the tools | It does not know where `uv` is | Write the full path of `uv` into `command` (`where uv`), restart the app completely | The tools appear |
| `invalid hubspot adapter settings: ...` | A name or value in `saf.yaml` does not fit. The words after the colon say which | Compare with [the settings](configuration.md) | The server starts |
| HTTP 401 or 403 from the server | `SAF_MCP_TOKEN` is missing or differs | Set the same value, 32 characters or more, for server and Claude. Use `127.0.0.1` | Claude connects |
| `not started: ... is set in this server's environment` | The key that can send is visible to Claude's server | Remove this variable there | The server starts |
| A ticket is refused although it exists | Its group is not in `mcp.acl_scopes` | Add the group. Demo: `seed --reset --acl-scopes ...` | Claude opens it |
| Every note is `BLOCKED` | The emergency switch is on | Look at `core.kill_switch_file` and `SAF_AI_ENABLED`. Ask who switched it on | A note is written |
| A note is refused with `ungrounded_entities` | Claude named an article that it has not read in this session | "Search the knowledge again, then write the note" | A note is written |

## Connection to HubSpot

Check the key first. This changes nothing:

```bash
uv run python scripts/smoke.py rights --backend live --allow-live-sandbox --env-file C:/private/.env --config C:/private/hubspot_sandbox.yaml
```

| You see | Why | What to do | It works when |
| --- | --- | --- | --- |
| `environment variable ... is not set` | The key is not visible in this window | Set it in the window in which you start the program | The check above says `PASS  connection` |
| `refused the request (401)` | Wrong, deleted or replaced key. Or the test account has ended after 90 days | Copy the key again. Renew the account under *Development > Testing > Test accounts* | The same |
| `refused the request (403)` | A right is missing | Tick it in HubSpot; the key stays the same: [rights](configuration.md#keys-and-their-rights) | The same |
| `the key belongs to another HubSpot account` or `is no test account` | The key was made in another account. Nothing was read | Choose the test account at the top of HubSpot and make the key there | The same |
| A certificate is not trusted | Your company reads HTTPS traffic | Ask your IT for the file of its authority and name it in `ca_file`. Never switch the check off | The same |
| No connection, although the browser works | The browser uses a proxy, this program does not | Ask your IT to allow `api.hubapi.com` directly | The same |
| `rate limited` | Too many requests, or the limit of the day | Wait. If another program uses the same account, lower [`rate_limit`](configuration.md#limits-and-waiting) | Reading works again |

## Reading a ticket

| You see | Why | What to do | It works when |
| --- | --- | --- | --- |
| The chat is missing, the ticket goes to a person | The ticket has a conversation that the connector does not read | Set `conversations_enabled: true`; the key needs `conversations.read` | The messages appear |
| The text of web form fields is missing | HubSpot does not say which fields customers fill in | Name them in [`customer_fields`](hubspot-connector.md#form-fields) | Claude shows them |
| Attached files are missing | Both switches are off | `attachment_names_enabled`, `attachment_downloads_enabled` and the switch of the core | Claude lists them |
| The waiting minutes are `null` | Nobody said for whom a ticket waits in each status | Write the list: [waiting minutes](hubspot-connector.md#waiting-minutes-sla) | Numbers appear |
| **Every** ticket is on hold | HubSpot does not return the `hold_property`, mostly a misspelt name | Use the internal name of the property | `read_ticket` shows no hold |
| A new ticket is not found by the search | HubSpot's search is some seconds behind | Open it by its number, or wait | The search finds it |

## Writing a note

| You see | Why | What to do | It works when |
| --- | --- | --- | --- |
| `writing to this portal is not allowed` | The account is not on your list of test accounts, or one of the two lists is empty | Fill both lists of the [sandbox file](configuration.md#the-sandbox-file-hubspot_sandboxyaml). Never add a real account | A note appears in HubSpot |
| `association type id note_to_ticket is not set` | Your sandbox file has a placeholder such as `<VERIFY_IN_PORTAL>` instead of the number | Delete the line `note_to_ticket`; then HubSpot's own number 228 is used | The same |
| "stale context" | Somebody changed the ticket meanwhile. Nothing was written | Let Claude read the ticket again | The same |
| "unknown outcome" | The answer was lost; the note may be there | **Do not write it again.** Look into the ticket, then follow the [runbook](https://github.com/JMartynov/support-agent-core/blob/main/docs/runbook.md) | The note is there once |

## Replies to customers

They are off at first. A refusal has a short name, for example `no_thread`. All names:
[why a reply is refused](errors.md#a-reply-or-a-ticket-change-is-refused).

| You see | Why | What to do |
| --- | --- | --- |
| `no_thread` | The ticket was made by hand or by a program, so there is no conversation to write into | Answer in HubSpot. For a test, write an e-mail to the connected inbox |
| `not_a_test_target` | The recipient is not listed, or the account is no test account | Right for a real customer. For a test, add **your own** address to `test_recipients` |
| `recipient_not_ticket_contact` | The writer of the last message is not the contact of the ticket | Add the contact to the ticket in HubSpot |

## Still stuck?

Try it with the emulator, then open an [issue](https://github.com/JMartynov/saf-adapter-hs/issues/new/choose) with the message and the
commands. Never send a key, an account number, a name or the text of a real ticket. A security problem goes the way in
[SECURITY.md](../SECURITY.md).
