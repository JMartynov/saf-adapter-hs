"""HubSpot allows five searches per second for one account, and 100 requests in ten seconds
for one key. One ticket needs many requests, so some tickets read together would pass that."""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable

from saf_adapter_sdk import RateLimitError, RateLimitProfile

SEARCHES_PER_SECOND = 5
#: Less than the 100 that HubSpot allows: other programs may use the same key.
REQUESTS = 80
REQUEST_WINDOW_SEC = 10.0
#: What HubSpot allows every account. Professional and Enterprise accounts may send 190.
HUBSPOT_REQUESTS = 100
#: Whoever would wait longer gets an error at once, as after a refusal by HubSpot.
MAX_WAIT_SEC = 30.0


def is_too_fast(limit: RateLimitProfile) -> bool:
    """Whether ten seconds could hold more requests than HubSpot allows: all requests of a window
    may start at once, and ten seconds touch several short windows."""
    windows = math.ceil(REQUEST_WINDOW_SEC / limit.window_sec)
    return limit.requests_per_window * windows > HUBSPOT_REQUESTS


class Pace:
    """At most ``count`` starts in ``window_sec``. Counts the requests of this client only.
    Another process with the same account can still use up the limit; HubSpot then answers 429,
    which the client handles like any other."""

    def __init__(
        self, count: int, window_sec: float = 1.0, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._clock = clock
        self._window = window_sec
        self._starts: deque[float] = deque(maxlen=count)

    def reserve(self) -> float:
        """Books the next free moment and returns the seconds until then. ``RateLimitError``, with
        nothing booked, if that is more than ``MAX_WAIT_SEC``."""
        now = self._clock()
        start = now
        if len(self._starts) == self._starts.maxlen:
            start = max(now, self._starts[0] + self._window)
        if start - now > MAX_WAIT_SEC:
            raise RateLimitError(retry_after_sec=start - now)
        self._starts.append(start)
        return start - now


class SearchPace(Pace):
    def __init__(
        self, per_second: int = SEARCHES_PER_SECOND, clock: Callable[[], float] = time.monotonic
    ) -> None:
        super().__init__(per_second, clock=clock)


class RequestPace(Pace):
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(REQUESTS, REQUEST_WINDOW_SEC, clock)
