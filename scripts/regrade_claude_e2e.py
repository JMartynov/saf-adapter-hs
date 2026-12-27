"""H-05 entry point: grade saved Claude end-to-end runs again (no model call).

    uv run python scripts/regrade_claude_e2e.py .claude-e2e/<time>

Reads only the saved events and emulator snapshots: no token, no network.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from claude_e2e.regrade import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
