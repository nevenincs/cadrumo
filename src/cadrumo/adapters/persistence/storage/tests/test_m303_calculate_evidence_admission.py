"""Calculate-operation admission of ordinary Modelo 303 evidence through real secure custody.

The executor authors filing evidence from the operator's answers and an attestation held in
encrypted attachment custody, so these checks run against the persistence adapters rather
than in the application package.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from cadrumo.adapters.persistence.profile.tests.taxpayer_persona_support import seed_modelo_ready_profile
from cadrumo.adapters.persistence.storage.attachment import AttachmentStore
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    bound_test_profile_record,
)
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.modelo import calculation_operation as definitions_module
from cadrumo.application.modelo.action_errors import (
    M303Exonerado390AttestationUnadmissibleError,
    M303FilingEvidenceError,
)
from cadrumo.application.modelo.calculate_input import WorkCalculateInputBundle
from cadrumo.application.modelo.calculation_action_ports import CalculationActionPorts, CalculationActionPortsFactory
from cadrumo.application.modelo.m303_exonerado_390_applicability_attestation import (
    M303Exonerado390ApplicabilityAttestationRequest,
    prepare_m303_exonerado_390_applicability_attestation,
    record_m303_exonerado_390_applicability_attestation,
)
from cadrumo.application.modelo.m303_filing_answer_contracts import ModeloWorkCalculateOrdinaryM303EvidenceRequestV2
from cadrumo.application.modelo.operation_shared import MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID
from cadrumo.application.modelo.work_calculation_contracts import (
    ModeloWorkCalculateRequest,
)
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.owner import OperationExecutorContext
from cadrumo.application.operator_actions.catalogue import lookup_action
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.application.user_profile.profile_record_repository import ProfileRecordRepository
from cadrumo.core.config import override_settings
from cadrumo.core.errors.error_codes import get_registered_error_code, resolve_error_message
from cadrumo.core.errors.hierarchy import CadrumoError
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.operations import OperationEffect
from cadrumo.core.operator_action_enums import ActionArgumentStatus, ActionConditionality
from cadrumo.core.period import Period
from cadrumo.domain.attachments.enums import AttachmentKind, AttachmentSource
from cadrumo.domain.attachments.m303_filing_evidence import (
    M303Exonerado390ApplicabilityAssertion,
    M303Exonerado390ApplicabilityAttestation,
    M303Exonerado390ApplicabilityProfileWitness,
)
from cadrumo.domain.attachments.service import AttachmentBytesContent, AttachmentIngestionRequest, add_attachment
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.modelos.work_unit import WorkUnit, WorkUnitCatalogue, derive_work_unit_id
from cadrumo.domain.user_profile.values import UserProfileFact
from cadrumo_client.contracts.access_refusals import AccessDenialCode

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_M303_BUCKET_ID = "3a1f0b2c-4d5e-4f60-8a71-92b3c4d5e6f7"
#: DP30301 Nota 4 asks the Modelo 390 exemption only in the last settlement period, so the attestation cases use 4T.
_M303_PERIOD = Period.from_year_and_code(2025, "4T")
_M303_CLOCK = datetime(2026, 1, 2, 10, tzinfo=UTC)
_M303_OBSERVED_AT = datetime.combine(_M303_PERIOD.end_date + timedelta(days=1), time(12), tzinfo=UTC)
_OUTSIDE_LAST_PERIOD = "modelo.work.calculate.m303_filing_evidence.exonerado_390_attestation_outside_last_period"


class _CalculateEvents:
    """Minimal executor event recorder; evidence stays in the typed writer call."""

    def __init__(self) -> None:
        self.phases: list[str] = []
        self.effects: list[OperationEffect] = []

    async def phase(self, phase_code: str) -> None:
        self.phases.append(phase_code)

    async def effect(self, effect: OperationEffect) -> None:
        self.effects.append(effect)


class _CalculateContext:
    """Narrow executor context containing the real pinned authority."""

    def __init__(self, operation: PinnedAuthorityOperation) -> None:
        self.authority_operation = operation
        self.events = _CalculateEvents()


def _calculate_context(operation: PinnedAuthorityOperation) -> OperationExecutorContext:
    """Project the exercised executor fields onto the full owner context protocol."""
    return cast(OperationExecutorContext, _CalculateContext(operation))


def _m303_work_unit(
    operation: PinnedAuthorityOperation,
    *,
    filing_year: int = 2025,
    period: Period = _M303_PERIOD,
    modelo: str = "303",
    bucket_id: str = _M303_BUCKET_ID,
) -> WorkUnit:
    snapshot = operation.snapshot(modelo, filing_year=filing_year, period=period.registry_token)
    return WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=bucket_id,
            modelo=modelo,
            filing_year=filing_year,
            period=period,
            revision_id=snapshot.revision.id,
        ),
        bucket_id=bucket_id,
        modelo=modelo,
        filing_year=filing_year,
        period=period,
        revision_id=snapshot.revision.id,
        name=f"{modelo}-{filing_year}-{period.registry_token}",
        created_at=_M303_CLOCK,
        updated_at=_M303_CLOCK,
    )


def _work_unit_read_ports(ports: object) -> CalculationActionPorts:
    """Present a work-unit-only stub as the bundle; the executor reads nothing else before admission."""
    return cast(CalculationActionPorts, ports)


def _calculation_ports_factory(work_unit: WorkUnit) -> CalculationActionPortsFactory:
    """Return the executor's exact work-unit read capability and no writer."""

    repository = SimpleNamespace(
        bucket_id=work_unit.bucket_id,
        load=lambda: WorkUnitCatalogue(work_units={work_unit.work_unit_id: work_unit}),
    )

    def build(
        *,
        bucket_id: str,
        operation: PinnedAuthorityOperation,
        profile_record: object | None = None,
        mutation_writer: Callable[[Callable[[], None]], None] | None = None,
    ) -> CalculationActionPorts:
        del bucket_id, operation, profile_record, mutation_writer
        return _work_unit_read_ports(SimpleNamespace(work_unit_repository=repository))

    return build


def _calculate_request(
    work_unit: WorkUnit,
    evidence: ModeloWorkCalculateOrdinaryM303EvidenceRequestV2 | None,
) -> OperationRequest[ModeloWorkCalculateRequest]:
    return OperationRequest(
        definition_id=MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
        subject_ref=work_unit.work_unit_id,
        payload=ModeloWorkCalculateRequest(
            work_unit_id=work_unit.work_unit_id,
            actor="operator",
            ordinary_m303_filing_evidence=evidence,
        ),
    )


def _m303_attestation_input(
    *,
    operation: PinnedAuthorityOperation,
    store: AttachmentStore,
) -> ModeloWorkCalculateOrdinaryM303EvidenceRequestV2:
    admission = record_m303_exonerado_390_applicability_attestation(
        prepare_m303_exonerado_390_applicability_attestation(
            bucket_id=_M303_BUCKET_ID,
            request=M303Exonerado390ApplicabilityAttestationRequest(
                filing_year=2025,
                period=_M303_PERIOD,
                asserted_value=M303Exonerado390ApplicabilityAssertion.NOT_APPLICABLE,
                observed_at=_M303_OBSERVED_AT,
            ),
            operation=operation,
            clock=lambda: _M303_CLOCK,
        ),
        actor="operator",
        store=store,
    )
    return ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(
        joint_return_elected=False,
        m303_exonerado_390_attachment_id=admission.attachment_id,
        m303_exonerado_390_sha256=admission.sha256,
    )


def _crafted_attestation(
    store: AttachmentStore,
    profiles: ProfileRecordRepository,
    *,
    value: M303Exonerado390ApplicabilityAssertion = M303Exonerado390ApplicabilityAssertion.NOT_APPLICABLE,
    kind: AttachmentKind = AttachmentKind.M303_EXONERADO_390_APPLICABILITY_ATTESTATION,
) -> ModeloWorkCalculateOrdinaryM303EvidenceRequestV2:
    """Ingest canonical attestation bytes under a deliberately chosen kind or assertion."""
    payload = M303Exonerado390ApplicabilityAttestation(
        schema_version=1,
        role="m303_exonerado_390_applicability",
        asserted_value=value,
        filing_year=2025,
        period=_M303_PERIOD,
        observed_at=_M303_OBSERVED_AT,
        profile_witness=M303Exonerado390ApplicabilityProfileWitness.from_profile_record(profiles.load(_M303_BUCKET_ID)),
    ).canonical_json_bytes()
    attachment = add_attachment(
        store,
        content=AttachmentBytesContent(data=payload),
        request=AttachmentIngestionRequest(
            kind=kind,
            source=AttachmentSource.INLINE,
            source_reference="m303-exonerado-390-applicability:2025:4T",
            mime_type="application/vnd.cadrumo.m303-exonerado-390-applicability+json",
            captured_at=_M303_CLOCK,
            bucket_id=_M303_BUCKET_ID,
            captured_by="operator",
            source_command="test:crafted-attestation",
        ),
    )
    return ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(
        joint_return_elected=False,
        m303_exonerado_390_attachment_id=attachment.attachment_id,
        m303_exonerado_390_sha256=attachment.sha256,
    )


def _unknown_digest(
    _store: AttachmentStore, _profiles: ProfileRecordRepository, _operation: PinnedAuthorityOperation
) -> ModeloWorkCalculateOrdinaryM303EvidenceRequestV2:
    return ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(
        joint_return_elected=False,
        m303_exonerado_390_attachment_id="e" * 64,
        m303_exonerado_390_sha256="e" * 64,
    )


def _wrong_role(
    store: AttachmentStore, profiles: ProfileRecordRepository, _operation: PinnedAuthorityOperation
) -> ModeloWorkCalculateOrdinaryM303EvidenceRequestV2:
    return _crafted_attestation(store, profiles, kind=AttachmentKind.METADATA_BLOB)


def _wrong_period(
    store: AttachmentStore, _profiles: ProfileRecordRepository, operation: PinnedAuthorityOperation
) -> ModeloWorkCalculateOrdinaryM303EvidenceRequestV2:
    admission = record_m303_exonerado_390_applicability_attestation(
        prepare_m303_exonerado_390_applicability_attestation(
            bucket_id=_M303_BUCKET_ID,
            request=M303Exonerado390ApplicabilityAttestationRequest(
                filing_year=2025,
                period=Period.from_year_and_code(2025, "12"),
                asserted_value=M303Exonerado390ApplicabilityAssertion.NOT_APPLICABLE,
                observed_at=_M303_OBSERVED_AT,
            ),
            operation=operation,
            clock=lambda: _M303_CLOCK,
        ),
        actor="operator",
        store=store,
    )
    return ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(
        joint_return_elected=False,
        m303_exonerado_390_attachment_id=admission.attachment_id,
        m303_exonerado_390_sha256=admission.sha256,
    )


def _stale_profile_witness(
    store: AttachmentStore, profiles: ProfileRecordRepository, operation: PinnedAuthorityOperation
) -> ModeloWorkCalculateOrdinaryM303EvidenceRequestV2:
    evidence = _m303_attestation_input(operation=operation, store=store)
    current = profiles.load(_M303_BUCKET_ID)
    profiles.apply_fact_changes(
        _M303_BUCKET_ID,
        facts=tuple(
            UserProfileFact(path=fact.path, value="Ana Maria") if fact.path == "identity.name" else fact
            for fact in current.facts
        ),
        expected_revision=current.record_revision,
        expected_content_digest=current.content_digest,
        event_type=BucketEventType.PROFILE_VALUES_UPDATED,
        event_payload={},
        now=current.updated_at + timedelta(minutes=1),
    )
    return evidence


def _conflicting_assertion(
    store: AttachmentStore, profiles: ProfileRecordRepository, operation: PinnedAuthorityOperation
) -> ModeloWorkCalculateOrdinaryM303EvidenceRequestV2:
    evidence = _m303_attestation_input(operation=operation, store=store)
    _crafted_attestation(store, profiles, value=M303Exonerado390ApplicabilityAssertion.APPLICABLE)
    return evidence


def _require_empty_caller_context(inputs: WorkCalculateInputBundle) -> None:
    """A never-calculated unit replays an empty, known caller context into the writer.

    The workspace Calculate action replays the current head's operator values,
    clears, detail rows and Modelo 210 selections; these units have no head, so
    every replayed channel is empty and the known (empty) operator layer is
    recorded.
    """
    assert inputs.record_operator_layer is True
    replayed = (
        inputs.casilla_inputs,
        inputs.text_casilla_inputs,
        inputs.binding_values,
        inputs.enum_binding_values,
        inputs.relation_values,
        inputs.detail_rows,
        inputs.cleared_casilla_ids,
        inputs.borrador_snapshot_id,
        inputs.m210_official_tipo_renta_code,
        inputs.m210_gross_income_source_mode,
    )
    assert all(value in (None, (), {}) for value in replayed), replayed


_EvidenceBuilder = Callable[
    [AttachmentStore, ProfileRecordRepository, PinnedAuthorityOperation],
    ModeloWorkCalculateOrdinaryM303EvidenceRequestV2,
]

_UNADMISSIBLE_EVIDENCE: dict[str, tuple[_EvidenceBuilder, type[CadrumoError]]] = {
    "unknown_digest": (_unknown_digest, M303Exonerado390AttestationUnadmissibleError),
    "wrong_role": (_wrong_role, M303Exonerado390AttestationUnadmissibleError),
    "wrong_period": (_wrong_period, M303Exonerado390AttestationUnadmissibleError),
    "stale_profile_witness": (_stale_profile_witness, M303Exonerado390AttestationUnadmissibleError),
    "conflicting_assertion": (_conflicting_assertion, M303Exonerado390AttestationUnadmissibleError),
}


def test_calculate_executor_refuses_missing_m303_evidence_without_entering_calculation(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """A missing ordinary envelope is a refusal, never an empty revision."""
    work_unit = _m303_work_unit(operation)
    executor = definitions_module.ModeloWorkCalculateExecutor(
        calculation_action_ports_factory=_calculation_ports_factory(work_unit),
        attachment_store_factory=lambda _bucket_id: pytest.fail(
            "missing M303 evidence must not open attachment custody"
        ),
    )
    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_M303_BUCKET_ID),
        pytest.raises(M303FilingEvidenceError) as raised,
    ):
        asyncio.run(executor.execute(_calculate_request(work_unit, None), _calculate_context(operation)))

    failure = raised.value.precondition_failure
    assert failure is not None
    assert failure.scenario_id == "modelo.work.calculate.m303_filing_evidence.joint_return_unanswered"
    # The refusal names the unanswered question and the calculation that takes it.
    verdict = failure.verdict
    assert verdict.action is not None
    assert lookup_action(verdict.action.action_id).target_command_key == "modelo.work.calculate"
    assert verdict.missing_argument_names == ("joint_return_elected",)
    assert verdict.conditionality is ActionConditionality.REQUIRES_ARGUMENTS
    resolved = {
        binding.argument_name: binding.value
        for binding in verdict.argument_bindings
        if binding.status is ActionArgumentStatus.RESOLVED
    }
    assert resolved == {"work_unit_id": work_unit.work_unit_id}
    # The sentence names the request member that takes the answer, never an option of one frontend.
    for language in OutputLanguage:
        with override_settings(cadrumo_output_language=language):
            sentence = resolve_error_message(raised.value, get_registered_error_code(raised.value))
        assert "ordinary_m303_filing_evidence.joint_return_elected" in sentence
        assert "--" not in sentence


def test_calculate_executor_refuses_mismatched_m303_attachment_pair_before_calculation(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """The split public attachment coordinates must still name one admitted object."""
    work_unit = _m303_work_unit(operation)
    evidence_input = ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(
        joint_return_elected=False,
        m303_exonerado_390_attachment_id="b" * 64,
        m303_exonerado_390_sha256="c" * 64,
    )
    executor = definitions_module.ModeloWorkCalculateExecutor(
        calculation_action_ports_factory=_calculation_ports_factory(work_unit),
        attachment_store_factory=lambda _bucket_id: pytest.fail("mismatched pair must not open attachment custody"),
    )
    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_M303_BUCKET_ID),
        pytest.raises(M303Exonerado390AttestationUnadmissibleError),
    ):
        asyncio.run(executor.execute(_calculate_request(work_unit, evidence_input), _calculate_context(operation)))


@pytest.mark.parametrize("case", sorted(_UNADMISSIBLE_EVIDENCE))
def test_calculate_executor_refuses_unadmissible_attestations_before_any_revision(
    case: str,
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """Custody, role, coordinate, freshness and conflict defects refuse before the revision writer."""
    build_evidence, expected_error = _UNADMISSIBLE_EVIDENCE[case]
    work_unit = _m303_work_unit(operation)
    context = _CalculateContext(operation)
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_M303_BUCKET_ID):
        seed_modelo_ready_profile(bucket_id=_M303_BUCKET_ID, at=_M303_CLOCK)
        with bound_test_profile_record(_M303_BUCKET_ID) as profiles:
            store = AttachmentStore()
            evidence_input = build_evidence(store, profiles, operation)
            executor = definitions_module.ModeloWorkCalculateExecutor(
                calculation_action_ports_factory=_calculation_ports_factory(work_unit),
                attachment_store_factory=lambda _bucket_id: store,
            )
            with pytest.raises(expected_error):
                asyncio.run(
                    executor.execute(
                        _calculate_request(work_unit, evidence_input),
                        cast(OperationExecutorContext, context),
                    )
                )

    assert OperationEffect.UPDATED not in context.events.effects


def test_calculate_executor_refuses_evidence_admitted_under_another_profile_bucket(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """A work unit outside the active profile bucket is refused before any attachment custody opens."""
    foreign_bucket_id = "9b2e0c1d-5f6a-4b70-9c81-a2b3c4d5e6f8"
    work_unit = _m303_work_unit(operation, bucket_id=foreign_bucket_id)
    opened: list[str] = []
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_M303_BUCKET_ID):
        seed_modelo_ready_profile(bucket_id=_M303_BUCKET_ID, at=_M303_CLOCK)
        with bound_test_profile_record(_M303_BUCKET_ID):
            store = AttachmentStore()
            evidence_input = _m303_attestation_input(operation=operation, store=store)

            def open_store(bucket_id: str) -> AttachmentStore:
                opened.append(bucket_id)
                return store

            executor = definitions_module.ModeloWorkCalculateExecutor(
                calculation_action_ports_factory=_calculation_ports_factory(work_unit),
                attachment_store_factory=open_store,
            )
            with pytest.raises(ProfileAccessRefusedError) as refused:
                asyncio.run(
                    executor.execute(_calculate_request(work_unit, evidence_input), _calculate_context(operation))
                )

    assert refused.value.reason is AccessDenialCode.PROFILE_MISMATCH
    assert opened == []


def test_calculate_executor_refuses_ordinary_evidence_outside_its_filing_context(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """The executor derives the period from the work unit; a month before 12 refuses a supplied attestation."""
    work_unit = _m303_work_unit(
        operation,
        filing_year=2025,
        period=Period.from_year_and_code(2025, "01"),
    )
    evidence_input = ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(
        joint_return_elected=False,
        m303_exonerado_390_attachment_id="b" * 64,
        m303_exonerado_390_sha256="b" * 64,
    )
    executor = definitions_module.ModeloWorkCalculateExecutor(
        calculation_action_ports_factory=_calculation_ports_factory(work_unit),
        attachment_store_factory=lambda _bucket_id: AttachmentStore(),
    )
    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_M303_BUCKET_ID),
        pytest.raises(M303FilingEvidenceError) as raised,
    ):
        asyncio.run(executor.execute(_calculate_request(work_unit, evidence_input), _calculate_context(operation)))

    assert raised.value.precondition_failure is not None
    assert raised.value.precondition_failure.scenario_id == _OUTSIDE_LAST_PERIOD


def test_calculate_executor_refuses_m303_evidence_for_another_modelo_before_calculation(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """An ordinary M303 envelope has no meaning for another modelo's revision."""
    work_unit = _m303_work_unit(operation, modelo="131")
    evidence_input = ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(
        joint_return_elected=False,
        m303_exonerado_390_attachment_id="b" * 64,
        m303_exonerado_390_sha256="b" * 64,
    )
    executor = definitions_module.ModeloWorkCalculateExecutor(
        calculation_action_ports_factory=_calculation_ports_factory(work_unit),
        attachment_store_factory=lambda _bucket_id: pytest.fail("non-M303 evidence must not open attachment custody"),
    )
    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_M303_BUCKET_ID),
        pytest.raises(M303FilingEvidenceError) as raised,
    ):
        asyncio.run(executor.execute(_calculate_request(work_unit, evidence_input), _calculate_context(operation)))

    assert raised.value.precondition_failure is not None
    assert (
        raised.value.precondition_failure.scenario_id == "modelo.work.calculate.m303_filing_evidence.unsupported_modelo"
    )


def test_calculation_preparation_authors_a_period_before_the_last_from_the_joint_return_answer_alone(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """1T asks only the joint-return election, and an uncalculated unit replays an empty, known context."""
    first_quarter = Period.from_year_and_code(2025, "1T")
    work_unit = _m303_work_unit(operation, period=first_quarter)
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_M303_BUCKET_ID):
        seed_modelo_ready_profile(bucket_id=_M303_BUCKET_ID, at=_M303_CLOCK)
        with bound_test_profile_record(_M303_BUCKET_ID):
            prepared = asyncio.run(
                definitions_module.prepare_modelo_work_calculation(
                    _calculate_request(
                        work_unit,
                        ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(joint_return_elected=True),
                    ).payload,
                    operation=operation,
                    calculation_action_ports_factory=_calculation_ports_factory(work_unit),
                    attachment_store_factory=lambda _bucket_id: AttachmentStore(),
                )
            )

    _require_empty_caller_context(prepared.inputs)
    authored = prepared.inputs.filing_instance_evidence
    assert authored is not None
    assert authored.m303.period == first_quarter
    assert authored.m303.joint_return_elected is True
    assert authored.m303.exonerado_390 is None
    assert authored.m303.annual_volume_nonzero is None


def test_calculate_executor_refuses_the_last_period_without_an_attestation(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """4T asks the exemption, so the joint-return answer alone is refused before the revision writer."""
    work_unit = _m303_work_unit(operation)
    executor = definitions_module.ModeloWorkCalculateExecutor(
        calculation_action_ports_factory=_calculation_ports_factory(work_unit),
        attachment_store_factory=lambda _bucket_id: AttachmentStore(),
    )
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_M303_BUCKET_ID):
        seed_modelo_ready_profile(bucket_id=_M303_BUCKET_ID, at=_M303_CLOCK)
        with bound_test_profile_record(_M303_BUCKET_ID), pytest.raises(M303FilingEvidenceError) as raised:
            asyncio.run(
                executor.execute(
                    _calculate_request(
                        work_unit,
                        ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(joint_return_elected=False),
                    ),
                    _calculate_context(operation),
                )
            )

    assert raised.value.precondition_failure is not None
    assert (
        raised.value.precondition_failure.scenario_id
        == "modelo.work.calculate.m303_filing_evidence.exonerado_390_attestation_missing"
    )
