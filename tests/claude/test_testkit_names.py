"""The names that the private acceptance run still imports are the parts of ``saf_testkit``.

Same objects, not copies: there is one set of billing guards. This file goes with the old names.
"""

from __future__ import annotations

import importlib

import h05_support
import pytest
from saf_testkit import samples


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("claude_e2e.driver", "saf_testkit.driver"),
        ("claude_e2e.billing", "saf_testkit.billing"),
        ("claude_e2e.environment", "saf_testkit.environment"),
        ("h05_fake_api", "saf_testkit.fake_api"),
    ],
)
def test_an_old_module_name_is_the_testkit_module(old: str, new: str) -> None:
    assert importlib.import_module(old) is importlib.import_module(new)


def test_the_old_values_are_those_of_the_testkit() -> None:
    assert h05_support.FAKE_TOKEN is samples.FAKE_TOKEN
