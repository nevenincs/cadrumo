"""A profile field edit is judged by the question that asks the field before anything is written.

The window's one-field edit went straight to the fact writer, which judges
only the schema's declared type. A NIF with a wrong check letter and a label
typed where a closed-vocabulary token belongs were stored, and every later
read that projects the taxpayer failed. The registered edit now refuses them
with a typed reason that names the field and never quotes the value, writes
nothing, and still stores what the question admits in its canonical form.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository
from cadrumo.adapters.persistence.operations.lease import OperationLeaseFilesystemRepository
from cadrumo.adapters.persistence.operations.secure_references import operation_secure_reference_repository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root
from cadrumo.application.operations.error_detail import OperationErrorDetailV1
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.operations.supervisor import OperationSupervisor
from cadrumo.application.user_profile.custody_ports import profile_custody_secure_object_repository
from cadrumo.application.user_profile.fact_reading import ProfileFieldValueRefusalKind
from cadrumo.application.user_profile.login_session import authenticate_profile_for_invocation
from cadrumo.application.user_profile.operations import (
    USER_PROFILE_OPERATION_DEFINITIONS,
    build_user_profile_operation_registrations,
)
from cadrumo.application.user_profile.profile_operation_contracts import (
    PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID,
    ProfileFieldMutationOperationRequest,
)
from cadrumo.application.user_profile.profile_record_repository import ProfileRecordRepository
from cadrumo.application.user_profile.projections import record_to_path_values
from cadrumo.application.user_profile.registration import register_profile_with_credentials
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority

from .supervision_support import run_to_settlement

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_PROFILE_CREDENTIAL = "registered-profile-field-value-passphrase"
_TAX_ID_PATH = "identity.tax_id"
_CATEGORIES_PATH = "taxpayer_type.irpf_income_categories"
# Synthetic identifiers: 12345678 mod 23 selects Z, so A is a wrong check letter.
_WRONG_CHECK_LETTER_NIF = "12345678A"
_VALID_NIF = "12345678Z"


def _register_profile() -> UUID:
    with bundled_indexed_authority().operation() as authority:
        registered = register_profile_with_credentials(
            label="Field value refusal",
            passphrase=_PROFILE_CREDENTIAL,
            profile_create_context=authority.profile_create_context(),
            profile_decode_context=authority.profile_decode_context(),
            authority=pinned_operation_for_tests(),
        )
        authenticate_profile_for_invocation(
            name=registered.profile_id,
            passphrase_callback=lambda: _PROFILE_CREDENTIAL,
            profile_decode_context=authority.profile_decode_context(),
        )
    return UUID(registered.profile_id)


def _supervisor(
    root: Path, *, objects: SecureObjectRepository, authority: PinnedAuthorityOperation
) -> OperationSupervisor:
    journal = OperationJournalRepository(storage_root=root)
    return OperationSupervisor(
        authority_operation=authority,
        registry=OperationRegistry(
            definitions=USER_PROFILE_OPERATION_DEFINITIONS,
            public_registrations=build_user_profile_operation_registrations(USER_PROFILE_OPERATION_DEFINITIONS),
        ),
        journal=journal,
        event_stream=journal,
        leases=OperationLeaseFilesystemRepository(storage_root=root),
        operands=operation_secure_reference_repository(objects=objects),
        owner_id="1" * 64,
        lease_token_factory=lambda: "2" * 64,
        clock=lambda: datetime.now(UTC),
        lease_duration=timedelta(minutes=6),
    )


def test_a_field_edit_refuses_what_its_question_refuses_and_stores_what_it_admits(tmp_path: Path) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _register_profile()
        with bundled_indexed_authority().operation() as authority:
            repository = ProfileRecordRepository.for_current_session(
                profile_id, profile_decode_context=authority.profile_decode_context()
            )
            with profile_custody_secure_object_repository(profile_id=profile_id, dek=b"", root=root) as objects:
                assert isinstance(objects, SecureObjectRepository)
                supervisor = _supervisor(root, objects=objects, authority=authority)

                async def edit(path: str, value: str, operation_id: str):
                    current = repository.load(profile_id)
                    request = OperationRequest(
                        definition_id=PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID,
                        subject_ref=f"profile:{profile_id}",
                        payload=ProfileFieldMutationOperationRequest(
                            profile_id=profile_id,
                            expected_revision=current.record_revision,
                            expected_content_digest=current.content_digest,
                            path=path,
                            value=value,
                        ),
                    )
                    submitted = await supervisor.submit(request, operation_id=operation_id)
                    return await run_to_settlement(supervisor, submitted)

                async def exercise() -> None:
                    before = repository.load(profile_id)
                    for operation, (path, value) in enumerate(
                        ((_TAX_ID_PATH, _WRONG_CHECK_LETTER_NIF), (_CATEGORIES_PATH, "Actividad económica")),
                        start=1,
                    ):
                        refused = await edit(path, value, f"{operation:x}" * 64)
                        assert refused.terminal_condition is OperationTerminalCondition.REFUSED
                        assert refused.effect is OperationEffect.NONE
                        assert refused.terminal_receipt is not None
                        assert refused.terminal_receipt.refusal_ref == "REFUSED_PROFILE_FIELD_VALUE"
                    unchanged = repository.load(profile_id)
                    assert unchanged.record_revision == before.record_revision
                    assert unchanged.content_digest == before.content_digest

                    stored_nif = await edit(_TAX_ID_PATH, _VALID_NIF, "a" * 64)
                    assert stored_nif.terminal_condition is OperationTerminalCondition.SUCCEEDED
                    stored_categories = await edit(_CATEGORIES_PATH, "trabajo, actividad_economica", "b" * 64)
                    assert stored_categories.terminal_condition is OperationTerminalCondition.SUCCEEDED
                    values = record_to_path_values(repository.load(profile_id))
                    assert values[_TAX_ID_PATH] == _VALID_NIF
                    assert values[_CATEGORIES_PATH] == "actividad_economica,trabajo"

                asyncio.run(exercise())


_GOVERNED_ROW_PATHS = (
    ("renta_family.descendiente.0.discapacidad", "50"),
    ("renta_family.ascendiente.0.convivientes", "2"),
    ("irpf.plantilla_media.0.average_workforce", "3"),
    ("renta_family.descendientes_count", "1"),
)


def test_a_field_edit_refuses_a_path_its_section_row_door_owns_and_still_stores_an_ordinary_field(
    tmp_path: Path,
) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _register_profile()
        with bundled_indexed_authority().operation() as authority:
            repository = ProfileRecordRepository.for_current_session(
                profile_id, profile_decode_context=authority.profile_decode_context()
            )
            with profile_custody_secure_object_repository(profile_id=profile_id, dek=b"", root=root) as objects:
                assert isinstance(objects, SecureObjectRepository)
                supervisor = _supervisor(root, objects=objects, authority=authority)
                operands = operation_secure_reference_repository(objects=objects)

                async def edit(path: str, value: str, operation_id: str):
                    current = repository.load(profile_id)
                    request = OperationRequest(
                        definition_id=PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID,
                        subject_ref=f"profile:{profile_id}",
                        payload=ProfileFieldMutationOperationRequest(
                            profile_id=profile_id,
                            expected_revision=current.record_revision,
                            expected_content_digest=current.content_digest,
                            path=path,
                            value=value,
                        ),
                    )
                    submitted = await supervisor.submit(request, operation_id=operation_id)
                    return await run_to_settlement(supervisor, submitted)

                async def exercise() -> None:
                    before = repository.load(profile_id)
                    for operation, (path, value) in enumerate(_GOVERNED_ROW_PATHS, start=1):
                        refused = await edit(path, value, f"{operation:x}" * 64)
                        assert refused.terminal_condition is OperationTerminalCondition.REFUSED
                        assert refused.effect is OperationEffect.NONE
                        receipt = refused.terminal_receipt
                        assert receipt is not None
                        assert receipt.refusal_ref == "REFUSED_PROFILE_FIELD_VALUE"
                        assert receipt.error_detail_ref is not None
                        detail = await operands.resolve(receipt.error_detail_ref, OperationErrorDetailV1)
                        context = {entry.key: entry.value for entry in detail.context}
                        assert context["refusal"] == ProfileFieldValueRefusalKind.GOVERNED_ROW.value
                        assert context["door"]
                        assert detail.refusal_words is not None
                        assert value not in detail.refusal_words
                    unchanged = repository.load(profile_id)
                    assert unchanged.record_revision == before.record_revision
                    assert unchanged.content_digest == before.content_digest

                    stored = await edit(_TAX_ID_PATH, _VALID_NIF, "a" * 64)
                    assert stored.terminal_condition is OperationTerminalCondition.SUCCEEDED
                    assert record_to_path_values(repository.load(profile_id))[_TAX_ID_PATH] == _VALID_NIF

                asyncio.run(exercise())
