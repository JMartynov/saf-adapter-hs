# Contributing to saf-adapter-hs

- One ticket = one branch `feat/T-XX-<slug>` = one pull request; stay inside the ticket's allowed paths.
- Write the failing tests first (see the ticket's TC table), then the code.
- Install the hooks once: `pre-commit install`.
- Never commit secrets, real customer data, `.env` files or database files.
- Every pull request gets one independent review and at most one check of the
  difference, then a human decides.
- While you work, run only the tests that your change affects: `uv run python -m saf_testkit.affected --run`.

## Setup

```bash
uv sync
uv run python -m saf_testkit.affected --run   # affected tests
uv run pytest -q                              # full suite
```

The plugin implements the interface in `support-agent-core/docs/adapter-interface.md` and must pass Conformance
Suite v1 before release.
