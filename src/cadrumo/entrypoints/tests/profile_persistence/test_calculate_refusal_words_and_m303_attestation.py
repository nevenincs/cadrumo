"""What a client in another process reads when a declaration's calculation is refused, and the way out it names.

The production calculate and attestation definitions run under a real
supervisor over the encrypted store and the published authority. Each refusal
is read back through the registered result reader, as the runtime serves it: it
carries its sentence, the missing input it names and the step that supplies it.
The last-period Modelo 303 refusal names the registered attestation, whose
returned attachment then serves as the calculation's evidence reference.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import BaseModel

from cadrumo.adapters.persistence.storage.attachment import AttachmentStore
from cadrumo.adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from cadrumo.application.modelo.calculation_operation import (
    build_modelo_work_calculate_definition,
    build_modelo_work_calculate_registration,
)
from cadrumo.application.modelo.m303_attestation_operation import (
    MODELO_WORK_M303_ATTESTATION_OPERATION_DEFINITION_ID,
    ModeloWorkM303AttestationPublicResultV2,
    ModeloWorkM303AttestationRequest,
    build_modelo_work_m303_attestation_definition,
    build_modelo_work_m303_attestation_registration,
)
from cadrumo.application.modelo.m303_filing_answer_contracts import ModeloWorkCalculateOrdinaryM303EvidenceRequestV2
from cadrumo.application.modelo.operation_shared import MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID
from cadrumo.application.modelo.work_calculation_contracts import (
    ModeloWorkCalculatePublicResultV3,
    ModeloWorkCalculateRequest,
)
from cadrumo.application.operations.error_detail import OperationErrorDetailV1, operation_error_detail_schema
from cadrumo.application.operations.frontend_requests import (
    OperationResultProjectionRequestV1,
    OperationResultProjectionSuccessV1,
)
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.core.hashing import content_hash_hex
from cadrumo.core.operations import OperationTerminalCondition
from cadrumo.domain.attachments.m303_filing_evidence import M303Exonerado390ApplicabilityAssertion
from cadrumo.domain.user_profile.values import UserProfileFact
from cadrumo.entrypoints.adapter_composition_work_ports import build_work_lifecycle_ports
from cadrumo.entrypoints.tests.dependency_operation_gating_support import supervisor_with_projections

from ....adapters.persistence.operations.tests.supervision_support import run_to_settlement
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..modelo_operator_work_storage import SeededOperatorWork, seeded_operator_work

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_ACTOR = "operator:test"
_YEAR = _HORIZON - 1
_ATTEST_ACTION = "operator.modelo.work.attest_m303_exonerado_390"


class _Runtime:
    """The two registered operations over one seeded declaration, settled and read as another process does."""

    def __init__(self, tmp_path: Path, work: SeededOperatorWork) -> None:
        bucket = work.work_unit.bucket_id
        objects = secure_object_repository_for_bucket(bucket)

        def attachments(_bucket_id: str) -> AttachmentStore:
            return AttachmentStore(objects=objects)

        calculate = build_modelo_work_calculate_definition(
            calculation_action_ports_factory=lambda **_composition: work.ports,
            attachment_store_factory=attachments,
        )
        attest = build_modelo_work_m303_attestation_definition(
            work_lifecycle_ports_factory=lambda: build_work_lifecycle_ports(bucket_id=bucket),
            attachment_store_factory=attachments,
        )
        self.registry = OperationRegistry(
            definitions=(calculate, attest),
            public_registrations=(
                build_modelo_work_calculate_registration(calculate),
                build_modelo_work_m303_attestation_registration(attest),
            ),
        )
        self._supervisor, self._projections = supervisor_with_projections(
            tmp_path=tmp_path,
            profile_objects=objects,
            authority_operation=work.operation,
            registry=self.registry,
        )
        self._submitted = 0

    def settle[Served: BaseModel](
        self, definition_id: str, subject_ref: str, payload: BaseModel, served: type[Served]
    ) -> tuple[OperationTerminalCondition, Served]:
        """Run one operation to its end and read ``served``: its error detail or its public result."""
        self._submitted += 1
        contract = self.registry.lookup_public_registration(definition_id).contract
        schema = operation_error_detail_schema() if served is OperationErrorDetailV1 else contract.result_schema
        assert schema is not None

        async def run() -> tuple[OperationTerminalCondition, Served]:
            operation_id = await self._supervisor.submit(
                OperationRequest[BaseModel](definition_id=definition_id, subject_ref=subject_ref, payload=payload),
                operation_id=content_hash_hex({"submission": self._submitted}),
            )
            terminal = await run_to_settlement(self._supervisor, operation_id)
            assert terminal.terminal_receipt is not None
            resolved = await self._projections.resolve(
                OperationResultProjectionRequestV1(
                    operation_id=operation_id,
                    terminal_revision=terminal.revision,
                    definition_contract_digest=contract.definition_contract_digest,
                    result_schema=schema,
                ),
                served,
            )
            assert isinstance(resolved, OperationResultProjectionSuccessV1), (terminal.terminal_receipt, resolved)
            assert isinstance(resolved.projection, served)
            return terminal.terminal_receipt.condition, resolved.projection

        return asyncio.run(run())

    def refused_calculation(
        self, work: SeededOperatorWork, evidence: ModeloWorkCalculateOrdinaryM303EvidenceRequestV2 | None = None
    ) -> OperationErrorDetailV1:
        condition, detail = self.settle(
            MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
            work.work_unit_id,
            _calculation(work, evidence),
            OperationErrorDetailV1,
        )
        assert condition is OperationTerminalCondition.REFUSED, detail
        return detail


def _calculation(
    work: SeededOperatorWork, evidence: ModeloWorkCalculateOrdinaryM303EvidenceRequestV2 | None = None
) -> ModeloWorkCalculateRequest:
    return ModeloWorkCalculateRequest(
        work_unit_id=work.work_unit_id, actor=_ACTOR, ordinary_m303_filing_evidence=evidence
    )


def _attestation(
    work: SeededOperatorWork, answer: M303Exonerado390ApplicabilityAssertion
) -> ModeloWorkM303AttestationRequest:
    return ModeloWorkM303AttestationRequest(
        profile_id=UUID(work.work_unit.bucket_id),
        work_unit_id=work.work_unit_id,
        asserted_value=answer,
        observed_at=datetime(_YEAR + 1, 1, 2, 12, tzinfo=UTC),
        actor=_ACTOR,
    )


def test_a_later_130_quarter_without_its_earlier_one_says_which_return_is_missing(tmp_path: Path) -> None:
    with seeded_operator_work(tmp_path, modelo="130", filing_year=_YEAR, period_code="2T") as work:
        detail = _Runtime(tmp_path, work).refused_calculation(work)

    assert detail.error_code == "REFUSED_MODELO_PRIOR_PERIOD_UNFILED"
    assert detail.refusal_words is not None and "130" in detail.refusal_words and "%{" not in detail.refusal_words
    missing = {entry.key: entry.value for entry in detail.context}["unfiled_period_words"]
    assert missing and str(missing) in detail.refusal_words
    verdict = detail.precondition_verdict()
    assert verdict is not None and verdict.target_operation_ids


def test_a_111_quarter_with_nothing_recorded_calculates_and_names_the_profile_answer_it_waits_on(
    tmp_path: Path,
) -> None:
    employer = (UserProfileFact(path="withholding.has_employees", value=True),)
    with seeded_operator_work(
        tmp_path, modelo="111", filing_year=_YEAR, period_code="4T", extra_facts=employer
    ) as work:
        condition, calculated = _Runtime(tmp_path, work).settle(
            MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
            work.work_unit_id,
            _calculation(work),
            ModeloWorkCalculatePublicResultV3,
        )

    assert condition is OperationTerminalCondition.SUCCEEDED
    assert "withholding_period_unstated_empty" in {row.reason for row in calculated.advisories.source_diagnostics}


def test_the_last_303_period_names_the_registered_attestation_and_calculates_with_its_reference(
    tmp_path: Path,
) -> None:
    answers = ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(joint_return_elected=False)
    with seeded_operator_work(tmp_path, modelo="303", filing_year=_YEAR, period_code="4T") as work:
        runtime = _Runtime(tmp_path, work)
        detail = runtime.refused_calculation(work, answers)

        assert detail.refusal_words is not None and "4T" in detail.refusal_words and "390" in detail.refusal_words
        assert "aeat " not in detail.refusal_words and "--" not in detail.refusal_words
        verdict = detail.precondition_verdict()
        assert verdict is not None and verdict.action is not None
        assert verdict.action.action_id == _ATTEST_ACTION
        assert verdict.target_operation_ids == (MODELO_WORK_M303_ATTESTATION_OPERATION_DEFINITION_ID,)

        request = _attestation(work, M303Exonerado390ApplicabilityAssertion.NOT_APPLICABLE)
        condition, attested = runtime.settle(
            MODELO_WORK_M303_ATTESTATION_OPERATION_DEFINITION_ID,
            request.subject_ref,
            request,
            ModeloWorkM303AttestationPublicResultV2,
        )
        assert condition is OperationTerminalCondition.SUCCEEDED
        assert work.head() is None

        wrong_digest = runtime.refused_calculation(
            work,
            ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(
                joint_return_elected=False,
                m303_exonerado_390_attachment_id=attested.attachment_id,
                m303_exonerado_390_sha256="0" * 64,
            ),
        )
        assert wrong_digest.refusal_words is not None
        assert work.head() is None

        condition, _calculated = runtime.settle(
            MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
            work.work_unit_id,
            _calculation(
                work,
                ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(
                    joint_return_elected=False,
                    m303_exonerado_390_attachment_id=attested.attachment_id,
                    m303_exonerado_390_sha256=attested.sha256,
                ),
            ),
            ModeloWorkCalculatePublicResultV3,
        )
        assert condition is OperationTerminalCondition.SUCCEEDED
        assert work.require_head().work_unit_id == work.work_unit_id


def test_attesting_that_the_exemption_applies_is_refused_in_words_and_stores_nothing(tmp_path: Path) -> None:
    with seeded_operator_work(tmp_path, modelo="303", filing_year=_YEAR, period_code="4T") as work:
        request = _attestation(work, M303Exonerado390ApplicabilityAssertion.APPLICABLE)
        condition, detail = _Runtime(tmp_path, work).settle(
            MODELO_WORK_M303_ATTESTATION_OPERATION_DEFINITION_ID,
            request.subject_ref,
            request,
            OperationErrorDetailV1,
        )
        stored = tuple(
            AttachmentStore(objects=secure_object_repository_for_bucket(work.work_unit.bucket_id)).iter_manifests()
        )

    assert condition is OperationTerminalCondition.REFUSED
    assert detail.refusal_words is not None and "390" in detail.refusal_words and "4T" in detail.refusal_words
    assert stored == ()
