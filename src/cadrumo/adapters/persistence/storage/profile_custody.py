"""Concrete persistence adapter for the application profile-custody port.

Core types:
:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`,
:class:`~cadrumo.core.classification.policies.SensitivityClass`.
"""

from __future__ import annotations

import base64
import os
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import AbstractContextManager, ExitStack, closing, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn
from uuid import UUID

from ....application.user_profile.authentication import ProfilePasswordProofOperation
from ....application.user_profile.automation_custody_port import AutomationSecretStore
from ....application.user_profile.custody_crypto_contracts import (
    ProfileCustodyConcurrentChangeError,
    ProfileCustodyPublicationUnconfirmedError,
    ProfileCustodyRecordIntegrityError,
    ProfilePassphraseEncryptedRecord,
    ProfilePassphraseKdfParameters,
    ProfilePassphraseKdfPolicy,
    ProfileRecordCryptoError,
    ProfileRecordCryptoPort,
    ProfileRecordEncryptedBlob,
)
from ....application.user_profile.custody_ports import (
    ProfileArchiveDatabase,
    ProfileBucketStoragePathsPort,
    ProfileBucketStoragePort,
    ProfileCapsuleArchiveContentsMaterial,
    ProfileCapsuleArchiveHeaderMaterial,
    ProfileCustodyBucketEventHistoryPort,
    ProfileCustodyCapsuleSourceMaterial,
    ProfileCustodyCarryMaterial,
    ProfileCustodyInventoryPort,
    ProfileCustodyPort,
    ProfileCustodyRecoveryEnrollmentMaterial,
    ProfileCustodyRecoveryMaterialPort,
    ProfileCustodyRecoveryUnlockPort,
    ProfileCustodyRegistrationMaterial,
    ProfileCustodySecureObjectNamespace,
    ProfileCustodyUnlockPort,
)
from ....application.user_profile.custody_record_ports import (
    ProfileCustodyCapsuleLabelPort,
    ProfileCustodyCapsuleSummaryWitnessPort,
    ProfileCustodyEnvelopePort,
    ProfileCustodyLabelHeadPort,
    ProfileCustodyLocalRecordStore,
    ProfileCustodyPasswordMaterialPort,
    ProfileCustodyPasswordProofMaterialPort,
    ProfileCustodyRecoveryEnvelopePort,
    ProfileCustodySecureObjectRepositoryPort,
    ProfileCustodySentinelPort,
)
from ....application.user_profile.kdf_strength import ProfileKdfStrength
from ....application.user_profile.proof_cancellation import ProfileProofCancellation
from ....core.config import settings_for_profile_at_root
from ....core.hashing import prefixed_digest
from ....core.profile_publication import ProfilePublicationKindValue
from ....core.storage_taxonomy import StorageCategory, StorageCustodyProfile
from ....core.storage_taxonomy_locations import storage_location
from ....core.time.clock import wall_now
from .bucket.directory_layout import bucket_paths
from .bucket.export_archive_header import ARCHIVE_SCHEMA_VERSION, ExportArchiveHeader
from .bucket.lockfile import acquire_lock, release_lock
from .bucket.output_language_hint import (
    clear_bucket_output_language_hint,
    read_bucket_output_language_hint,
    write_bucket_output_language_hint,
)
from .bucket.sealed_archive_reader import open_sealed_archive
from .bucket.sealed_archive_writer import write_sealed_archive
from .crypto.aead import EncryptedBlob, decrypt_record, encrypt_record
from .custody.automation_retirement import profile_automation_enrolled, retire_profile_automation
from .custody.capsule import (
    ProfileCustodyRecoveryMaterial,
    install_committed_profile_custody_recovery_envelope,
    inventory_committed_profile_custody_capsule,
    inventory_staged_profile_custody_capsule,
    list_current_profile_custody_capsule_ids,
    list_current_profile_custody_capsule_summary_witnesses,
    load_committed_profile_custody_label_record,
    load_committed_profile_password_material,
    load_committed_profile_recovery_material,
    load_staged_profile_custody_label_record,
    open_committed_profile_archive_database,
    profile_custody_deletion_path,
    profile_custody_publication_unconfirmed,
    profile_custody_staging_path,
    publish_staged_profile_custody_capsule,
    recognize_current_profile_capsule,
    refence_published_profile_custody_capsule,
    remove_committed_profile_custody_recovery_envelope,
    remove_profile_custody_abandoned_stage,
    remove_profile_custody_deletion_tombstone,
    rename_profile_custody_capsule_for_deletion,
    replace_committed_profile_custody_envelope,
    stage_profile_custody_capsule,
    verify_profile_custody_deletion_marker,
    verify_profile_custody_deletion_tombstone,
    write_profile_custody_deletion_marker,
)
from .custody.capsule_records import PROFILE_CUSTODY_LABEL_FILENAME, ProfileCustodyCapsuleLabel
from .custody.envelope import create_profile_custody_password_envelope
from .custody.errors import (
    ProfileCustodyCapsuleUnfencedError,
    ProfileCustodyConcurrentCapsuleChangeError,
    ProfileCustodyLockContendedError,
    ProfileCustodyPasswordError,
    ProfileCustodyRecordError,
    ProfileCustodyRecoverySecretError,
)
from .custody.filesystem import (
    PROFILE_CUSTODY_DATA_FILE_MAX_BYTES,
    clear_profile_custody_local_record,
    clear_unheld_profile_custody_local_lock,
    profile_custody_local_entry_names,
    profile_custody_local_lock,
    profile_custody_root_lock,
    read_profile_custody_local_record,
    write_profile_custody_local_record,
)
from .custody.filesystem_primitives import ensure_profile_custody_local_directory
from .custody.kdf_strengthening import profile_kdf_strengthening_point, profile_kdf_strictly_stronger
from .custody.kdf_supervision import (
    ProfileKdfPrewarm,
    calibrate_profile_kdf,
    calibrate_profile_kdf_in_background,
    profile_kdf_at_fallback,
    unlock_profile_custody,
)
from .custody.label_head_repository import ProfileLabelHeadRepository
from .custody.password_replacement_intent import (
    ProfilePasswordReplacementIntent,
    clear_profile_password_replacement_intent,
    make_profile_record_durable,
    profile_password_replacement_intent_path,
    resolve_profile_password_replacement,
    stage_profile_password_replacement_intent,
)
from .custody.records import PROFILE_CUSTODY_ENVELOPE_MAX_BYTES, ProfileCustodyEnvelope, parse_profile_custody_envelope
from .custody.recovery import (
    PROFILE_CUSTODY_RECOVERY_FILENAME,
    ProfileCustodyRecoveryEnvelope,
    create_profile_custody_recovery_envelope,
    unlock_profile_custody_recovery_envelope,
)
from .custody.sentinel import (
    PROFILE_CUSTODY_SENTINEL_FILENAME,
    PROFILE_CUSTODY_SENTINEL_MAX_BYTES,
    create_profile_custody_sentinel,
)
from .custody.sentinel_contract import (
    ProfileCustodySentinelRecord,
    parse_profile_custody_sentinel_record,
    verify_profile_custody_sentinel,
)
from .custody.sign_in_generation import fence_profile_sign_in_for_custody_transition
from .errors import (
    KeyringUnavailableError,
    PersistenceError,
    StorageValidationError,
)
from .kdf_salt import KDF_SALT_BYTES
from .master_key.active_session import activate_session, current_active_bucket_session, session_serves_bucket
from .master_key.bucket_session import BucketSession
from .master_key.kdf_params import (
    ARGON2_VERSION,
    MAX_MEMORY_COST_KIB,
    MAX_PARALLELISM,
    MAX_TIME_COST,
    MIN_MEMORY_COST_KIB,
    MIN_PARALLELISM,
    MIN_TIME_COST,
    KdfParams,
)
from .master_key.master_key_derivation import derive_kek_with_params
from .recovery_key import canonical_recovery_code, generate_recovery_key
from .secure_object_namespaces import USER_PROFILE_VALUE_NAMESPACE

if TYPE_CHECKING:
    from ....domain.calculations.registry.authority import PinnedAuthorityOperation
    from ....domain.calculations.registry.authority_artifact import ProfileDecodeContext


def _capsule_relative(category: StorageCategory) -> Path:
    """Return the capsule-relative subpath the storage taxonomy declares for ``category``.

    A capsule is read from a supplied source directory rather than the operator's
    storage root, so these are joined onto that source -- but the subpath itself is
    still the taxonomy's to declare, not this module's to spell.
    """
    return storage_location(category).relative_path()


def _substrate_handle[T](value: object, expected: type[T], subject: str) -> T:
    if not isinstance(value, expected):
        raise TypeError(f"{subject} did not originate from the custody substrate: {type(value).__name__}")
    return value


class _PersistenceProfileCustodyLocalRecordStore:
    def ensure_directory(self, path: Path) -> None:
        ensure_profile_custody_local_directory(path)

    def lock(self, path: Path, *, timeout_seconds: float = 30.0) -> AbstractContextManager[None]:
        return profile_custody_local_lock(path, timeout_seconds=timeout_seconds)

    def root_lock(self, root: Path, *, timeout_seconds: float = 30.0) -> AbstractContextManager[None]:
        return profile_custody_root_lock(root, timeout_seconds=timeout_seconds)

    def read(self, path: Path, *, maximum_bytes: int) -> bytes:
        return read_profile_custody_local_record(path, maximum_bytes=maximum_bytes)

    def write(self, path: Path, payload: bytes, *, publish_once: bool) -> None:
        write_profile_custody_local_record(path, payload, publish_once=publish_once)

    def clear(self, path: Path) -> None:
        clear_profile_custody_local_record(path)

    def clear_unheld_lock(self, path: Path) -> bool:
        return clear_unheld_profile_custody_local_lock(path)

    @contextmanager
    def hold_if_unheld(self, root: Path, leaf: Path, *, timeout_seconds: float) -> Generator[bool]:
        with ExitStack() as stack:
            try:
                stack.enter_context(profile_custody_root_lock(root, timeout_seconds=timeout_seconds))
                stack.enter_context(profile_custody_local_lock(leaf, timeout_seconds=timeout_seconds))
            except ProfileCustodyLockContendedError:
                yield False
                return
            yield True

    def entry_names(self, directory: Path) -> frozenset[str]:
        return profile_custody_local_entry_names(directory)


class _PersistenceProfileBucketStorage:
    def resolve(self, root: Path, bucket_id: str) -> ProfileBucketStoragePathsPort:
        return bucket_paths(root, bucket_id)

    def acquire_lock(self, paths: ProfileBucketStoragePathsPort, *, wait_seconds: float) -> None:
        acquire_lock(paths, wait_seconds=wait_seconds)

    def release_lock(self, paths: ProfileBucketStoragePathsPort) -> None:
        release_lock(paths)


class PersistenceProfileRecordCrypto:
    """Profile record cryptography backed by the persistence layer's key derivation and AEAD."""

    def passphrase_kdf_policy(self) -> ProfilePassphraseKdfPolicy:
        """Return the Argon2 passphrase key-derivation policy bounds."""
        return ProfilePassphraseKdfPolicy(
            version=ARGON2_VERSION,
            minimum_memory_cost_kib=MIN_MEMORY_COST_KIB,
            maximum_memory_cost_kib=MAX_MEMORY_COST_KIB,
            minimum_time_cost=MIN_TIME_COST,
            maximum_time_cost=MAX_TIME_COST,
            minimum_parallelism=MIN_PARALLELISM,
            maximum_parallelism=MAX_PARALLELISM,
            salt_bytes=KDF_SALT_BYTES,
        )

    def passphrase_kdf_window_accepts(
        self,
        *,
        memory_cost: int,
        time_cost: int,
        parallelism: int,
        salt: bytes,
    ) -> bool:
        """Report whether the given Argon2 cost parameters fall inside the accepted window."""
        policy = self.passphrase_kdf_policy()
        return (
            policy.minimum_memory_cost_kib <= memory_cost <= policy.maximum_memory_cost_kib
            and policy.minimum_time_cost <= time_cost <= policy.maximum_time_cost
            and policy.minimum_parallelism <= parallelism <= policy.maximum_parallelism
            and len(salt) == policy.salt_bytes
        )

    def encrypt_record(
        self,
        plaintext: bytes,
        *,
        key: bytes,
        associated_data: bytes | None = None,
    ) -> ProfileRecordEncryptedBlob:
        """Encrypt a profile record under the key with optional associated data."""
        try:
            blob = encrypt_record(plaintext, key=key, associated_data=associated_data)
            return ProfileRecordEncryptedBlob(nonce=blob.nonce, ciphertext=blob.ciphertext)
        except Exception as exc:
            raise ProfileRecordCryptoError("profile record encryption failed") from exc

    def decrypt_record(
        self,
        blob: ProfileRecordEncryptedBlob,
        *,
        key: bytes,
        associated_data: bytes | None = None,
    ) -> bytes:
        """Decrypt a profile record blob under the key with optional associated data."""
        try:
            adapter_blob = EncryptedBlob(nonce=blob.nonce, ciphertext=blob.ciphertext)
            return decrypt_record(adapter_blob, key=key, associated_data=associated_data)
        except Exception as exc:
            raise ProfileRecordCryptoError("profile record decryption failed") from exc

    def seal_with_passphrase(
        self,
        plaintext: bytes,
        *,
        passphrase: bytes,
        associated_data: bytes,
    ) -> ProfilePassphraseEncryptedRecord:
        """Encrypt plaintext under a key derived from the passphrase."""
        try:
            parameters = KdfParams.default()
            sealing_key = derive_kek_with_params(
                passphrase,
                parameters.salt,
                memory_cost=parameters.memory_cost,
                time_cost=parameters.time_cost,
                parallelism=parameters.parallelism,
            )
            blob = encrypt_record(
                plaintext,
                key=sealing_key,
                associated_data=associated_data,
            )
        except Exception as exc:
            raise ProfileRecordCryptoError("profile passphrase record encryption failed") from exc
        return ProfilePassphraseEncryptedRecord(
            parameters=ProfilePassphraseKdfParameters(
                version=parameters.version,
                memory_cost=parameters.memory_cost,
                time_cost=parameters.time_cost,
                parallelism=parameters.parallelism,
                salt=parameters.salt,
            ),
            blob=ProfileRecordEncryptedBlob(nonce=blob.nonce, ciphertext=blob.ciphertext),
        )


class _PersistenceProfileCustody:
    """Compose canonical persistence authorities behind the custody port."""

    def __init__(self, automation_secrets_store: AutomationSecretStore | None = None) -> None:
        self.automation_secrets_store = automation_secrets_store

    def local_record_store(self) -> ProfileCustodyLocalRecordStore:
        return _PersistenceProfileCustodyLocalRecordStore()

    def archive_schema_version(self) -> int:
        return ARCHIVE_SCHEMA_VERSION

    def write_archive_container(
        self,
        target: Path,
        *,
        header: ProfileCapsuleArchiveHeaderMaterial,
        payload: Iterable[bytes],
        payload_size: int,
    ) -> None:
        write_sealed_archive(
            target,
            header=ExportArchiveHeader(
                product=header.product,
                bucket_id=header.bucket_id,
                manifest_digest=header.manifest_digest,
                archive_schema_version=header.archive_schema_version,
                created_at=header.created_at,
            ),
            payload=payload,
            payload_size=payload_size,
        )

    @contextmanager
    def open_archive_container(self, source: Path) -> Generator[ProfileCapsuleArchiveContentsMaterial]:
        with open_sealed_archive(source) as (header, payload):
            yield ProfileCapsuleArchiveContentsMaterial(
                header=ProfileCapsuleArchiveHeaderMaterial(
                    product=header.product,
                    bucket_id=header.bucket_id,
                    manifest_digest=header.manifest_digest,
                    archive_schema_version=header.archive_schema_version,
                    created_at=header.created_at,
                ),
                payload=payload,
            )

    def parse_capsule_members(
        self,
        *,
        envelope_bytes: bytes,
        sentinel_bytes: bytes,
        database: ProfileArchiveDatabase,
    ) -> ProfileCustodyCapsuleSourceMaterial[ProfileArchiveDatabase]:
        return ProfileCustodyCapsuleSourceMaterial(
            password_envelope=parse_profile_custody_envelope(envelope_bytes),
            sentinel=parse_profile_custody_sentinel_record(sentinel_bytes),
            database=database,
        )

    def read_capsule_source(self, source: Path) -> ProfileCustodyCapsuleSourceMaterial[bytes]:
        def required(relative: Path, maximum_bytes: int, subject: str) -> bytes:
            try:
                return read_profile_custody_local_record(source / relative, maximum_bytes=maximum_bytes)
            except Exception as exc:
                raise ValueError(f"capsule source is missing or has an invalid {subject}") from exc

        envelope = parse_profile_custody_envelope(
            required(
                _capsule_relative(StorageCategory.PROFILE_CAPSULE_PASSWORD_ENVELOPE),
                PROFILE_CUSTODY_ENVELOPE_MAX_BYTES,
                "password envelope",
            )
        )
        sentinel = parse_profile_custody_sentinel_record(
            required(
                _capsule_relative(StorageCategory.PROFILE_CAPSULE_DATA) / PROFILE_CUSTODY_SENTINEL_FILENAME,
                PROFILE_CUSTODY_SENTINEL_MAX_BYTES,
                "DEK sentinel",
            )
        )
        database_bytes = required(
            _capsule_relative(StorageCategory.BUCKET_DATABASE_FILE),
            PROFILE_CUSTODY_DATA_FILE_MAX_BYTES,
            "profile database",
        )
        return ProfileCustodyCapsuleSourceMaterial(envelope, sentinel, database_bytes)

    @contextmanager
    def open_archive_source(
        self, profile_id: UUID, *, maximum_database_bytes: int, root: Path | None = None
    ) -> Generator[tuple[ProfileCustodyCapsuleSourceMaterial[ProfileArchiveDatabase], bool]]:
        with open_committed_profile_archive_database(
            profile_id, maximum_database_bytes=maximum_database_bytes, root=root
        ) as (material, stream, size):
            source = ProfileCustodyCapsuleSourceMaterial(
                material.envelope, material.sentinel, ProfileArchiveDatabase(stream, size)
            )
            yield source, self.recovery_envelope_path(material.capsule_path).exists()

    def inventory_committed(
        self,
        profile_id: UUID,
        *,
        root: Path | None = None,
    ) -> ProfileCustodyInventoryPort:
        return inventory_committed_profile_custody_capsule(profile_id, root=root)

    def create_capsule_label(self, *, profile_id: UUID, label: str) -> ProfileCustodyCapsuleLabelPort:
        return ProfileCustodyCapsuleLabel.create(profile_id=profile_id, label=label)

    def staging_path(self, *, profile_id: UUID, transaction_id: UUID, root: Path) -> Path:
        return profile_custody_staging_path(
            profile_id=profile_id,
            transaction_id=transaction_id,
            root=root,
        )

    def deletion_path(self, *, profile_id: UUID, transaction_id: UUID, root: Path) -> Path:
        return profile_custody_deletion_path(
            profile_id=profile_id,
            transaction_id=transaction_id,
            root=root,
        )

    def committed_capsule_path(self, profile_id: UUID, *, root: Path) -> Path | None:
        return recognize_current_profile_capsule(profile_id, root=root)

    def list_committed_profile_ids(self, *, root: Path) -> tuple[UUID, ...]:
        return list_current_profile_custody_capsule_ids(root=root)

    def list_committed_capsule_summaries(
        self,
        *,
        root: Path,
    ) -> tuple[ProfileCustodyCapsuleSummaryWitnessPort, ...]:
        try:
            return list_current_profile_custody_capsule_summary_witnesses(root=root)
        except ProfileCustodyConcurrentCapsuleChangeError as exc:
            raise ProfileCustodyConcurrentChangeError(str(exc)) from exc
        except ProfileCustodyRecordError as exc:
            raise ProfileCustodyRecordIntegrityError(str(exc)) from exc

    def load_committed_capsule_label(self, profile_id: UUID, *, root: Path) -> ProfileCustodyCapsuleLabelPort:
        return load_committed_profile_custody_label_record(profile_id, root=root)

    def verify_or_recover_initial_label_head(
        self,
        *,
        label: ProfileCustodyCapsuleLabelPort,
        source_witness: str,
        root: Path,
    ) -> ProfileCustodyLabelHeadPort:
        try:
            repository = ProfileLabelHeadRepository(root=root)
            custody_label = _substrate_handle(label, ProfileCustodyCapsuleLabel, "capsule label")
            repository.recover_pending(profile_id=custody_label.profile_id, current_label=custody_label)
            verified = repository.verify(label=custody_label)
            return (
                verified
                if verified is not None
                else repository.publish_initial(label=custody_label, source_witness=source_witness)
            )
        except ProfileCustodyConcurrentCapsuleChangeError as exc:
            raise ProfileCustodyConcurrentChangeError(str(exc)) from exc
        except ProfileCustodyRecordError as exc:
            raise ProfileCustodyRecordIntegrityError(str(exc)) from exc

    def load_staged_capsule_label(
        self,
        profile_id: UUID,
        transaction_id: UUID,
        *,
        root: Path,
    ) -> ProfileCustodyCapsuleLabelPort:
        return load_staged_profile_custody_label_record(
            profile_id,
            transaction_id,
            root=root,
        )

    def stage_capsule(
        self,
        *,
        profile_id: UUID,
        transaction_id: UUID,
        publication_kind: ProfilePublicationKindValue,
        password_envelope: ProfileCustodyEnvelopePort,
        sentinel: ProfileCustodySentinelPort,
        data_files: Mapping[str, bytes],
        label_record: ProfileCustodyCapsuleLabelPort,
        root: Path,
        published_at: datetime,
        stage_initializer: Callable[[Path], None] | None,
    ) -> Path:
        return stage_profile_custody_capsule(
            profile_id=profile_id,
            transaction_id=transaction_id,
            publication_kind=publication_kind,
            password_envelope=_substrate_handle(
                password_envelope,
                ProfileCustodyEnvelope,
                "password envelope",
            ),
            sentinel=_substrate_handle(sentinel, ProfileCustodySentinelRecord, "DEK sentinel"),
            data_files={
                **data_files,
                PROFILE_CUSTODY_LABEL_FILENAME: label_record.canonical_json_bytes(),
            },
            root=root,
            published_at=published_at,
            stage_initializer=stage_initializer,
        )

    def inventory_staged(
        self,
        *,
        profile_id: UUID,
        transaction_id: UUID,
        root: Path,
    ) -> ProfileCustodyInventoryPort:
        return inventory_staged_profile_custody_capsule(
            profile_id=profile_id,
            transaction_id=transaction_id,
            root=root,
        )

    def publish_staged(self, *, profile_id: UUID, transaction_id: UUID, root: Path) -> Path:
        try:
            return publish_staged_profile_custody_capsule(
                profile_id=profile_id,
                transaction_id=transaction_id,
                root=root,
            )
        except ProfileCustodyCapsuleUnfencedError as exc:
            raise ProfileCustodyPublicationUnconfirmedError(str(exc)) from exc

    def publication_unconfirmed(self, profile_id: UUID, *, root: Path) -> bool:
        return profile_custody_publication_unconfirmed(profile_id, root=root)

    def refence_committed(self, profile_id: UUID, *, root: Path) -> None:
        try:
            refence_published_profile_custody_capsule(profile_id, root=root)
        except ProfileCustodyCapsuleUnfencedError as exc:
            raise ProfileCustodyPublicationUnconfirmedError(str(exc)) from exc

    def write_deletion_marker(
        self,
        *,
        profile_id: UUID,
        transaction_id: UUID,
        inventory_digest: str,
        root: Path,
    ) -> None:
        write_profile_custody_deletion_marker(
            profile_id=profile_id,
            transaction_id=transaction_id,
            inventory_digest=inventory_digest,
            root=root,
        )

    def verify_deletion_marker(
        self,
        *,
        profile_id: UUID,
        transaction_id: UUID,
        inventory_digest: str,
        root: Path,
    ) -> None:
        verify_profile_custody_deletion_marker(
            profile_id=profile_id,
            transaction_id=transaction_id,
            inventory_digest=inventory_digest,
            root=root,
        )

    def verify_deletion_tombstone(
        self,
        *,
        profile_id: UUID,
        transaction_id: UUID,
        inventory_digest: str,
        root: Path,
    ) -> None:
        verify_profile_custody_deletion_tombstone(
            profile_id=profile_id,
            transaction_id=transaction_id,
            inventory_digest=inventory_digest,
            root=root,
        )

    def rename_capsule_for_deletion(self, *, profile_id: UUID, transaction_id: UUID, root: Path) -> Path:
        return rename_profile_custody_capsule_for_deletion(
            profile_id=profile_id,
            transaction_id=transaction_id,
            root=root,
        )

    def remove_deletion_tombstone(self, *, profile_id: UUID, transaction_id: UUID, root: Path) -> None:
        remove_profile_custody_deletion_tombstone(
            profile_id=profile_id,
            transaction_id=transaction_id,
            root=root,
        )

    def remove_abandoned_stage(self, *, profile_id: UUID, transaction_id: UUID, root: Path) -> None:
        remove_profile_custody_abandoned_stage(profile_id=profile_id, transaction_id=transaction_id, root=root)

    def bucket_storage(self) -> ProfileBucketStoragePort:
        return _PersistenceProfileBucketStorage()

    def read_output_language_hint(self, *, storage_root: Path, bucket_id: str) -> str | None:
        return read_bucket_output_language_hint(
            storage_root=storage_root,
            bucket_id=bucket_id,
        )

    def write_output_language_hint(self, *, storage_root: Path, bucket_id: str, language: object) -> bool:
        return write_bucket_output_language_hint(
            storage_root=storage_root,
            bucket_id=bucket_id,
            language=language,
        )

    def clear_output_language_hint(self, *, storage_root: Path, bucket_id: str) -> None:
        clear_bucket_output_language_hint(
            storage_root=storage_root,
            bucket_id=bucket_id,
        )

    def collect_profile_custody_carry(
        self,
        *,
        bucket_id: str,
        profile: StorageCustodyProfile,
        profile_decode_context: ProfileDecodeContext,
        operation: PinnedAuthorityOperation,
    ) -> ProfileCustodyCarryMaterial:
        # Carry reaches the ledger, invoice and workflow graphs, which in turn
        # reach the authenticated profile aggregate.  Importing it at module
        # scope made every consumer of this adapter -- including a pure profile
        # listing -- pay for all of it, so it is loaded only when carry runs.
        from .profile_custody_carry import collect_profile_custody_carry

        return collect_profile_custody_carry(
            bucket_id=bucket_id,
            profile=profile,
            profile_decode_context=profile_decode_context,
            operation=operation,
        )

    def record_crypto(self) -> ProfileRecordCryptoPort:
        return PersistenceProfileRecordCrypto()

    def create_registration_material(
        self,
        *,
        profile_id: UUID,
        password: str,
        dek: bytes,
        dek_epoch: str,
        salt: bytes,
        predecessor: ProfileCustodyEnvelopePort | None,
        strength: ProfileKdfStrength | None = None,
    ) -> ProfileCustodyRegistrationMaterial:
        if strength is not None:
            return self._strengthened_registration_material(
                profile_id=profile_id,
                password=password,
                dek=dek,
                dek_epoch=dek_epoch,
                salt=salt,
                predecessor=predecessor,
                strength=strength,
            )
        # Each calibration sample and the wrap run in a fresh contained child.
        # A spare scoped to this one mint is launched between samples, never
        # during a timed one, and is contained before the mint returns.
        with closing(ProfileKdfPrewarm()) as prewarm:
            prewarm.refill()
            with prewarm.bound():
                calibration = calibrate_profile_kdf(salt=salt)
            with prewarm.bound(refill=False):
                envelope = create_profile_custody_password_envelope(
                    profile_id=profile_id,
                    password=password,
                    dek=dek,
                    dek_epoch=dek_epoch,
                    kdf=calibration.parameters,
                    password_generation=1 if predecessor is None else predecessor.password_generation + 1,
                    previous_envelope_digest=None if predecessor is None else predecessor.self_digest,
                )
        sentinel = create_profile_custody_sentinel(envelope=envelope, dek=dek)
        return ProfileCustodyRegistrationMaterial(envelope=envelope, sentinel=sentinel)

    def _strengthened_registration_material(
        self,
        *,
        profile_id: UUID,
        password: str,
        dek: bytes,
        dek_epoch: str,
        salt: bytes,
        predecessor: ProfileCustodyEnvelopePort | None,
        strength: ProfileKdfStrength,
    ) -> ProfileCustodyRegistrationMaterial:
        """Mint ``predecessor``'s successor at a measured point, checked again here rather than trusted."""
        if predecessor is None:
            raise ValueError("a measured KDF point only strengthens an existing password envelope")
        committed = _substrate_handle(predecessor, ProfileCustodyEnvelope, "password envelope")
        kdf = profile_kdf_strengthening_point(
            memory_mib=strength.memory_mib,
            iterations=strength.iterations,
            parallelism=strength.parallelism,
            salt=salt,
            committed=committed.kdf,
        )
        envelope = create_profile_custody_password_envelope(
            profile_id=profile_id,
            password=password,
            dek=dek,
            dek_epoch=dek_epoch,
            kdf=kdf,
            password_generation=committed.password_generation + 1,
            previous_envelope_digest=committed.self_digest,
        )
        sentinel = create_profile_custody_sentinel(envelope=envelope, dek=dek)
        return ProfileCustodyRegistrationMaterial(envelope=envelope, sentinel=sentinel)

    def measure_stronger_password_kdf(self, profile_id: UUID, *, root: Path | None = None) -> ProfileKdfStrength | None:
        committed = load_committed_profile_password_material(profile_id, root=root).envelope.kdf
        if not profile_kdf_at_fallback(committed):
            return None
        measured = calibrate_profile_kdf_in_background(salt=base64.b64decode(committed.salt_b64))
        if measured is None or not profile_kdf_strictly_stronger(measured, committed):
            return None
        return ProfileKdfStrength(
            memory_mib=measured.memory_mib, iterations=measured.iterations, parallelism=measured.parallelism
        )

    def create_recovery_enrollment_material(
        self,
        *,
        profile_id: UUID,
        dek: bytes,
        dek_epoch: str,
        salt: bytes,
    ) -> ProfileCustodyRecoveryEnrollmentMaterial:
        calibration = calibrate_profile_kdf(salt=salt)
        recovery_key = generate_recovery_key()
        try:
            envelope = create_profile_custody_recovery_envelope(
                profile_id=profile_id,
                recovery_secret=recovery_key.code,
                dek=dek,
                dek_epoch=dek_epoch,
                kdf=calibration.parameters,
            )
        except BaseException:
            recovery_key.wipe()
            raise
        return ProfileCustodyRecoveryEnrollmentMaterial(envelope=envelope, recovery_key=recovery_key)

    def install_recovery_envelope(
        self,
        *,
        profile_id: UUID,
        envelope: ProfileCustodyRecoveryEnvelopePort,
        root: Path,
    ) -> None:
        install_committed_profile_custody_recovery_envelope(
            profile_id,
            _substrate_handle(envelope, ProfileCustodyRecoveryEnvelope, "recovery envelope").canonical_json_bytes(),
            root=root,
        )

    def remove_recovery_envelope(
        self,
        *,
        profile_id: UUID,
        current: ProfileCustodyRecoveryEnvelopePort,
        root: Path,
    ) -> None:
        remove_committed_profile_custody_recovery_envelope(
            profile_id,
            expected_sha256=prefixed_digest(
                _substrate_handle(current, ProfileCustodyRecoveryEnvelope, "recovery envelope").canonical_json_bytes()
            ),
            root=root,
        )

    def load_recovery_material(
        self,
        profile_id: UUID,
        *,
        root: Path | None = None,
    ) -> ProfileCustodyRecoveryMaterialPort:
        return load_committed_profile_recovery_material(profile_id, root=root)

    def unlock_recovery(
        self,
        material: ProfileCustodyRecoveryMaterialPort,
        *,
        recovery_secret: str,
    ) -> ProfileCustodyRecoveryUnlockPort:
        substrate = _substrate_handle(material, ProfileCustodyRecoveryMaterial, "recovery material")
        try:
            canonical = canonical_recovery_code(recovery_secret)
        except StorageValidationError as exc:
            # A value that cannot be a recovery code is the same refusal as a
            # wrong one: the caller learns nothing about which it was.
            raise ProfileCustodyRecoverySecretError("profile recovery code is not in a recognisable form") from exc
        return unlock_profile_custody_recovery_envelope(
            substrate.recovery_envelope,
            canonical,
            sentinel=substrate.sentinel,
            expected_profile_id=substrate.password_envelope.profile_id,
            expected_dek_epoch=substrate.password_envelope.dek_epoch,
        )

    def verify_dek_against_sentinel(
        self,
        *,
        dek: bytes,
        profile_id: UUID,
        dek_epoch: str,
        sentinel: ProfileCustodySentinelPort,
    ) -> None:
        verify_profile_custody_sentinel(
            dek=dek,
            profile_id=profile_id,
            dek_epoch=dek_epoch,
            sentinel=_substrate_handle(sentinel, ProfileCustodySentinelRecord, "DEK sentinel"),
        )

    def recovery_envelope_path(self, capsule_path: Path) -> Path:
        return capsule_path / "custody" / PROFILE_CUSTODY_RECOVERY_FILENAME

    def unlock_password(
        self,
        material: ProfileCustodyPasswordProofMaterialPort,
        *,
        password: str,
        timeout_deadline: float | None = None,
        cancellation: ProfileProofCancellation | None = None,
    ) -> ProfileCustodyUnlockPort:
        return unlock_profile_custody(
            _substrate_handle(material.envelope, ProfileCustodyEnvelope, "password envelope"),
            password,
            sentinel=_substrate_handle(material.sentinel, ProfileCustodySentinelRecord, "DEK sentinel"),
            timeout_deadline=timeout_deadline,
            cancellation=cancellation,
        )

    def fence_human_sign_in(self, *, profile_id: UUID, root: Path) -> None:
        fence_profile_sign_in_for_custody_transition(root=root, profile_id=profile_id)

    def retire_automation(self, *, profile_id: UUID, root: Path) -> bool:
        return retire_profile_automation(root=root, profile_id=profile_id, secrets_store=self.automation_secrets_store)

    def automation_enrolled(self, *, profile_id: UUID, root: Path) -> bool:
        return profile_automation_enrolled(root=root, profile_id=profile_id)

    def replace_password_envelope(
        self,
        *,
        profile_id: UUID,
        current: ProfileCustodyEnvelopePort,
        rotated: ProfileCustodyEnvelopePort,
        root: Path,
    ) -> None:
        replace_committed_profile_custody_envelope(
            profile_id,
            rotated.canonical_json_bytes(),
            expected_sha256=prefixed_digest(current.canonical_json_bytes()),
            root=root,
        )

    def load_password_material(
        self,
        profile_id: UUID,
        *,
        root: Path | None = None,
    ) -> ProfileCustodyPasswordMaterialPort:
        return load_committed_profile_password_material(profile_id, root=root)

    def stage_password_replacement(
        self,
        *,
        profile_id: UUID,
        current: ProfileCustodyEnvelopePort,
        rotated: ProfileCustodyEnvelopePort,
        previous_row_provenance: str,
        rehead_row_provenance: str,
        root: Path,
    ) -> None:
        stage_profile_password_replacement_intent(
            ProfilePasswordReplacementIntent.create(
                profile_id=profile_id,
                expected_envelope=current.canonical_json_bytes(),
                proposed_envelope=rotated.canonical_json_bytes(),
                previous_row_provenance=previous_row_provenance,
                rehead_row_provenance=rehead_row_provenance,
            ),
            root=root,
        )

    def make_record_durable(self, profile_id: UUID, *, root: Path) -> None:
        make_profile_record_durable(profile_id, root=root)

    def resolve_password_replacement(self, profile_id: UUID, *, root: Path) -> str:
        return resolve_profile_password_replacement(profile_id, root=root).value

    def clear_password_replacement(self, profile_id: UUID, *, root: Path) -> None:
        clear_profile_password_replacement_intent(profile_id, root=root)

    def password_replacement_pending(self, profile_id: UUID, *, root: Path) -> bool:
        return os.path.lexists(profile_password_replacement_intent_path(profile_id, root=root))

    def password_kdf_at_fallback(self, profile_id: UUID, *, root: Path | None = None) -> bool:
        material = load_committed_profile_password_material(profile_id, root=root)
        return profile_kdf_at_fallback(material.envelope.kdf)

    def is_authentication_proof_failure(
        self,
        error: BaseException,
        *,
        operation: ProfilePasswordProofOperation,
    ) -> bool:
        expected = (
            ProfileCustodyRecoverySecretError
            if operation is ProfilePasswordProofOperation.RECOVERY_RESET
            else ProfileCustodyPasswordError
        )
        return isinstance(error, expected)

    def refuse_login_without_password_channel(self) -> NoReturn:
        raise ProfileCustodyPasswordError("profile login requires an explicit password channel")

    def is_keyring_unavailable(self, error: BaseException) -> bool:
        return isinstance(error, KeyringUnavailableError)

    def is_persistence_failure(self, error: BaseException) -> bool:
        return isinstance(error, PersistenceError)

    def secure_object_namespace(self) -> ProfileCustodySecureObjectNamespace:
        return ProfileCustodySecureObjectNamespace(
            namespace=USER_PROFILE_VALUE_NAMESPACE.namespace,
            sensitivity=USER_PROFILE_VALUE_NAMESPACE.sensitivity,
            schema_version=USER_PROFILE_VALUE_NAMESPACE.schema_version,
        )

    @contextmanager
    def secure_object_repository(
        self,
        *,
        profile_id: UUID,
        dek: bytes,
        root: Path,
        database_file: Path | None = None,
    ) -> Generator[ProfileCustodySecureObjectRepositoryPort]:
        from .runtime_repository import secure_object_repository_for_bucket, secure_object_repository_for_staged_bucket

        active = current_active_bucket_session()
        if database_file is None and session_serves_bucket(active, str(profile_id)):
            yield secure_object_repository_for_bucket(
                str(profile_id), settings_for_profile_at_root(root, str(profile_id))
            )
            return

        if database_file is None:
            database_file = bucket_paths(root, str(profile_id)).database_file
        with (
            self._temporary_session(profile_id=profile_id, dek=dek, root=root),
            secure_object_repository_for_staged_bucket(str(profile_id), database_file=database_file) as staged,
        ):
            yield staged

    @contextmanager
    def _temporary_session(self, *, profile_id: UUID, dek: bytes, root: Path) -> Generator[None]:
        instant = wall_now()
        bridge = BucketSession.open_resumed(
            bucket_id=str(profile_id),
            dek=dek,
            idle_minutes=1,
            opened_at=instant,
            idle_deadline=instant + timedelta(minutes=1),
            absolute_deadline=instant + timedelta(minutes=1),
            storage_root=root,
        )
        try:
            with activate_session(bridge):
                yield
        finally:
            bridge.close()

    def bucket_event_history_repository(
        self,
        *,
        objects: ProfileCustodySecureObjectRepositoryPort | None = None,
    ) -> ProfileCustodyBucketEventHistoryPort:
        from ..profile.buckets import BucketEventHistoryRepository
        from .sql.secure_objects import SecureObjectRepository

        resolved = (
            None if objects is None else _substrate_handle(objects, SecureObjectRepository, "secure-object repository")
        )
        return BucketEventHistoryRepository(objects=resolved)


def build_profile_custody_port(*, automation_secrets_store: AutomationSecretStore | None = None) -> ProfileCustodyPort:
    """Compose canonical custody with an explicitly selected optional native store."""
    return _PersistenceProfileCustody(automation_secrets_store)


__all__ = ["build_profile_custody_port"]
