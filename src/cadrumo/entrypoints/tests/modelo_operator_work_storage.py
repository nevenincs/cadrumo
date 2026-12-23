"""Real encrypted storage for proving that operator work survives edits and recalculation.

Shared operator tests consume this defining test-support module directly. It seeds
one complete synthetic taxpayer and one work unit through the production doors
(profile capsule, ``create_work_unit``) and hands back the composed calculation
ports, so a test drives the same calculation boundary, edit executor and
persistence writer production uses. Every value is synthetic.

A Modelo 303 unit additionally needs what every real 303 calculation needs: an
activity start years earlier, the operator's nil opening balance for the
preceding quarter declared through the IVA-wallet seed service, from which the
wallet gate derives the compensation, and the operator's filing evidence for
the first calculation.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import cast
from uuid import UUID

from pydantic import BaseModel

from cadrumo.adapters.persistence.profile.tests.event_history_adoption import adopt_event_history
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    load_test_profile_record,
    profile_authority_contexts,
    replace_test_profile_record,
    seed_test_profile_record,
)
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.calculations.tests.filing_evidence import general_m303_filing_evidence
from cadrumo.application.modelo.calculation_action_ports import CalculationActionPorts
from cadrumo.application.modelo.calculation_operation import ModeloWorkCalculateExecutor
from cadrumo.application.modelo.edit_admission import (
    ModeloEditRenewalResultV1,
    admit_modelo_edit_baseline,
    renew_modelo_edit_baseline,
)
from cadrumo.application.modelo.edit_apply_contracts import ModeloEditApplyPublicResultV1, ModeloEditApplySubmissionV1
from cadrumo.application.modelo.edit_contract import ModeloEditMutationFamily
from cadrumo.application.modelo.edit_models import (
    ModeloBindingEditIntentV1,
    ModeloEditAdmissionResultV1,
    ModeloEditAdmittedV1,
    ModeloEditBaselineV1,
    ModeloEditSubmissionV1,
    ModeloScalarEditIntentV1,
)
from cadrumo.application.modelo.edit_operation import ModeloEditApplyExecutor
from cadrumo.application.modelo.edit_operator_input import ModeloEditOperatorInputV2, prepare_modelo_edit_operand
from cadrumo.application.modelo.edit_receipt_ports import ModeloEditReceiptRepositoryFactory
from cadrumo.application.modelo.edit_transient_operand import modelo_edit_financial_operand
from cadrumo.application.modelo.iva_wallet_seed import seed_iva_compensation_period_for_bucket
from cadrumo.application.modelo.m303_filing_answer_contracts import ModeloWorkCalculateOrdinaryM303EvidenceRequestV2
from cadrumo.application.modelo.operation_shared import (
    MODELO_EDIT_APPLY_OPERATION_DEFINITION_ID,
    MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
)
from cadrumo.application.modelo.work_calculation_contracts import ModeloWorkCalculateRequest
from cadrumo.application.modelo.work_lifecycle import create_work_unit
from cadrumo.application.operations.models import OperationIdentity, OperationRequest, new_operation_id
from cadrumo.application.operations.owner import OperationExecutorContext
from cadrumo.application.operations.tests.financial_operand_delivery import deliver_financial_operand
from cadrumo.application.operations.typed_financial_operand_context import BoundTypedFinancialOperandAccess
from cadrumo.application.user_profile.tests.persona_profile_facts import (
    COLEGIO_CONCERTADO_ATTESTATION,
    persona_facts_beneath,
)
from cadrumo.core.errors.hierarchy import CadrumoError
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.hashing import content_hash_hex
from cadrumo.core.operations import OperationEffect
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.modelos.calculation_revision import CalculationRevision
from cadrumo.domain.modelos.calculation_revision_m303_handoff import FilingInstanceEvidence
from cadrumo.domain.modelos.work_unit import WorkUnit
from cadrumo.domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from cadrumo.entrypoints.adapter_composition_ports import (
    build_attachment_store,
    build_modelo_edit_receipt_repository,
    build_modelo_iva_wallet_seed_ports,
)
from cadrumo.entrypoints.adapter_composition_work_ports import (
    build_calculation_action_ports,
    build_work_lifecycle_ports,
)

from ...adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from .production_operation_registry import production_operation_registry

SEEDED_AT = datetime(2026, 4, 2, 9, 0, tzinfo=UTC)
_BUCKET_ID = "13000000-0000-4000-8000-000000000730"
_ACTIVITY_START = UserProfileFact(path="censo.activity_start_date", value=date(2020, 1, 1))
# An activity in estimación directa always runs under one modality; the normal one leaves box 02
# as the expenses the filer states, with no art. 30.2.ª provision added.
_ESTIMATION_REGIME_PATH = "irpf.estimation_regime"


@dataclass(slots=True)
class _RecordedEvents:
    """The executor's phase and effect reports, kept for assertions."""

    phases: list[str] = field(default_factory=list)
    effects: list[OperationEffect] = field(default_factory=list)

    async def phase(self, phase_code: str) -> None:
        self.phases.append(phase_code)

    async def effect(self, effect: OperationEffect) -> None:
        self.effects.append(effect)


class _CommitSection:
    """The supervisor's irreversible section, which these direct executor runs never cancel."""

    @asynccontextmanager
    async def irreversible_section(self) -> AsyncGenerator[None]:
        yield


@dataclass(slots=True)
class _RecordedOperands:
    """The public results an executor hands the supervisor's operand custody, kept in memory."""

    results: list[BaseModel] = field(default_factory=list)

    async def put(self, operand: BaseModel, *, written_at: datetime) -> str:
        del written_at
        self.results.append(operand)
        return content_hash_hex({"operand": len(self.results)})


@dataclass(frozen=True, slots=True)
class _ExecutorContext:
    """The narrow slice of the supervisor context the edit executor reads.

    The supervisor itself (journal, lease, custody) is proven by the registered
    executor conformance suite; these tests are about what the edit does to the
    operator's work, so they drive the production executor directly.
    """

    identity: OperationIdentity
    authority_operation: PinnedAuthorityOperation
    events: _RecordedEvents
    cancellation: _CommitSection = field(default_factory=_CommitSection)
    operands: _RecordedOperands = field(default_factory=_RecordedOperands)
    typed_financial_operand: BoundTypedFinancialOperandAccess = field(
        default_factory=lambda: BoundTypedFinancialOperandAccess(broker=None, declaration=None, requirement=None)
    )


@dataclass(frozen=True, slots=True)
class AppliedEdit:
    """One executor run: the settled revision id, or the registered refusal it raised.

    ``calculation_revision_id`` is ``None`` on a refusal and on an applied edit
    that withdrew the work unit's calculation.
    """

    calculation_revision_id: str | None
    refusal: CadrumoError | None
    effects: tuple[OperationEffect, ...]
    public_result: ModeloEditApplyPublicResultV1 | None = None


@dataclass(frozen=True, slots=True)
class SeededOperatorWork:
    """One seeded work unit with the ports and pinned authority that calculate and edit it."""

    work_unit: WorkUnit
    ports: CalculationActionPorts
    operation: PinnedAuthorityOperation
    receipt_repository_factory: ModeloEditReceiptRepositoryFactory

    @property
    def work_unit_id(self) -> str:
        return self.work_unit.work_unit_id

    def head(self) -> CalculationRevision | None:
        """Load the work unit's current calculation revision afresh from storage."""
        unit = self.ports.work_unit_repository.load().get(self.work_unit.work_unit_id)
        if unit is None or unit.current_calculation_revision_id is None:
            return None
        return self.ports.calculation_repository.load(operation=self.operation).get(
            unit.current_calculation_revision_id
        )

    def require_head(self) -> CalculationRevision:
        head = self.head()
        if head is None:
            raise AssertionError("the seeded work unit has no current calculation revision")
        return head

    def admit(self, *, issued_at: datetime | None = None) -> ModeloEditAdmissionResultV1:
        """Admit a fresh edit baseline against the stored catalogues."""
        return admit_modelo_edit_baseline(
            work_unit_id=self.work_unit_id,
            work_catalogue=self.ports.work_unit_repository.load(),
            calculation_catalogue=self.ports.calculation_repository.load(operation=self.operation),
            operation=self.operation,
            operation_contracts=production_operation_registry().public_contract_set,
            issued_at=issued_at,
            observation_repository=self.ports.observation_repository,
            filing_catalogue=self.ports.filing_repository.load(operation=published_authority_operation()),
        )

    def renew(self, baseline: ModeloEditBaselineV1) -> ModeloEditRenewalResultV1:
        """Renew ``baseline`` against the stored catalogues, as an editor does before review and submit."""
        return renew_modelo_edit_baseline(
            baseline,
            work_catalogue=self.ports.work_unit_repository.load(),
            calculation_catalogue=self.ports.calculation_repository.load(operation=self.operation),
            operation=self.operation,
            operation_contracts=production_operation_registry().public_contract_set,
            observation_repository=self.ports.observation_repository,
            filing_catalogue=self.ports.filing_repository.load(operation=published_authority_operation()),
        )

    def sibling(self, period_code: str) -> SeededOperatorWork:
        """Create another declaration of the same modelo and year in the same profile."""
        unit = create_work_unit(
            bucket_id=self.work_unit.bucket_id,
            modelo=str(self.work_unit.modelo),
            filing_year=self.work_unit.filing_year,
            period=Period.from_year_and_code(self.work_unit.filing_year, period_code),
            revision_id=str(
                self.operation.revision_for_context(
                    str(self.work_unit.modelo),
                    filing_year=self.work_unit.filing_year,
                    period=Period.from_year_and_code(self.work_unit.filing_year, period_code).registry_token,
                ).id
            ),
            ports=build_work_lifecycle_ports(bucket_id=self.work_unit.bucket_id),
            clock=SEEDED_AT,
            operation=self.operation,
        )
        return SeededOperatorWork(
            work_unit=unit,
            ports=self.ports,
            operation=self.operation,
            receipt_repository_factory=self.receipt_repository_factory,
        )

    def baseline(self) -> ModeloEditBaselineV1:
        admission = self.admit()
        if not isinstance(admission, ModeloEditAdmittedV1):
            raise AssertionError(f"the seeded work unit was refused edit admission: {admission!r}")
        return admission.baseline

    def apply(
        self,
        *,
        scalar: tuple[ModeloScalarEditIntentV1, ...] = (),
        binding: tuple[ModeloBindingEditIntentV1, ...] = (),
        baseline: ModeloEditBaselineV1 | None = None,
        filing_answers: ModeloWorkCalculateOrdinaryM303EvidenceRequestV2 | None = None,
    ) -> AppliedEdit:
        """Run one submission through the production edit executor, as the operation would."""
        admitted = baseline if baseline is not None else self.baseline()
        submission = ModeloEditSubmissionV1(
            baseline=admitted,
            mutation_family=ModeloEditMutationFamily.CALCULATE,
            scalar_intents=scalar,
            binding_intents=binding,
            ordinary_m303_filing_evidence=filing_answers,
        )
        request = OperationRequest(
            definition_id=MODELO_EDIT_APPLY_OPERATION_DEFINITION_ID,
            subject_ref=self.work_unit_id,
            payload=ModeloEditOperatorInputV2(
                submission=ModeloEditApplySubmissionV1.from_submission(submission), output_language=OutputLanguage.EN
            ),
        )
        return self._run_edit(request, operation_id=new_operation_id())

    def execute(self, request: OperationRequest[BaseModel]) -> CadrumoError | None:
        """Run an edit request a frontend submitted through the production edit executor; its refusal, if any."""
        return self._run_edit(request, operation_id=new_operation_id()).refusal

    def _run_edit(self, request: OperationRequest[BaseModel], *, operation_id: str) -> AppliedEdit:
        if not isinstance(request.payload, ModeloEditOperatorInputV2):
            raise TypeError("edit executor fixture requires volatile operator input")
        prepared = prepare_modelo_edit_operand(
            definition_id=request.definition_id,
            profile_id=UUID(self.work_unit.bucket_id),
            subject_ref=request.subject_ref,
            input_json=request.payload.model_dump_json(),
            authority=self.operation,
        )
        typed_request = OperationRequest(
            definition_id=request.definition_id,
            subject_ref=request.subject_ref,
            payload=prepared.request,
        )
        executor = ModeloEditApplyExecutor(
            calculation_action_ports_factory=lambda **_: self.ports,
            receipt_repository_factory=self.receipt_repository_factory,
            attachment_store_factory=build_attachment_store,
        )
        events = _RecordedEvents()
        operands = _RecordedOperands()
        identity = OperationIdentity(
            operation_id=operation_id,
            definition_id=request.definition_id,
            subject_ref=self.work_unit_id,
        )

        async def execute() -> None:
            assert prepared.operand is not None
            async with deliver_financial_operand(
                identity=identity,
                declaration=modelo_edit_financial_operand(self.receipt_repository_factory),
                operand=prepared.operand,
            ) as access:
                prepared.release()
                context = _ExecutorContext(
                    identity=identity,
                    authority_operation=self.operation,
                    events=events,
                    operands=operands,
                    typed_financial_operand=access,
                )
                await executor.execute(typed_request, cast(OperationExecutorContext, context))

        try:
            asyncio.run(execute())
        except CadrumoError as refused:
            return AppliedEdit(calculation_revision_id=None, refusal=refused, effects=tuple(events.effects))
        finally:
            prepared.release()
        # A withdrawn calculation leaves the work unit with no current calculation.
        head = self.head()
        return AppliedEdit(
            calculation_revision_id=None if head is None else head.calculation_revision_id,
            refusal=None,
            effects=tuple(events.effects),
            public_result=next(
                (result for result in operands.results if isinstance(result, ModeloEditApplyPublicResultV1)), None
            ),
        )

    def recalculate(self) -> CalculationRevision:
        """Run the workspace Calculate operation's production executor, with no new answers."""
        executor = ModeloWorkCalculateExecutor(
            calculation_action_ports_factory=lambda **_: self.ports,
            attachment_store_factory=build_attachment_store,
        )
        context = _ExecutorContext(
            identity=OperationIdentity(
                operation_id=content_hash_hex({"recalculate": self.work_unit_id, "at": datetime.now(UTC).isoformat()}),
                definition_id=MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
                subject_ref=self.work_unit_id,
            ),
            authority_operation=self.operation,
            events=_RecordedEvents(),
        )
        request = OperationRequest(
            definition_id=MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
            subject_ref=self.work_unit_id,
            payload=ModeloWorkCalculateRequest(work_unit_id=self.work_unit_id, actor="operator:test"),
        )
        asyncio.run(executor.execute(request, cast(OperationExecutorContext, context)))
        return self.require_head()

    def m303_filing_evidence(self) -> FilingInstanceEvidence:
        """The operator's first-calculation filing evidence for a Modelo 303 unit."""
        return general_m303_filing_evidence(
            self.work_unit.period, reference="test:operator-work", operation=self.operation
        )


_QUARTERS = ("1T", "2T", "3T", "4T")


def _seed_nil_preceding_iva_compensation(unit: WorkUnit, *, operation: PinnedAuthorityOperation) -> None:
    """Declare, through the wallet seed service, that the preceding 303 quarter carried nothing.

    Zero is the grounded answer: the seeded activity start is years earlier and
    no 303 was filed in this fresh bucket, so the operator declares the nil
    opening balance the wallet gate then derives the unit's compensation from.
    """
    quarter = _QUARTERS.index(unit.period.registry_token)
    preceding = (
        Period.from_year_and_code(unit.filing_year, _QUARTERS[quarter - 1])
        if quarter
        else Period.from_year_and_code(unit.filing_year - 1, _QUARTERS[-1])
    )
    seed_iva_compensation_period_for_bucket(
        bucket_id=unit.bucket_id,
        period=preceding,
        amount=Decimal("0"),
        ports=build_modelo_iva_wallet_seed_ports(bucket_id=unit.bucket_id, operation=operation),
        operation=operation,
    )


@contextmanager
def seeded_operator_work(
    tmp_path: Path,
    *,
    modelo: str = "130",
    filing_year: int = 2026,
    period_code: str = "1T",
    extra_facts: tuple[UserProfileFact, ...] = (),
    without_facts: tuple[str, ...] = (),
    estimation_regime: str | None = "directa_normal",
    seed_iva_opening_balance: bool = True,
) -> Generator[SeededOperatorWork]:
    """Yield one seeded, not yet calculated work unit over isolated encrypted storage.

    ``extra_facts`` are profile facts the declaration needs beyond the
    modelo-ready baseline, such as an attestation the check reads.
    ``without_facts`` are the baseline's profile paths left unstated, as a
    profile that never answered them.
    ``estimation_regime`` is the activity's IRPF estimation regime; ``None``
    leaves it unrecorded, as a profile that never answered it. A Modelo 303
    unit has the preceding quarter's nil opening balance declared unless
    ``seed_iva_opening_balance`` is false, as for a filer who never declared it.
    """
    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile,
        bundled_indexed_authority().operation() as operation,
    ):
        adopt_event_history(profile.bucket_id)
        create_context, _ = profile_authority_contexts()
        seed_test_profile_record(
            create_user_profile_record(
                context=create_context,
                setup_state=ProfileSetupState.COMPLETE,
                profile_id=profile.bucket_id,
                facts=persona_facts_beneath(
                    (
                        COLEGIO_CONCERTADO_ATTESTATION,
                        _ACTIVITY_START,
                        *(
                            ()
                            if estimation_regime is None
                            else (UserProfileFact(path=_ESTIMATION_REGIME_PATH, value=estimation_regime),)
                        ),
                        *extra_facts,
                    ),
                    without=without_facts,
                ),
                created_at=SEEDED_AT,
                updated_at=SEEDED_AT,
            )
        )
        period = Period.from_year_and_code(filing_year, period_code)
        revision = operation.revision_for_context(modelo, filing_year=filing_year, period=period.registry_token)
        unit = create_work_unit(
            bucket_id=profile.bucket_id,
            modelo=modelo,
            filing_year=filing_year,
            period=period,
            revision_id=str(revision.id),
            ports=build_work_lifecycle_ports(bucket_id=profile.bucket_id),
            clock=SEEDED_AT,
            operation=operation,
        )
        if estimation_regime is None:
            # A completed profile owes the method, so one stored before it was owed is
            # reproduced by taking it out of the stored record.
            stored = load_test_profile_record(profile.bucket_id)
            replace_test_profile_record(
                stored.model_copy(
                    update={"facts": tuple(fact for fact in stored.facts if fact.path != _ESTIMATION_REGIME_PATH)}
                )
            )
        if modelo == "303" and seed_iva_opening_balance:
            _seed_nil_preceding_iva_compensation(unit, operation=operation)
        yield SeededOperatorWork(
            work_unit=unit,
            ports=build_calculation_action_ports(bucket_id=profile.bucket_id, operation=operation),
            operation=operation,
            receipt_repository_factory=build_modelo_edit_receipt_repository,
        )
