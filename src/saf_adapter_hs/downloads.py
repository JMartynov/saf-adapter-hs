"""Download of one file (H-13): which hosts are asked, and what they get to see.

``GET /files/v3/files/{fileId}/download`` is asked with the key. HubSpot does not document whether
it answers with the file or with a redirect, so a redirect is followed here and not by ``httpx``:
only to HubSpot's file hosts, over HTTPS, a few times, and never with the key.
"""

from __future__ import annotations

import re

import httpx
from saf_adapter_sdk import ValidationAdapterError

MAX_REDIRECTS = 3
REDIRECTS = frozenset({301, 302, 303, 307, 308})
#: HubSpot's guide shows ``<n>.fs1.hubspotusercontent-na1.net``. The other regions are assumed to
#: be named alike (to be checked on a portal).
_FILE_HOST = re.compile(r"(?:[a-z0-9-]{1,63}\.){0,5}hubspotusercontent-(?:na|eu|ap|ca)\d\.net")


def _origin(url: httpx.URL) -> tuple[str, str, int | None]:
    return url.scheme, url.host, url.port


def is_same_origin(url: httpx.URL, base: httpx.URL) -> bool:
    return _origin(url) == _origin(base) and not url.userinfo


def _is_file_host(url: httpx.URL) -> bool:
    """``url.port`` is ``None`` for the usual port. An IP address never matches the pattern."""
    usual = url.scheme == "https" and url.port is None and not url.userinfo
    return usual and _FILE_HOST.fullmatch(url.host) is not None


def next_url(current: httpx.URL, location: str, base: httpx.URL) -> httpx.URL:
    """Where a redirect may lead. The address is never part of the error: it may hold a
    signature or the name of the file."""
    try:
        url = current.join(location)
    except (httpx.InvalidURL, ValueError):
        raise ValidationAdapterError("the download was redirected to an invalid address") from None
    allowed = is_same_origin(url, base) or _is_file_host(url)
    if not (location and allowed):
        raise ValidationAdapterError("the download was redirected to a host that is not allowed")
    return url
