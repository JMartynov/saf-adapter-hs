"""T-06 review round 3 (saf-adapter-hs #4): regression tests."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from saf_adapter_sdk import CanonicalTimelineEntry

from saf_adapter_hs import mapper

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
DESCRIPTION = "The export to CSV stops at the first nested array of the orders collection."


def _entry(entry_id: str, body: str) -> CanonicalTimelineEntry:
    return CanonicalTimelineEntry(entry_id=entry_id, kind="client", body=body, created_at=T0)


# 1 ---------------------------------------------- Office conditionals and CDATA are not text
@pytest.mark.parametrize(
    ("markup", "text"),
    [
        ("<p><![if !supportLists]>1.<![endif]>Install the update</p>", "1. Install the update"),
        ("<![CDATA[ p.MsoNormal {margin:0} ]]>Hello", "Hello"),
        ("<!--[if gte mso 9]><xml>x</xml><![endif]-->Body", "Body"),
    ],
)
def test_office_conditionals_and_cdata_are_stripped(markup: str, text: str) -> None:
    assert mapper.plain_text(markup) == text


# 2 ---------------------------------------------- a longer description is never dropped
def test_longer_description_than_the_first_email_is_kept() -> None:
    short_email = _entry("email:1", DESCRIPTION[:40])
    content = _entry("ticket:7", DESCRIPTION)
    merged = mapper.with_content([short_email], content)
    assert [e.entry_id for e in merged] == ["ticket:7", "email:1"]


def test_description_inside_the_first_email_is_still_a_duplicate() -> None:
    email = _entry("email:1", f"{DESCRIPTION} Best regards, Synthetic Person")
    merged = mapper.with_content([email], _entry("ticket:7", DESCRIPTION))
    assert [e.entry_id for e in merged] == ["email:1"]
