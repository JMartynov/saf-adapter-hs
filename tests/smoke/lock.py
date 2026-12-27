"""One writing smoke test or cleanup at a time per state directory."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from .report import SmokeError


def _lock(file: BinaryIO) -> None:
    """Raises ``OSError`` when another process holds it. The system frees it with the process, so
    a crash leaves no stale lock."""
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def state_lock(state: Path) -> Iterator[None]:
    state.mkdir(parents=True, exist_ok=True)
    with (state / "smoke.lock").open("ab") as file:
        try:
            _lock(file)
        except OSError:
            raise SmokeError(f"another smoke test or cleanup is using {state}") from None
        yield
