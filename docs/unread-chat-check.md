# Check: can an unread chat be seen without the right to read it?

**Result of 2026-12-27 on the test portal: the hint is possible.** The ticket from a web form showed all three signs, the ticket
without a conversation none. The connector uses this now ([hubspot-connector.md](hubspot-connector.md), "Incomplete tickets").
Not checked: a customer chat, and a conversation that was added to a ticket later.

For the owner, about 15 minutes, for issue #51. By default the connector does not read conversations. This check shows
whether it could at least **notice** one. It uses a temporary key on the **test portal**, never on the production portal.

## 1. Prepare tickets

In the test portal, have at least two made-up tickets and note their ids (the number in the address of the ticket page):

- one from a web form or chat, so that it has a conversation;
- one that was created by hand, without a conversation.

## 2. Create the temporary key

1. In the **test portal** open **Development → Keys → Service keys → Create service key**.
2. Name: `unread-chat-check`. Add only the scope `crm.objects.tickets.read`. **Not** `conversations.read`.
3. Create it. Do not change or delete another key.

## 3. Run the check

In the folder `saf-adapter-hs`; put in the portal's id and your ticket ids:

```powershell
uv run python scripts/check_unread_chat.py --env CONFIG_FOLDER/.env --portal TEST_PORTAL_ID TICKET_WITH_CHAT TICKET_WITHOUT_CHAT
```

`CONFIG_FOLDER` is the folder with your local `.env`, whose `HUBSPOT_PORTAL_ID` names the test portal. If it does not name
the portal after `--portal`, the check stops before it asks for the key. So a production portal is refused. Nothing else
is taken from that file.

It asks for the key. Copy the key in HubSpot, paste it and press Enter. Nothing appears while you paste. The key is not
stored. If the key has more rights or belongs to another portal, the check stops.

## 4. Delete the key

Delete `unread-chat-check` in HubSpot, and clear the clipboard by copying something else. If you keep the key for later
checks, store it only in the local `.env` that git ignores, and only a key of the test portal.

## 5. Send the result

The output holds only ticket ids and yes or no; it can go into the issue.

| Ticket with a chat shows | Meaning |
| --- | --- |
| At least one "yes", and the ticket without a chat only "no" | The hint is possible |
| Only "no" or "refused" | The hint is not possible: tickets from chat or form go to a person |
| The ticket without a chat shows "yes" too | The sign says nothing: look at the tickets again |

For a chat that was added later, also check such a ticket if you have one: the property names only the conversation that
the ticket was created for.
