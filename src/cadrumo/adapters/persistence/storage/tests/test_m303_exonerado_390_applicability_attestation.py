"""Real encrypted-custody regression for ordinary Modelo 390 applicability evidence."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from pydantic import BaseModel

from cadrumo.adapters.persistence.profile.tests.taxpayer_persona_support import seed_modelo_ready_profile
from cadrumo.application.modelo.action_errors import (
    M303Exonerado390AttestationUnadmissibleError,
    M303FilingEvidenceError,
)
from cadrumo.application.modelo.m303_attestation_operation import (
    MODELO_WORK_M303_ATTESTATION_OPERATION_DEFINITION_ID,
    ModeloWorkM303AttestationExecutor,
    ModeloWorkM303AttestationPublicResultV2,
    ModeloWorkM303AttestationRequest,
)
from cadrumo.application.modelo.m303_exonerado_390_applicability_attestation import (
    M303Exonerado390ApplicabilityAttestationRequest,
    m303_exonerado_390_filing_evidence_reference,
    prepare_m303_exonerado_390_applicability_attestation,
    record_m303_exonerado_390_applicability_attestation,
    resolve_m303_exonerado_390_not_applicable_attestation,
)
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.owner import OperationExecutorContext
from cadrumo.application.operations.public_period import PublicPeriod
from cadrumo.core.operations import OperationEffect, profile_operation_subject
from cadrumo.domain.attachments.enums import AttachmentKind, AttachmentSource
from cadrumo.domain.attachments.m303_filing_evidence import (
    M303Exonerado390ApplicabilityAssertion,
    M303Exonerado390ApplicabilityAttestation,
    M303Exonerado390ApplicabilityProfileWitness,
)
from cadrumo.domain.attachments.service import AttachmentBytesContent, AttachmentIngestionRequest, add_attachment
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.user_profile.values import UserProfileFact

from .....core.period import Period
from ..attachment import AttachmentStore
from .profile_capsule_runtime import bound_test_profile_record
from .secure_sql import isolated_runtime_profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_BUCKET_ID = "3a1f0b2c-4d5e-4f60-8a71-92b3c4d5e6f7"
_CAPTURED_AT = datetime(2026, 1, 2, 10, tzinfo=UTC)
#: DP30301 Nota 4 asks the Modelo 390 exemption only in the last settlement period of the year.
_PERIOD = Period.from_year_and_code(2025, "4T")
_OBSERVED_AT = datetime.combine(_PERIOD.end_date + timedelta(days=1), time(12), tzinfo=UTC)


def _request(
    value: M303Exonerado390ApplicabilityAssertion = M303Exonerado390ApplicabilityAssertion.NOT_APPLICABLE,
    *,
    period: Period = _PERIOD,
    observed_at: datetime = _OBSERVED_AT,
) -> M303Exonerado390ApplicabilityAttestationRequest:
    return M303Exonerado390ApplicabilityAttestationRequest(
        filing_year=period.filing_year,
        period=period,
        asserted_value=value,
        observed_at=observed_at,
    )


def test_admission_and_resolution_are_profile_witnessed_and_custody_verified(
    tmp_path: Path,
    operation,
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID):
        seed_modelo_ready_profile(bucket_id=_BUCKET_ID, at=_CAPTURED_AT)
        with bound_test_profile_record(_BUCKET_ID):
            store = AttachmentStore()
            admission = record_m303_exonerado_390_applicability_attestation(
                prepare_m303_exonerado_390_applicability_attestation(
                    bucket_id=_BUCKET_ID,
                    request=_request(),
                    operation=operation,
                    clock=lambda: _CAPTURED_AT,
                ),
                actor="operator:test",
                store=store,
            )

            reference = admission.filing_evidence_reference()
            resolved = resolve_m303_exonerado_390_not_applicable_attestation(
                bucket_id=_BUCKET_ID,
                filing_year=2025,
                period=_PERIOD,
                evidence_reference=reference,
                operation=operation,
                store=store,
                clock=lambda: _CAPTURED_AT,
            )

            attachment = store.load_manifest(admission.attachment_id)
            assert resolved == reference
            assert admission.attachment_id == admission.sha256
            assert attachment.kind is AttachmentKind.M303_EXONERADO_390_APPLICABILITY_ATTESTATION
            assert attachment.metadata == {}
            assert attachment.bucket_id == _BUCKET_ID


@pytest.mark.parametrize(
    ("code", "observed_at"),
    [("1T", datetime(2025, 3, 31, 12, tzinfo=UTC)), ("11", datetime(2025, 11, 30, 12, tzinfo=UTC))],
    ids=["quarter-before-4T", "month-before-12"],
)
def test_admission_refuses_a_period_whose_return_does_not_ask_the_exemption(
    tmp_path: Path, operation, code: str, observed_at: datetime
) -> None:
    """Only 12 and 4T ask the Modelo 390 exemption; an earlier period's attestation is refused before custody."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID):
        seed_modelo_ready_profile(bucket_id=_BUCKET_ID, at=_CAPTURED_AT)
        with bound_test_profile_record(_BUCKET_ID):
            store = AttachmentStore()

            with pytest.raises(M303FilingEvidenceError) as raised:
                record_m303_exonerado_390_applicability_attestation(
                    prepare_m303_exonerado_390_applicability_attestation(
                        bucket_id=_BUCKET_ID,
                        request=_request(period=Period.from_year_and_code(2025, code), observed_at=observed_at),
                        operation=operation,
                        clock=lambda: _CAPTURED_AT,
                    ),
                    actor="operator:test",
                    store=store,
                )

            failure = raised.value.precondition_failure
            assert failure is not None
            assert failure.scenario_id == (
                "modelo.work.calculate.m303_filing_evidence.exonerado_390_attestation_outside_last_period"
            )
            assert tuple(store.iter_manifests()) == ()


def test_admission_accepts_the_last_monthly_period(tmp_path: Path, operation) -> None:
    """A monthly filer answers the exemption in period 12, as a quarterly filer does in 4T."""
    december = Period.from_year_and_code(2025, "12")
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID):
        seed_modelo_ready_profile(bucket_id=_BUCKET_ID, at=_CAPTURED_AT)
        with bound_test_profile_record(_BUCKET_ID):
            store = AttachmentStore()
            admission = record_m303_exonerado_390_applicability_attestation(
                prepare_m303_exonerado_390_applicability_attestation(
                    bucket_id=_BUCKET_ID,
                    request=_request(period=december),
                    operation=operation,
                    clock=lambda: _CAPTURED_AT,
                ),
                actor="operator:test",
                store=store,
            )

            assert (
                resolve_m303_exonerado_390_not_applicable_attestation(
                    bucket_id=_BUCKET_ID,
                    filing_year=2025,
                    period=december,
                    evidence_reference=admission.filing_evidence_reference(),
                    operation=operation,
                    store=store,
                    clock=lambda: _CAPTURED_AT,
                )
                == admission.filing_evidence_reference()
            )


def test_applicable_assertion_refuses_before_custody_mutation(tmp_path: Path, operation) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID):
        seed_modelo_ready_profile(bucket_id=_BUCKET_ID, at=_CAPTURED_AT)
        with bound_test_profile_record(_BUCKET_ID):
            store = AttachmentStore()

            with pytest.raises(M303Exonerado390AttestationUnadmissibleError) as raised:
                record_m303_exonerado_390_applicability_attestation(
                    prepare_m303_exonerado_390_applicability_attestation(
                        bucket_id=_BUCKET_ID,
                        request=_request(M303Exonerado390ApplicabilityAssertion.APPLICABLE),
                        operation=operation,
                        clock=lambda: _CAPTURED_AT,
                    ),
                    actor="operator:test",
                    store=store,
                )

            assert dict(raised.value.context or {}).get("reason") == "applicable_unsupported"

            assert tuple(store.iter_manifests()) == ()


@pytest.mark.parametrize(
    ("observed_at", "captured_at"),
    [
        (_OBSERVED_AT, _OBSERVED_AT - timedelta(days=270)),
        (_OBSERVED_AT - timedelta(days=1), _CAPTURED_AT),
    ],
    ids=["observed-after-the-capture-clock", "observed-before-the-period-ended"],
)
def test_admission_refuses_an_observation_outside_its_window_as_unadmissible_evidence(
    tmp_path: Path, operation, observed_at: datetime, captured_at: datetime
) -> None:
    """The operator's observation instant is refused as their evidence, not reported as a custody integrity fault."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID):
        seed_modelo_ready_profile(bucket_id=_BUCKET_ID, at=_CAPTURED_AT)
        with bound_test_profile_record(_BUCKET_ID):
            store = AttachmentStore()

            with pytest.raises(M303Exonerado390AttestationUnadmissibleError) as raised:
                record_m303_exonerado_390_applicability_attestation(
                    prepare_m303_exonerado_390_applicability_attestation(
                        bucket_id=_BUCKET_ID,
                        request=_request(observed_at=observed_at),
                        operation=operation,
                        clock=lambda: captured_at,
                    ),
                    actor="operator:test",
                    store=store,
                )

            assert dict(raised.value.context or {}).get("reason") == "observation_timing"
            assert tuple(store.iter_manifests()) == ()


def test_split_attachment_identifiers_refuse_malformed_or_conflicting_values() -> None:
    with pytest.raises(M303Exonerado390AttestationUnadmissibleError):
        m303_exonerado_390_filing_evidence_reference(attachment_id="not-a-digest", sha256="a" * 64)
    with pytest.raises(M303Exonerado390AttestationUnadmissibleError):
        m303_exonerado_390_filing_evidence_reference(attachment_id="a" * 64, sha256="b" * 64)


def test_resolution_refuses_a_conflicting_typed_assertion_in_the_same_coordinate(
    tmp_path: Path,
    operation,
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID):
        seed_modelo_ready_profile(bucket_id=_BUCKET_ID, at=_CAPTURED_AT)
        with bound_test_profile_record(_BUCKET_ID) as profiles:
            store = AttachmentStore()
            admission = record_m303_exonerado_390_applicability_attestation(
                prepare_m303_exonerado_390_applicability_attestation(
                    bucket_id=_BUCKET_ID,
                    request=_request(),
                    operation=operation,
                    clock=lambda: _CAPTURED_AT,
                ),
                actor="operator:test",
                store=store,
            )
            reference = admission.filing_evidence_reference()
            conflicting = M303Exonerado390ApplicabilityAttestation(
                schema_version=1,
                role="m303_exonerado_390_applicability",
                asserted_value=M303Exonerado390ApplicabilityAssertion.APPLICABLE,
                filing_year=2025,
                period=_PERIOD,
                observed_at=_OBSERVED_AT,
                profile_witness=M303Exonerado390ApplicabilityProfileWitness.from_profile_record(
                    profiles.load(_BUCKET_ID)
                ),
            )
            add_attachment(
                store,
                content=AttachmentBytesContent(data=conflicting.canonical_json_bytes()),
                request=AttachmentIngestionRequest(
                    kind=AttachmentKind.M303_EXONERADO_390_APPLICABILITY_ATTESTATION,
                    source=AttachmentSource.INLINE,
                    source_reference="m303-exonerado-390-applicability:2025:4T",
                    mime_type="application/vnd.cadrumo.m303-exonerado-390-applicability+json",
                    captured_at=_CAPTURED_AT,
                    bucket_id=_BUCKET_ID,
                    captured_by="operator:test",
                    source_command="test:conflicting-typed-attestation",
                ),
            )

            with pytest.raises(M303Exonerado390AttestationUnadmissibleError) as raised:
                resolve_m303_exonerado_390_not_applicable_attestation(
                    bucket_id=_BUCKET_ID,
                    filing_year=2025,
                    period=_PERIOD,
                    evidence_reference=reference,
                    operation=operation,
                    store=store,
                    clock=lambda: _CAPTURED_AT,
                )

            assert dict(raised.value.context or {}).get("reason") == "conflicting_assertions"


def test_resolution_refuses_an_attestation_stale_against_the_current_profile_witness(
    tmp_path: Path,
    operation,
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID):
        seed_modelo_ready_profile(bucket_id=_BUCKET_ID, at=_CAPTURED_AT)
        with bound_test_profile_record(_BUCKET_ID) as profiles:
            store = AttachmentStore()
            admission = record_m303_exonerado_390_applicability_attestation(
                prepare_m303_exonerado_390_applicability_attestation(
                    bucket_id=_BUCKET_ID,
                    request=_request(),
                    operation=operation,
                    clock=lambda: _CAPTURED_AT,
                ),
                actor="operator:test",
                store=store,
            )
            reference = admission.filing_evidence_reference()
            current = profiles.load(_BUCKET_ID)
            updated_at = current.updated_at + timedelta(minutes=1)
            profiles.apply_fact_changes(
                _BUCKET_ID,
                facts=tuple(
                    UserProfileFact(path=fact.path, value="Ana Maria") if fact.path == "identity.name" else fact
                    for fact in current.facts
                ),
                expected_revision=current.record_revision,
                expected_content_digest=current.content_digest,
                event_type=BucketEventType.PROFILE_VALUES_UPDATED,
                event_payload={},
                now=updated_at,
            )

            with pytest.raises(M303Exonerado390AttestationUnadmissibleError) as raised:
                resolve_m303_exonerado_390_not_applicable_attestation(
                    bucket_id=_BUCKET_ID,
                    filing_year=2025,
                    period=_PERIOD,
                    evidence_reference=reference,
                    operation=operation,
                    store=store,
                    clock=lambda: updated_at,
                )

            assert dict(raised.value.context or {}).get("reason") == "evidence_coordinate_mismatch"


class _Recorder:
    """The operation host's executor surface, recording the effects the executor declares."""

    def __init__(self) -> None:
        self.effects: list[OperationEffect] = []
        self.operands: list[BaseModel] = []

    def context(self, operation) -> OperationExecutorContext:
        recorder = self

        class Cancellation:
            @asynccontextmanager
            async def irreversible_section(self):
                yield

        class Events:
            async def phase(self, _phase: str) -> None:
                return None

            async def effect(self, effect: OperationEffect) -> None:
                recorder.effects.append(effect)

        class Operands:
            async def put(self, operand: BaseModel, *, written_at: datetime) -> str:
                assert written_at.tzinfo is not None
                recorder.operands.append(operand)
                return "d" * 64

        return cast(
            OperationExecutorContext,
            SimpleNamespace(
                identity=SimpleNamespace(
                    definition_id=MODELO_WORK_M303_ATTESTATION_OPERATION_DEFINITION_ID,
                    subject_ref=profile_operation_subject(_BUCKET_ID),
                ),
                authority_operation=operation,
                cancellation=Cancellation(),
                events=Events(),
                operands=Operands(),
            ),
        )


def _no_work_units() -> WorkLifecyclePorts:
    raise AssertionError("a period-addressed attestation reads no work unit")


def _attest(operation, store: AttachmentStore, recorder: _Recorder, *, observed_at: datetime) -> None:
    payload = ModeloWorkM303AttestationRequest(
        profile_id=UUID(_BUCKET_ID),
        period=PublicPeriod.from_period(_PERIOD),
        asserted_value=M303Exonerado390ApplicabilityAssertion.NOT_APPLICABLE,
        observed_at=observed_at,
        actor="operator:test",
    )
    executor = ModeloWorkM303AttestationExecutor(
        work_lifecycle_ports_factory=_no_work_units, attachment_store_factory=lambda _bucket: store
    )
    asyncio.run(
        executor.execute(
            OperationRequest(
                definition_id=MODELO_WORK_M303_ATTESTATION_OPERATION_DEFINITION_ID,
                subject_ref=payload.subject_ref,
                payload=payload,
            ),
            recorder.context(operation),
        )
    )


def test_the_operation_refuses_an_open_period_before_declaring_any_effect(tmp_path: Path, operation) -> None:
    """A refusal raised before the custody write declares no effect, so it settles as having changed nothing."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID):
        seed_modelo_ready_profile(bucket_id=_BUCKET_ID, at=_CAPTURED_AT)
        with bound_test_profile_record(_BUCKET_ID):
            store = AttachmentStore()
            recorder = _Recorder()

            with pytest.raises(M303Exonerado390AttestationUnadmissibleError) as raised:
                _attest(operation, store, recorder, observed_at=_OBSERVED_AT - timedelta(days=1))

            assert dict(raised.value.context or {}).get("reason") == "observation_timing"
            assert recorder.effects == []
            assert tuple(store.iter_manifests()) == ()


def test_the_operation_declares_its_effect_only_around_the_custody_write(tmp_path: Path, operation) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID):
        seed_modelo_ready_profile(bucket_id=_BUCKET_ID, at=_CAPTURED_AT)
        with bound_test_profile_record(_BUCKET_ID):
            store = AttachmentStore()

            recorder = _Recorder()

            _attest(operation, store, recorder, observed_at=_OBSERVED_AT)

            assert recorder.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
            (result,) = recorder.operands
            assert isinstance(result, ModeloWorkM303AttestationPublicResultV2)
            assert store.load_manifest(result.attachment_id).bucket_id == _BUCKET_ID
