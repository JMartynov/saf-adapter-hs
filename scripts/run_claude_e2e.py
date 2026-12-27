"""H-05 entry point: run the Claude end-to-end scenarios (see docs/claude-mcp-quickstart.md).

    uv run python scripts/run_claude_e2e.py --scenario triage_happy_path --repeats 1

Needs the sibling support-agent-core checkout and the subscription token CLAUDE_CODE_OAUTH_TOKEN;
refuses to start when an API key (or anything else that could bill beyond the subscription) is set.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from claude_e2e.runner import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
