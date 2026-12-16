"""Verify modelo revisions and persist their reports, co-commits, and lifecycle events.

Core types:
:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from ...core.config import Settings
from ...core.errors.hierarchy import InternalInvariantError
from ...core.identity.hex_ids import CalculationRevisionId
from ...core.secure_object_write import SecureObjectWriteUnit
from ...core.time.clock import MADRID_TZ, today_madrid
from ...core.time.clock import now as clock_utc_now
from ...domain.buckets.event import BucketEvent, BucketEventObjectType, BucketEventType
from ...domain.buckets.event_repository import bucket_event_history_write
from ...domain.calculations.registry.errors import RegistryFailureCondition, RegistryValidationError
from ...domain.deadlines.models import TaxpayerProfile
from ...domain.modelos.calculation_repository import upsert_calculation_revision
from ...domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionCatalogue,
    CalculationRevisionState,
)
from ...domain.modelos.calculation_revision_sources import RecordedCalculationNote
from ...domain.modelos.verification_report import VerificationReport
from ...domain.modelos.verification_repository import upsert_verification_report
from ...domain.modelos.work_unit import WorkUnit
from ...domain.transactions.models import TransactionCatalogue
from ..aggregation.ledger_filing_snapshot import (
    assert_evidence_covers_snapshot,
    compute_ledger_filing_snapshot,
)
from ..calculations.cross_period_models import CrossPeriodExpectedMemberSet
from ..calculations.m303_regimen_simplificado_annual_summary import (
    validate_m303_regimen_simplificado_annual_summary_target_revision,
)
from ..calculations.verification_report_gate import require_verification_report_coordinates_current
from ..ledger.persistence_ports import LedgerPersistenceConflictError
from ..operator_actions.invariant_verdicts import internal_invariant_verdict
from ..wizard.status import taxpayer_profile_from_record
from ..workflow.engine import WorkflowEngine
from ..workflow.run_models import WorkflowPurpose
from .action_errors import (
    CalculationRevisionNotFoundError,
    CalculationRevisionStateError,
    ModeloProfileReadinessError,
    ModeloVerificationRaceError,
    WorkUnitNotFoundError,
)
from .calculation_note_gate import require_work_unit_calculation_unblocked
from .calculation_notes import read_recorded_notes
from .calculation_revision_gate import require_calculation_revision_coordinates_current
from .credit_resolution import applied_resolution_notes, credit_resolutions_for_work, load_credit_resolutions
from .filing_revision_persistence import require_filing_instance_evidence_for_work_unit
from .ledger_anchor_capture import capture_revision_ledger_evidence
from .lifecycle_clock_gate import (
    ModeloLifecycleClockOperation,
    require_lifecycle_clock_not_before,
    verification_ordering_instants,
)
from .lifecycle_view_refusal_doors import no_active_profile_verdict
from .m123_count_authority_gate import Modelo123CountAuthorityStage, require_modelo_123_count_authority
from .m303_regimen_simplificado_scope import (
    m303_regimen_simplificado_annual_summary_applies_to_profile,
    taxpayer_profile_for_work,
)
from .modelo_bucket_events import build_modelo_bucket_event
from .participation_writes import build_participation_writes
from .preconditions import ModeloPreconditionFailure
from .projection_next_steps import verify_work_step
from .prorrata_seed_gate import require_filed_prorrata_seed_current
from .registry_helpers import assert_revision_content_integrity
from .required_binding_gate import (
    require_persisted_revision_required_bindings_resolved,
)
from .selectors import require_work_unit_holds_a_calculation
from .stored_row_field_input_gate import refuse_stored_row_field_scalar_inputs
from .verification_gate_findings import collect_verification_gate_findings
from .verification_model_findings import append_readable_model_findings
from .verification_preconditions import ModeloVerificationResult, project_verification_findings
from .verification_report_facts import (
    build_verification_report,
    classify_verification_outcome,
    granting_verification_report,
    verification_sources_digest,
)
from .verification_repository_ports import VerificationRepositoryBundle
from .work_create_policy import work_profile_as_of
from .work_lifecycle import RevisionParentOperation, require_revision_parent_active
from .workflow_gate import build_revision_workflow_engine, run_revision_workflow_gate

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ..auth.certificate_secret_backend import CertificateSecretBackendFactory
    from ..auth.operator_scope_ports import OperatorScopePorts
    from .work_profile import ModeloWorkProfile


@dataclass(frozen=True, slots=True)
class _VerificationInputs:
    repos: VerificationRepositoryBundle
    operation: PinnedAuthorityOperation
    workflow_profile: TaxpayerProfile
    expected_member_sets: tuple[CrossPeriodExpectedMemberSet, ...]
    now: datetime


def _load_verification_context(
    calculation_revision_id: CalculationRevisionId,
    repos: VerificationRepositoryBundle,
    operation: PinnedAuthorityOperation,
) -> tuple[CalculationRevisionCatalogue, str, CalculationRevision, WorkUnit]:
    cr_repo = repos.calculation
    wu_repo = repos.work_unit
    # Revisioned, and threaded to the persistence below: the catalogue is
    # composed into a co-commit there, so it cannot use a self-committing
    # mutation, and the revision belongs to whoever performed the read.
    revisions, revisions_revision_id = cr_repo.load_revisioned(operation=operation)
    target = revisions.get(calculation_revision_id)
    if target is None:
        raise CalculationRevisionNotFoundError(
            translated_message="application.modelo.errors.calculation_revision_not_found",
            context={"calculation_revision_id": calculation_revision_id},
        )
    require_calculation_revision_coordinates_current(target, operation=operation)
    work_units = wu_repo.load()
    work_unit = work_units.get(target.work_unit_id)
    if work_unit is None:
        raise WorkUnitNotFoundError(
            f"calculation revision {calculation_revision_id!r} references missing work_unit_id={target.work_unit_id!r}",
            translated_message="application.modelo.errors.work_unit_not_found",
            context={"work_unit_id": target.work_unit_id},
        )
    require_revision_parent_active(
        work_unit=work_unit,
        calculation_revision_id=calculation_revision_id,
        operation=RevisionParentOperation.VERIFY,
    )
    require_work_unit_holds_a_calculation(work_unit)
    # Before the idempotent no-op below: a revision granted before evidence was
    # captured must not be reported as verified beside that evidence either.
    require_modelo_123_count_authority(
        work_unit,
        retencion_ports=repos.retencion_observation_ports,
        stage=Modelo123CountAuthorityStage.VERIFY,
        authority=operation,
    )
    return revisions, revisions_revision_id, target, work_unit


def _existing_verification(
    target: CalculationRevision,
    work_unit: WorkUnit,
    calculation_revision_id: CalculationRevisionId,
    repos: VerificationRepositoryBundle,
    operation: PinnedAuthorityOperation,
) -> ModeloVerificationResult | None:
    if target.state is not CalculationRevisionState.BORRADOR:
        # Idempotent re-verify (aeat-cli-contract): a
        # revision that has already been verified-and-granted (VERIFICADO_COMPLETO,
        # or PRESENTADO after filing) is LOCKED — its content, and therefore its
        # verification outcome, cannot change — so a retry returns the existing
        # granting VerificationReport as a clean no-op: no re-run of the
        # verification gates, no duplicate report (the report id is clock-free —
        # derive_verification_report_id folds the outcome, not run_at), and no
        # second lifecycle event. The CLI surfaces the no-op as an info Notice.
        # A non-draft revision with no granting report is an inconsistent state,
        # so it falls through to the hard refusal below rather than fabricating
        # one. Mirrors the re-file no-op in file_modelo_revision.
        existing = granting_verification_report(
            require_verification_report_coordinates_current(
                repos.verification.load(operation=operation), operation=operation
            ),
            target,
        )
        if existing is not None:
            # The revision is locked, but the register figure it deducted under is not:
            # a superseded figure is refused here with the amendment door, never a clean no-op.
            require_filed_prorrata_seed_current(
                work_unit=work_unit,
                target=target,
                prorrata_register_repository=repos.prorrata_register,
                operation=operation,
            )
            return ModeloVerificationResult(
                report=existing,
                published=False,
                finding_preconditions=project_verification_findings(
                    existing.findings,
                    failures_by_finding_id={},
                ),
                calculation_notes=_recorded_notes(target, work_unit, repos),
            )
        raise CalculationRevisionStateError(
            translated_message="errors.error.error_modelo_calculation_revision_state",
            context={"calculation_revision_id": calculation_revision_id, "state": target.state.value},
        )

    return None


def _prepare_verification_profile(
    target: CalculationRevision,
    work_unit: WorkUnit,
    repos: VerificationRepositoryBundle,
    operation: PinnedAuthorityOperation,
    *,
    migrate_schema: bool = True,
) -> ModeloWorkProfile:
    assert_revision_content_integrity(target)
    refuse_stored_row_field_scalar_inputs(target, work_unit=work_unit, operation=operation)
    from .profile_readiness_gate import load_modelo_work_profile, require_profile_ready_for_work_unit

    profile = load_modelo_work_profile(
        bucket_id=work_unit.bucket_id,
        profile_decode_context=operation.profile_decode_context(),
        use_invocation_record=False,
        migrate_schema=migrate_schema,
    )
    if profile is None:
        raise ModeloProfileReadinessError(
            translated_message="application.modelo.errors.profile_readiness_profile_missing",
            context={"bucket_id": work_unit.bucket_id},
            profile_precondition_verdict=no_active_profile_verdict("profile_readiness_profile"),
        )
    validate_m303_regimen_simplificado_annual_summary_target_revision(
        target_work_unit=work_unit,
        target_revision=target,
        work_unit_repository=repos.work_unit,
        calculation_repository=repos.calculation,
        filing_repository=repos.filing,
        regimen_simplificado_applies=lambda: m303_regimen_simplificado_annual_summary_applies_to_profile(
            taxpayer_profile_for_work(profile, authority=operation), authority=operation
        ),
        operation=operation,
    )
    require_filing_instance_evidence_for_work_unit(work_unit=work_unit, revision=target, operation=operation)

    checked_profile = require_profile_ready_for_work_unit(
        work_unit,
        profile_decode_context=operation.profile_decode_context(),
        operation=operation,
        profile=profile,
    )
    require_persisted_revision_required_bindings_resolved(
        work_unit=work_unit, revision=target, action="verify", operation=operation, profile=checked_profile
    )
    try:
        require_work_unit_calculation_unblocked(
            work_unit=work_unit,
            revision=target,
            action="verify",
            operation=operation,
            resolutions=credit_resolutions_for_work(repos.credit_resolution, work_unit),
        )
    except RegistryValidationError as refused:
        # The note gate screens against the filing-grade snapshot. Authority below
        # filing grade cannot be screened, and verification reports it as its
        # blocking finding from the same snapshot request, so the attempt still
        # persists a report that grants nothing.
        failure = refused.registry_failure
        if failure is None or failure.condition is not RegistryFailureCondition.SNAPSHOT_AUTHORITY_GRADE_SUFFICIENT:
            raise

    return checked_profile


def verify_modelo_revision_with_preconditions(
    calculation_revision_id: CalculationRevisionId,
    *,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    operator_scope_ports: OperatorScopePorts,
    actor: str,
    workflow_profile: TaxpayerProfile | None = None,
    verification_repositories: VerificationRepositoryBundle,
    cross_period_expected_member_sets: Iterable[CrossPeriodExpectedMemberSet] = (),
    workflow_engine: WorkflowEngine | None = None,
    workflow_runs_dir: Path | None = None,
    settings: Settings | None = None,
    clock: datetime | None = None,
    operation: PinnedAuthorityOperation,
    profile: ModeloWorkProfile | None = None,
    publication_fence: Callable[[Callable[[], bool]], bool] | None = None,
) -> ModeloVerificationResult:
    """Verify a saved revision against its pinned authority and retained evidence.

    A previously granted revision returns its existing report without publishing
    again. Otherwise, profile and lifecycle gates run before collecting findings;
    a provisional grant requires the workflow gate and a fresh source check at
    publication. The report and its lifecycle event commit together, with the
    sealed revision and participation writes when granted. ``publication_fence``
    admits that local commit for a caller that does not already hold COMMIT.

    Direct callers have the same guarded batch through the repository bundle.
    ``workflow_profile`` and ``profile`` remain accepted for existing callers.
    Verification and the workflow derive their profile from the current record.

    ``workflow_profile`` is a :class:`TaxpayerProfile`; the ledger is read as a
    :class:`TransactionCatalogue`.
    """
    repos = verification_repositories
    revisions, _, target, work_unit = _load_verification_context(calculation_revision_id, repos, operation)
    existing = _existing_verification(target, work_unit, calculation_revision_id, repos, operation)
    if existing is not None:
        return existing

    checked_profile = _prepare_verification_profile(target, work_unit, repos, operation)
    taxpayer = taxpayer_profile_from_record(
        checked_profile.record,
        schema=operation.profile_schema(),
        as_of=work_profile_as_of(work_unit.period, today=today_madrid()),
        authority=operation,
    )

    inputs = _VerificationInputs(
        repos=repos,
        operation=operation,
        workflow_profile=taxpayer,
        expected_member_sets=tuple(cross_period_expected_member_sets),
        now=clock or clock_utc_now(),
    )
    report, failures, _ = _evaluate_revision(
        inputs, target, work_unit, revisions, checked_profile, actor=actor, persist_wallet_refresh=True
    )
    return _finish_verification(
        workflow_engine=workflow_engine,
        certificate_secret_backend_factory=certificate_secret_backend_factory,
        operator_scope_ports=operator_scope_ports,
        target=target,
        work_unit=work_unit,
        settings=settings,
        inputs=inputs,
        checked_profile=checked_profile,
        workflow_runs_dir=workflow_runs_dir,
        report=report,
        failures_by_finding_id=failures,
        publication_fence=publication_fence,
    )


def _evaluate_revision(
    inputs: _VerificationInputs,
    target: CalculationRevision,
    work_unit: WorkUnit,
    revisions: CalculationRevisionCatalogue,
    checked_profile: ModeloWorkProfile,
    *,
    actor: str,
    persist_wallet_refresh: bool,
) -> tuple[VerificationReport, dict[int, ModeloPreconditionFailure], TransactionCatalogue]:
    """Evaluate the same gates on the first attempt and at publication."""
    repos, operation = inputs.repos, inputs.operation
    # The initial evaluation can refresh persisted wallet authority.
    require_lifecycle_clock_not_before(
        inputs.now,
        operation=ModeloLifecycleClockOperation.VERIFY,
        instants=verification_ordering_instants(revision=target, work_unit=work_unit),
    )
    findings, resolved_casilla_ids, missing_required_casilla_ids, failures_by_finding_id = (
        collect_verification_gate_findings(
            work_unit=work_unit,
            target=target,
            workflow_profile=inputs.workflow_profile,
            observation_repository=repos.observation,
            filing_repository=repos.filing,
            calculation_repository=repos.calculation,
            verification_repository=repos.verification,
            calculation_catalogue=revisions,
            justificante_repository=repos.justificante,
            transaction_repository=repos.transaction,
            invoice_repository=repos.draft_review_ports.invoice_repository,
            attachment_store=repos.attachment,
            iva_compensation_decision_repository=repos.iva_compensation_decision,
            iva_compensation_history_repository=repos.iva_compensation_history,
            cross_period_expected_member_sets=inputs.expected_member_sets,
            operation=operation,
            work_profile=checked_profile,
            ledger_membership_ports=repos.ledger_membership_ports,
            evaluated_at=inputs.now,
            work_unit_repository=repos.work_unit,
            persist_wallet_refresh=persist_wallet_refresh,
        )
    )
    # A registry-snapshot refusal already stands as a blocking finding, and
    # without a valid snapshot the model-specific checks have nothing to compare
    # against; running them would only re-request the refused snapshot.
    append_readable_model_findings(
        findings, failures_by_finding_id, work_unit, target, repos, operation, calculation_catalogue=revisions
    )
    completeness, granted = classify_verification_outcome(
        findings=findings,
        missing_required=missing_required_casilla_ids,
    )

    catalogue = repos.transaction.load_by_ids(target.source_transaction_ids, operation=inputs.operation)
    report = build_verification_report(
        calculation_revision_id=target.calculation_revision_id,
        registry_snapshot_ref=target.registry_snapshot_ref,
        findings=findings,
        resolved_casilla_ids=resolved_casilla_ids,
        missing_required_casilla_ids=missing_required_casilla_ids,
        completeness=completeness,
        granted=granted,
        actor=actor,
        run_at=inputs.now,
        source_transactions_digest=verification_sources_digest(target, catalogue),
    )
    return report, failures_by_finding_id, catalogue


def _finish_verification(
    *,
    workflow_engine: WorkflowEngine | None,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    operator_scope_ports: OperatorScopePorts,
    target: CalculationRevision,
    work_unit: WorkUnit,
    settings: Settings | None,
    inputs: _VerificationInputs,
    checked_profile: ModeloWorkProfile,
    workflow_runs_dir: Path | None,
    report: VerificationReport,
    failures_by_finding_id: dict[int, ModeloPreconditionFailure],
    publication_fence: Callable[[Callable[[], bool]], bool] | None,
) -> ModeloVerificationResult:
    repos, operation = inputs.repos, inputs.operation
    workflow_epoch = None
    if report.granted_verificado_completo:
        workflow_epoch = repos.publication_source_epoch()
        gate_engine = workflow_engine or build_revision_workflow_engine(
            certificate_secret_backend_factory=certificate_secret_backend_factory,
            operator_scope_ports=operator_scope_ports,
            revision=target,
            work_unit=work_unit,
            profile=inputs.workflow_profile,
            actor=report.verified_by,
            clock=report.run_at,
            settings=settings,
            draft_review_ports=repos.draft_review_ports,
            workflow_gate_ports=repos.workflow_gate_ports,
            operation=operation,
        )
        run_revision_workflow_gate(
            engine=gate_engine,
            profile=inputs.workflow_profile,
            work_unit=work_unit,
            # The filing calendar is a Europe/Madrid civil boundary, the date
            # the receipt's posture and the FILE gate are judged on; the UTC
            # date reports the previous Spanish day for two hours every night.
            today=report.run_at.astimezone(MADRID_TZ).date(),
            runs_dir=workflow_runs_dir,
            run_repository=repos.workflow_run,
            operation=operation,
            purpose=WorkflowPurpose.VERIFY,
        )

    outcome: ModeloVerificationResult | None = None
    preparation_failure: Exception | None = None
    publication_conflict: LedgerPersistenceConflictError | None = None

    def publish() -> bool:
        nonlocal outcome, preparation_failure, publication_conflict
        try:
            source_epoch = repos.publication_source_epoch()
            outcome, unit, draft_revision_id = _prepare_publication(
                target=target,
                inputs=inputs,
                checked_profile=checked_profile,
                report=report,
                failures_by_finding_id=failures_by_finding_id,
                workflow_current=source_epoch == workflow_epoch,
            )
        except Exception as error:
            # A preparation failure precedes the only write. Return it after the
            # operation settles this attempt with no additional effect.
            preparation_failure = error
            return False
        if unit is None:
            return False
        try:
            repos.commit_publication(unit, draft_revision_id, source_epoch)
        except LedgerPersistenceConflictError as error:
            publication_conflict = error
            return False
        return True

    if publication_fence is None:
        publish()
    else:
        publication_fence(publish)
    if preparation_failure is not None:
        raise preparation_failure
    if publication_conflict is not None:
        # A compare-and-swap refusal wrote nothing. Resolve the possible
        # winner once the write attempt has already settled.
        outcome = _replay_after_publication_conflict(target, inputs)
        if outcome is None:
            raise publication_conflict
    if outcome is None:
        raise InternalInvariantError(
            "verification publication returned without a result",
            precondition_verdict=internal_invariant_verdict("verification_publication.outcome_settled"),
        )
    return outcome


def _prepare_publication(
    *,
    target: CalculationRevision,
    inputs: _VerificationInputs,
    checked_profile: ModeloWorkProfile,
    report: VerificationReport,
    failures_by_finding_id: dict[int, ModeloPreconditionFailure],
    workflow_current: bool,
) -> tuple[ModeloVerificationResult, SecureObjectWriteUnit | None, str]:
    """Re-read grant inputs under publication authority and assemble the audit and seal together."""
    repos, operation = inputs.repos, inputs.operation
    revisions, revision_id, current, work_unit = _load_verification_context(
        target.calculation_revision_id, repos, operation
    )
    # Even a non-grant upsert supersedes orphan grants for a draft. If another
    # operation has since sealed it, its witness is now the replay result.
    existing = _existing_verification(current, work_unit, current.calculation_revision_id, repos, operation)
    if existing is not None:
        return existing, None, revision_id
    if current != target:
        raise ModeloVerificationRaceError(
            translated_message="application.modelo.errors.verification_race_calculation_changed",
            next_step=verify_work_step(work_unit),
        )

    seal = None
    if report.granted_verificado_completo:
        refreshed_inputs, fresh_profile = _refresh_grant_profile(inputs, target, work_unit, checked_profile)
        report, failures_by_finding_id, catalogue = _evaluate_revision(
            refreshed_inputs,
            target,
            work_unit,
            revisions,
            fresh_profile,
            actor=report.verified_by,
            persist_wallet_refresh=False,
        )
        if report.granted_verificado_completo:
            if not workflow_current or refreshed_inputs.workflow_profile != inputs.workflow_profile:
                # The earlier workflow also gates a grant. Its preparation
                # and audit stay outside this write attempt.
                raise ModeloVerificationRaceError(
                    translated_message="application.modelo.errors.verification_race_workflow_changed",
                    next_step=verify_work_step(work_unit),
                )
            seal = _verified_revision_writes(
                target=target,
                actor=report.verified_by,
                now=report.run_at,
                revisions=revisions,
                revisions_revision_id=revision_id,
                work_unit=work_unit,
                catalogue=catalogue,
                repos=repos,
                operation=operation,
            )

    finding_preconditions = project_verification_findings(
        report.findings, failures_by_finding_id=failures_by_finding_id
    )
    notes = _recorded_notes(target, work_unit, repos)
    reports, reports_revision_id = repos.verification.load_revisioned(operation=operation)
    audit_writes = (
        repos.verification.to_secure_object_write(
            upsert_verification_report(
                require_verification_report_coordinates_current(reports, operation=operation), report
            ),
            expected_revision_id=reports_revision_id,
            operation=operation,
        ),
        bucket_event_history_write(repos.bucket_event, (_verification_bucket_event(work_unit, report),)),
    )
    return (
        ModeloVerificationResult(
            report=report,
            published=True,
            finding_preconditions=finding_preconditions,
            calculation_notes=notes,
        ),
        SecureObjectWriteUnit(writes=audit_writes)
        if seal is None
        else SecureObjectWriteUnit(writes=(*seal.writes, *audit_writes), assertions=seal.assertions),
        revision_id,
    )


def _refresh_grant_profile(
    inputs: _VerificationInputs,
    target: CalculationRevision,
    work_unit: WorkUnit,
    checked_profile: ModeloWorkProfile,
) -> tuple[_VerificationInputs, ModeloWorkProfile]:
    operation = inputs.operation
    fresh_profile = _prepare_verification_profile(target, work_unit, inputs.repos, operation, migrate_schema=False)
    if fresh_profile.record == checked_profile.record:
        return inputs, fresh_profile
    taxpayer = taxpayer_profile_from_record(
        fresh_profile.record,
        schema=operation.profile_schema(),
        as_of=work_profile_as_of(work_unit.period, today=today_madrid()),
        authority=operation,
    )
    return replace(inputs, workflow_profile=taxpayer), fresh_profile


def _replay_after_publication_conflict(
    target: CalculationRevision, inputs: _VerificationInputs
) -> ModeloVerificationResult | None:
    """Look for the exact seal witness after a batch is known to have lost its CAS."""
    repos, operation = inputs.repos, inputs.operation
    _, _, current, work_unit = _load_verification_context(target.calculation_revision_id, repos, operation)
    return _existing_verification(current, work_unit, current.calculation_revision_id, repos, operation)


def _recorded_notes(
    target: CalculationRevision, work_unit: WorkUnit, repos: VerificationRepositoryBundle
) -> tuple[RecordedCalculationNote, ...]:
    """The notes the calculation kept, then one for each acceptance that covers a disagreement among them."""
    lookup = load_credit_resolutions(
        repos.credit_resolution,
        modelo=str(work_unit.modelo),
        filing_year=work_unit.filing_year,
        period=work_unit.period.registry_token,
    )
    return (
        *read_recorded_notes(target.source_issues, repos.ledger_membership_ports.activity_asset_history_repository),
        *applied_resolution_notes(target, lookup),
    )


def _verified_revision_writes(
    *,
    target: CalculationRevision,
    actor: str,
    now: datetime,
    revisions: CalculationRevisionCatalogue,
    revisions_revision_id: str,
    work_unit: WorkUnit,
    catalogue: TransactionCatalogue,
    repos: VerificationRepositoryBundle,
    operation: PinnedAuthorityOperation,
) -> SecureObjectWriteUnit:
    filing_snapshot = compute_ledger_filing_snapshot(
        source_transaction_ids=target.source_transaction_ids,
        catalogue=catalogue,
        captured_at=now,
    )
    filing_evidence = capture_revision_ledger_evidence(
        revision=target,
        catalogue=catalogue,
        snapshot_fingerprint=filing_snapshot.snapshot_fingerprint,
        captured_at=now,
    )
    assert_evidence_covers_snapshot(filing_snapshot, filing_evidence)
    verified = target.model_copy(
        update={
            "state": CalculationRevisionState.VERIFICADO_COMPLETO,
            "verified_at": now,
            "verified_by": actor.strip(),
            "updated_at": now,
            "ledger_filing_snapshot": filing_snapshot,
            "ledger_filing_evidence": filing_evidence,
        },
    )
    updated_catalogue = upsert_calculation_revision(revisions, verified, authority=operation)
    participation_writes = build_participation_writes(
        revision=verified,
        work_unit=work_unit,
        revision_state=CalculationRevisionState.VERIFICADO_COMPLETO,
        participation_index_repository=repos.participation_index,
    )
    unit = repos.calculation.to_secure_object_write_unit(
        updated_catalogue, expected_revision_id=revisions_revision_id, operation=operation
    )
    return SecureObjectWriteUnit(
        writes=(*unit.writes, *participation_writes),
        assertions=unit.assertions,
    )


def _verification_bucket_event(work_unit: WorkUnit, report: VerificationReport) -> BucketEvent:
    return build_modelo_bucket_event(
        bucket_id=work_unit.bucket_id,
        event_type=(
            BucketEventType.MODELO_VERIFICATION_PASSED
            if report.granted_verificado_completo
            else BucketEventType.MODELO_VERIFICATION_REFUSED
        ),
        occurred_at=report.run_at,
        actor=report.verified_by,
        object_type=BucketEventObjectType.VERIFICATION_REPORT,
        object_id=report.verification_report_id,
        payload={
            "calculation_revision_id": report.calculation_revision_id,
            "work_unit_id": work_unit.work_unit_id,
            "modelo": work_unit.modelo,
            "filing_year": str(work_unit.filing_year),
            "period": work_unit.period.registry_token,
            "completeness_status": report.completeness_status.value,
            "finding_count": str(len(report.findings)),
            "missing_required_count": str(len(report.missing_required_casilla_ids)),
        },
    )
