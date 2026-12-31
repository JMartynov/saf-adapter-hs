# When HubSpot and the program do not understand each other

Only errors of the connection to HubSpot. Errors of Claude and the MCP server:
[guide of the core](https://github.com/JMartynov/support-agent-core/blob/main/docs/errors.md).

## Reading and writing

| You see | Why | What helps |
| --- | --- | --- |
| **hubspot refused the request (401)** | The key is wrong, was deleted, or has ended after a rotation | Check that the variable named in `token_env` holds the current key |
| **hubspot refused the request (403)** | The key lacks a right | Compare its rights with the [list](hubspot-connector.md). HubSpot lets you add a right without a new key |
| **hubspot object not found** | The ticket does not exist in this account, or was deleted | Check the number, and that the key belongs to the right account |
| **rate limited; retry after …** | Too many requests in ten seconds, or the limit of the day | The program waits by itself. If the limit of the day is reached, only tomorrow helps |
| **hubspot rejected the request (400, 409 or 422)** | A value does not fit, for example a status that this pipeline does not have | The names after the message say which. Correct the mapping in your settings |
| **hubspot error 5…** | A fault at HubSpot | Look at HubSpot's status page. Reading is repeated by itself |
| **the file arrived in a compressed answer** | The program refuses it, because unpacking could fill the memory | Open the file in HubSpot |

**A write timed out?** The note may be there. The program looks for it by its mark and does not simply write again. Do not write it by hand
before you have looked into the ticket.

## "Nothing was sent": the protection of real accounts

These messages are no faults. They keep tests away from a real helpdesk.

| You see | Why | What helps |
| --- | --- | --- |
| **writing to this portal is not allowed** | The account is not on your list of test accounts | Use the key of a test account. Do not add a real account to the list |
| **portal is not an allowed sandbox** | The same, for `ticket-sim` | Add the number of your **test** account to `allowed_sandbox_portal_ids` |
| **live backend needs --allow-live-sandbox** | A run on HubSpot must be meant | Add the option, or use the emulator |
| **environment variable … is not set** | The key is not visible for this program | Set the variable in the same window |
| **pipeline_mapping holds placeholders** | The example was not filled in | Write the ids of your pipeline and statuses |
| **… must hold numeric portal ids only** | A name instead of a number | HubSpot shows the number in the menu of the account |

## The test account itself

| You see | Why | What helps |
| --- | --- | --- |
| The account is gone or locked | HubSpot ends developer test accounts after 90 days without a request to its API | Renew it in HubSpot, under *Development > Testing > Test accounts*, before that |

## Reporting an error

Open an [issue](https://github.com/JMartynov/saf-adapter-hs/issues/new/choose) with the message, what you did and the versions. Best is an
example that shows the error with the emulator. Never send a key, the number of your account, a name of a customer or the text of a real ticket. A
security problem goes the way in [SECURITY.md](../SECURITY.md).
