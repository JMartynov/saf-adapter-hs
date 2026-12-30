"""A release is tested with a named core, and it needs the results of the slow tests."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import yaml
from saf_adapter_sdk.version import SDK_API_VERSION

import saf_adapter_hs as plugin

ROOT = Path(__file__).resolve().parents[2]


def _steps() -> list[dict[str, Any]]:
    text = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    steps = yaml.safe_load(text)["jobs"]["build"]["steps"]
    assert isinstance(steps, list)
    return steps


def test_the_release_uses_only_the_named_core() -> None:
    steps = _steps()
    asked = next(i for i, step in enumerate(steps) if step.get("id") == "core")
    core = next(
        i for i, s in enumerate(steps) if s.get("with", {}).get("path") == "support-agent-core"
    )
    assert asked < core
    assert steps[core]["with"]["ref"] == "refs/tags/${{ steps.core.outputs.tag }}"
    assert "exit 1" in steps[asked]["run"] and "if" not in steps[asked]
    named = ROOT / "core-version.txt"  # missing until the first release of the core
    if named.exists():
        assert re.fullmatch(r"v\d+\.\d+\.\d+\n?", named.read_text(encoding="utf-8"))


def test_the_slow_tests_are_named() -> None:
    data = tomllib.loads((ROOT / "release-evidence.toml").read_text(encoding="utf-8"))
    assert "all tests" in data["required"]
    checks = [step["run"] for step in _steps() if "check_release.py" in step.get("run", "")]
    assert len(checks) == 1 and "--strict-publish" in checks[0]


def test_the_lowest_interface_is_one_that_exists() -> None:
    needs = [int(part) for part in plugin.SAF_SDK_API_MIN.split(".")]
    assert needs <= [int(part) for part in SDK_API_VERSION.split(".")]
