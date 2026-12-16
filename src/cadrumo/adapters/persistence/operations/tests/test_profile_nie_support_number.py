"""A NIE's número de soporte and a DNI's validity date are set, read back and refused through the profile field mutation."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository
from cadrumo.adapters.persistence.operations.lease import OperationLeaseFilesystemRepository
from cadrumo.adapters.persistence.operations.secure_references import (
    OperationSecureReferenceRepository,
    operation_secure_reference_repository,
)
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root
from cadrumo.application.operations.error_detail import OperationErrorDetailV1
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.persistence.journal import OperationPersistedSnapshot
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.operations.supervisor import OperationSupervisor
from cadrumo.application.user_profile.custody_ports import profile_custody_secure_object_repository
from cadrumo.application.user_profile.login_session import authenticate_profile_for_invocation
from cadrumo.application.user_profile.operations import (
    USER_PROFILE_OPERATION_DEFINITIONS,
    build_user_profile_operation_registrations,
)
from cadrumo.application.user_profile.overview import build_profile_overview
from cadrumo.application.user_profile.profile_operation_contracts import (
    PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID,
    ProfileFieldMutationOperationRequest,
)
from cadrumo.application.user_profile.profile_record_repository import ProfileRecordRepository
from cadrumo.application.user_profile.projections import record_to_path_values
from cadrumo.application.user_profile.registration import register_profile_with_credentials
from cadrumo.core.i18n.render import tr
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.published_authority import published_supported_filing_years

from .supervision_support import run_to_settlement

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_PASSWORD = "nie-support-number-passphrase"  # noqa: S105 - isolated test credential
_SUPPORT = "auth.numero_soporte"
_VALIDITY = "auth.fecha_validez"
_FILING_YEARS = published_supported_filing_years()
assert _FILING_YEARS is not None
#: A document validity date some years past the newest supported filing year.
_VALIDITY_DATE = date(max(_FILING_YEARS.years) + 4, 1, 1).isoformat()
_TAX_ID = "identity.tax_id"
_NIE = "X1234567L"
"""A synthetic checksum-valid NIE."""
_DNI = "12345678Z"
"""A synthetic checksum-valid DNI."""


def _profile() -> UUID:
    with bundled_indexed_authority().operation() as authority:
        created = register_profile_with_credentials(
            label="NIE support number",
            passphrase=_PASSWORD,
            profile_create_context=authority.profile_create_context(),
            profile_decode_context=authority.profile_decode_context(),
            authority=pinned_operation_for_tests(),
        )
        authenticate_profile_for_invocation(
            name=created.profile_id,
            passphrase_callback=lambda: _PASSWORD,
            profile_decode_context=authority.profile_decode_context(),
        )
    return UUID(created.profile_id)


def _supervisor(
    root: Path, objects: SecureObjectRepository, authority: PinnedAuthorityOperation
) -> tuple[OperationSupervisor, OperationSecureReferenceRepository]:
    journal = OperationJournalRepository(storage_root=root)
    operands = operation_secure_reference_repository(objects=objects)
    supervisor = OperationSupervisor(
        authority_operation=authority,
        registry=OperationRegistry(
            definitions=USER_PROFILE_OPERATION_DEFINITIONS,
            public_registrations=build_user_profile_operation_registrations(USER_PROFILE_OPERATION_DEFINITIONS),
        ),
        journal=journal,
        event_stream=journal,
        leases=OperationLeaseFilesystemRepository(storage_root=root),
        operands=operands,
        owner_id="a" * 64,
        lease_token_factory=lambda: "b" * 64,
        clock=lambda: datetime.now(UTC),
        lease_duration=timedelta(minutes=6),
    )
    return supervisor, operands


def _current(profile_id: UUID, authority: PinnedAuthorityOperation):
    return ProfileRecordRepository.for_current_session(
        profile_id, profile_decode_context=authority.profile_decode_context()
    ).load(profile_id)


class _Door:
    """The registered field mutation, sent under the revision the profile holds now."""

    def __init__(self, profile_id: UUID, supervisor: OperationSupervisor, authority: PinnedAuthorityOperation) -> None:
        self._profile_id = profile_id
        self._supervisor = supervisor
        self._authority = authority
        self._sent = 0

    def write(self, path: str, value: str) -> OperationPersistedSnapshot:
        before = _current(self._profile_id, self._authority)
        self._sent += 1
        request = OperationRequest(
            definition_id=PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID,
            subject_ref=f"profile:{self._profile_id}",
            payload=ProfileFieldMutationOperationRequest(
                profile_id=self._profile_id,
                expected_revision=before.record_revision,
                expected_content_digest=before.content_digest,
                path=path,
                value=value,
            ),
        )

        async def settle() -> OperationPersistedSnapshot:
            created = await self._supervisor.submit(request, operation_id=f"{self._sent:x}" * 64)
            return await run_to_settlement(self._supervisor, created)

        return asyncio.run(settle())


def _refusal(
    snapshot: OperationPersistedSnapshot, operands: OperationSecureReferenceRepository
) -> OperationErrorDetailV1:
    assert snapshot.terminal_condition is OperationTerminalCondition.REFUSED
    assert snapshot.effect is OperationEffect.NONE
    receipt = snapshot.terminal_receipt
    assert receipt is not None
    assert receipt.error_detail_ref is not None
    return asyncio.run(operands.resolve(receipt.error_detail_ref, OperationErrorDetailV1))


def test_a_nie_holder_sets_reads_back_and_is_refused_a_malformed_support_number(tmp_path: Path) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _profile()
        with (
            bundled_indexed_authority().operation() as authority,
            profile_custody_secure_object_repository(profile_id=profile_id, dek=b"", root=root) as objects,
        ):
            assert isinstance(objects, SecureObjectRepository)
            supervisor, operands = _supervisor(root, objects, authority)
            door = _Door(profile_id, supervisor, authority)
            assert door.write(_TAX_ID, _NIE).terminal_condition is OperationTerminalCondition.SUCCEEDED

            # The overview offers the field to a NIE holder, with the format it takes as its help.
            overview = build_profile_overview(
                _current(profile_id, authority), schema=authority.profile_schema(), authority=authority
            )
            offered = {view.path: view for section in overview.sections for view in section.fields}
            assert offered[_SUPPORT].help == (tr("profile.schema.field.auth.numero_soporte.format"),)

            for value, normalized in (("E235566", "E00235566"), ("C1234567", "C01234567")):
                saved = door.write(_SUPPORT, value)
                assert saved.terminal_condition is OperationTerminalCondition.SUCCEEDED
                assert record_to_path_values(_current(profile_id, authority))[_SUPPORT] == normalized

            for malformed in ("235566", "IXESPE00000019", "e00000018", "E123456789"):
                before = _current(profile_id, authority)
                detail = _refusal(door.write(_SUPPORT, malformed), operands)
                assert detail.message_key == "application.user_profile.errors.profile_value_format"
                context = detail.context_mapping()
                assert context["format"] == tr("profile.schema.field.auth.numero_soporte.format")
                assert malformed not in str(detail.model_dump())
                after = _current(profile_id, authority)
                assert after.content_digest == before.content_digest
                assert record_to_path_values(after)[_SUPPORT] == "C01234567"


def test_a_dni_holder_is_not_offered_nor_admitted_a_support_number(tmp_path: Path) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _profile()
        with (
            bundled_indexed_authority().operation() as authority,
            profile_custody_secure_object_repository(profile_id=profile_id, dek=b"", root=root) as objects,
        ):
            assert isinstance(objects, SecureObjectRepository)
            supervisor, operands = _supervisor(root, objects, authority)
            door = _Door(profile_id, supervisor, authority)
            # While the tax identifier is unstated, which document the taxpayer holds is undecided.
            unstated = build_profile_overview(
                _current(profile_id, authority), schema=authority.profile_schema(), authority=authority
            )
            assert _SUPPORT in {view.path for section in unstated.sections for view in section.fields}

            assert door.write(_TAX_ID, _DNI).terminal_condition is OperationTerminalCondition.SUCCEEDED
            overview = build_profile_overview(
                _current(profile_id, authority), schema=authority.profile_schema(), authority=authority
            )
            offered = {view.path for section in overview.sections for view in section.fields}
            assert _SUPPORT not in offered
            # The DNI holder's own contraste stays offered.
            assert _VALIDITY in offered

            before = _current(profile_id, authority)
            detail = _refusal(door.write(_SUPPORT, "E00235566"), operands)
            assert detail.message_key == "application.user_profile.errors.profile_field_identity_document"
            assert _current(profile_id, authority).content_digest == before.content_digest
            assert _SUPPORT not in record_to_path_values(_current(profile_id, authority))


def test_a_support_number_stored_for_a_nie_blocks_turning_the_tax_id_into_a_dni(tmp_path: Path) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _profile()
        with (
            bundled_indexed_authority().operation() as authority,
            profile_custody_secure_object_repository(profile_id=profile_id, dek=b"", root=root) as objects,
        ):
            assert isinstance(objects, SecureObjectRepository)
            supervisor, operands = _supervisor(root, objects, authority)
            door = _Door(profile_id, supervisor, authority)
            assert door.write(_TAX_ID, _NIE).terminal_condition is OperationTerminalCondition.SUCCEEDED
            assert door.write(_SUPPORT, "E00235566").terminal_condition is OperationTerminalCondition.SUCCEEDED
            detail = _refusal(door.write(_TAX_ID, _DNI), operands)
            assert detail.message_key == "application.user_profile.errors.profile_field_identity_document"
            assert record_to_path_values(_current(profile_id, authority))[_TAX_ID] == _NIE


def test_a_nie_holder_is_not_offered_nor_admitted_a_dni_validity_date(tmp_path: Path) -> None:
    """The validity date is a DNI's contraste, as the support number is a NIE's."""
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _profile()
        with (
            bundled_indexed_authority().operation() as authority,
            profile_custody_secure_object_repository(profile_id=profile_id, dek=b"", root=root) as objects,
        ):
            assert isinstance(objects, SecureObjectRepository)
            supervisor, operands = _supervisor(root, objects, authority)
            door = _Door(profile_id, supervisor, authority)
            unstated = build_profile_overview(
                _current(profile_id, authority), schema=authority.profile_schema(), authority=authority
            )
            assert _VALIDITY in {view.path for section in unstated.sections for view in section.fields}

            assert door.write(_TAX_ID, _NIE).terminal_condition is OperationTerminalCondition.SUCCEEDED
            overview = build_profile_overview(
                _current(profile_id, authority), schema=authority.profile_schema(), authority=authority
            )
            offered = {view.path for section in overview.sections for view in section.fields}
            assert _VALIDITY not in offered
            assert _SUPPORT in offered

            before = _current(profile_id, authority)
            detail = _refusal(door.write(_VALIDITY, _VALIDITY_DATE), operands)
            assert detail.message_key == "application.user_profile.errors.profile_field_identity_document"
            assert _current(profile_id, authority).content_digest == before.content_digest
            assert _VALIDITY not in record_to_path_values(_current(profile_id, authority))


def test_a_validity_date_stored_for_a_dni_blocks_turning_the_tax_id_into_a_nie(tmp_path: Path) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _profile()
        with (
            bundled_indexed_authority().operation() as authority,
            profile_custody_secure_object_repository(profile_id=profile_id, dek=b"", root=root) as objects,
        ):
            assert isinstance(objects, SecureObjectRepository)
            supervisor, operands = _supervisor(root, objects, authority)
            door = _Door(profile_id, supervisor, authority)
            assert door.write(_TAX_ID, _DNI).terminal_condition is OperationTerminalCondition.SUCCEEDED
            assert door.write(_VALIDITY, _VALIDITY_DATE).terminal_condition is OperationTerminalCondition.SUCCEEDED
            detail = _refusal(door.write(_TAX_ID, _NIE), operands)
            assert detail.message_key == "application.user_profile.errors.profile_field_identity_document"
            assert record_to_path_values(_current(profile_id, authority))[_TAX_ID] == _DNI
