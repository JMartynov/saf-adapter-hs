"""Which HubSpot account does a credential belong to, and may we write there?

The answer always comes from the account itself (``GET /account-info/v3/details``), never from the
configuration alone. Everything unknown, empty or a placeholder means no.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .client import HubSpotClient
from .config import PortalGuard, are_portal_ids
from .errors import SandboxGuardError

ACCOUNT = "/account-info/v3/details"
#: Account types HubSpot documents for tests.
TEST_ACCOUNTS = frozenset({"DEVELOPER_TEST", "SANDBOX"})


@dataclass(frozen=True)
class TestBasis:
    __test__ = False  # not a test class for pytest

    #: For the audit trail.
    label: str
    #: For the approver's screen.
    text: str


OWNER_CONFIRMED = TestBasis(
    "test_system:owner_confirmed:STANDARD",
    "test portal confirmed by the owner, HubSpot account type STANDARD",
)


@dataclass(frozen=True)
class Portal:
    portal_id: str
    account_type: str

    @classmethod
    async def of(cls, client: HubSpotClient) -> Portal:
        return cls.from_details(await client.read("GET", ACCOUNT))

    @classmethod
    def from_details(cls, answer: Any) -> Portal:
        data = answer if isinstance(answer, Mapping) else {}
        return cls(str(data.get("portalId") or ""), str(data.get("accountType") or "").upper())

    def is_listed(self, guard: PortalGuard) -> bool:
        """On the allowlist, not on the forbidden list, and both lists are really filled in."""
        allowed, forbidden = guard.allowed_sandbox_portal_ids, guard.forbidden_prod_portal_ids
        if not (are_portal_ids(allowed) and are_portal_ids(forbidden)):
            return False
        return self.portal_id in allowed and self.portal_id not in forbidden

    def is_test_account(self, guard: PortalGuard) -> bool:
        """HubSpot says so, or the owner confirmed this very portal."""
        return self.account_type in TEST_ACCOUNTS or self.test_basis(guard) is not None

    def test_basis(self, guard: PortalGuard) -> TestBasis | None:
        """Why this is a test portal, or ``None``. A list entry alone is not enough: HubSpot
        reports a test account, or the owner confirmed this very portal and it is STANDARD."""
        if not self.is_listed(guard):
            return None
        if self.account_type in TEST_ACCOUNTS:
            return TestBasis(
                f"test_system:{self.account_type}", f"HubSpot account type {self.account_type}"
            )
        confirmed = self.portal_id == guard.owner_confirmed_test_portal
        return OWNER_CONFIRMED if confirmed and self.account_type == "STANDARD" else None


class WriteGuard:
    """Runs once per live client before its first write of any kind."""

    def __init__(self, guard: PortalGuard, test_account_id: str | None = None) -> None:
        self._guard = guard
        self._account_id = test_account_id

    async def __call__(self, client: HubSpotClient) -> None:
        portal = await Portal.of(client)
        named = portal.portal_id == self._account_id and portal.is_test_account(self._guard)
        forbidden = portal.portal_id in self._guard.forbidden_prod_portal_ids
        if forbidden or not (named or portal.is_listed(self._guard)):
            raise SandboxGuardError("writing to this portal is not allowed; nothing was sent")


class AccountGuard:
    """With ``test_account_id``: runs once before the first request of a client, reads included.
    A key does not show to which account it belongs; with a wrong one, real customers were read."""

    def __init__(self, account_id: str, guard: PortalGuard) -> None:
        self._account_id = account_id
        self._guard = guard

    async def __call__(self, client: HubSpotClient) -> None:
        portal = Portal.from_details(await client.read("GET", ACCOUNT, guarded=False))
        if portal.portal_id != self._account_id:
            raise SandboxGuardError("the key belongs to another HubSpot account; nothing was read")
        if not portal.is_test_account(self._guard):
            raise SandboxGuardError("this HubSpot account is no test account; nothing was read")
