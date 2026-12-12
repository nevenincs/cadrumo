"""Trusted native login evidence supplied by the local transport owner."""

from dataclasses import dataclass
from typing import Protocol

from cadrumo.application.user_profile.access_contracts import LoginEligibility, OsLoginContext

from .access_vocabulary import Availability


class LoginEvidence(Protocol):
    """Nonportable native provenance; never constructed from a client document."""

    @property
    def login_id(self) -> str:
        """Identify one non-reused native login incarnation."""
        ...

    @property
    def logout_pushed(self) -> bool:
        """Say whether the OS reports this login's logout through its session-change notifications."""
        ...

    def observe(self, *, credential_facilities: Availability) -> OsLoginContext:
        """Reobserve native lifetime independently of store readiness."""
        ...


@dataclass(frozen=True)
class LoginInventory:
    """Fresh native owner witnesses; incomplete absence never proves logout.

    Trusted adapters supply eligible incarnations independently of credential
    facilities. Consumers must reobserve each witness before authorization.
    """

    logins: tuple[LoginEvidence, ...]
    complete: bool

    @property
    def eligibility(self) -> LoginEligibility:
        """Distinguish a positive witness, proven absence and uncertain absence."""
        if self.logins:
            return LoginEligibility.ELIGIBLE
        return LoginEligibility.INELIGIBLE if self.complete else LoginEligibility.UNKNOWN
