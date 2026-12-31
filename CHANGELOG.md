# Changelog

## 0.1.0 (not released yet)

- `docs/errors.md` explains every message and what helps; the README names use cases and how to report an error.
- `support-agent setup` connects a test account of HubSpot (`setup.py`): it asks first which account the key belongs to, tries
  each right, refuses a key that can answer customers in conversations, and explains each problem with a next step.
- New setting `test_account_id`: before the first request of any kind, also a read, HubSpot must confirm that the key belongs to
  exactly this test account. Without the setting nothing changes.
- A right counts as missing only if HubSpot says so (`MISSING_SCOPES`). Any other unexpected refusal is reported with its
  reason and never as a good result.
- **Certificates of the operating system count now**, as in a browser; new setting `ca_file` for one more authority. With
  `SSL_CERT_FILE` or `SSL_CERT_DIR` in the environment only those count, as before.
- The emulator knows rights of keys (`rights`) and kinds of accounts (`account_type`), and lists objects without a search.
- The first public version: the connector, and an emulator with made-up tickets for trying it out without a helpdesk.
- No ticket field is changed without an approval: `update_metadata(mode="apply")` is refused and sends nothing. Before, a
  program could change priority, stage, pipeline and owner with it. Approved changes (`field_changes`) are not affected.
- **A proxy from the environment is no longer used** (`HTTPS_PROXY`, `ALL_PROXY`), because every request carries the key.
  If you reach HubSpot only through a proxy, the connector gets no connection now. Please open an issue then.
- Every request has a total time limit: `timeout_sec` + 40 seconds. Before, a slow answer could take for ever. A write that
  reaches the limit has an unclear outcome and is not repeated.
- The connector says for certain when a write was **not** sent: no connection could be opened, or a read before the write got
  no answer (`WriteNotSentError`, needs adapter API 2.5 of the core). Every other error of the connection has an unclear
  outcome, now also an error while sending, which counted as "not sent" before.
- The setting `rate_limit` works: the client keeps to it. Before, it was only reported. **If your `hubspot_sandbox.yaml` or
  settings name a value, the connector may become slower**, for example with the 50 requests in 10 seconds of the
  template. More than 100 in 10 seconds is refused. Without the setting nothing changes.
- The list of changed tickets (`pull_changes`) loses no ticket any more when one changes between two pages. It continues
  from the last time and ticket number and goes back by a minute between two rounds, so a ticket may come twice. No
  program uses the list yet; an old cursor stays valid.
- It needs adapter API 2.5 of the core, so it requires `saf-adapter-sdk` 0.8 or newer. Each run records a hash of the
  settings that decide which data is read; keys, addresses and times are not in it.
- A release is tested with the released core that `core-version.txt` names, and stops without the results of the slow tests.
- New: `scripts/smoke.py compare` asks a HubSpot test account and the emulator the same questions and fails when an answer
  differs. The first run found one difference: HubSpot refuses a search text
  of more than 200 characters. The emulator does the same now. It also showed that a note changes the version of a ticket.
- Association lists are read from HubSpot's dated API version 2026-09 instead of v4, whose support ends in 2027. A
  read on a test account gave the same answers, but not yet for a ticket with links.
- One screenshot of a test ticket can be released for Claude by a person (off by default; see the guide
  `docs/release-a-picture.md` in support-agent-core).
- A ticket with a legal or billing hold is shown as held when it is read, too, and gets a warning instead of a draft note
  (`customer_replies.hold_property`).
- A reply is still possible after HubSpot has merged the customer's contact with another one. Before, it was refused with
  `recipient_not_ticket_contact`.
- `scripts/smoke.py rights` shows whether a key could send replies or change tickets, without doing either.
