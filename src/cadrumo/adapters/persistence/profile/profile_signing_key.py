"""Secure-object adapter for the profile signing keypair.

Core types:
:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from pydantic import ValidationError

from ....application.modelo.profile_signing_key import ProfileSigningKeyError, ProfileSigningKeypair
from ....application.modelo.profile_signing_key_ports import (
    ProfileSigningKeypairCapability,
    ProfileSigningKeypairReader,
)
from ....core.ed25519_signing import generate_ed25519_keypair_hex
from ....core.identity.bucket import canonical_bucket_id
from ....core.time.clock import now
from ..storage.errors import StorageError
from ..storage.runtime_repository import secure_object_repository_for_bucket
from ..storage.secure_object_namespaces import PROFILE_SIGNING_KEY_NAMESPACE
from ..storage.sql.secure_objects import SecureObjectRepository
from .singleton_keypair import ensure_singleton_keypair


def _signing_key_object_key(bucket_id: str) -> str:
    """Return the namespace-owned natural key for one bucket's keypair.

    The key keeps the name it was first stored under, so existing profiles
    still find their keypair.
    """
    return f"review-package-signing-key:{canonical_bucket_id(bucket_id)}"


class ProfileSigningKeypairAdapter:
    """Concrete signing-keypair capability backed by encrypted storage."""

    def __init__(
        self,
        *,
        repository: SecureObjectRepository,
        bucket_id: str,
        mutation_writer: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        """Bind signing-key storage to one canonical bucket."""
        self._repository = repository
        self._bucket_id = canonical_bucket_id(bucket_id)
        self._mutation_writer = mutation_writer

    def ensure_keypair(
        self,
        *,
        bucket_id: str,
        generated_at: datetime | None = None,
    ) -> ProfileSigningKeypair:
        """Load or atomically mint the signing keypair for ``bucket_id``."""
        normalized_bucket_id = canonical_bucket_id(bucket_id)
        if normalized_bucket_id != self._bucket_id:
            raise ProfileSigningKeyError(
                "profile signing capability is bound to a different bucket",
            )

        def _generate() -> ProfileSigningKeypair:
            minted = generate_ed25519_keypair_hex()
            return ProfileSigningKeypair(
                bucket_id=normalized_bucket_id,
                private_key_hex=minted.private_key_hex,
                public_key_hex=minted.public_key_hex,
                created_at=generated_at or now(),
            )

        def _mismatch_error() -> ProfileSigningKeyError:
            return ProfileSigningKeyError(
                "stored profile signing keypair does not belong to the bucket it was read from",
            )

        try:
            return ensure_singleton_keypair(
                repository=self._repository,
                namespace=PROFILE_SIGNING_KEY_NAMESPACE,
                object_key=_signing_key_object_key(normalized_bucket_id),
                model_type=ProfileSigningKeypair,
                generate=_generate,
                bucket_id_of=lambda keypair: keypair.bucket_id,
                created_at_of=lambda keypair: keypair.created_at,
                expected_bucket_id=normalized_bucket_id,
                mismatch_error=_mismatch_error,
                write_provenance="adapters.persistence.profile.profile_signing_key",
                mutation_writer=self._mutation_writer,
            )
        except ProfileSigningKeyError:
            raise
        except (OSError, StorageError, TypeError, ValueError, ValidationError) as exc:
            raise ProfileSigningKeyError(
                "unable to load or persist the profile signing keypair",
            ) from exc

    def load_keypair(self, *, bucket_id: str) -> ProfileSigningKeypair | None:
        """Read the bound bucket's existing keypair without minting or writing."""
        normalized_bucket_id = canonical_bucket_id(bucket_id)
        if normalized_bucket_id != self._bucket_id:
            raise ProfileSigningKeyError(
                "profile signing capability is bound to a different bucket",
            )
        try:
            existing = self._repository.load(
                PROFILE_SIGNING_KEY_NAMESPACE.namespace,
                _signing_key_object_key(normalized_bucket_id),
                expected_class=PROFILE_SIGNING_KEY_NAMESPACE.sensitivity,
                max_supported_version=PROFILE_SIGNING_KEY_NAMESPACE.schema_version,
            )
            if existing is None:
                return None
            keypair = ProfileSigningKeypair.model_validate_json(existing.payload)
            if keypair.bucket_id != normalized_bucket_id:
                raise ProfileSigningKeyError(
                    "stored profile signing keypair does not belong to the bucket it was read from",
                )
            return keypair
        except ProfileSigningKeyError:
            raise
        except (OSError, StorageError, TypeError, ValueError, ValidationError) as exc:
            raise ProfileSigningKeyError(
                "unable to load the profile signing keypair",
            ) from exc


def build_profile_signing_keypair_capability(
    *,
    bucket_id: str,
    mutation_writer: Callable[[Callable[[], None]], None] | None = None,
) -> ProfileSigningKeypairCapability:
    """Bind the signing-keypair capability to the secure store for ``bucket_id``.

    ``mutation_writer`` admits the commit that mints a missing keypair.
    """
    normalized_bucket_id = canonical_bucket_id(bucket_id)
    return ProfileSigningKeypairAdapter(
        repository=secure_object_repository_for_bucket(normalized_bucket_id),
        bucket_id=normalized_bucket_id,
        mutation_writer=mutation_writer,
    )


def build_profile_signing_keypair_reader(
    *,
    bucket_id: str,
) -> ProfileSigningKeypairReader:
    """Bind read-only signing-keypair access to ``bucket_id``'s secure store."""
    normalized_bucket_id = canonical_bucket_id(bucket_id)
    return ProfileSigningKeypairAdapter(
        repository=secure_object_repository_for_bucket(normalized_bucket_id),
        bucket_id=normalized_bucket_id,
    )


__all__ = [
    "ProfileSigningKeypairAdapter",
    "build_profile_signing_keypair_capability",
    "build_profile_signing_keypair_reader",
]
