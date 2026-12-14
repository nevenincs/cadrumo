"""Encrypted SQL persistence for the Modelo 720 foreign-asset register.

The :class:`domain.foreign_assets.register.ForeignAssetRegister` document is stored
as a ``FINANCIAL`` secure object through the profile secure-object kernel, in the
singleton namespace
:data:`adapters.persistence.storage.secure_object_namespaces.PROFILE_FOREIGN_ASSET_REGISTER_NAMESPACE`.

The adapter loads the typed register consumed by the Modelo 720 resolver.
Finite fixtures author register documents through the guarded secure-object
kernel.

See Also:
    :mod:`domain.foreign_assets.register`
        Typed register payload and its invariants.
    :mod:`adapters.persistence.profile.bienes_inversion`
        Sibling register adapter on the same storage kernel.

Core types: :class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext

from ....core.errors.hierarchy import CadrumoError
from ....core.logging import get_logger
from ....core.secure_object_write import ABSENT_SECURE_OBJECT_REVISION_ID, DEFAULT_WRITE_PROVENANCE, SecureObjectWrite
from ....core.time.clock import now
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource, governed_facts_in_scope
from ....domain.foreign_assets.register import (
    ForeignAssetRegister,
    ForeignAssetRegisterError,
    load_foreign_asset_register_json,
)
from ..storage.envelope.governed_fact_codec import encode_governed_json
from ..storage.secure_object_namespaces import PROFILE_FOREIGN_ASSET_REGISTER_NAMESPACE
from ..storage.sql.secure_objects import SecureObjectRepository
from .revision_guarded_singleton_mutation import mutate_revision_guarded_singleton
from .secure_model_document import resolve_profile_secure_object_repository

_log = get_logger(__name__)


class ForeignAssetRegisterRepository:
    """Governed repository for the encrypted foreign-asset register singleton."""

    def __init__(
        self,
        *,
        bucket_id: str | None = None,
        objects: SecureObjectRepository | None = None,
        authority: GovernedFactSource | None = None,
    ) -> None:
        """Bind the repository to one bucket, or to an explicit secure-object store (tests)."""
        self._objects = resolve_profile_secure_object_repository(objects=objects, bucket_id=bucket_id)
        self._definition = PROFILE_FOREIGN_ASSET_REGISTER_NAMESPACE
        self._authority = authority

    @property
    def _namespace(self) -> str:
        return self._definition.namespace

    @property
    def _object_key(self) -> str:
        return self._definition.require_default_object_key()

    def _authority_scope(self, authority: GovernedFactSource | None):
        selected = authority if authority is not None else self._authority
        if selected is not None:
            return nullcontext(selected)
        scoped = governed_facts_in_scope()
        if scoped is not None:
            return nullcontext(scoped)
        return bundled_indexed_authority().operation()

    def load(self, *, authority: GovernedFactSource | None = None) -> ForeignAssetRegister:
        """Load the register, returning an empty document when absent.

        Raises:
            ForeignAssetRegisterError: When the stored envelope cannot be loaded or decrypted.
        """
        register, _revision_id = self.load_revisioned(authority=authority)
        return register

    def load_revisioned(self, *, authority: GovernedFactSource | None = None) -> tuple[ForeignAssetRegister, str]:
        """Load the register and its storage revision under explicit or leased authority."""
        try:
            record = self._objects.load(
                self._namespace,
                self._object_key,
                expected_class=self._definition.sensitivity,
                max_supported_version=self._definition.schema_version,
            )
            if record is None:
                return ForeignAssetRegister(), ABSENT_SECURE_OBJECT_REVISION_ID
            with self._authority_scope(authority) as active_authority:
                # RegistryCodedEnum wire codes ("1".."8") require authority in Pydantic's
                # JSON validation context before validate_governed_model runs.
                return (
                    load_foreign_asset_register_json(record.payload, authority=active_authority),
                    record.revision_id,
                )
        except (OSError, CadrumoError) as exc:
            _log.debug(
                "foreign asset register load failed",
                extra={
                    "namespace": self._namespace,
                    "object_key": self._object_key,
                    "error_type": type(exc).__name__,
                },
            )
            raise ForeignAssetRegisterError(
                f"unable to load foreign asset register: {self._object_key}",
                context={"namespace": self._namespace, "object_key": self._object_key},
                translated_message="adapters.persistence.profile.foreign_assets.errors.load_register_failed",
            ) from exc

    def to_secure_object_write(
        self,
        register: ForeignAssetRegister,
        *,
        expected_revision_id: str | None = None,
        authority: GovernedFactSource | None = None,
    ) -> SecureObjectWrite:
        """Prepare the encrypted-SQL upsert for ``register`` using explicit or leased authority."""
        with self._authority_scope(authority) as active_authority:
            payload = encode_governed_json(
                register,
                authority=active_authority,
                validate_before_encode=True,
            )
        return SecureObjectWrite(
            namespace=self._namespace,
            object_key=self._object_key,
            classification=self._definition.sensitivity,
            schema_version=self._definition.schema_version,
            written_at=now(),
            payload=payload,
            write_provenance=DEFAULT_WRITE_PROVENANCE,
            expected_revision_id=expected_revision_id,
        )

    def save(
        self,
        register: ForeignAssetRegister,
        *,
        authority: GovernedFactSource | None = None,
    ) -> None:
        """Encrypt and save one foreign-asset register."""
        self._objects.save_many((self.to_secure_object_write(register, authority=authority),))

    def mutate(
        self,
        mutation: Callable[[ForeignAssetRegister], ForeignAssetRegister],
        *,
        authority: GovernedFactSource | None = None,
        attempts: int = 4,
    ) -> ForeignAssetRegister:
        """Apply ``mutation`` to the stored register as one revision-guarded unit of work."""
        with self._authority_scope(authority) as active_authority:
            return mutate_revision_guarded_singleton(
                mutation,
                load_revisioned=lambda: self.load_revisioned(authority=active_authority),
                write=lambda document, expected_revision_id: self.to_secure_object_write(
                    document,
                    expected_revision_id=expected_revision_id,
                    authority=active_authority,
                ),
                save=lambda write: self._objects.save_many((write,)),
                attempts=attempts,
            )


__all__ = ["ForeignAssetRegisterRepository"]
