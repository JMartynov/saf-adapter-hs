# Settings of the HubSpot connector

Every setting, environment variable and file of this repository, taken from
[`config.py`](../src/saf_adapter_hs/config.py). The settings of the program around it (the MCP server, the rules, the audit trail) are in
the [core: configuration](https://github.com/JMartynov/support-agent-core/blob/main/docs/configuration.md).

- [Where the settings are](#where-the-settings-are)
- [The smallest configurations](#the-smallest-configurations)
- [Connection](#connection), [reading](#reading), [limits and waiting](#limits-and-waiting)
- [`emulator`](#emulator), [`customer_replies`](#customer_replies), [`field_changes`](#field_changes)
- [The sandbox file](#the-sandbox-file-hubspot_sandboxyaml)
- [Keys and their rights](#keys-and-their-rights)
- [Environment variables](#environment-variables)
- [Settings of `ticket-sim`](#settings-of-ticket-sim)
- [Files that the programs make](#files-that-the-programs-make)

## Where the settings are

The connector is switched on in `saf.yaml`. Its own settings are under `adapter.settings`.

- **An unknown name is refused.** The program stops with `invalid hubspot adapter settings` and names the place, never the value.
- **A change works after a restart.** The settings are read once, when the program starts. Restart the MCP server, or in Claude Code
  reconnect it with `/mcp`.
- **A relative path** starts at the folder in which the program runs, not at the folder of `saf.yaml`. Absolute paths are safer.
- **A key never goes into a file with settings.** The file names the environment variable that holds it.

## The smallest configurations

Emulator (`saf-hubspot-emulator seed` writes this for you):

```yaml
adapter:
  plugin: hubspot
  settings:
    mode: emulator
    emulator:
      data_db: C:/work/saf-adapter-hs/.saf-demo/emulator.sqlite
```

HubSpot test account. With `test_account_id`, no other account is even read. Without it, real accounts can be read, but nothing is written to an
account that is not on your list of test accounts:

```yaml
adapter:
  plugin: hubspot
  settings:
    mode: live
    token_env: HUBSPOT_SANDBOX_TOKEN       # the name of the variable, never the key
    sandbox_config: C:/private/hubspot_sandbox.yaml
    test_account_id: "1000001"             # made-up number: use that of your test account
```

## Connection

| Setting | Type | Default | Meaning |
| --- | --- | --- | --- |
| `mode` | `emulator` or `live` | `emulator` | `emulator` talks to a made-up HubSpot inside the program. `live` talks to HubSpot |
| `base_url` | text | `https://api.hubapi.com` | Live mode accepts only `https` and this host |
| `token_env` | name of a variable | `HUBSPOT_SANDBOX_TOKEN` | Live: the variable with the normal key. Not `HUBSPOT_REPLY_TOKEN` and not `HUBSPOT_CHANGE_TOKEN` |
| `sandbox_config` | path | none | Live: the [sandbox file](#the-sandbox-file-hubspot_sandboxyaml) with the list of test accounts. Without it, and without `test_account_id`, nothing can be written. |
| `test_account_id` | 1 to 20 digits | none | The only account that may be used. Before the first request, also a read, HubSpot has to confirm that the key belongs to it and that it is a test account. Then notes may be written there |
| `ca_file` | path to a `.pem` file | none | One more certificate authority, for a company that reads HTTPS traffic. It is added to those of your computer |

## Reading

| Setting | Type | Default | Meaning |
| --- | --- | --- | --- |
| `bot_actor_ref` | text | from the sandbox file | The owner id under which the agent writes its notes. It is used to recognise them |
| `conversations_enabled` | yes or no | `false` | Read chat and e-mail messages of the ticket's conversation. While this and customer replies are off, a ticket with a conversation goes to a person |
| `conversation_thread_property` | text | `hs_conversations_originating_thread_id` | The ticket property with the id of the conversation |
| `attachment_names_enabled` | yes or no | `false` | Read name, type and size of attached files |
| `attachment_downloads_enabled` | yes or no | `false` | Download a file when the core asks for it. The core has a [switch of its own](https://github.com/JMartynov/support-agent-core/blob/main/docs/configuration.md) |
| `knowledge_file` | path, JSON lines | none | Exported knowledge articles. HubSpot's own articles are not read |
| `templates_file` | path, JSON lines | none | Exported reply templates |
| `acl_scope_property` | name of a property | none | The ticket property that says who may see the ticket. Small letters, digits and `_`, up to 100 |
| `customer_fields` | table: property to label | empty | Form fields that customers fill in: [Form fields](hubspot-connector.md#form-fields). Properties for owner, team, pipeline, stage, conversation, access and hold are refused |
| `context_provider` | `module:function` | none | Your own Python function that adds facts about the customer. Without `:function` the name `build_context` is used |

## Limits and waiting

| Setting | Type | Default | Meaning |
| --- | --- | --- | --- |
| `rate_limit` | section, see below | from the sandbox file, else 80 requests in 10 seconds | How fast the connector asks HubSpot |
| `timeout_sec` | number above 0 | `15` | Longest wait for the connection and for each part of an answer. A whole request ends at most 40 seconds later |
| `get_max_attempts` | 1 to 10 | `3` | How often a read is tried. **A write is never repeated** |
| `max_retry_wait_sec` | 0 or more | `10` | Longest wait between two tries |
| `reconcile_window_sec` | whole number above 0 | `180` | How long the core looks for a note when nobody knows whether it was written |

`rate_limit` (also in the sandbox file) has these parts:

| Part | Meaning |
| --- | --- |
| `requests_per_window`, `window_sec` | So many requests in so many seconds. Live mode allows at most 100 in 10 seconds |
| `max_concurrent_requests` | How many requests run at the same time |
| `daily_quota` | Requests in one day, if you want a limit of your own |

## `emulator`

Only for `mode: emulator`. How the emulator works: [emulator.md](emulator.md).

| Setting | Type | Default | Meaning |
| --- | --- | --- | --- |
| `data_file` | path, JSON lines | none | Tickets, kept in memory. What is written is lost at the end |
| `data_db` | path, SQLite | none | Tickets that stay. Use one of `data_file` and `data_db`, never both |
| `knowledge_file` | path, JSON lines | none | Knowledge articles of the made-up account |
| `crm_file` | path, JSON lines | none | Contacts, companies and deals, together with `data_file` |
| `faults` | list | empty | Errors to imitate: [list](emulator.md#fault-injection-spec) |
| `portal_id` | text | `1000001` | The account number that the emulator reports |

## `customer_replies`

Off as long as the section is missing. What it does and how it is protected: [customer replies](customer-replies.md). The core needs
[its own switch](https://github.com/JMartynov/support-agent-core/blob/main/docs/customer-replies.md) as well. **In live mode only listed
recipients of a test account can get a reply.**

| Setting | Type | Default | Meaning |
| --- | --- | --- | --- |
| `sender_actor_id` | `A-` and 1 to 20 digits | **required** | The HubSpot user in whose name the message is sent |
| `hold_property` | name of a property | **required** | The ticket property for a legal or billing hold, for example a checkbox of your own. HubSpot has none. See [A ticket on hold](customer-replies.md#a-ticket-on-hold) |
| `no_hold_values` | list | `["false"]` | Values that mean "no hold", besides empty. **Any other value is a hold** |
| `token_env` | name of a variable | `HUBSPOT_REPLY_TOKEN` | Live: the variable with the sending key. It must differ from the normal one. It is read only when a reply is sent |
| `channel_ids` | list | `["1000", "1002"]` | 1000 is live chat, 1002 is e-mail |
| `form_reply_account_id` | digits | none | The id of an e-mail channel account of the same inbox. With it, a message from a web form is answered by e-mail. Without it, such a ticket gets no reply |
| `test_recipients` | list | empty | E-mail addresses or chat visitor ids that replies may reach |

## `field_changes`

Off as long as the section is missing. It lets a person approve a change that Claude proposed:
[ticket changes](hubspot-connector.md#ticket-changes-after-an-approval-off-by-default).

| Setting | Type | Default | Meaning |
| --- | --- | --- | --- |
| `fields` | list of `pipeline`, `stage`, `priority`, `owner` | **required**, at least one | What may be changed. The core has a list of its own on top |
| `token_env` | name of a variable | `HUBSPOT_CHANGE_TOKEN` | Live: the variable with the key that may change tickets. It must differ from the normal one |

## The sandbox file (`hubspot_sandbox.yaml`)

`sandbox_config` names it, and `ticket-sim` and `scripts/smoke.py` get it with `--config`. It says which accounts are test accounts.
Keep it outside this repository. All numbers below are made up.

```yaml
portal_guard:
  allowed_sandbox_portal_ids: ["1000001"]      # your test account
  forbidden_prod_portal_ids: ["2000002"]       # your real account: always refused
  # owner_confirmed_test_portal: "1000001"     # only if HubSpot calls your test account STANDARD
auth:
  token_env_var: HUBSPOT_SANDBOX_TOKEN
pipeline_mapping:
  default_pipeline_id: "0"
  default_stage_id: "1"
  association_type_ids:            # made-up numbers, always in quotes
    ticket_to_contact: "1"
    ticket_to_company: "2"
    contact_to_company: "3"
    note_to_ticket: "228"
bot_actor_ref: "3000003"
```

Write every number in quotes: without them it is refused.

| Setting | Default | Meaning |
| --- | --- | --- |
| `portal_guard.allowed_sandbox_portal_ids` | empty | Accounts that may be written to. Numbers only. Empty means none |
| `portal_guard.forbidden_prod_portal_ids` | empty | Accounts that are always refused. Numbers only. **If one of the two lists is empty, the lists allow nothing**; then only `test_account_id` can |
| `portal_guard.owner_confirmed_test_portal` | none | For replies and changes: confirms that this one `STANDARD` account is a test account. Use it only on the word of the account's owner |
| `auth.token_env_var` | `HUBSPOT_SANDBOX_TOKEN` | The variable with the key for `ticket-sim` and the smoke tests. The connector itself uses `token_env` |
| `pipeline_mapping.default_pipeline_id`, `default_stage_id` | `"0"`, `"1"` | Where test tickets are made |
| `pipeline_mapping.association_type_ids` | `note_to_ticket`: `"228"`, others none | HubSpot's numbers for links: `note_to_ticket`, `ticket_to_contact`, `ticket_to_company`, `ticket_to_deal`, `email_to_ticket`, `contact_to_company`, `deal_to_company`. Notes need only the first, which HubSpot defines itself; the others are for test tickets |
| `rate_limit` | none | As [above](#limits-and-waiting); `adapter.settings.rate_limit` wins |
| `bot_actor_ref` | none | As [above](#reading); `adapter.settings.bot_actor_ref` wins |

## Keys and their rights

HubSpot calls a key that belongs to an account and not to a person a *service key*. It starts with `pat-`. You make it in HubSpot under
*Development > Keys > Service keys*; a super admin can give you this right ("Developer tools access"). A right is called a *scope* there.

| Key | Variable | Rights | Who has it |
| --- | --- | --- | --- |
| Normal | `HUBSPOT_SANDBOX_TOKEN` | `crm.objects.tickets.read`, `crm.objects.contacts.read`, `crm.objects.companies.read`, `crm.objects.deals.read`, `crm.objects.owners.read`, `sales-email-read`, `conversations.read`, and for notes `crm.objects.tickets.write` | The MCP server |
| Sending | `HUBSPOT_REPLY_TOKEN` | `conversations.write` | Only the window of the person who approves replies |
| Changing | `HUBSPOT_CHANGE_TOKEN` | `crm.objects.tickets.write` | Only the window of the person who approves changes |

- **Never give `conversations.write` to the normal key.** Then the program that Claude uses could write to customers. The setup refuses such
  a key with "This key can write to customers".
- The MCP server does not start when it can see the sending or the changing key.
- The right for notes also allows ticket changes. What was checked on a test account, and what is open:
  [tokens](customer-replies.md#sending-token-for-the-live-test).
- To see what a key can do, without changing anything: [`scripts/smoke.py rights`](cli.md#scriptssmokepy).
- To change a key, use "Rotate" in HubSpot, put the new value into the variable and restart the program. Steps in an emergency:
  [runbook of the core](https://github.com/JMartynov/support-agent-core/blob/main/docs/runbook.md).

## Environment variables

| Variable | Used by | Meaning |
| --- | --- | --- |
| `HUBSPOT_SANDBOX_TOKEN` | connector, `ticket-sim`, scripts | The normal key. Another name: `token_env` |
| `HUBSPOT_REPLY_TOKEN` | the approver's program | The sending key. Another name: `customer_replies.token_env` |
| `HUBSPOT_CHANGE_TOKEN` | the approver's program | The changing key. Another name: `field_changes.token_env` |
| `HUBSPOT_PORTAL_ID` | `scripts/smoke.py`, `scripts/check_unread_chat.py` | The number of the test account, from the environment or the `.env` file |
| `SSL_CERT_FILE`, `SSL_CERT_DIR` | connector | If set, **only** the certificate authorities in this file or folder are trusted |
| `SAF_MCP_TOKEN` | MCP server over HTTP | See the [quick start](claude-mcp-quickstart.md#claude-code--mcpjson) |
| `SAF_AI_ENABLED` | core | Any value but `1`, `true`, `yes` or `on` switches all writing off |
| `SAF_E2E_MODEL`, `CLAUDE_CODE_OAUTH_TOKEN` | `scripts/run_claude_e2e.py` | Model and subscription token for the [tests with real Claude](claude-mcp-quickstart.md#8-automated-end-to-end-suite-with-a-real-claude-agent) |
| `SAF_CONFORMANCE_REPORT` | tests | Where the conformance test writes its report |

`HTTP_PROXY` and `HTTPS_PROXY` are **not** used: a proxy would see the key. All other variables of the core:
[core: configuration](https://github.com/JMartynov/support-agent-core/blob/main/docs/configuration.md).

## Settings of `ticket-sim`

[`ticket-sim`](cli.md#ticket-sim-with-hubspot) has most of them as options. The others are given with `--set NAME=VALUE`. They are checked
by [`sim_backend.py`](../src/saf_adapter_hs/emulator/sim_backend.py).

| Name | Default | Meaning |
| --- | --- | --- |
| `backend`, `allow_live`, `config_file`, `crm_file`, `knowledge_file`, `state_dir`, `gdpr_delete_contacts` | `emulator`, no, none, none, none, `state`, no | Use the options `--backend`, `--allow-live-sandbox`, `--config`, `--crm`, `--knowledge`, `--state-dir`, `--gdpr-delete-contacts` |
| `templates_file` | none | Reply templates |
| `emulator_db` | none | Keep the made-up account in this file instead of in memory |
| `faults` | empty | Errors to imitate, as a JSON list |
| `token_env`, `base_url` | from the sandbox file, HubSpot's address | As above |
| `context_provider`, `acl_scope_property` | none | As [above](#reading) |

## Files that the programs make

| Place | Made by | Content |
| --- | --- | --- |
| `.saf-demo/` | `saf-hubspot-emulator seed` | `emulator.sqlite` (the made-up account), `saf.yaml`, `stage_policy.yaml`, `seed.json`, `run_manifest_claude-mcp.json` |
| `.saf-demo/saf_mcp.sqlite` | MCP server | What the agent did, and the index of the articles. What is in it: [stored data](https://github.com/JMartynov/support-agent-core/blob/main/docs/stored-data.md) |
| `state/` | `ticket-sim`, `scripts/smoke.py` | List of the objects that a run made, results |
| `.claude-e2e/`, `artifacts/` | tests with Claude | Reports |

Git ignores all of them. `saf-hubspot-emulator seed --reset` deletes the demo data in `.saf-demo/` and writes `saf.yaml` again; the others you can delete by hand after a run
has cleaned up.
