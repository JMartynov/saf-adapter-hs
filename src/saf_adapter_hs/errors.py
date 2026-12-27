"""Errors specific to this plugin."""

from __future__ import annotations

from saf_adapter_sdk import AuthError


class SandboxGuardError(AuthError):
    """A live run was refused before the first mutating request (FR-05-05, EC-05-05)."""
