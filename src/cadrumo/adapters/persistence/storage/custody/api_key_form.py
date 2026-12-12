"""The versioned API key string and its domain-separated verifier.

A key reads ``cadrumo-api-v2.<key id>.<secret>``: the key id is a canonical
UUID and the secret is 32 random bytes in unpadded URL-safe base64. The prefix
names the version, so a string of any earlier form is refused by its form
before any custody is read.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from typing import Final
from uuid import UUID, uuid4

from pydantic import SecretBytes

API_KEY_PREFIX: Final = b"cadrumo-api-v2"
_SECRET_BYTES: Final = 32
_ENCODED_SECRET_LENGTH: Final = 43
_KEY_ID_LENGTH: Final = 36
API_KEY_LENGTH: Final = len(API_KEY_PREFIX) + 1 + _KEY_ID_LENGTH + 1 + _ENCODED_SECRET_LENGTH
_VERIFIER_DOMAIN: Final = b"cadrumo.api-key.v2.verifier\x00"


def mint_api_key() -> tuple[UUID, SecretBytes]:
    """Mint a key id and its key string; the string goes only to protected delivery."""
    key_id = uuid4()
    encoded = base64.urlsafe_b64encode(secrets.token_bytes(_SECRET_BYTES)).rstrip(b"=")
    return key_id, SecretBytes(API_KEY_PREFIX + b"." + str(key_id).encode("ascii") + b"." + encoded)


def parse_api_key(presented: SecretBytes) -> tuple[UUID, bytes] | None:
    """Return the key id and raw secret of a key of the current form, or ``None`` for any other string."""
    raw = presented.get_secret_value()
    if len(raw) != API_KEY_LENGTH:
        return None
    parts = raw.split(b".")
    if len(parts) != 3 or parts[0] != API_KEY_PREFIX:
        return None
    identifier, encoded = parts[1], parts[2]
    try:
        key_id = UUID(identifier.decode("ascii"))
        secret = base64.b64decode(encoded + b"=", altchars=b"-_", validate=True)
    except ValueError:
        return None
    if (
        str(key_id).encode("ascii") != identifier
        or len(secret) != _SECRET_BYTES
        or base64.urlsafe_b64encode(secret).rstrip(b"=") != encoded
    ):
        return None
    return key_id, secret


def api_key_verifier(key_id: UUID, secret: bytes) -> bytes:
    """Derive the stored verifier of one key: SHA-256 over a domain tag, the key id and the secret."""
    return hashlib.sha256(_VERIFIER_DOMAIN + key_id.bytes + secret).digest()


def verifier_matches(expected: bytes, presented: bytes) -> bool:
    """Compare two verifiers in time independent of where they differ."""
    return secrets.compare_digest(expected, presented)
