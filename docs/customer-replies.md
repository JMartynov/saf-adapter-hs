# Customer replies through HubSpot

_Off by default. The approval flow, switches and text checks are in the core:
[ADR-013](https://github.com/JMartynov/support-agent-core/blob/main/docs/adr/ADR-013-customer-replies.md) and the
[approver runbook](https://github.com/JMartynov/support-agent-core/blob/main/docs/customer-replies.md). This page
covers the HubSpot part. **On the test portal only what carries a date below was checked;
everything else is unverified.** Accepted for the test portal only; replies to real customers
are not approved._

Set-up of Claude Desktop and Claude Code, and example questions for engineers:
[from a question to a sent reply](https://github.com/JMartynov/support-agent-core/blob/main/docs/question-to-reply.md). For HubSpot it also needs the settings below and two
tokens: the normal one (`HUBSPOT_SANDBOX_TOKEN`, or the name in your settings) for Claude's server, and in every new
approval window both this one and `HUBSPOT_REPLY_TOKEN`. Enter them so that they do not reach the command history
([how](https://github.com/JMartynov/support-agent-core/blob/main/docs/question-to-reply.md#enter-the-keys)). `saf-cli reply check` needs only the normal one. The ticket number is the ticket id.

## Where a reply can go

| Option | Reaches the customer? | Decision |
| --- | --- | --- |
| Message in the ticket's existing conversation thread (chat or e-mail intake) | Yes, according to HubSpot's guide | **Used** |
| Log an e-mail on the ticket (`POST /crm/v3/objects/emails`) | **No.** It only creates a CRM record | Never used; never shown as sent |
| Start a new thread for a ticket without one | No documented endpoint for the standard inbox channels was found | Not possible; a person answers in HubSpot |
| Send through another mail system | Yes, but outside the ticket's conversation, with new credentials and consent questions | Not supported |

A ticket created through the API probably has no thread [unverified]. The adapter then refuses with `no_thread`.
**Test tickets that need a reply must therefore be created by a real intake** (chat, or an e-mail to the connected
inbox), not through the CRM API.

Other refusals: `several_threads`, `thread_not_open`, `channel_not_allowed`, `no_customer_message`,
`sender_not_unique`, `recipient_unknown`, `recipient_not_ticket_contact`, `conversation_too_long`, `different_portal`,
`portal_unknown`, `not_a_test_target`, `message_not_readable` (cut or only formatted text, or an e-mail or note that HubSpot does not return or returns empty), `hold_property_unknown`.

The reply goes to one person: the writer of the newest customer message, who must be the contact of the ticket.

## Settings (`adapter.settings.customer_replies`)

| Key | Meaning |
| --- | --- |
| `sender_actor_id` | Required. HubSpot user the message is sent as: `A-<user id>` |
| `hold_property` | Required. Ticket property that marks a legal or billing hold, for example a custom checkbox. HubSpot has no built-in one. It also counts when a ticket is read: see [A ticket on hold](#a-ticket-on-hold) |
| `no_hold_values` | Values that mean "no hold", besides empty; default `["false"]`. **Any other value is a hold** |
| `token_env` | Live: variable with the **sending** token, default `HUBSPOT_REPLY_TOKEN`; must differ from `settings.token_env`, which can be neither this default name nor `HUBSPOT_CHANGE_TOKEN`. Read only when a reply is sent |
| `channel_ids` | `"1000"` (live chat) and `"1002"` (e-mail); default both |
| `test_recipients` | Delivery identifiers (e-mail address or chat visitor id) replies may reach while the core setting `test_targets_only` is on (the core accepts nothing else), and always for the scripted approver; default none |

### A ticket on hold

`read_ticket`, the work list and the reply check use the same property and the same rule. On a held ticket no reply is
prepared, and instead of a draft, a proposal for the ticket's fields, a hand-over to the second level or an engineer's own note
only a warning is written, as with osTicket. An ordinary hand-over to a person is still written with its summary. Reading
works as usual.

If HubSpot does not return the property at all, for example because its name is misspelt, nobody knows whether there is a
hold. Then **every** ticket counts as held, replies are refused with `hold_property_unknown`, and the log says
`hubspot did not send the hold_property`. Without the section `customer_replies` no ticket has a hold.

The scripted approver may confirm doubtful wording on the emulator only (core setting
`scripted_approver.confirm_doubtful_on_emulator`). The adapter reports the emulator only when `mode` is `emulator`
**and** the client in use can reach nothing but the emulator in this process. The test portal is never the emulator.
On a test target (see below; for a `STANDARD` portal the reason is only the owner's entry in the configuration) the core
setting `scripted_approver.confirm_data_validation_on_test_account` (default off, owner's decision of 2026-12-27) lets the
script confirm one kind of wording, `skips_data_validation`, in unattended tests only, and only if a cited public article
supports it.

The token in `settings.token_env` should not have `conversations.write`; put that scope only on the sending token,
and set that variable only in the approver's terminal. **If one token with `conversations.write` is available to the
MCP server or the model's shell, the separation described in ADR-013 does not hold.** Both tokens must belong to the
same portal.

A test target is a recipient in `test_recipients`, **and** emulator mode or a live portal that

- is on `allowed_sandbox_portal_ids` and not on `forbidden_prod_portal_ids` (empty or placeholder lists mean no), and
- is a test account. The adapter reads `portalId` and `accountType` from `GET /account-info/v3/details` at run time:

| `accountType` | Test portal? |
| --- | --- |
| `SANDBOX`, `DEVELOPER_TEST` | Yes |
| `STANDARD` | Only if `portal_guard.owner_confirmed_test_portal` in the sandbox configuration names exactly this portal id |
| `APP_DEVELOPER`, missing or anything else | No |

The approval is bound to the portal id and account type that were read. The approval screen names the reason, for example
"test portal confirmed by the owner, HubSpot account type STANDARD", and the audit trail holds a label for it.
**Residual risk:** whoever can edit the configuration can claim a `STANDARD` portal is a test portal (core ADR-013,
section 9). Set the value only on the word of the portal's owner, and only in your local configuration.

Only addresses in `test_recipients` count. Contacts a test run creates must be added there; no domain is allowed as a
whole.

### Every live write is guarded

Before the first write of any kind (note, metadata, reply) the adapter reads the portal id with the same token and
refuses unless the portal is on the allowed list and not on the forbidden one. The `ticket-sim` client has its own guard
that covers every request.

- **Replies** need more: in live mode the target must always be a test target as defined above, **also with
  `test_targets_only: false`**. The adapter cannot send a live reply to a real customer. **The core refuses
  `test_targets_only: false` too** (owner decision of 2026-12-26): the MCP server and the reply
  commands do not start with it. Both need an owner decision and a code change. Whoever may edit `test_recipients` decides
  who counts as a test target, so keep only your own test addresses there.
- **Notes and metadata** need the lists only. The lists do not prove that a portal is a test portal: whoever puts a live
  portal on the allowed list, and not on the forbidden one, allows notes there. Notes stay internal.

## Order of requests when sending

1. Look for the same reply (thread, sender, text hash, position). 2. Read ticket, thread, messages, notes and e-mails
again and compare them with the approval. 3. Read the ticket version. 4. **Read the messages again; this is the last
request before the POST.** Then compare the end of the approval with the clock. 5. One POST. 6. Read back: delivery state, changed text, and a message that crossed ours
(`somebody_wrote_meanwhile`).

Between steps 4 and 5 a new customer message is not noticed beforehand. A thread longer than 100 messages needs several
requests for step 4, which makes that window longer. `get_ticket_bundle` and notes work on threads of any length and
with unreadable messages; only replies are strict.

## What HubSpot documents

Read on 2026-12-22 in the public
[conversations guide](https://developers.hubspot.com/docs/api-reference/legacy/conversations/guide) and its reference
pages (legacy v3). A newer, dated API version exists; this adapter uses v3.

| Topic | Documented |
| --- | --- |
| Send | `POST /conversations/v3/conversations/threads/{threadId}/messages`, scope `conversations.write`; the message is sent to the visitor |
| Required fields | `type`, `text`, `senderActorId`, `channelId`, `channelAccountId`, `recipients`, `attachments` (the guide's example omits `attachments`) |
| Sender | An agent actor, `A-<user id>` |
| Recipients | `deliveryIdentifiers` with type `HS_EMAIL_ADDRESS`, `HS_PHONE_NUMBER` or `CHANNEL_SPECIFIC_OPAQUE_ID` |
| Channels | 1000 live chat, 1001 Facebook Messenger, 1002 e-mail. WhatsApp cannot be sent through this API |
| Sender's name | `GET /conversations/v3/conversations/actors/{actorId}`; shown to the approver |
| Channel account | Copy it from the most recent message of the thread |
| `COMMENT` type | Internal only |
| Ticket to thread | Thread list with `associatedTicketId`; `association=TICKET` returns the ticket id |
| Delivery | `status.statusType`: `SENT`, `RECEIVED`, `READ`, `FAILED` |
| Long messages | `truncationStatus`, full text at `…/original-content` |
| Account type | `accountType` in `GET /account-info/v3/details`: `STANDARD`, `DEVELOPER_TEST`, `SANDBOX`, `APP_DEVELOPER` ([account information](https://developers.hubspot.com/docs/api-reference/legacy/account/account-information/guide)) |
| Idempotency key | None found, so an unknown outcome is looked up (thread, sender, text hash, position) |

## Chat window of a website

Checked on the test portal on 2026-12-27 with a real chat window and made-up messages.

| Case | Result |
| --- | --- |
| Several short messages in a row | All are read, in the right order |
| Approved reply | Appears in the chat window and in the inbox |
| The customer writes again before the reply | The next reply is prepared for the new message |
| The customer has left the page | The reply is sent and is there when the customer returns in the same browser |
| A file in the chat | Can be opened, like a file from a web form |
| A password in the chat | No reply; the ticket goes to a person |

Limits:

- HubSpot made no ticket from the chat by itself: an employee chose "Create ticket" in the inbox. Whether a setting or a
  paid plan does this automatically was not checked.
- **The customer must have left an e-mail address.** Without it there is no contact, and a reply is refused with
  `recipient_not_ticket_contact`. If the address came after the ticket was made, add the contact to the ticket.
- If the address belongs to a contact that is already there, HubSpot merges the two. Messages
  written before that can still be answered: the connector looks up which contact the old one has become. Not checked:
  a customer who goes on writing in the same chat after the merge.
- Not checked: whether HubSpot also sends an e-mail to a customer who has left, chatbots, Facebook Messenger, pictures and
  large files in the chat, and two employees who answer at the same time.

## Sending token for the live test

A **second** private app (or equivalent access token) in the test portal, used only for sending. Its value goes only into
the variable named in `token_env` (default `HUBSPOT_REPLY_TOKEN`), set by a person in the approver's terminal.
The adapter names this variable to the core, and the MCP server of a core with adapter API 1.4 does not start when it is set.

**Smallest rights of each token.** This is the only list; other pages point here.

| Token | Scopes | Used for | Checked on the test portal on 2026-12-30 |
| --- | --- | --- | --- |
| Normal (`settings.token_env`) | `conversations.read`; read access to tickets, contacts, companies, deals, emails and owners; a right to write notes. **No** `conversations.write` | Everything except the two rows below | Sending refused (403). Changing a ticket was **not** refused: the key of the test portal has that right |
| Sending (`customer_replies.token_env`) | `conversations.write` (documented for sending) | The POST, and `GET /account-info/v3/details` to compare the portal | Sending not refused, changing a ticket refused (403) |
| Changing (`field_changes.token_env`) | `crm.objects.tickets.write` (documented) | Changes of a ticket that a person approved | No such key exists yet |

The check is `scripts/smoke.py rights` ([command](smoke-tests.md#live-test-portal)). It proves the difference: with the same invalid request, a
key with the right gets an answer about the content, and one without it gets 403. A third key, which only reads tickets, was
refused both.

**So sending is separated on the test portal, and changing tickets is not.** For notes, HubSpot lists `crm.objects.contacts.write`
and `crm.objects.tickets.write` among others. Whether the first alone is enough is **not known**; until then the normal token
may need the right to change tickets. What protects instead: no tool changes a ticket, changes are off by default, and only
listed test portals are written to. A program with the token could do it.

Unverified: whether the account endpoint needs an extra scope, whether HubSpot lets an app have `conversations.write`
without `conversations.read` (if not, add it), and the exact scope for reading actors. The scope applies to the whole
portal, so revoke the token after the test. While the MCP server or the model's shell can read a key with
`conversations.write`, the separation is not real.

## Unverified, check live

- The thread list names the ticket in `threadAssociations.associatedTicketId`. If it does not, the thread is refused.
- How soon a new message appears in the message list, and in which order pages are listed.
- Tickets created through the API have no thread.
- `CALL` and `MIGRATION` channels are refused until checked. `FORMS` was checked on 2026-12-24 in the test portal: with
  `customer_replies.form_reply_account_id` (the id of an e-mail channel account of the same inbox) the answer leaves as
  an e-mail to the address in the form, with the ticket's subject. Without that setting a form gets no reply. A second
  form message of the same person opens a conversation of its own.
- The text is stored unchanged. If HubSpot adds a signature, a lost answer ends as `AMBIGUOUS`, not as a second message.
- Whether messages and notes change `hs_lastmodifieddate`, and how late. A late change cancels an approval; the
  conversation fingerprint notices new messages even if the version does not change. One late change is known and does
  not count: the topics that HubSpot adds about 40 seconds after a ticket was created (`recalculated.py`). Still to check
  live: that these properties are read-only or have the source `CALCULATED`. If not, the change counts as real; the log
  then names the properties that changed or are missing in the answer. A newly linked company or deal has no history and
  is noticed only if a property of the ticket changed with it.
- Both tokens can read `/account-info/v3/details` (the guide names no scope). If not, live writes are refused.

Checked on the test portal on 2026-12-27: a hold property that was never set comes back with an empty value. A chat visitor's
actor id is `V-<contact id>`, and a reply to the visitor id with `attachments: []` is accepted.

## Live check list (test portal only)

**Stop condition.** Step 1 must show the id of your test portal. Stop on any other id, and whenever a step does not give the
expected result. **A sent message cannot be recalled.** Nothing below may reach a real customer.

### Before you start

- `test_targets_only: true` (the default; the core refuses `false`) and `mode: live`.
- `allowed_sandbox_portal_ids` holds only `<test portal id>`; `forbidden_prod_portal_ids` holds the production portal id. If one
  list is empty or has a placeholder, every live write is refused.
- `owner_confirmed_test_portal: "<test portal id>"`: needed only if HubSpot reports your test portal as `STANDARD`.
- `test_recipients` holds only a mailbox or chat visitor you own.
- `sender_actor_id` and `hold_property` are set. The sending token is **not** set yet.
- Open a private list for the ids you create. Keep addresses and tokens out of tickets, commits and that list.

### A. Read only

1. `GET /account-info/v3/details`: `portalId` is `<test portal id>` and `accountType` is `STANDARD`, as
   expected. Stop if either differs.
2. List inboxes, channels and channel accounts; note the accounts of channels 1000 and 1002.
3. For an existing ticket of each kind (API, chat, form, e-mail) read
   `GET /conversations/v3/conversations/threads?associatedTicketId=…&association=TICKET`. Which have a thread, on which
   channel, and does `threadAssociations` name the ticket?
4. Read the messages of an existing chat and e-mail thread: sender actor, `deliveryIdentifier`, `associatedContactId`,
   `truncationStatus`.
5. Read the actor `A-<user id>` of the intended sender.
6. Read a ticket without a hold: does HubSpot return the hold property with an empty value?

### B. Set-up (writes, no message to a customer)

After **every** step write down what was created or changed.

| Step | Record | Undo |
| --- | --- | --- |
| 7. Write to the inbox from your own mailbox, and once by chat, so that two tickets with a thread exist | Ticket, thread, contact, and the **company** HubSpot adds for a new contact domain | Closing steps |
| 8. Add an internal note through the adapter. Does the ticket version change? | Note id, versions before and after | Delete the note |
| 9. Set the hold property and prepare a reply: it must be handed over, which writes a note | Old value, note id | Restore the old value and read it back; delete the note |
| 10. Prepare a reply (stored locally only), run `saf-cli reply list`, and approve **without** the sending token: refused | Reply id | `saf-cli reply cancel --reply-id …` |

HubSpot refuses contacts with a `.test` address and accepts `example.com` (seen on the test portal). Such a contact
cannot receive mail, so step 7 needs a mailbox you own.

### C. Sending (each step needs the owner's agreement first)

Set the sending token now, only in the approver's terminal. The approval screen must show portal `<test portal id>`, `TEST`,
"test portal confirmed by the owner, HubSpot account type STANDARD" and your own address.

11. Prepare a reply, write again from your mailbox, then approve: it must be refused. Record the reply id; its
    state is already `CANCELLED`, so there is nothing to cancel.
12. Send one reply in the e-mail thread. Look at the mailbox: one message, right sender, thread and subject, text
    unchanged. Read it back: identical text, which status? Record the reply and message id.
13. The same in the chat thread.
14. Add a note between prepare and approve: the reply must survive it. This sends another message. Record both ids.

If an outcome is `UNKNOWN` or `AMBIGUOUS`, do not send again: `saf-cli reply check`, look at the thread, then `resolve`.

### D. Closing steps

**Do these after a stop too**, from the first write on. Settle the replies first: once replies are off, `saf-cli reply
list`, `check`, `cancel` and `purge` refuse.

15. `saf-cli reply list`: settle (`check`, then `resolve`) or `cancel` every open reply.
16. Turn replies off: `customer_replies_enabled: false` and `customer_replies.enabled: false`.
17. Unset the sending token, close that terminal, and revoke the token if it is not needed again.
18. Stop the MCP server and delete the test database with its `.key` file (`purge` would remove only what has expired).
    Do this only for a database used for nothing but this test.
19. Remove everything on your list: notes, threads (in the inbox; whether the API can do it is unverified), tickets,
    contacts and the added company. Reset the hold value.
20. Read each id again to confirm that it is gone, and note what could not be removed.
