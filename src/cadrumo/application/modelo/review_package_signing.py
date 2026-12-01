"""The profile's Ed25519 signing keypair, which signs the calculation report.

Key custody (``sensitive-financial-data-secure-storage-only`` /
``no-legacy-compatibility``): the private key is generated once per profile
bucket and persisted ONLY as ciphertext by the required signing-keypair
capability. Its outer binding owns the secure-storage classification and
failure translation. The key is never logged, never written to a plaintext
file, and never leaves this module as raw bytes except transiently in process
memory to sign. The public key carries no secrecy requirement.

The module keeps its original name because the keypair's stored namespace
does: existing profiles hold the key under it.

See Also:
    :mod:`~application.modelo.review_package_signing_ports`
        Application-owned keypair capability contract.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import BaseModel, Field

from ...core.ed25519_signing import ed25519_private_key_from_hex, ed25519_public_key_from_hex
from ...core.errors.hierarchy import CadrumoError, TerminalPreconditionErrorMixin
from ...core.hex import HEX_PATTERN_64
from ...core.identity.bucket import BucketId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.time.utc import UtcInstant

if TYPE_CHECKING:
    from .review_package_signing_ports import ReviewPackageSigningKeypairCapability


class ReviewPackageSigningError(TerminalPreconditionErrorMixin[object], CadrumoError):
    """Base error for the profile signing keypair."""


class ReviewPackageSigningKeypair(BaseModel):
    """A profile's Ed25519 signing keypair, private key included.

    This model is the PLAINTEXT in-memory shape used only transiently around
    generation, persistence, and signing; :meth:`private_key` /
    :meth:`public_key` reconstruct live ``cryptography`` key objects from the
    stored raw hex bytes. Nothing about this model changes the secure-storage
    contract: the caller (:func:`ensure_review_package_signing_keypair`) is
    responsible for obtaining it through the required signing-keypair
    capability.
    """

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    private_key_hex: str = Field(pattern=HEX_PATTERN_64)
    public_key_hex: str = Field(pattern=HEX_PATTERN_64)
    created_at: UtcInstant

    def private_key(self) -> Ed25519PrivateKey:
        """Reconstruct the live :class:`Ed25519PrivateKey` from stored raw bytes."""
        return ed25519_private_key_from_hex(self.private_key_hex)

    def public_key(self) -> Ed25519PublicKey:
        """Reconstruct the live :class:`Ed25519PublicKey` from stored raw bytes."""
        return ed25519_public_key_from_hex(self.public_key_hex)


def ensure_review_package_signing_keypair(
    *,
    bucket_id: str,
    signing_keypair: ReviewPackageSigningKeypairCapability,
    generated_at: datetime | None = None,
) -> ReviewPackageSigningKeypair:
    """Return the profile's Ed25519 signing keypair through its capability.

    Args:
        bucket_id: The active profile bucket id this keypair is scoped to.
        signing_keypair: The required application-facing keypair capability.
        generated_at: Optional override for the keypair's ``created_at``
            timestamp (tests only); defaults to the current UTC time.
    """
    return signing_keypair.ensure_keypair(bucket_id=bucket_id, generated_at=generated_at)


__all__ = [
    "ReviewPackageSigningError",
    "ReviewPackageSigningKeypair",
    "ensure_review_package_signing_keypair",
]
