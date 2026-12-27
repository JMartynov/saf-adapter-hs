"""H-17: the search questions through the real CLI and MCP server. The model is a script."""

from __future__ import annotations

from pathlib import Path

from claude_e2e.search_questions import HELPDESK
from saf_testkit.search_run import NAMES, Options, run
from test_driver import needs_cli


@needs_cli
def test_the_search_questions_pass_with_the_scripted_model(tmp_path: Path) -> None:
    result = run(HELPDESK, Options(tmp_path / "out"))
    checks = [(s.number, c) for s in result.scenarios for c in s.stages["S3"].checks]
    assert [(n, c) for n, c in checks if c.status != "PASS"] == []
    assert result.planned == list(NAMES) and result.status == "PASS"
