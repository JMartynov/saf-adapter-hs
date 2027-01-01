# Documentation of the HubSpot connector

New here? Start with [the installation](installation.md), then the [quick start](claude-mcp-quickstart.md). You need no HubSpot account for
it.

## I want to ...

| I want to ... | Page |
| --- | --- |
| install it | [Installation](installation.md) |
| try it with Claude and made-up tickets | [Quick start](claude-mcp-quickstart.md) |
| understand what happens inside | [How it works](how-it-works.md) |
| look up a setting, or the rights of a key | [Configuration](configuration.md) |
| look up a command | [Commands](cli.md) |
| solve a problem | [Troubleshooting](troubleshooting.md) |
| understand an error message | [Errors](errors.md) |
| check a HubSpot test account | [Smoke tests](smoke-tests.md) |
| let a person approve replies | [Customer replies](customer-replies.md) |
| open Claude from a ticket | [Link in the ticket](chat-link-in-the-ticket.md) |
| know what is not proven | [Not proven yet](not-proven-yet.md) |
| report a security problem | [SECURITY.md](../SECURITY.md) |
| change the code | [CONTRIBUTING.md](../CONTRIBUTING.md) |

## All documents

| Document | Content |
| --- | --- |
| [README.md](../README.md) | Overview |
| [installation.md](installation.md) | Prerequisites, installing, updating, removing |
| [claude-mcp-quickstart.md](claude-mcp-quickstart.md) | First result with Claude; for developers also the tests with real Claude |
| [how-it-works.md](how-it-works.md) | Parts, way of a ticket, stored data, protection |
| [configuration.md](configuration.md) | Every setting, variable and file |
| [cli.md](cli.md) | Every command and option |
| [troubleshooting.md](troubleshooting.md) | What you see, and what to do |
| [errors.md](errors.md) | Every error message of this connector |
| [hubspot-connector.md](hubspot-connector.md) | Requirements, safety rules and details for developers |
| [emulator.md](emulator.md) | The made-up HubSpot: data, imitated errors, differences |
| [customer-replies.md](customer-replies.md) | Replies: rules, what HubSpot documents, check list |
| [smoke-tests.md](smoke-tests.md) | What each check proves, and how a run cleans up |
| [chat-link-in-the-ticket.md](chat-link-in-the-ticket.md) | Open the Claude app from a ticket |
| [claude-app-check.md](claude-app-check.md) | Ten-minute check of the Claude app by hand |
| [unread-chat-check.md](unread-chat-check.md) | Can an unread chat be noticed? |
| [threats.md](threats.md) | What can happen, what protects, which test proves it |
| [not-proven-yet.md](not-proven-yet.md) | What nobody has tried |
| [best-practices.md](best-practices.md) | Why it is built this way |
| [examples/claude-mcp/](../examples/claude-mcp/) | Files for Claude Code and Claude Desktop to copy |
| [CONTRIBUTING.md](../CONTRIBUTING.md), [SECURITY.md](../SECURITY.md), [CHANGELOG.md](../CHANGELOG.md) | Taking part, security, changes |

## The other repositories

| Repository | What it is | Start here |
| --- | --- | --- |
| [support-agent-core](https://github.com/JMartynov/support-agent-core) | The core: MCP server, rules, approval. Needed by this connector | [Documentation](https://github.com/JMartynov/support-agent-core/blob/main/docs/README.md), [commands](https://github.com/JMartynov/support-agent-core/blob/main/docs/cli.md), [settings](https://github.com/JMartynov/support-agent-core/blob/main/docs/configuration.md) |
| [support-agent-hubspot-installer](https://github.com/JMartynov/support-agent-hubspot-installer) | Connects a HubSpot test account step by step | [Installation](https://github.com/JMartynov/support-agent-hubspot-installer/blob/main/docs/installation.md), [errors](https://github.com/JMartynov/support-agent-hubspot-installer/blob/main/docs/ERRORS.md) |
| [support-agent-hubspot-template](https://github.com/JMartynov/support-agent-hubspot-template) | A starting point for your own settings and rules | [Documentation](https://github.com/JMartynov/support-agent-hubspot-template/blob/main/docs/README.md) |
| [adapter-osticket](https://github.com/JMartynov/adapter-osticket) | The same kind of connector for osTicket | [Documentation](https://github.com/JMartynov/adapter-osticket/blob/main/docs/README.md) |
| [osticket-ai-bridge](https://github.com/JMartynov/osticket-ai-bridge) | The plugin for osTicket | [Documentation](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/README.md) |
| [support-agent-osticket-installer](https://github.com/JMartynov/support-agent-osticket-installer), [support-agent-osticket-template](https://github.com/JMartynov/support-agent-osticket-template) | The same two for osTicket | Their READMEs |
