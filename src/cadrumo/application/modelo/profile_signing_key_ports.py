"""Application-owned capability for the profile signing keypair.

Signing policy and the keypair DTO remain application concerns.  The
bucket-scoped mint/load/persist operation is supplied by an outer composition
root so secure-object storage and its failure modes cannot enter the
application service.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from .profile_signing_key import ProfileSigningKeypair


class ProfileSigningKeypairCapability(Protocol):
    """Application-facing capability for one bucket's signing keypair."""

    def ensure_keypair(
        self,
        *,
        bucket_id: str,
        generated_at: datetime | None = None,
    ) -> ProfileSigningKeypair:
        """Return or mint the bucket-scoped signing keypair."""
        ...


class ProfileSigningKeypairReader(Protocol):
    """Read an existing bucket signing keypair without creating one."""

    def load_keypair(self, *, bucket_id: str) -> ProfileSigningKeypair | None:
        """Return the existing bucket keypair, or ``None`` when absent."""
        ...


class ProfileSigningKeypairCapabilityFactory(Protocol):
    """Construct a signing-keypair capability for one profile bucket."""

    def __call__(
        self,
        *,
        bucket_id: str,
        mutation_writer: Callable[[Callable[[], None]], None] | None = None,
    ) -> ProfileSigningKeypairCapability:
        """Return the capability for ``bucket_id``.

        ``mutation_writer``, when supplied, admits the commit that mints a
        missing keypair.
        """
        ...


__all__ = [
    "ProfileSigningKeypairCapability",
    "ProfileSigningKeypairCapabilityFactory",
    "ProfileSigningKeypairReader",
]
