"""What a client is really connected to (core ADR-013, section 9): read from the transport in use,
never from a setting."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
from saf_adapter_sdk import IN_PROCESS, ConnectionFacts

from .certificates import trusted


class EmulatorTransport(httpx.MockTransport):
    """Hands every request to the emulator in this process; nothing goes to a network. ``on_close``
    is for an emulator that nobody else holds: its database closes with the HTTP client."""

    def __init__(
        self,
        handler: Callable[[httpx.Request], httpx.Response],
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(handler)
        self._on_close = on_close

    async def aclose(self) -> None:
        if self._on_close is not None:
            self._on_close()


def live_http(
    base_url: str, token: str, timeout_sec: float, ca_file: Path | None = None
) -> httpx.AsyncClient:
    """The one way to HubSpot. A proxy named in the environment is not used, because every request
    carries the key."""
    return httpx.AsyncClient(
        base_url=base_url,
        timeout=httpx.Timeout(timeout_sec),
        headers={"Authorization": f"Bearer {token}"},
        verify=trusted(ca_file),
        trust_env=False,
    )


def connection_of(http: httpx.AsyncClient) -> ConnectionFacts:
    """The emulator only if this very client can do nothing but use its transport. A wrapper or a
    subclass, of the client or of the transport, could pass requests on, so neither is proof, and
    neither is an extra route."""
    plain = type(http) is httpx.AsyncClient and type(http._transport) is EmulatorTransport
    if plain and not http._mounts:
        return ConnectionFacts(emulator=True, address=IN_PROCESS)
    return ConnectionFacts()
