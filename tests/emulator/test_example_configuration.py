"""The example ``saf.yaml`` for Claude loads as it is, with the attachment tools off."""

from __future__ import annotations

from pathlib import Path

from saf_core.config import load_config
from saf_mcp_server.auth import load_mcp_section

EXAMPLE = Path(__file__).parents[2] / "examples" / "claude-mcp" / "saf.yaml"


def test_the_example_loads_and_shows_the_attachment_section() -> None:
    section = load_mcp_section(load_config(EXAMPLE))
    assert "attachments" in section.model_fields_set and section.support_chat is None
    assert section.attachment_settings.enabled is False
