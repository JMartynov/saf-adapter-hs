"""Which HubSpot account does a credential belong to, and may we write there? (H-07)

The answer always comes from the account itself (``GET /account-info/v3/details``), never from the
configuration alone. Everything unknown, empty or a placeholder means no.
"""

from __future__ import annotations

from dataclasses import dataclass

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
        data = await client.read("GET", ACCOUNT) or {}
        return cls(str(data.get("portalId") or ""), str(data.get("accountType") or "").upper())

    def is_listed(self, guard: PortalGuard) -> bool:
        """On the allowlist, not on the forbidden list, and both lists are really filled in."""
        allowed, forbidden = guard.allowed_sandbox_portal_ids, guard.forbidden_prod_portal_ids
        if not (are_portal_ids(allowed) and are_portal_ids(forbidden)):
            return False
        return self.portal_id in allowed and self.portal_id not in forbidden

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

    def __init__(self, guard: PortalGuard) -> None:
        self._guard = guard

    async def __call__(self, client: HubSpotClient) -> None:
        if not (await Portal.of(client)).is_listed(self._guard):
            raise SandboxGuardError("writing to this portal is not allowed; nothing was sent")
