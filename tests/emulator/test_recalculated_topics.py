"""Issue #61: the topics that HubSpot adds 40 seconds later do not make a reply outdated."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest
from saf_adapter_sdk import StaleContextError
from test_customer_replies import TEXT, Bench, make, run

from saf_adapter_hs import recalculated
from saf_adapter_hs.client import HubSpotClient
from saf_adapter_hs.emulator.conversations import FORM

MARKER = "saf-" + "a" * 32


def topics(bench: Bench) -> None:
    bench.wired.emulator.recalculate_topics(int(bench.ticket))


def test_a_reply_prepared_before_the_topics_is_sent() -> None:
    bench = make(channel=FORM, form_reply_account_id="77")
    request = bench.request()
    topics(bench)
    assert bench.context().version_token != request.expected_version
    assert bench.send(request).message_ref
    assert bench.inbox.texts(bench.thread) == [TEXT]


def test_a_note_for_the_ticket_as_read_before_the_topics_is_saved() -> None:
    bench = make()
    before = bench.context().version_token
    topics(bench)
    assert run(bench.wired.adapter.add_internal_note(bench.ticket, "x", MARKER, before)).ok


@pytest.mark.parametrize(
    "change",
    [
        lambda b, t: b.wired.emulator.update(t, {"hs_pipeline_stage": "3"}, "CRM_UI"),
        lambda b, t: b.wired.emulator.update(t, {"customer_field": "x"}, "CRM_UI"),
        lambda b, t: b.wired.emulator.update(t, {"escalated": "yes"}, "AUTOMATION_PLATFORM"),
        lambda b, t: b.inbox.receive(b.thread, "It works again."),
        lambda b, t: b.wired.emulator.create("notes", {"hs_note_body": "x"}, [("tickets", t)]),
        lambda b, t: b.wired.emulator.touch(t),
    ],
    ids=["stage", "field we do not read", "workflow", "customer", "colleague", "anything else"],
)
@pytest.mark.parametrize("topics_first", [True, False])
def test_a_real_change_beside_the_topics_still_stops_the_reply(
    change: Callable[[Bench, int], Any], topics_first: bool
) -> None:
    bench = make()
    request = bench.request()
    if topics_first:
        topics(bench)
    change(bench, int(bench.ticket))
    if not topics_first:
        topics(bench)
    with pytest.raises(StaleContextError):
        bench.send(request)
    assert bench.inbox.texts(bench.thread) == []


SINCE, NOW = "2026-12-24T17:00:00.000Z", "2026-12-24T17:00:40.000Z"
READ_ONLY = {"modificationMetadata": {"readOnlyValue": True}}


def judged(
    definition: dict[str, Any],
    entry: dict[str, Any],
    name: str = "hs_primary_topic_x",
    version: str = NOW,
    status: int = 200,
    also_defined: str | None = None,
) -> bool:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            listed = [{"name": name, **definition}]
            listed += [{"name": also_defined}] if also_defined else []
            return httpx.Response(status, json={"results": listed})
        written = {"value": "v", "timestamp": NOW, **entry}
        ticket = {
            "id": "7",
            "properties": {"hs_lastmodifieddate": version},
            "propertiesWithHistory": {name: [written]},
        }
        return httpx.Response(200, json={"results": [ticket]})

    async def ask() -> bool:
        transport = httpx.MockTransport(answer)
        async with httpx.AsyncClient(transport=transport, base_url="https://x.test") as http:
            client = HubSpotClient(http)
            return await recalculated.only_topics(client, "7", SINCE, NOW)

    return bool(run(ask()))


def test_only_a_proven_calculation_counts() -> None:
    assert judged(READ_ONLY, {})
    assert judged({}, {"sourceType": "CALCULATED"})
    assert not judged({}, {"sourceType": "CRM_UI"})
    assert not judged({}, {})
    assert not judged(READ_ONLY, {"updatedByUserId": 5})
    assert not judged(READ_ONLY, {"sourceType": "CALCULATED"}, name="num_notes")


def test_every_doubt_counts_as_a_real_change() -> None:
    assert not judged(READ_ONLY, {}, version="2026-12-24T17:00:41.000Z")  # changed again
    assert not judged(READ_ONLY, {"timestamp": None})
    assert not judged(READ_ONLY, {"timestamp": SINCE})  # nothing found that moved the version
    assert not judged(READ_ONLY, {}, status=403)
    assert not judged(READ_ONLY, {}, also_defined="customer_field")  # missing in the answer
    assert judged(READ_ONLY, {}, also_defined=recalculated.VERSION)
