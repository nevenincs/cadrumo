"""Inward signing-capability fakes for application-layer tests."""

from __future__ import annotations

from datetime import UTC, datetime
from threading import Lock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ..profile_signing_key import ProfileSigningKeypair


class InMemoryProfileSigningKeypairCapability:
    """Small application-bound fake with bucket-scoped singleton semantics."""

    def __init__(self) -> None:
        self._keypairs: dict[str, ProfileSigningKeypair] = {}
        self._lock = Lock()

    def ensure_keypair(
        self,
        *,
        bucket_id: str,
        generated_at: datetime | None = None,
    ) -> ProfileSigningKeypair:
        """Return one in-memory keypair per bucket without touching persistence."""
        with self._lock:
            existing = self._keypairs.get(bucket_id)
            if existing is not None:
                return existing
            private_key = Ed25519PrivateKey.generate()
            keypair = ProfileSigningKeypair(
                bucket_id=bucket_id,
                private_key_hex=private_key.private_bytes_raw().hex(),
                public_key_hex=private_key.public_key().public_bytes_raw().hex(),
                created_at=generated_at or datetime.now(UTC),
            )
            self._keypairs[bucket_id] = keypair
            return keypair

    def load_keypair(self, *, bucket_id: str) -> ProfileSigningKeypair | None:
        """Read an existing in-memory keypair without minting one."""
        with self._lock:
            return self._keypairs.get(bucket_id)


__all__ = ["InMemoryProfileSigningKeypairCapability"]
