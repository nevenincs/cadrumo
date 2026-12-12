"""API key custody of one storage root, readable with nobody signed in.

Each key is one record in its profile's ``api-keys.v2`` directory, named by
its key id: the verifier of its secret, the metadata fixed at add, and the
profile data key sealed under a wrap key of its own. The wrap key is the only
part held in the operating system's credential store, under the namespace
:data:`API_KEY_WRAP_NAMESPACE`, which no earlier key mechanism used.

Lookup scans the bounded set of profile directories for the key id. A key id
that names no record does the same work as one whose secret does not match:
every profile directory is probed, one record is parsed (a fixed decoy on a
miss), one verifier is derived and one constant-time comparison is made.
Verification reads no OS store; only lending the data key does, so a locked or
absent store refuses the key as ``key_store_unavailable`` and destroys nothing.
"""

from __future__ import annotations

import base64
import json
import secrets
from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, SecretBytes

from cadrumo_client.contracts.access_refusals import KeyVerificationOutcome
from cadrumo_client.contracts.access_vocabulary import AccessScope
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError
from cadrumo_client.contracts.session_policy import StoredKey

from .....application.user_profile.access_contracts import KeyState, ProfileAccessBinding
from .....application.user_profile.api_key_store_port import (
    ApiKeyEntry,
    ApiKeyMetadata,
    ApiKeyStoreError,
    ApiKeyStoreRefusal,
    ApiKeyVerification,
    IssuedApiKey,
)
from .....application.user_profile.automation_custody_port import AutomationSecretStore
from .....core.base64_codec import b64_decode_canonical
from .....core.hashing import canonical_json_bytes, reject_duplicate_json_members, reject_json_constant
from .....core.hex import Hex64Str
from .....core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from .....core.storage_taxonomy import StorageCategory
from .....core.storage_taxonomy_locations import storage_location
from ..crypto.aead import EncryptedBlob, decrypt_record, encrypt_record
from ..errors import EncryptionError
from .api_key_form import api_key_verifier, mint_api_key, parse_api_key, verifier_matches
from .automation_native_identity import automation_root_digest
from .automation_secret_target import AUTOMATION_NAMESPACE_PREFIX
from .capsule import load_committed_profile_password_material
from .capsule_discovery import canonical_profile_id
from .errors import ProfileCustodyRecordError
from .filesystem import (
    clear_profile_custody_local_record,
    profile_custody_local_entry_names,
    profile_custody_root_lock,
    read_optional_profile_custody_local_record,
    write_profile_custody_local_record,
)
from .filesystem_primitives import anchor_directory, is_real_directory, shared_directory_anchors
from .paths import profile_custody_path
from .sentinel_contract import verify_profile_custody_sentinel
from .zeroise import zeroise

API_KEY_WRAP_NAMESPACE: Final = f"{AUTOMATION_NAMESPACE_PREFIX}api-key-wrap.v2"
"""The OS-store namespace of every key's wrap key; distinct from every earlier key mechanism's."""

MAXIMUM_PROFILES_SCANNED: Final = 256
"""More profile directories than this under one root refuse a lookup rather than slow every one."""

MAXIMUM_KEYS_PER_PROFILE: Final = 256

_MAXIMUM_RECORD_BYTES: Final = 64 * 1024
_WRAP_KEY_BYTES: Final = 32
_RECORD_SUFFIX: Final = ".json"
_WRAP_PURPOSE: Final = "cadrumo.api-key.v2.dek-wrap"
_COPY_PURPOSE: Final = "cadrumo.api-key.v2.recoverable-copy"
_UNAVAILABLE_CODES: Final = frozenset(
    {AutomationCustodyCode.UNAVAILABLE, AutomationCustodyCode.NEEDS_USER, AutomationCustodyCode.UNSUPPORTED}
)


class _ApiKeyRecord(BaseModel):
    """One key's custody record: no secret in the clear, only its verifier and two sealed values.

    ``wrapped_dek`` is the profile data key sealed under the key's wrap key;
    ``recoverable_copy`` is the key string sealed under the profile data key,
    so only the signed-in person can read it again.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    version: Literal[2]
    key_id: UUID
    binding: ProfileAccessBinding
    verifier: Hex64Str = Field(repr=False)
    metadata: ApiKeyMetadata
    wrapped_dek: str = Field(repr=False)
    recoverable_copy: str = Field(repr=False)

    def stored_key(self) -> StoredKey:
        return StoredKey(
            key_id=self.key_id,
            binding=self.binding,
            scope=self.metadata.scope,
            expires_at=self.metadata.expires_at,
            state=KeyState.USABLE,
        )


def _encode_record(record: _ApiKeyRecord) -> bytes:
    return canonical_json_bytes(record.model_dump(mode="json"))


def _decode_record(raw: bytes) -> _ApiKeyRecord:
    try:
        if not raw or len(raw) > _MAXIMUM_RECORD_BYTES:
            raise ValueError
        json.loads(raw, object_pairs_hook=reject_duplicate_json_members, parse_constant=reject_json_constant)
        return _ApiKeyRecord.model_validate_json(raw)
    except (ValueError, TypeError):
        raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID) from None


def _decoy_record() -> bytes:
    """A well-formed record no key id can name, parsed in place of a record on a miss."""
    binding = ProfileAccessBinding(
        profile_id=uuid4(), installation_id=uuid4(), os_owner_id="decoy", custody_generation=1, dek_epoch=uuid4()
    )
    scope = AccessScope(
        operations=frozenset(),
        actions=frozenset(),
        disclosures=frozenset(),
        periods=None,
        allow_period_independent=False,
        allow_delegation=False,
    )
    return _encode_record(
        _ApiKeyRecord(
            version=2,
            key_id=uuid4(),
            binding=binding,
            verifier=secrets.token_hex(32),
            metadata=ApiKeyMetadata(
                label="decoy", scope=scope, expires_at=None, created_at=datetime.fromtimestamp(0, UTC)
            ),
            wrapped_dek=base64.b64encode(secrets.token_bytes(60)).decode("ascii"),
            recoverable_copy=base64.b64encode(secrets.token_bytes(123)).decode("ascii"),
        )
    )


_DECOY_RECORD: Final = _decoy_record()
_DECOY_KEY_ID: Final = uuid4()
_DECOY_SECRET: Final = secrets.token_bytes(32)


def _wrap_aad(key_id: UUID, binding: ProfileAccessBinding) -> bytes:
    return canonical_json_bytes(
        {
            "purpose": _WRAP_PURPOSE,
            "key_id": str(key_id),
            "profile_id": str(binding.profile_id),
            "installation_id": str(binding.installation_id),
            "os_owner_id": binding.os_owner_id,
            "dek_epoch": str(binding.dek_epoch),
        }
    )


def _copy_aad(key_id: UUID, binding: ProfileAccessBinding) -> bytes:
    return canonical_json_bytes(
        {
            "purpose": _COPY_PURPOSE,
            "key_id": str(key_id),
            "profile_id": str(binding.profile_id),
            "dek_epoch": str(binding.dek_epoch),
        }
    )


def _refuse_for_native(error: AutomationCustodyError) -> ApiKeyStoreError:
    if error.reason in _UNAVAILABLE_CODES:
        return ApiKeyStoreError(ApiKeyStoreRefusal.KEY_STORE_UNAVAILABLE)
    return ApiKeyStoreError(ApiKeyStoreRefusal.INVALID)


class ApiKeyCustodyStore:
    """The key store of one storage root; it needs no session and selects no profile."""

    def __init__(self, *, root: Path, wrap_store: Callable[[], AutomationSecretStore]) -> None:
        """Bind the root and the factory of the OS store that holds wrap keys.

        The factory is called for each OS-store use, so a store that was
        locked or absent is read again once it can be.
        """
        if not root.is_absolute():
            raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID)
        self._root = root
        self._wrap_store = wrap_store
        self._root_digest = automation_root_digest(root)

    def wrap_account(self, profile_id: UUID, key_id: UUID) -> str:
        """Name one key's wrap key in the OS store, scoped to this storage root."""
        return f"{self._root_digest}/{profile_id}/{key_id}"

    def _native(self) -> AutomationSecretStore:
        try:
            return self._wrap_store()
        except AutomationCustodyError as error:
            raise _refuse_for_native(error) from None
        except OSError:
            raise ApiKeyStoreError(ApiKeyStoreRefusal.KEY_STORE_UNAVAILABLE) from None

    def _keys_directory(self, profile_id: UUID) -> Path:
        return profile_custody_path(profile_id, StorageCategory.PROFILE_API_KEYS, root=self._root)

    def _record_path(self, profile_id: UUID, key_id: UUID) -> Path:
        return self._keys_directory(profile_id) / f"{key_id}{_RECORD_SUFFIX}"

    def _buckets_directory(self) -> Path:
        return self._root / storage_location(StorageCategory.BUCKETS).relative_path()

    def _profiles(self) -> tuple[UUID, ...]:
        try:
            names = profile_custody_local_entry_names(self._buckets_directory())
        except ProfileCustodyRecordError:
            raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID) from None
        profiles = tuple(sorted(profile for name in names if (profile := canonical_profile_id(name)) is not None))
        if len(profiles) > MAXIMUM_PROFILES_SCANNED:
            raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID)
        return profiles

    def _read_record(self, profile_id: UUID, key_id: UUID) -> bytes | None:
        directory = self._keys_directory(profile_id)
        if not is_real_directory(directory):
            return None
        try:
            return read_optional_profile_custody_local_record(
                self._record_path(profile_id, key_id), maximum_bytes=_MAXIMUM_RECORD_BYTES
            )
        except ProfileCustodyRecordError:
            raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID) from None

    def _find(self, key_id: UUID) -> tuple[UUID, bytes] | None:
        """Probe every profile directory for the key id, without stopping at a hit.

        Every request verifies its key, so the probes hold the verified chain
        down to the profiles once and each opens only its own directories,
        rather than verifying every component of the storage root again.
        """
        found: tuple[UUID, bytes] | None = None
        with shared_directory_anchors(), ExitStack() as shared_chain:
            profiles = self._profiles()
            if profiles:
                try:
                    anchor_directory(shared_chain, self._buckets_directory())
                except ProfileCustodyRecordError:
                    raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID) from None
            for profile_id in profiles:
                raw = self._read_record(profile_id, key_id)
                if raw is not None and found is None:
                    found = (profile_id, raw)
        return found

    def issue(self, *, binding: ProfileAccessBinding, dek: bytes, metadata: ApiKeyMetadata) -> IssuedApiKey:
        """Add a key whose wrap key is new in the OS store; the data key is proven against the profile first."""
        self._require_profile_dek(binding, dek)
        key_id, presented = mint_api_key()
        parsed = parse_api_key(presented)
        if parsed is None or parsed[0] != key_id:
            raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID)
        wrap_key = bytearray(secrets.token_bytes(_WRAP_KEY_BYTES))
        try:
            sealed = encrypt_record(dek, key=bytes(wrap_key), associated_data=_wrap_aad(key_id, binding))
            record = _ApiKeyRecord(
                version=2,
                key_id=key_id,
                binding=binding,
                verifier=api_key_verifier(key_id, parsed[1]).hex(),
                metadata=metadata,
                wrapped_dek=base64.b64encode(sealed.to_wire()).decode("ascii"),
                recoverable_copy=base64.b64encode(
                    encrypt_record(
                        presented.get_secret_value(), key=dek, associated_data=_copy_aad(key_id, binding)
                    ).to_wire()
                ).decode("ascii"),
            )
            with profile_custody_root_lock(self._root):
                directory = self._keys_directory(binding.profile_id)
                directory.mkdir(exist_ok=True)
                if not is_real_directory(directory):
                    raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID)
                native = self._native()
                account = self.wrap_account(binding.profile_id, key_id)
                try:
                    native.replace(API_KEY_WRAP_NAMESPACE, account, SecretBytes(bytes(wrap_key)))
                except AutomationCustodyError as error:
                    raise _refuse_for_native(error) from None
                try:
                    write_profile_custody_local_record(
                        self._record_path(binding.profile_id, key_id), _encode_record(record), publish_once=True
                    )
                except (ProfileCustodyRecordError, OSError):
                    self._withdraw_wrap_key(native, account)
                    raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID) from None
        except (EncryptionError, ValueError):
            raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID) from None
        finally:
            zeroise(wrap_key)
        return IssuedApiKey(key_id=key_id, secret=presented)

    def verify(self, presented: SecretBytes) -> ApiKeyVerification:
        """Compare the presented secret with the stored verifier; reads no OS store."""
        return self._verify(presented)[0]

    def _verify(self, presented: SecretBytes) -> tuple[ApiKeyVerification, _ApiKeyRecord | None]:
        parsed = parse_api_key(presented)
        key_id, secret = parsed if parsed is not None else (_DECOY_KEY_ID, _DECOY_SECRET)
        found = self._find(key_id) if parsed is not None else None
        record = _decode_record(found[1] if found is not None else _DECOY_RECORD)
        matches = verifier_matches(bytes.fromhex(record.verifier), api_key_verifier(key_id, secret))
        if found is None:
            absent = ApiKeyVerification(outcome=KeyVerificationOutcome.KEY_ABSENT, key=None, secret_matches=False)
            return absent, None
        if record.key_id != key_id or record.binding.profile_id != found[0]:
            raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID)
        verification = ApiKeyVerification(
            outcome=KeyVerificationOutcome.VERIFIED if matches else KeyVerificationOutcome.KEY_MISMATCH,
            key=record.stored_key(),
            secret_matches=matches,
        )
        return verification, record

    @contextmanager
    def unwrap(self, presented: SecretBytes) -> Generator[bytearray]:
        """Lend the data key of a verified key, proven against the profile's sentinel and wiped on exit."""
        verification, record = self._verify(presented)
        if verification.outcome is not KeyVerificationOutcome.VERIFIED or record is None:
            raise ApiKeyStoreError(ApiKeyStoreRefusal.KEY_REFUSED)
        try:
            wrap_key = self._native().read(
                API_KEY_WRAP_NAMESPACE, self.wrap_account(record.binding.profile_id, record.key_id)
            )
        except AutomationCustodyError as error:
            raise _refuse_for_native(error) from None
        if wrap_key is None:
            raise ApiKeyStoreError(ApiKeyStoreRefusal.KEY_REFUSED)
        try:
            blob = EncryptedBlob.from_wire(b64_decode_canonical(record.wrapped_dek))
            dek = bytearray(
                decrypt_record(
                    blob, key=wrap_key.get_secret_value(), associated_data=_wrap_aad(record.key_id, record.binding)
                )
            )
        except (EncryptionError, ValueError):
            raise ApiKeyStoreError(ApiKeyStoreRefusal.KEY_REFUSED) from None
        try:
            self._require_profile_dek(record.binding, bytes(dek), refusal=ApiKeyStoreRefusal.KEY_REFUSED)
            yield dek
        finally:
            zeroise(dek)

    def reveal(self, *, profile_id: UUID, key_id: UUID, dek: bytes) -> SecretBytes:
        """Open the recoverable copy of one key with the signed-in person's data key; reads no OS store."""
        raw = self._read_record(profile_id, key_id)
        if raw is None:
            raise ApiKeyStoreError(ApiKeyStoreRefusal.KEY_REFUSED)
        record = _decode_record(raw)
        if record.key_id != key_id or record.binding.profile_id != profile_id:
            raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID)
        try:
            blob = EncryptedBlob.from_wire(b64_decode_canonical(record.recoverable_copy))
            secret = SecretBytes(
                decrypt_record(blob, key=dek, associated_data=_copy_aad(record.key_id, record.binding))
            )
        except (EncryptionError, ValueError):
            raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID) from None
        parsed = parse_api_key(secret)
        if parsed is None or parsed[0] != key_id:
            raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID)
        return secret

    def keys(self, profile_id: UUID) -> tuple[ApiKeyEntry, ...]:
        """List one profile's keys from custody alone; a locked OS store does not empty the list."""
        directory = self._keys_directory(profile_id)
        if not is_real_directory(directory):
            return ()
        try:
            names = profile_custody_local_entry_names(directory)
        except ProfileCustodyRecordError:
            raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID) from None
        key_ids: list[UUID] = []
        for name in names:
            if not name.endswith(_RECORD_SUFFIX):
                continue
            try:
                key_id = UUID(name.removesuffix(_RECORD_SUFFIX))
            except ValueError:
                raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID) from None
            if name != f"{key_id}{_RECORD_SUFFIX}":
                raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID)
            key_ids.append(key_id)
        if len(key_ids) > MAXIMUM_KEYS_PER_PROFILE:
            raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID)
        entries = tuple(entry for key_id in key_ids if (entry := self.key(profile_id, key_id)) is not None)
        return tuple(sorted(entries, key=lambda entry: (entry.metadata.created_at, str(entry.key.key_id))))

    def key(self, profile_id: UUID, key_id: UUID) -> ApiKeyEntry | None:
        """Read one of the profile's keys from custody alone: its record only, not the profile's other keys."""
        raw = self._read_record(profile_id, key_id)
        if raw is None:
            return None
        record = _decode_record(raw)
        if record.key_id != key_id or record.binding.profile_id != profile_id:
            raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID)
        return ApiKeyEntry(key=record.stored_key(), metadata=record.metadata)

    def remove(self, *, profile_id: UUID, key_id: UUID) -> None:
        """Destroy the wrap key first, so a record left by a crash names a key that can no longer open anything."""
        with profile_custody_root_lock(self._root):
            if self._read_record(profile_id, key_id) is None:
                return
            native = self._native()
            try:
                native.delete(API_KEY_WRAP_NAMESPACE, self.wrap_account(profile_id, key_id))
            except AutomationCustodyError as error:
                raise _refuse_for_native(error) from None
            try:
                clear_profile_custody_local_record(self._record_path(profile_id, key_id))
            except ProfileCustodyRecordError:
                raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID) from None

    @staticmethod
    def _withdraw_wrap_key(native: AutomationSecretStore, account: str) -> None:
        """Delete a wrap key whose record was never published; a failure leaves an item that opens nothing."""
        try:
            native.delete(API_KEY_WRAP_NAMESPACE, account)
        except AutomationCustodyError:
            return

    def _require_profile_dek(
        self,
        binding: ProfileAccessBinding,
        dek: bytes,
        *,
        refusal: ApiKeyStoreRefusal = ApiKeyStoreRefusal.INVALID,
    ) -> None:
        """Prove the data key against the profile's committed sentinel and data-key epoch."""
        try:
            material = load_committed_profile_password_material(binding.profile_id, root=self._root)
            epoch = UUID(bytes=base64.b64decode(material.envelope.dek_epoch, validate=True))
            if epoch != binding.dek_epoch:
                raise ApiKeyStoreError(refusal)
            verify_profile_custody_sentinel(
                dek=dek,
                profile_id=binding.profile_id,
                dek_epoch=material.envelope.dek_epoch,
                sentinel=material.sentinel,
            )
        except (ProfileCustodyRecordError, ValueError):
            raise ApiKeyStoreError(refusal) from None
