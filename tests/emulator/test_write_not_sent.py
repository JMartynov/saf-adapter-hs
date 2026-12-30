"""Only an error before the first byte counts as "not sent". After it the outcome is unclear."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

import httpx
import pytest
from conftest import Wired
from saf_adapter_sdk import (
    FieldChange,
    TransientNetworkError,
    WriteNotSentError,
    WriteTimeoutUnknownOutcome,
)
from test_customer_replies import Bench, make
from test_field_changes import on, request

from saf_adapter_hs.client import HubSpotClient
from saf_adapter_hs.connection import live_http

NEVER_SENT = [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout]
UNCLEAR = [
    httpx.WriteError,
    httpx.WriteTimeout,
    httpx.ReadError,
    httpx.ReadTimeout,
    httpx.CloseError,
    httpx.RemoteProtocolError,
    httpx.LocalProtocolError,
    httpx.ProxyError,
    httpx.DecodingError,
]


def _write(answer: Callable[[httpx.Request], httpx.Response]) -> HubSpotClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="https://x.test")
    client = HubSpotClient(http)
    asyncio.run(client.write("POST", "/crm/v3/objects/notes", json={}, correlation_id="saf-1"))
    return client


def _failing(error: type[Exception], sent: list[str]) -> Callable[[httpx.Request], httpx.Response]:
    def answer(asked: httpx.Request) -> httpx.Response:
        sent.append(asked.method)
        raise error("broken")

    return answer


@pytest.mark.parametrize("error", NEVER_SENT)
def test_an_error_before_the_first_byte_is_not_sent(error: type[Exception]) -> None:
    sent: list[str] = []
    with pytest.raises(WriteNotSentError):
        _write(_failing(error, sent))
    assert sent == ["POST"]


@pytest.mark.parametrize("error", UNCLEAR)
def test_every_other_error_is_unclear(error: type[Exception]) -> None:
    sent: list[str] = []
    with pytest.raises(WriteTimeoutUnknownOutcome):
        _write(_failing(error, sent))
    assert sent == ["POST"]


def test_an_answer_that_cannot_be_read_is_unclear() -> None:
    with pytest.raises(WriteTimeoutUnknownOutcome):
        _write(lambda _: httpx.Response(200, content=b"<html>"))


def test_a_server_error_does_not_say_that_nothing_was_stored() -> None:
    with pytest.raises(TransientNetworkError) as error:
        _write(lambda _: httpx.Response(502))
    assert not isinstance(error.value, WriteNotSentError)


def test_a_real_refused_connection_and_a_real_broken_one() -> None:
    """What ``httpx`` really raises: nobody listens, and a server that hangs up on the request."""

    async def hang_up(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readline()
        writer.transport.abort()

    async def write(port: int) -> None:
        client = HubSpotClient(live_http(f"http://127.0.0.1:{port}", "fake", 5.0))
        try:
            await client.write("POST", "/x", json={}, correlation_id="saf-1")
        finally:
            await client.aclose()

    async def run() -> None:
        server = await asyncio.start_server(hang_up, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        with pytest.raises(WriteTimeoutUnknownOutcome):
            await write(port)
        server.close()
        await server.wait_closed()
        with pytest.raises(WriteNotSentError):
            await write(port)

    asyncio.run(run())


# ------------------------------------------------------------------ notes, replies and changes


def _note(b: Bench) -> Callable[[], Coroutine[Any, Any, Any]]:
    return lambda: b.wired.adapter.add_internal_note(b.ticket, "text", "saf-1")


def _reply(b: Bench) -> Callable[[], Coroutine[Any, Any, Any]]:
    prepared = b.request()
    return lambda: b.wired.adapter.send_customer_reply(prepared)


def _stored(b: Bench) -> tuple[int, int]:
    return b.wired.emulator.count("notes"), len(b.inbox.sent)


@pytest.mark.parametrize("prepare", [_note, _reply])
def test_a_note_and_a_reply_without_a_connection_are_not_sent(prepare: Any) -> None:
    b = make("write_not_sent")
    act, before = prepare(b), _stored(b)
    with pytest.raises(WriteNotSentError):
        asyncio.run(act())
    assert _stored(b) == before
    asyncio.run(act())  # what the next approval does
    assert sum(_stored(b)) == sum(before) + 1


def _break_reads(w: Wired, monkeypatch: pytest.MonkeyPatch) -> None:
    async def down(*_args: Any, **_kwargs: Any) -> Any:
        raise httpx.ConnectError("no connection")

    monkeypatch.setattr(w.adapter.client._http, "request", down)


@pytest.mark.parametrize("prepare", [_note, _reply])
def test_a_helpdesk_that_is_down_before_the_write_means_not_sent(
    prepare: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    b = make()
    act = prepare(b)
    _break_reads(b.wired, monkeypatch)
    with pytest.raises(WriteNotSentError):
        asyncio.run(act())
    assert b.wired.adapter.client.write_requests == 0


@pytest.mark.parametrize("down", [True, False])
def test_an_approved_change_without_a_connection_is_not_sent(
    down: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, ticket = on()
    change = FieldChange(field="assigned_staff_ref", old_value=None, new_value="201")
    asked = request(w, ticket, change)
    version = asyncio.run(w.adapter.get_ticket_version(ticket))
    if down:
        with monkeypatch.context() as patched:
            _break_reads(w, patched)
            with pytest.raises(WriteNotSentError):
                asyncio.run(w.adapter.apply_metadata_change(asked))
    else:
        w.emulator.faults.append("write_not_sent")
        with pytest.raises(WriteNotSentError):
            asyncio.run(w.adapter.apply_metadata_change(asked))
    assert asyncio.run(w.adapter.get_ticket_version(ticket)) == version


def test_an_error_after_the_write_is_never_not_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    """The note is stored, then the helpdesk is down: the confirmation fails."""
    b = make()
    client = b.wired.adapter.client
    write = client.write_booked

    async def then_down(*args: Any, **kwargs: Any) -> Any:
        made = await write(*args, **kwargs)
        _break_reads(b.wired, monkeypatch)
        return made

    monkeypatch.setattr(client, "write_booked", then_down)
    with pytest.raises(Exception) as error:
        asyncio.run(_note(b)())
    assert type(error.value).__name__ == "SilentWriteFailureError"
