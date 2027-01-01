# When HubSpot and the program do not understand each other

Only errors of the connection to HubSpot. Errors of Claude and the MCP server:
[guide of the core](https://github.com/JMartynov/support-agent-core/blob/main/docs/errors.md). You do not know the message, only what goes
wrong? [Troubleshooting](troubleshooting.md).

## Reading and writing

| You see | Why | What helps |
| --- | --- | --- |
| **hubspot refused the request (401)** | The key is wrong, was deleted, or has ended after a rotation | Check that the variable named in `token_env` holds the current key |
| **hubspot refused the request (403)** | The key lacks a right | Compare its rights with the [list](configuration.md#keys-and-their-rights). HubSpot lets you add a right without a new key |
| **hubspot object not found** | The ticket does not exist in this account, or was deleted | Check the number, and that the key belongs to the right account |
| **rate limited; retry after …** | Too many requests in ten seconds, or the limit of the day | The program waits by itself. If the limit of the day is reached, only tomorrow helps |
| **hubspot rejected the request (400, 409 or 422)** | A value does not fit, for example a status that this pipeline does not have | The names after the message say which. Correct the mapping in your settings |
| **hubspot error 5…** | A fault at HubSpot | Look at HubSpot's status page. Reading is repeated by itself |
| **stale context** | Somebody changed the ticket meanwhile | Nothing was written. Read the ticket again |
| **note is too long** | HubSpot takes only notes up to a certain length | Ask for a shorter note |
| **note acknowledged but not readable**, **sent but not confirmed** | HubSpot accepted the note, but it could not be read back. It may be there | Look into the ticket. Do not write it again |
| **association type id … is not set** | The number of a link between two objects is missing or a placeholder. For notes, `note_to_ticket` has a default | Correct it in the [sandbox file](configuration.md#the-sandbox-file-hubspot_sandboxyaml) |
| **correlation_id must be saf-…, conf-… or smoke-…** | A program passed a mark that could not be found again | An error of that program. Nothing was written |
| **changes need an approval** | A program tried to change a ticket by the old way | On purpose. [Ticket changes](hubspot-connector.md#ticket-changes-after-an-approval-off-by-default) |
| **the file arrived in a compressed answer** | The program refuses it, because unpacking could fill the memory | Open the file in HubSpot |
| **the file download failed**, **the download was redirected …** | HubSpot did not give the file, or sent the program to an address that is not allowed | Open the file in HubSpot |
| **no such attachment** | The file is gone, or the number is not one of HubSpot | Read the ticket again |

**A write timed out?** The note may be there. The program looks for it by its mark and does not simply write again. Do not write it by hand
before you have looked into the ticket.

## Settings

| You see | Why | What helps |
| --- | --- | --- |
| **invalid hubspot adapter settings: …** | A name or value under `adapter.settings` does not fit. The words after the colon say which | [Settings](configuration.md) |
| **invalid hubspot sandbox file: …** | The same in the sandbox file. Often a number without quotes | [The sandbox file](configuration.md#the-sandbox-file-hubspot_sandboxyaml) |
| **context_provider … is not callable** | The name does not lead to a function | Write `module:function` |

## Searching tickets

| You see | Why | What helps |
| --- | --- | --- |
| **unknown search cursor**, **this cursor belongs to another search** | The next page of a list that has ended, or of other filters | Search again |
| **HubSpot lists at most 10,000 tickets for one search** | A limit of HubSpot | Use more filters |
| **HubSpot cannot apply this many access scopes and filters** | Too many conditions in one search | Fewer filters |
| **unknown status: …** | This account has no such status | Use one from the directory |
| **HubSpot's search does not find archived tickets** | A limit of HubSpot | Open the ticket by its number |
| **HubSpot does not say which statuses are closed** | The pipelines could not be read completely | Name the statuses instead |
| **the ticket has several contacts** | It is not clear who the customer is | Look in HubSpot |

## "Nothing was sent": the protection of real accounts

These messages are no faults. They keep tests away from a real helpdesk.

| You see | Why | What helps |
| --- | --- | --- |
| **writing to this portal is not allowed** | The account is not on your list of test accounts | Use the key of a test account. Do not add a real account to the list |
| **the key belongs to another HubSpot account; nothing was read** | `test_account_id` names another account | Make the key in your test account |
| **this HubSpot account is no test account; nothing was read** | HubSpot says that it is a real account | Use a test account |
| **run … still has seeded objects** | An earlier run of `ticket-sim` was not cleaned up | `ticket-sim cleanup` with the same `--run-id` and options |
| **portal is not an allowed sandbox** | The same, for `ticket-sim` | Add the number of your **test** account to `allowed_sandbox_portal_ids` |
| **live backend needs --allow-live-sandbox** | A run on HubSpot must be meant | Add the option, or use the emulator |
| **environment variable … is not set** | The key is not visible for this program | Set the variable in the same window |
| **pipeline_mapping holds placeholders** | The example was not filled in | Write the ids of your pipeline and statuses |
| **… must hold numeric portal ids only** | A name instead of a number | HubSpot shows the number in the menu of the account |

## A reply or a ticket change is refused

Nothing was sent or changed. The screen for approving and `saf-cli` show the short name.

| Short name | Why |
| --- | --- |
| `no_thread`, `several_threads`, `thread_not_open` | The ticket has no conversation, more than one, or a closed one |
| `channel_not_allowed` | The last message came by a way that is not in `channel_ids`, for example a web form without `form_reply_account_id` |
| `no_customer_message`, `message_not_readable`, `conversation_too_long` | There is nothing to answer, or the conversation cannot be read completely |
| `sender_not_unique`, `recipient_unknown`, `recipient_not_ticket_contact` | It is not certain who would get the reply |
| `recipient_changed` | The conversation or the person who would get the reply is another one than at the approval |
| `hold_property_unknown` | HubSpot does not return the property in `hold_property`, mostly a misspelt name |
| `not_a_test_target` | The recipient is not in `test_recipients`, or the account is no test account |
| `portal_unknown`, `different_portal` | The account could not be confirmed, or the two keys belong to different accounts |
| `approval_expired` | Too much time has passed since the approval. Approve again |
| `field_not_enabled:…` | This field is not in `field_changes.fields` |
| `target_not_available` | The new status, pipeline, priority or owner does not exist, or the status belongs to another pipeline |

Two messages belong here, too: **no sending credential is configured** (the key for sending is missing in the window of the person who
approves) and **the token for changes belongs to another portal**.

## Messages of the setup

`support-agent setup` and `support-agent doctor` explain each problem in words and say what to do. The codes are for error reports:

| Code | Meaning |
| --- | --- |
| `key_missing`, `key_unknown` | There is no key, or HubSpot does not know it |
| `real_account`, `account_kind_unknown` | It is no test account, or HubSpot does not say what it is. No ticket was read |
| `right_missing`, `can_send` | The key lacks a right, or it has one that it must not have: `conversations.write` |
| `key_can_change_tickets` | Only a hint: the right for notes also allows ticket changes |
| `limit_short`, `limit_day` | Too many requests in ten seconds, or today |
| `host_unknown`, `no_connection`, `timeout`, `certificate`, `unexpected_answer` | The way to HubSpot: name, network, time, certificate, or something else answers in its place |
| `hubspot_error`, `strange_refusal` | HubSpot reports an error, or refuses for a reason that the program does not know |
| `settings_wrong` | `saf.yaml` holds a value that does not fit |
| `other_helpdesk` | The key belongs to another HubSpot account than before. No ticket was read |

## The test account itself

| You see | Why | What helps |
| --- | --- | --- |
| The account is gone or locked | HubSpot ends developer test accounts after 90 days without a request to its API | Renew it in HubSpot, under *Development > Testing > Test accounts*, before that |

## Reporting an error

Open an [issue](https://github.com/JMartynov/saf-adapter-hs/issues/new/choose) with the message, what you did and the versions. Best is an
example that shows the error with the emulator. Never send a key, the number of your account, a name of a customer or the text of a real
ticket. A security problem goes the way in [SECURITY.md](../SECURITY.md).
