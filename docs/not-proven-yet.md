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
| The association lists of HubSpot's API version 2026-09 ([description](hubspot-connector.md#versions-of-hubspots-api)) for a ticket with notes and for a second page. The test account held no ticket when they were read | Maintainer | Before the first release |
| Whether the emulator still answers like HubSpot. The [comparison](emulator.md#comparison-with-hubspot) ran on 31 December 2026 on one test account and found no difference after one correction; HubSpot can change | Maintainer | Before each release |
| The link to the ticket chat, clicked in a HubSpot ticket ([guide](chat-link-in-the-ticket.md), [core #2](https://github.com/JMartynov/support-agent-core/issues/2)) | Maintainer | Before the first release |
| The automatic checks on GitHub: none has run there yet ([core #5](https://github.com/JMartynov/support-agent-core/issues/5)) | Maintainer | When GitHub Actions is switched on |
| The support chat scenarios (`--suite chat`) with a real Claude ([guide](claude-mcp-quickstart.md)) | Maintainer | Before the first release |
