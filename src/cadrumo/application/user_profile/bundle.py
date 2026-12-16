"""Portable profile-bundle serialisation and payload validation.

This module composes
:class:`~cadrumo.domain.user_profile.portable_export.UserProfilePortableExport` payloads at
the application boundary. A v3 bundle contains the profile record plus
the four bucket-local history categories that must move with it: work
units, ledger transactions, calculation revisions, and filing records.
The v3 shape additionally carries the generic secure-object custody
schema and coverage manifest, default-empty until the transport-aware
phases populate them.
The ledger category is the explicit walk of every stored
:class:`~cadrumo.domain.transactions.models.Transaction`, read a page at a
time through its application-owned repository port.

Bundles carry typed domain-model payloads, not encrypted blobs, key
material, or raw secure-storage rows. Export reads domain records from
their owning repositories.

The serializer stamps the current bundle version on every exported payload.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ...core.storage_taxonomy import StorageCustodyProfile
from ...domain.transactions.ledger_walk import walk_transactions

__all__ = [
    "serialize_profile_bundle",
]

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.calculations.registry.authority_artifact import ProfileDecodeContext
    from ...domain.user_profile.portable_export import UserProfilePortableExport

#: Current bundle write version. Every export stamps this.
BUNDLE_SCHEMA_VERSION: Final[int] = 3

# ---------------------------------------------------------------------------
# Serialiser
# ---------------------------------------------------------------------------


def serialize_profile_bundle(
    *,
    bucket_id: str,
    custody_profile: StorageCustodyProfile | str = StorageCustodyProfile.STRUCTURED,
    profile_decode_context: ProfileDecodeContext,
    authority_operation: PinnedAuthorityOperation,
) -> UserProfilePortableExport:
    """Build a v3 :class:`~cadrumo.domain.user_profile.portable_export.UserProfilePortableExport`.

    Reads the profile record and all four financial-history categories
    from ``bucket_id``'s encrypted repositories and assembles them into
    one portable payload. The caller is responsible for ensuring a live
    bucket session is active for ``bucket_id``.

    Args:
        bucket_id: Profile bucket whose domain repositories are exported.
        custody_profile: Secure-object custody scope to apply, as a
            :class:`~cadrumo.core.storage_taxonomy.StorageCustodyProfile`
            or one of its string values.
        profile_decode_context: Decode context supplied by the enclosing
            pinned authority operation for the encrypted profile rows.
        authority_operation: Held authority pin used to bind profile calculation reads.

    The bundle carries only decrypted pydantic domain-model payloads
    (no encrypted envelopes or key material). The recipient re-encrypts
    each object under its own bucket data-encryption key through the
    standard repository save paths on import.
    """
    from ...domain.calculations.registry.governed_fact_boundary import load_governed_model
    from ...domain.user_profile.portable_export import UserProfilePortableExport
    from ...domain.user_profile.values import profile_context_extra
    from ..ledger.transaction_repository import transaction_catalogue_repository
    from ..modelo.calculation_repository import calculation_revision_catalogue_repository
    from ..modelo.filing_repository import modelo_record_catalogue_repository
    from ..modelo.work_unit_repository import work_unit_catalogue_repository
    from .custody_carry import build_secure_object_custody_payload, normalize_storage_custody_profile
    from .profile_record_repository import ProfileRecordRepository

    record = ProfileRecordRepository.for_current_session(
        bucket_id,
        profile_decode_context=profile_decode_context,
    ).load(bucket_id)

    work_unit_catalogue = work_unit_catalogue_repository(bucket_id=bucket_id).load()
    work_units = tuple(work_unit_catalogue.values())

    # The portable export carries every row, so the rows are taken from the walk's pages as they
    # come rather than first gathered into a catalogue.
    ledger_transactions = tuple(
        walk_transactions(transaction_catalogue_repository(bucket_id=bucket_id), operation=authority_operation)
    )

    revision_catalogue = calculation_revision_catalogue_repository(
        bucket_id=bucket_id, operation=authority_operation
    ).load(operation=authority_operation)
    calculation_revisions = tuple(revision_catalogue.values())

    filing_catalogue = modelo_record_catalogue_repository(bucket_id=bucket_id).load(operation=authority_operation)
    filing_records = tuple(filing_catalogue.values())

    carried_objects, coverage_manifest = build_secure_object_custody_payload(
        bucket_id=bucket_id,
        custody_profile=normalize_storage_custody_profile(custody_profile),
        profile_decode_context=profile_decode_context,
        operation=authority_operation,
    )

    # The profile record validates only against its pinned schema, so the
    # bundle is built through the same decode context that loaded it.
    return load_governed_model(
        UserProfilePortableExport,
        {
            "bundle_schema_version": BUNDLE_SCHEMA_VERSION,
            "profile": record,
            "work_units": work_units,
            "ledger_transactions": ledger_transactions,
            "calculation_revisions": calculation_revisions,
            "filing_records": filing_records,
            "carried_objects": carried_objects,
            "coverage_manifest": coverage_manifest,
        },
        authority=authority_operation,
        extra_context=profile_context_extra(profile_decode_context),
    )
