"""docs/configuration.md and docs/cli.md name every setting, command and option of the code."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import BaseModel

from saf_adapter_hs import config
from saf_adapter_hs.emulator.sim_backend import SimSettings

ROOT = Path(__file__).parents[2]
CLI = (ROOT / "docs/cli.md").read_text("utf-8")
CONFIGURATION = (ROOT / "docs/configuration.md").read_text("utf-8")
MODELS = [
    SimSettings,
    *(
        m
        for m in vars(config).values()
        if isinstance(m, type) and issubclass(m, BaseModel) and m.__module__ == config.__name__
    ),
]
COMMANDS = {
    "`saf-hubspot-emulator seed`": ("-m", "saf_adapter_hs.emulator", "seed"),
    "`saf-hubspot-emulator list`": ("-m", "saf_adapter_hs.emulator", "list"),
    "`scripts/smoke.py`": ("scripts/smoke.py",),
    "`scripts/chat_links.py`": ("scripts/chat_links.py",),
    "`scripts/check_unread_chat.py`": ("scripts/check_unread_chat.py",),
    "`scripts/run_claude_e2e.py`": ("scripts/run_claude_e2e.py",),
    "`scripts/run_search_questions.py`": ("scripts/run_search_questions.py",),
}


@pytest.mark.parametrize("model", MODELS, ids=lambda m: m.__name__)
def test_every_setting_is_described(model: type[BaseModel]) -> None:
    missing = [
        n for n in model.model_fields if not re.search(rf"`([\w.]+\.)?{n}[`.]", CONFIGURATION)
    ]
    assert not missing


@pytest.mark.parametrize("title", COMMANDS)
def test_every_option_is_described(title: str) -> None:
    command = [sys.executable, *COMMANDS[title], "--help"]
    shown = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True).stdout
    section = re.split(r"\n#{2,3} ", CLI.split(f"# {title}\n", 1)[1])[0]
    options = set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", shown)) - {"--help"}
    described = set(re.findall(r"`(--[a-z][a-z-]+)`", section))
    assert options <= described, "an option of the program is missing in docs/cli.md"
    in_table = set(re.findall(r"^\| `(--[a-z-]+)`", section, re.M))
    assert in_table <= options, "docs/cli.md names an option that the program does not have"


def test_every_script_is_described() -> None:
    assert not [p.name for p in (ROOT / "scripts").glob("*.py") if f"`scripts/{p.name}`" not in CLI]
