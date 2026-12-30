# Security policy — saf-adapter-hs

## Reporting a vulnerability

Do not open a public issue. Report privately through GitHub's "Report a vulnerability" (private security advisory)
on this repository, or contact the repository owner directly. Include steps to reproduce, the affected version and
the impact. Do not include real customer data or live credentials in the report.

## Threats

[docs/threats.md](docs/threats.md) lists what can happen, what protects against it and which test proves it.

## Zero-PII policy

Logs, traces, audit records and issues carry identifiers only — never ticket text, e-mail addresses, names, tokens or
secrets. Test data is synthetic.

## Secrets

Secrets come only from environment variables or a secret store, never from committed files. If a secret is committed:
revoke and rotate it first, then remove it from the repository, then record the incident.

## Live HubSpot access

CI uses the emulator only. Live access needs explicit flags and passes the live-system guards described in
`docs/`. Never commit tokens, portal/instance IDs or real ticket data.

Reports are read by the maintainer. This is a free project without a guarantee, so no response or fix time is promised.
