"""H-04: ready-to-copy Claude configs and docs stay valid (H04-TC-11…14)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

from saf_adapter_hs.config import HubSpotSettings

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples" / "claude-mcp"
SERVER = "support-agent-hubspot-emulator"
ALLOWED_BEARERS = {"${SAF_MCP_TOKEN}"}


def load_json(name: str) -> dict[str, Any]:
    data = json.loads((EXAMPLES / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def assert_stdio_entry(entry: dict[str, Any]) -> None:
    assert entry["command"] == "uv"
    args = entry["args"]
    assert args[:3] == ["run", "--directory", args[2]]
    assert args[2].startswith("REPLACE_WITH_") and args[2].endswith("saf-adapter-hs")
    assert args[3:] == [
        "saf-mcp-server",
        "--transport",
        "stdio",
        "--config",
        ".saf-demo/saf.yaml",
    ]


def test_h04_tc_11_claude_code_config_is_stdio_only_and_http_is_separate() -> None:
    servers = load_json(".mcp.json")["mcpServers"]
    assert set(servers) == {SERVER}  # no ${SAF_MCP_TOKEN}: an unset variable cannot break it
    assert_stdio_entry(servers[SERVER])
    assert "SAF_MCP_TOKEN" not in (EXAMPLES / ".mcp.json").read_text(encoding="utf-8")
    http_servers = load_json("mcp-http.json")["mcpServers"]
    assert set(http_servers) == {f"{SERVER}-http"}
    http = http_servers[f"{SERVER}-http"]
    assert http["type"] == "http"
    assert http["url"] == "http://127.0.0.1:8765/mcp"
    assert http["headers"] == {"Authorization": "Bearer ${SAF_MCP_TOKEN}"}


def test_h04_tc_11_claude_desktop_snippets_are_stdio_only() -> None:
    for name in ("claude_desktop_config.windows.json", "claude_desktop_config.macos.json"):
        servers = load_json(name)["mcpServers"]
        assert set(servers) == {SERVER}, name
        entry = servers[SERVER]
        assert "url" not in entry and "headers" not in entry
        args = entry["args"]
        assert args[0] == "run" and args[1] == "--directory"
        assert args[-2:] == ["--config", ".saf-demo/saf.yaml"]
        assert "REPLACE_WITH_" in entry["command"] + args[2]


def test_h04_tc_11_examples_hold_no_real_token() -> None:
    for path in EXAMPLES.iterdir():
        text = path.read_text(encoding="utf-8")
        for value in re.findall(r"Bearer ([^\"\s]+)", text):
            assert value in ALLOWED_BEARERS, (path.name, value)
        assert not re.search(r"pat-[a-z0-9-]{10,}", text)  # HubSpot private app token shape


def test_h04_tc_12_example_saf_yaml_validates() -> None:
    config = yaml.safe_load((EXAMPLES / "saf.yaml").read_text(encoding="utf-8"))
    assert config["adapter"]["plugin"] == "hubspot"
    settings = HubSpotSettings.model_validate(config["adapter"]["settings"])
    assert settings.mode == "emulator"
    assert settings.emulator.data_db == Path(".saf-demo/emulator.sqlite")
    assert settings.knowledge_file is not None
    assert config["mcp"]["token_env"] == "SAF_MCP_TOKEN"  # noqa: S105 - variable name


def test_h04_tc_13_readme_settings_block_validates() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```yaml\n(.*?)```", readme, flags=re.S)
    adapters = [yaml.safe_load(b)["adapter"] for b in blocks if "plugin: hubspot" in b]
    assert adapters, "README has no saf.yaml example"
    for adapter in adapters:
        HubSpotSettings.model_validate(adapter["settings"])


def test_h04_tc_14_quickstart_covers_the_test_script_and_both_clients() -> None:
    text = (ROOT / "docs" / "claude-mcp-quickstart.md").read_text(encoding="utf-8")
    for needle in (
        "saf-hubspot-emulator seed",
        "--reset",
        "claude mcp add",
        "claude_desktop_config.json",
        "read_ticket",
        "search_knowledge",
        "`times`",
        "write_note",
        "already_existed",
        "SAF_AI_ENABLED",
    ):
        assert needle in text, needle
    assert (ROOT / "README.md").read_text(encoding="utf-8").count("claude-mcp-quickstart.md") >= 1
