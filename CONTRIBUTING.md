# Contributing to saf-adapter-hs

Thank you for looking at this project. It is maintained by one person, so an answer can take a while.

## How to propose a change

1. Open an issue first and describe the problem. For a small correction, such as a typing mistake, a pull request is enough.
2. Create a branch from `main` with a short name, for example `fix/empty-subject`.
3. Write a test that fails without your change, then the code.
4. Run the checks below.
5. Open one pull request for one change. Say what you tested and what you did not test.

**Security problems never go into an issue:** see [SECURITY.md](SECURITY.md).

**Never commit** secrets, real customer data, `.env` files or database files. Tests use made-up data only.

## Licence of contributions

By opening a pull request you offer your contribution under the licence of this repository. Sign off each commit
(`git commit -s`) to confirm the [Developer Certificate of Origin](https://developercertificate.org/): you may submit this code,
and your employer or others with rights to it agree. Check generated code for copied parts before you submit it.

## Setup and checks

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/) and the core in a folder **next to** this one:

```bash
git clone https://github.com/JMartynov/support-agent-core
git clone https://github.com/JMartynov/saf-adapter-hs
cd saf-adapter-hs
uv sync --frozen
uv run python -m saf_testkit.affected --run   # while you work: only the tests that your change affects
uv run python -m saf_testkit.check            # before a pull request: these tests, lint and types
```

A deleted or shortened test needs `--reason "..."`. Once in a clone, `uv run python -m saf_testkit.check --install` makes git
ask for a passed result before each push. `uv run pytest -q` runs all of them and takes much longer.

In the automatic checks a skipped test makes the run red, unless `tests/allowed-skips.toml` allows its reason.

[pre-commit](https://pre-commit.com) runs the quick checks before each commit. It is not part of `uv sync`: install it as
its page describes, then once in this folder:

```bash
pre-commit install
```

The connector implements the interface in
[adapter-interface.md](https://github.com/JMartynov/support-agent-core/blob/main/docs/adapter-interface.md) and must pass
Conformance Suite v1 before a release.

## Review

- **A small change:** one independent review, and one check of the corrections.
- **A change to writing, sending, access rights or deletion:** review in rounds, until a round finds nothing.
- The same kind of mistake is found twice: look for all other places of this kind before the next round.
- A finding is still disputed after two rounds: the maintainer decides.

## Updates of actions, images and packages

GitHub proposes newer versions of the pinned actions once a month. Such a proposal is only a hint: the maintainer reads what
changed, makes the change in an own commit and closes the proposal.

How to release: [maintaining.md](https://github.com/JMartynov/support-agent-core/blob/main/docs/maintaining.md).

**Look for newer versions by hand before each release**, because nothing reports them: the gitleaks image in the workflows,
the version of `uv` in `audit.yml`, the hooks in `.pre-commit-config.yaml`. Known holes in Python packages are found by the
weekly audit.
