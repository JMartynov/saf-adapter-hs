"""Which text below a sent e-mail counts as the quoted customer message."""

from __future__ import annotations

import pytest
from saf_adapter_sdk.replies import reply_match_hash

from saf_adapter_hs.replies import _same_text

TEXT = "Hello,\n\nWhich version are you using?"
HEAD = "\n\nOn Thu, Dec 24, 2026 at 1:04 PM, A Customer <a@example.test> wrote:\n"
QUOTE = f"{HEAD}>Hello,\n>\n>it does not start\n"


def same(full: str, listed: str = TEXT, status: str = "TRUNCATED_TO_MOST_RECENT_REPLY") -> bool:
    message = {"text": full, "_saf_listed_text": listed, "truncationStatus": status}
    return _same_text(message, reply_match_hash(TEXT))


@pytest.mark.parametrize("full", [TEXT, TEXT + QUOTE, (TEXT + QUOTE).replace("\n", "\r\n")])
def test_the_same_text(full: str) -> None:
    assert same(full)


@pytest.mark.parametrize(
    "below",
    [
        "\n\nYour contract is cancelled.",
        "\n\nYour contract is cancelled." + QUOTE,
        QUOTE + "Your contract is cancelled.",
        HEAD,
    ],
)
def test_other_text_below_ours_is_a_change(below: str) -> None:
    assert not same(TEXT + below)


def test_a_changed_or_otherwise_cut_text_is_a_change() -> None:
    assert not same("Hi" + QUOTE, "Hi")
    assert not same(TEXT + QUOTE, status="TRUNCATED")
