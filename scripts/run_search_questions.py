"""Questions of an engineer about finding tickets and the next work, on the HubSpot emulator.

    uv run python scripts/run_search_questions.py --out artifacts/search

The model is a script unless ``--real --max-sessions 19`` is given: then it is real Claude on the
subscription of the person who starts it (docs/claude-mcp-quickstart.md).
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from claude_e2e.search_questions import HELPDESK  # noqa: E402
from saf_testkit.search_run import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(HELPDESK))
