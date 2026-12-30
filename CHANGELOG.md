# Changelog

## 0.1.0 (not released yet)

- The first public version: the connector, and an emulator with made-up tickets for trying it out without a helpdesk.
- No ticket field is changed without an approval: `update_metadata(mode="apply")` is refused and sends nothing. Before, a
  program could change priority, stage, pipeline and owner with it. Approved changes (`field_changes`) are not affected.
- **A proxy from the environment is no longer used** (`HTTPS_PROXY`, `ALL_PROXY`), because every request carries the key.
  If you reach HubSpot only through a proxy, the connector gets no connection now. Please open an issue then.
- Every request has a total time limit: `timeout_sec` + 40 seconds. Before, a slow answer could take for ever. A write that
  reaches the limit has an unclear outcome and is not repeated.
- One screenshot of a test ticket can be released for Claude by a person (off by default; see the guide
  `docs/release-a-picture.md` in support-agent-core).
- A ticket with a legal or billing hold is shown as held when it is read, too, and gets a warning instead of a draft note
  (`customer_replies.hold_property`).
- A reply is still possible after HubSpot has merged the customer's contact with another one. Before, it was refused with
  `recipient_not_ticket_contact`.
- `scripts/smoke.py rights` shows whether a key could send replies or change tickets, without doing either.
