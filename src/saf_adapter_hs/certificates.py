"""Which certificates are trusted: those of this computer, as in a browser."""

from __future__ import annotations

import os
import ssl
from pathlib import Path

import httpx
import truststore


def trusted(ca_file: Path | None = None) -> ssl.SSLContext:
    """``ca_file``: one more authority, for example of the company. It replaces no other. Who
    names authorities in the environment (``SSL_CERT_FILE``, ``SSL_CERT_DIR``) means only those."""
    if os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR"):
        context = httpx.create_ssl_context()
    else:
        context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if ca_file is not None:
        context.load_verify_locations(cafile=str(ca_file))
    return context
