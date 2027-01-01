# How the HubSpot connector works

The connector translates between the [core](https://github.com/JMartynov/support-agent-core/blob/main/docs/how-it-works.md) and HubSpot. The
core decides what may happen; this repository knows how HubSpot says it. The core never imports it: Python finds it by its name (`hubspot`)
through an *entry point*, a line in [`pyproject.toml`](../pyproject.toml).

## The parts

```mermaid
flowchart LR
  Claude -->|MCP tools| Server[MCP server and rules<br>support-agent-core]
  Server -->|adapter interface| Adapter[adapter.py<br>HubSpotAdapter]
  Adapter --> Client[client.py<br>pace, repeats of reads]
  Client -->|mode: live, HTTPS| HubSpot[(HubSpot<br>test account)]
  Client -->|mode: emulator, same process| Emulator[emulator/server.py]
  Emulator --> DB[(emulator.sqlite)]
  Server --> Store[(saf_mcp.sqlite<br>audit trail, articles)]
  Person[Person who approves] -->|saf-cli, sending key| Replies[replies.py<br>field_changes.py]
  Replies --> Client
```

| Part | Files | What it does |
| --- | --- | --- |
| Settings | [`config.py`](../src/saf_adapter_hs/config.py) | Checks every setting; an unknown name is refused |
| Adapter | [`adapter.py`](../src/saf_adapter_hs/adapter.py) | Reads tickets and writes notes. It implements the [adapter interface](https://github.com/JMartynov/support-agent-core/blob/main/docs/adapter-interface.md) |
| Translation | [`mapper.py`](../src/saf_adapter_hs/mapper.py), [`markup.py`](../src/saf_adapter_hs/markup.py) | HubSpot's objects become the core's objects; HTML becomes plain text |
| HTTP | [`client.py`](../src/saf_adapter_hs/client.py), [`pace.py`](../src/saf_adapter_hs/pace.py), [`certificates.py`](../src/saf_adapter_hs/certificates.py) | Sends requests, keeps HubSpot's limits, repeats reads, never writes |
| Search | [`search.py`](../src/saf_adapter_hs/search.py), [`customer_tickets.py`](../src/saf_adapter_hs/customer_tickets.py), [`changes.py`](../src/saf_adapter_hs/changes.py) | Finds tickets, the customer's other tickets, and changed tickets |
| Files | [`attachments.py`](../src/saf_adapter_hs/attachments.py), [`downloads.py`](../src/saf_adapter_hs/downloads.py) | Names of attached files, and their contents if that is switched on |
| Protection | [`portal.py`](../src/saf_adapter_hs/portal.py), [`hold.py`](../src/saf_adapter_hs/hold.py), [`refusals.py`](../src/saf_adapter_hs/refusals.py) | Which account is this, may we write, what may an error say |
| Approved actions | [`replies.py`](../src/saf_adapter_hs/replies.py), [`field_changes.py`](../src/saf_adapter_hs/field_changes.py) | Replies and ticket changes, both off at first |
| Set-up | [`setup.py`](../src/saf_adapter_hs/setup.py), [`rights.py`](../src/saf_adapter_hs/rights.py) | What `support-agent setup` asks and checks |
| Emulator | [`emulator/`](../src/saf_adapter_hs/emulator/) | A made-up HubSpot for tests and demos: [emulator.md](emulator.md) |

## Reading a ticket, step by step

You say "Open ticket 2". Claude calls the tool `read_ticket`, and the core asks the adapter.

1. **Which account?** With `test_account_id` the connector first asks HubSpot to whom the key belongs. Another account or a real one stops
   everything: nothing is read.
2. **Ticket.** One request gets the ticket with its history of values.
3. **Messages.** Notes and e-mails come from the lists of linked objects, not from HubSpot's search, because the search is some seconds
   behind. Conversation messages are read only with `conversations_enabled`.
4. **Translation.** HTML is removed, a message that comes twice is kept once, and the agent's own notes are recognised by their mark.
5. **Incomplete?** If something is missing, for example a chat that may not be read, the connector says so. The core then gives the ticket
   to a person instead of guessing.
6. **Back to the core**, which masks personal data and gives the result to Claude.

## Writing a note, step by step

1. The note gets a *correlation id*, a mark such as `saf-...` that is unique. It stands at the end of the note.
2. The connector reads the version of the ticket. If somebody changed the ticket since Claude read it, nothing is written ("stale context").
3. It looks for a note with the same mark. If there is one, it returns that note and writes no second one.
4. It checks that the account is your test account: the one in `test_account_id`, or one on your list.
5. It sends the note **once**.
6. It reads the note back. Only then it counts as written.

If the answer is lost in step 5, nobody knows whether the note is there. The connector says exactly this, and the core looks for the mark
later. It never simply writes again.

## Sending a reply

Claude can only prepare a reply. A person looks at it in another program, with another key. The connector then reads the ticket and the
messages again, compares them with what was approved, and sends one message into the existing conversation. Every step:
[customer replies](customer-replies.md#order-of-requests-when-sending).

## Where data is stored

| Data | Place |
| --- | --- |
| Tickets, notes, replies | HubSpot, or `emulator.sqlite` in the demo |
| Audit trail, article index, waiting replies | The core's database: [stored data](https://github.com/JMartynov/support-agent-core/blob/main/docs/stored-data.md) |
| Downloaded files | A folder of the core, only if downloads are on |
| Keys | Environment variables. Never in a file of this repository, a log or an error |

The connector itself keeps nothing on the disk.

## What protects what

| Danger | Protection | Where |
| --- | --- | --- |
| A test writes to a real account | Account number and kind come from HubSpot itself. They must match `test_account_id`, or your two lists must be filled and allow the account | `portal.py` |
| Claude sends something to a customer | The key for sending is not in Claude's server, and the server does not start if it sees it | `config.py`, core |
| A note is written twice | The mark, one request, no repeat | `adapter.py`, `client.py` |
| Somebody else's change is lost | The version is compared right before writing | `adapter.py` |
| The key leaves the computer | Live mode talks to `api.hubapi.com` only; proxies from the environment are not used | `config.py`, `client.py` |
| Customer data in logs | Errors name fields, never values | `refusals.py` |

Each threat with the test that proves the protection: [threats](threats.md). What nobody has tried yet: [not proven yet](not-proven-yet.md).
