# Claude from the HubSpot ticket page

A link in a ticket that is meant to open the Claude app with a chat about that ticket. The text is filled in; you press
Enter.

Checked on a free HubSpot test portal on 2026-12-27: the field can be created, the script fills it, and HubSpot shows it as
a clickable link. In a note HubSpot removed the link. Not checked: the click itself, from the browser into the app.

## What is possible

| Way | Works with a Claude subscription | State |
| --- | --- | --- |
| **Link in a ticket field** that opens the Claude app | Yes: every engineer uses their own app and sign-in | **Built**, this page |
| Card with a button on the ticket page (HubSpot app card) that opens the Claude app | Probably; whether a card accepts a `claude://` address is not checked | Not built. Needs HubSpot's command-line tool and an app in the portal |
| Card with the whole chat inside HubSpot | **No.** The card needs a server of ours that asks Claude. Anthropic does not permit developers to route requests of their users through a Free, Pro, Max or Ultra plan. Such a server needs an API key or a supported cloud provider, and both are paid by use | Not built |

Sources: [HubSpot: app cards](https://knowledge.hubspot.com/integrations/install-and-manage-app-cards) (available with all
plans), [HubSpot: how a card gets data](https://developers.hubspot.com/docs/apps/developer-platform/add-features/ui-extensibility/fetching-data)
(own server, HTTPS), [Claude Code: legal and compliance](https://code.claude.com/docs/en/legal-and-compliance)
(subscription sign-in and API keys).

## Set it up once

1. Every engineer has the Claude app with this connector: [Claude Desktop](claude-mcp-quickstart.md#claude-desktop-stdio),
   with the support chat switched on (`mcp.support_chat`).
2. An administrator creates the field in HubSpot: **Settings → Properties → Ticket properties → Create property**, label
   `Claude chat link`, type *Single-line text*. The internal name must be `claude_chat_link`.
3. Optional: show the field in the ticket's left column (**Customize**). Else it is under **View all properties**.

**Keep the field safe.** Whoever can change it can put another request there. Never use it in a form that customers fill
in, and let only administrators edit it if your HubSpot plan offers that. Engineers read the filled-in text before they
press Enter: it must ask to discuss this ticket and nothing else.

## Put the link into tickets

```powershell
uv run python scripts/chat_links.py --config saf.yaml 12345 12346
```

This shows what would happen. Add `--write` to write the links. The key of the connector needs the right to change tickets.

- The link holds the ticket id and a fixed request, nothing else of the ticket.
- A field that already holds another text is not changed; the script prints `CHECK` for it. Look who wrote it. A second run
  writes nothing.
- The connector's portal check applies: only portals that the configuration allows are written to.
- Writing the field changes the ticket. Do it when the ticket arrives, not while a reply waits for approval, else the reply
  has to be prepared again.

## Limits

- A link in a **note** does not work: HubSpot removes addresses that begin with `claude://` from notes.
- The browser is expected to ask whether it may open the Claude app (not checked).
- The chat runs in the Claude app, not in HubSpot. Notes and approved replies appear in the ticket as before.
