# Not proven yet

The main points that nobody has tried so far, as of 2026-12-30. "Tested" in the other documents never covers these points. Who settles a
point removes it here and writes the result with its date into the document of the function.

**Maintainer** is the owner of this repository. **Administrator** is the person who runs an installation. No calendar dates
are set; "by when" names the event before which a point has to be settled.

| What | Who | By when |
| --- | --- | --- |
| Use with a production account. Live checks ran on one test account only (region `eu1`) | Administrator, with the maintainer | Before the first real customer |
| Internal notes with a key that cannot change tickets. The normal key of the test account cannot send replies, but it can change tickets ([#11](https://github.com/JMartynov/saf-adapter-hs/issues/11)) | Maintainer | Before the first real customer |
| Whether two keys work at the same time while a key is changed ([practice sheet](https://github.com/JMartynov/support-agent-core/blob/main/docs/runbook-practice.md)) | Administrator | Before the first real customer |
| Customer replies: the points under [Unverified, check live](customer-replies.md#unverified-check-live) | Maintainer | Before replies to real customers |
| Scopes and details of HubSpot's answers that are marked "unverified" or "to check on the portal" in the [description of the connector](hubspot-connector.md) | Maintainer | Before the function is switched on for a production account |
| Whether the emulator answers like HubSpot, above all whether a note changes the version of a ticket. The [command for it](emulator.md#comparison-with-hubspot) has only run with a simulated portal ([#20](https://github.com/JMartynov/saf-adapter-hs/issues/20)) | Maintainer | Before the first release, then before each one |
| The link to the ticket chat, clicked in a HubSpot ticket ([guide](chat-link-in-the-ticket.md), [core #3](https://github.com/JMartynov/support-agent-core/issues/3)) | Maintainer | Before the first release |
| The automatic checks on GitHub: none has run there yet ([core #45](https://github.com/JMartynov/support-agent-core/issues/45)) | Maintainer | When GitHub Actions is switched on |
| The support chat scenarios (`--suite chat`) with a real Claude ([guide](claude-mcp-quickstart.md)) | Maintainer | Before the first release |
