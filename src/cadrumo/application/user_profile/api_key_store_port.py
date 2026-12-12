"""The key store an outside agent's API key is verified against, as the application sees it.

One key admits one profile. The store holds, per key, a verifier of its
secret, its metadata, a wrap of the profile's data key whose wrap key lives
in the operating system's own credential store, and a recoverable copy of the
key sealed under the profile's data key for the signed-in person to read
again. A key is looked up by its key id with nobody signed in. An OS store
that is locked or absent is the typed state ``key_store_unavailable``: the key
is refused as an absent one would be, nothing is destroyed, and it works again
once the store can be read.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from enum import StrEnum
from typing import Annotated, Protocol
from uuid import UUID

from pydantic import AfterValidator, BaseModel, Field, SecretBytes, StringConstraints

from cadrumo_client.contracts.access_refusals import KeyVerificationOutcome
from cadrumo_client.contracts.access_vocabulary import AccessScope
from cadrumo_client.contracts.session_policy import StoredKey

from ...core.credentials import API_KEY_LABEL_MAXIMUM_LENGTH
from ...core.errors.hierarchy import CadrumoError
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.time.utc import UtcInstant
from .access_contracts import ProfileAccessBinding


def _require_printable(value: str) -> str:
    if any(not character.isprintable() for character in value):
        raise ValueError("a key label is printable text")
    return value


type ApiKeyLabel = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=API_KEY_LABEL_MAXIMUM_LENGTH),
    AfterValidator(_require_printable),
]
"""The person's name for a key; it authenticates nothing."""


class ApiKeyMetadata(BaseModel):
    """What the person fixed when adding a key; never its secret or verifier."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    label: ApiKeyLabel
    scope: AccessScope
    expires_at: UtcInstant | None
    """The expiry fixed at add, or ``None`` for a key added with no expiry."""
    created_at: UtcInstant


class ApiKeyEntry(BaseModel):
    """One stored key as its profile's own list reads it."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    key: StoredKey
    metadata: ApiKeyMetadata


class IssuedApiKey(BaseModel):
    """A key just added; its secret goes only to the one-shot secret reply."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    key_id: UUID
    secret: SecretBytes = Field(repr=False)


class ApiKeyVerification(BaseModel):
    """What the store found for one presented key, before any OS-store read.

    ``key`` is present whenever the key id named a stored key, also when the
    secret did not match, so the decision record can name the key id. The
    outcome is ``verified``, ``key_absent`` or ``key_mismatch``.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    outcome: KeyVerificationOutcome
    key: StoredKey | None
    secret_matches: bool


class ApiKeyStoreRefusal(StrEnum):
    """Why the key store refused; none names a key id, a profile or a native error."""

    KEY_STORE_UNAVAILABLE = "key_store_unavailable"
    """The OS store holding the key's wrap key is locked or absent; nothing was destroyed."""
    KEY_REFUSED = "key_refused"
    """The key is absent, its secret does not match, or its wrap material is gone: refused as absent."""
    INVALID = "invalid"
    """The request or the stored custody does not satisfy the key-store contract."""


class ApiKeyStoreError(CadrumoError):
    """A key-store refusal carrying only its closed reason."""

    def __init__(self, reason: ApiKeyStoreRefusal) -> None:
        """Retain only the reason."""
        self.reason = reason
        super().__init__(reason.value)


class ApiKeyStorePort(Protocol):
    """The key store of one storage root, readable with nobody signed in."""

    def issue(self, *, binding: ProfileAccessBinding, dek: bytes, metadata: ApiKeyMetadata) -> IssuedApiKey:
        """Add a key for ``binding``'s profile, wrapping ``dek`` under a new OS-store wrap key."""
        ...

    def verify(self, presented: SecretBytes) -> ApiKeyVerification:
        """Find the key by its id and compare the secret in constant time; a miss does the same work."""
        ...

    def unwrap(self, presented: SecretBytes) -> AbstractContextManager[bytearray]:
        """Lend the profile data key a verified key wraps, wiped on every exit."""
        ...

    def reveal(self, *, profile_id: UUID, key_id: UUID, dek: bytes) -> SecretBytes:
        """Read one key again from its recoverable copy, sealed under the profile data key."""
        ...

    def keys(self, profile_id: UUID) -> tuple[ApiKeyEntry, ...]:
        """List one profile's stored keys without reading the OS store."""
        ...

    def key(self, profile_id: UUID, key_id: UUID) -> ApiKeyEntry | None:
        """Read one of the profile's stored keys, ``None`` when it holds no such key; reads no OS store."""
        ...

    def remove(self, *, profile_id: UUID, key_id: UUID) -> None:
        """Destroy one key's wrap key, then its record."""
        ...
