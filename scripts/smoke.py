"""H-03 entry point: smoke tests of HubSpot, the MCP server, Claude and the whole workflow.

    uv run python scripts/smoke.py all --backend emulator --allow-writes

See docs/smoke-tests.md for the live command, what each check proves and what it does not.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from smoke.runner import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
