"""Real-path tests for the verify-time invoice-drift gate.

Modelo 347 worked by hand: two received invoices of 2,500.00 base plus 21 % IVA
are 3,025.00 each, so the supplier's annual record is 6,050.00; without one of
them it is 3,025.00, still above the 3,005.06 floor. Modelo 303 worked by hand:
an issued invoice of 1,000.00 at 21 % carries 210.00, equal to the sale the
ledger already holds, so the invoice screen passes and the draft calculates.
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.catalogue_creation import build_catalogue_lifecycle_ports
from cadrumo.adapters.persistence.profile.catalogue_reads import build_invoice_catalogue_read_ports
from cadrumo.adapters.persistence.profile.counterparty_establishment import CounterpartyEstablishmentRepository
from cadrumo.adapters.persistence.profile.filing_drafts import ModeloDraftRepository
from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_verification_reports import VerificationReportCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.tests.event_history_adoption import adopt_event_history
from cadrumo.adapters.persistence.profile.tests.modelo_export_ports_support import modelo_export_ports_for_test
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.errors import SecureObjectRevisionConflictError
from cadrumo.adapters.persistence.storage.operator_scope import build_operator_scope_ports
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    seed_test_profile_record,
    upsert_test_profile_facts,
)
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.aggregation.invoice_filing_fingerprint import (
    capture_invoice_fingerprint,
    evaluate_invoice_fingerprint,
    fingerprint_scope_is_narrower,
    invoice_row_fingerprint,
)
from cadrumo.application.aggregation.renta_imputation import ImputationCriteria, declared_imputation_criteria
from cadrumo.application.invoices.catalogue_lifecycle import (
    CatalogueInvoicePatch,
    remove_catalogue_invoice,
    update_catalogue_invoice,
)
from cadrumo.application.ledger.counterparty_establishment import record_counterparty_filing_name
from cadrumo.application.ledger.persistence_ports import LedgerPersistenceConflictError
from cadrumo.application.modelo import quickfile_operation as quickfile_operation_module
from cadrumo.application.modelo import verification_actions as verification_module
from cadrumo.application.modelo.action_errors import ModeloVerificationRaceError
from cadrumo.application.modelo.calculation_bucket_actions import (
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from cadrumo.application.modelo.edit_services import calculation_head_digest
from cadrumo.application.modelo.export import export_modelo_revision
from cadrumo.application.modelo.export_contracts import ModeloExportCommand, ModeloExportEvidenceMissingError
from cadrumo.application.modelo.invoice_drift_gate import INVOICES_SUPERSEDED_FILED_KEY
from cadrumo.application.modelo.operation_definitions import ModeloWorkVerifyExecutor
from cadrumo.application.modelo.operation_shared import MODELO_WORK_VERIFY_OPERATION_DEFINITION_ID
from cadrumo.application.modelo.quickfile import QuickfileStage, QuickfileStageStatus
from cadrumo.application.modelo.quickfile_operation import (
    QUICKFILE_OPERATION_DEFINITION_ID,
    QuickfileExecutionResult,
    QuickfileExecutor,
)
from cadrumo.application.modelo.quickfile_operation_contracts import QuickfileCalculationInputs, QuickfileRequest
from cadrumo.application.modelo.quickfile_operation_ports import QuickfileOperationPorts, QuickfileOperationPortsFactory
from cadrumo.application.modelo.sealed_source_drift import (
    SealedSourceReads,
    require_sources_current_for_export,
    sealed_source_drift_findings,
)
from cadrumo.application.modelo.tests.m036_operation_support import CommitFence
from cadrumo.application.modelo.verification_actions import verify_modelo_revision_with_preconditions
from cadrumo.application.modelo.verification_preconditions import ModeloVerificationResult
from cadrumo.application.modelo.verification_repository_ports import VerificationRepositoryBundle
from cadrumo.application.modelo.work_form_findings import finding_door_action_id
from cadrumo.application.modelo.work_form_next_step import ModeloFormNextAction
from cadrumo.application.modelo.work_lifecycle import create_work_unit
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.application.modelo.work_verification_contracts import ModeloWorkVerifyRequest
from cadrumo.application.modelo.workbench_read import (
    ModeloWorkbenchFilingStateReadV1,
    read_modelo_workbench_filing_state,
)
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.next_step import OperationVerifyWorkStepV1, error_next_step
from cadrumo.application.operations.public_period import PublicPeriod
from cadrumo.application.tests.operation_host_fakes import RecordingEvents, RecordingOperands, executor_context
from cadrumo.application.user_profile import profile_record_repository
from cadrumo.application.user_profile.capsule_record import ProfileRecordMigrationRequiredError, ProfileRecordStore
from cadrumo.application.user_profile.tests.persona_profile_facts import persona_facts_beneath
from cadrumo.application.wizard.status import taxpayer_profile_from_record
from cadrumo.application.workflow.run_models import WorkflowResult
from cadrumo.core.config import override_settings
from cadrumo.core.errors.error_codes import get_registered_error_code
from cadrumo.core.errors.hierarchy import CadrumoError
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.operations import OperationEffect, profile_operation_subject
from cadrumo.core.period import Period
from cadrumo.core.secure_object_write import SecureObjectWriteUnit
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.filing.declared_party_name import DeclaredPartyFilingName, DeclaredPartyKind
from cadrumo.domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus, operation_performed_role
from cadrumo.domain.invoices.models import Invoice, InvoiceLine, derive_invoice_id
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue
from cadrumo.domain.iva.classification import TransactionKind
from cadrumo.domain.iva.oss import OssIossRegime
from cadrumo.domain.iva.schema import InvoiceKind, IvaCategory
from cadrumo.domain.modelos.calculation_repository import upsert_calculation_revision
from cadrumo.domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id_from_revision,
)
from cadrumo.domain.modelos.errors import ModeloValidationError
from cadrumo.domain.modelos.invoice_fingerprint import InvoiceRowFingerprint, invoice_snapshot_fingerprint
from cadrumo.domain.modelos.verification_report import (
    ModeloVerificationFinding,
    ModeloVerificationFindingKind,
    ModeloVerificationFindingSeverity,
    VerificationReport,
)
from cadrumo.domain.modelos.work_unit import WorkUnit
from cadrumo.domain.transactions.enums import TransactionDirection
from cadrumo.domain.transactions.models import TransactionCatalogue
from cadrumo.domain.user_profile.tests.imputation_criterion_facts import cash_criterion_facts
from cadrumo.domain.user_profile.tests.profile_creation_authority import (
    profile_creation_context_for_test,
)
from cadrumo.domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from cadrumo.entrypoints.adapter_composition_work_ports import (
    build_calculation_action_ports,
    build_ledger_membership_ports,
    build_verification_repository_bundle,
)
from cadrumo.entrypoints.operation_composition_inputs import build_modelo_workbench_read_ports
from cadrumo.entrypoints.quickfile_operation_composition import build_quickfile_operation_ports
from cadrumo.entrypoints.tests.profile_persistence.ledger_drift_support import (
    BUCKET_ID as IRENE_BUCKET,
)
from cadrumo.entrypoints.tests.profile_persistence.ledger_drift_support import (
    TAX_ID,
    calculate_irene,
    calculate_irene_revision,
    iva_transaction,
    workflow_profile,
)
from cadrumo.entrypoints.tests.profile_persistence.verification_repository_support import (
    build_test_certificate_secret_backend_factory,
)
from cadrumo.tests.env_scope import ready_clave_settings

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_BUCKET = "34700000-0000-4000-8000-000000000348"
_YEAR = 2025
_REVISION_ID = "2025-y-siguientes"
_T0 = datetime(2026, 1, 10, 10, 0, tzinfo=UTC)
_T1 = datetime(2026, 1, 10, 11, 0, tzinfo=UTC)
_LATER = itertools.count()
_DRIFT_KEY = "application.modelo.findings.invoice_fingerprint_drift"
_ABSENT_KEY = "application.modelo.findings.invoice_fingerprint_absent"
_SUPPLIER = "B00015016"
_ROW_IMPORTE = "modelo-347-contraparte-row-importe"
_OPERATOR_SCOPE_PORTS = build_operator_scope_ports()


def _profile_facts() -> tuple[UserProfileFact, ...]:
    return persona_facts_beneath(
        (
            UserProfileFact(path="identity.tax_id", value=TAX_ID),
            UserProfileFact(path="identity.name", value="Ready"),
            UserProfileFact(path="identity.surnames", value="Operator"),
            UserProfileFact(path="activities.description", value="invoice-drift"),
            UserProfileFact(path="censo.activity_start_date", value=date(2020, 1, 1)),
            UserProfileFact(path="withholding.colegio_concertado", value=False),
        )
    )


def _later() -> datetime:
    """Each lifecycle step strictly after every calculation and verify before it."""
    return datetime(2026, 4, 20, 12, 0, tzinfo=UTC) + timedelta(hours=next(_LATER))


def _invoice(
    number: str,
    *,
    issued_at: date,
    kind: InvoiceKind = InvoiceKind.RECEIVED,
    bucket_id: str = _BUCKET,
    tax_id: str = _SUPPLIER,
    base: Decimal = Decimal("2500.00"),
    iva: Decimal = Decimal("525.00"),
) -> Invoice:
    grand_total = base + iva
    return Invoice(
        invoice_class=InvoiceClass.from_registry("ORDINARIA"),
        invoice_id=derive_invoice_id(
            kind=kind,
            invoice_number=number,
            issued_at=issued_at,
            counterparty_tax_id=tax_id,
            currency="EUR",
            grand_total=grand_total,
        ),
        bucket_id=bucket_id,
        kind=kind,
        invoice_number=number,
        issued_at=issued_at,
        counterparty_name="PROVEEDOR GRANDE SL",
        counterparty_tax_id=tax_id,
        counterparty_country="ES",
        iva_category=IvaCategory("domestic_general"),
        base_total=base,
        iva_total=iva,
        grand_total=grand_total,
        currency="EUR",
        lines=(
            InvoiceLine(
                description="Operacion interior",
                quantity=Decimal("1"),
                unit_price=base,
                subtotal=base,
                iva_rate=IvaRate.from_registry("RATE_21"),
                iva_amount=iva,
            ),
        ),
        payment_status=PaymentStatus.PAID,
    )


@dataclass(frozen=True)
class _M347:
    objects: SecureObjectRepository
    invoices: InvoiceCatalogueRepository
    calculations: CalculationRevisionCatalogueRepository
    work_unit: WorkUnit
    first: Invoice
    second: Invoice


def _calculate(work_unit: WorkUnit, *, clock: datetime = _T1) -> CalculationRevision:
    with bundled_indexed_authority().operation() as operation:
        return calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            ports=build_calculation_action_ports(bucket_id=work_unit.bucket_id, operation=operation),
            clock=clock,
        ).revision


def _verify(revision_id: str, *, bucket_id: str, objects: SecureObjectRepository) -> VerificationReport:
    with bundled_indexed_authority().operation() as operation:
        repos = replace(
            build_verification_repository_bundle(bucket_id, operation=operation),
            ledger_membership_ports=build_ledger_membership_ports(
                bucket_id=bucket_id,
                transaction_repository=TransactionCatalogueRepository(bucket_id=bucket_id, objects=objects),
            ),
        )
        return _verify_with_bundle(revision_id, repos, operation).report


def _verify_with_bundle(
    revision_id: str, repos: VerificationRepositoryBundle, operation: PinnedAuthorityOperation
) -> ModeloVerificationResult:
    return verify_modelo_revision_with_preconditions(
        revision_id,
        certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
        actor="operator",
        workflow_profile=workflow_profile(),
        settings=ready_clave_settings(TAX_ID),
        verification_repositories=repos,
        clock=_later(),
        operator_scope_ports=_OPERATOR_SCOPE_PORTS,
        operation=operation,
    )


def _with_key(report: VerificationReport, key: str) -> list[ModeloVerificationFinding]:
    return [finding for finding in report.findings if finding.message_locale_key == key]


def _drift_counts(report: VerificationReport) -> tuple[object, object, object]:
    (finding,) = _with_key(report, _DRIFT_KEY)
    assert finding.kind is ModeloVerificationFindingKind.STALE_CALCULATION
    assert finding.severity is ModeloVerificationFindingSeverity.BLOCKING
    facts = finding.message_facts
    return facts["changed_count"], facts["removed_count"], facts["added_count"]


def _supplier_importe(revision: CalculationRevision) -> Decimal:
    (value,) = revision.row_binding_values[_ROW_IMPORTE].values()
    return Decimal(value)


@pytest.fixture
def m347(tmp_path: Path, authority_operation: PinnedAuthorityOperation) -> Iterator[_M347]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        adopt_event_history(profile.bucket_id)
        seed_test_profile_record(
            create_user_profile_record(
                setup_state=ProfileSetupState.COMPLETE,
                profile_id=_BUCKET,
                facts=_profile_facts(),
                created_at=_T0,
                updated_at=_T0,
                context=profile_creation_context_for_test(),
            ),
        )
        objects = profile.repository
        invoices = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects)
        first = _invoice("P-001", issued_at=date(_YEAR, 2, 10))
        second = _invoice("P-002", issued_at=date(_YEAR, 8, 10))
        invoices.save(build_invoice_catalogue((first, second)), operation=authority_operation)
        with bundled_indexed_authority().operation() as operation:
            work_unit = create_work_unit(
                bucket_id=_BUCKET,
                modelo="347",
                filing_year=_YEAR,
                period=Period.from_year_and_code(_YEAR, "0A"),
                revision_id=_REVISION_ID,
                ports=WorkLifecyclePorts(
                    work_unit_repository=WorkUnitCatalogueRepository(objects=objects),
                    bucket_event_repository=BucketEventHistoryRepository(objects=objects),
                ),
                operation=operation,
                clock=_T0,
            )
        yield _M347(
            objects=objects,
            invoices=invoices,
            calculations=CalculationRevisionCatalogueRepository(objects=objects),
            work_unit=work_unit,
            first=first,
            second=second,
        )


def _stored(fixture: _M347, revision_id: str, operation: PinnedAuthorityOperation) -> CalculationRevision:
    stored = fixture.calculations.load(operation=operation).get(revision_id)
    assert stored is not None
    return stored


def _verify_m347(fixture: _M347, revision: CalculationRevision) -> VerificationReport:
    return _verify(revision.calculation_revision_id, bucket_id=_BUCKET, objects=fixture.objects)


def _rekey_invoice(m347: _M347, operation: PinnedAuthorityOperation) -> Invoice:
    return update_catalogue_invoice(
        bucket_id=_BUCKET,
        invoice_id=m347.first.invoice_id,
        patch=CatalogueInvoicePatch(taxable_base=Decimal("2000.00")),
        ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET, operation=operation),
        occurred_at=_later(),
        authority=operation,
    ).invoice


def test_invoice_rekey_after_workflow_publishes_only_a_refusal(
    m347: _M347, monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    revision = _calculate(m347.work_unit)
    original_gate = verification_module.run_revision_workflow_gate

    def gate_then_rekey(**kwargs) -> WorkflowResult:
        result = original_gate(**kwargs)
        assert _rekey_invoice(m347, operation=operation).invoice_id != m347.first.invoice_id
        return result

    monkeypatch.setattr(verification_module, "run_revision_workflow_gate", gate_then_rekey)
    report = _verify_m347(m347, revision)

    assert _drift_counts(report) == (0, 1, 1)
    assert not report.granted_verificado_completo
    stored = m347.calculations.load(operation=operation).revisions[revision.calculation_revision_id]
    assert stored == revision
    reports = VerificationReportCatalogueRepository(bucket_id=_BUCKET, objects=m347.objects)
    assert list(reports.load().reports.values()) == [report]
    events = BucketEventHistoryRepository(objects=m347.objects).load().events.values()
    assert [event.event_type for event in events if event.object_id == report.verification_report_id] == [
        BucketEventType.MODELO_VERIFICATION_REFUSED,
    ]


def test_an_invoice_a_verified_revision_read_is_rekeyed_and_the_revision_stays_as_verified(
    m347: _M347, operation: PinnedAuthorityOperation
) -> None:
    revision = _calculate(m347.work_unit)
    report = _verify_m347(m347, revision)
    assert report.granted_verificado_completo, report.findings
    sealed = m347.calculations.load(operation=operation).revisions[revision.calculation_revision_id]
    assert sealed.state is CalculationRevisionState.VERIFICADO_COMPLETO

    rekeyed = _rekey_invoice(m347, operation=operation)

    assert rekeyed.invoice_id != m347.first.invoice_id
    assert m347.first.invoice_id not in m347.invoices.load(operation=operation).invoices
    assert m347.calculations.load(operation=operation).revisions[revision.calculation_revision_id] == sealed


def test_direct_refusal_after_a_competing_seal_replays_the_grant(
    m347: _M347, monkeypatch: pytest.MonkeyPatch, *, operation: PinnedAuthorityOperation
) -> None:
    revision = _calculate(m347.work_unit)
    original_invoices = m347.invoices.load(operation=operation)
    _rekey_invoice(m347, operation=operation)
    with bundled_indexed_authority().operation() as operation:
        repos = build_verification_repository_bundle(_BUCKET, operation=operation)
        read_reports = repos.verification.load_revisioned
        entered_publication = False
        winner: VerificationReport | None = None

        def epoch() -> str:
            nonlocal entered_publication
            entered_publication = True
            return repos.publication_source_epoch()

        def read_after_seal(*, operation: PinnedAuthorityOperation):
            nonlocal winner
            if entered_publication and winner is None:
                m347.invoices.save(original_invoices, operation=operation)
                winner = _verify_m347(m347, revision)
                assert winner.granted_verificado_completo, winner.findings
            return read_reports(operation=operation)

        def commit_with_current_epoch(unit: SecureObjectWriteUnit, draft_revision_id: str, _epoch: str) -> None:
            # Report and event revisions were read after the competing seal.
            # Neutralize the source epoch here to exercise the draft CAS itself.
            repos.commit_publication(unit, draft_revision_id, repos.publication_source_epoch())

        monkeypatch.setattr(repos.verification, "load_revisioned", read_after_seal)
        outcome = _verify_with_bundle(
            revision.calculation_revision_id,
            replace(repos, publication_source_epoch=epoch, commit_publication=commit_with_current_epoch),
            operation,
        )
        assert winner is not None
        assert not outcome.published
        assert outcome.report == winner
        assert list(repos.verification.load(operation=operation).reports.values()) == [winner]
        assert (
            _stored(m347, revision.calculation_revision_id, operation=operation).state
            is CalculationRevisionState.VERIFICADO_COMPLETO
        )
        assert _verification_events(m347) == [BucketEventType.MODELO_VERIFICATION_PASSED]


def test_a_grant_whose_workflow_inputs_moved_refuses_as_a_replayable_race_with_the_verify_door(
    m347: _M347, *, operation: PinnedAuthorityOperation
) -> None:
    revision = _calculate(m347.work_unit)
    with bundled_indexed_authority().operation() as operation:
        repos = build_verification_repository_bundle(_BUCKET, operation=operation)
        reads = itertools.count()

        def epoch_moves_after_the_workflow() -> str:
            epoch = repos.publication_source_epoch()
            return epoch if next(reads) == 0 else f"{epoch}-moved"

        with pytest.raises(LedgerPersistenceConflictError) as raced:
            _verify_with_bundle(
                revision.calculation_revision_id,
                replace(repos, publication_source_epoch=epoch_moves_after_the_workflow),
                operation,
            )
        assert isinstance(raced.value, ModeloVerificationRaceError)
        assert get_registered_error_code(type(raced.value)).code == "LOCKED_MODELO_VERIFICATION_RACE"
        assert raced.value.translated_message == "application.modelo.errors.verification_race_workflow_changed"
        step = error_next_step(raced.value, OutputLanguage.EN)
        assert isinstance(step, OperationVerifyWorkStepV1)
        assert step.work_unit_id == m347.work_unit.work_unit_id
        assert not repos.verification.load(operation=operation).reports
        assert _stored(m347, revision.calculation_revision_id, operation=operation) == revision
        assert _verification_events(m347) == []

    replayed = _verify_m347(m347, revision)
    assert replayed.granted_verificado_completo, replayed.findings
    assert (
        _stored(m347, revision.calculation_revision_id, operation=operation).state
        is CalculationRevisionState.VERIFICADO_COMPLETO
    )


def _verification_events(m347: _M347) -> list[BucketEventType]:
    return [
        event.event_type
        for event in BucketEventHistoryRepository(objects=m347.objects).load().events.values()
        if event.event_type in (BucketEventType.MODELO_VERIFICATION_PASSED, BucketEventType.MODELO_VERIFICATION_REFUSED)
    ]


def test_direct_grant_checks_sources_in_the_batch_after_revalidation(m347: _M347) -> None:
    revision = _calculate(m347.work_unit)
    with bundled_indexed_authority().operation() as operation:
        repos = build_verification_repository_bundle(_BUCKET, operation=operation)

        def rekey_then_commit(unit: SecureObjectWriteUnit, draft_revision_id: str, epoch: str) -> None:
            assert _rekey_invoice(m347, operation=operation).invoice_id != m347.first.invoice_id
            repos.commit_publication(unit, draft_revision_id, epoch)

        with pytest.raises(SecureObjectRevisionConflictError):
            _verify_with_bundle(
                revision.calculation_revision_id, replace(repos, commit_publication=rekey_then_commit), operation
            )
        assert not repos.verification.load(operation=operation).reports
        assert _stored(m347, revision.calculation_revision_id, operation=operation) == revision
        assert _verification_events(m347) == []


def test_publication_refuses_a_profile_that_requires_migration(m347: _M347, monkeypatch: pytest.MonkeyPatch) -> None:
    revision = _calculate(m347.work_unit)
    run_gate = verification_module.run_revision_workflow_gate
    workflow_finished = False
    load_profile = ProfileRecordStore.load

    def gate_then_expose_legacy_profile(**kwargs) -> WorkflowResult:
        nonlocal workflow_finished
        result = run_gate(**kwargs)
        workflow_finished = True
        return result

    def load_profile_with_late_schema_change(store: ProfileRecordStore):
        if workflow_finished:
            version = store.session.profile_decode_context.schema.version
            raise ProfileRecordMigrationRequiredError(version - 1, version)
        return load_profile(store)

    def unexpected_migration(*_args, **_kwargs) -> None:
        pytest.fail("verification publication attempted to migrate a profile")

    monkeypatch.setattr(verification_module, "run_revision_workflow_gate", gate_then_expose_legacy_profile)
    monkeypatch.setattr(ProfileRecordStore, "load", load_profile_with_late_schema_change)
    monkeypatch.setattr(profile_record_repository, "migrate_profile_record_on_open", unexpected_migration)
    with bundled_indexed_authority().operation() as operation:
        repos = build_verification_repository_bundle(_BUCKET, operation=operation)
        with pytest.raises(ProfileRecordMigrationRequiredError):
            _verify_with_bundle(revision.calculation_revision_id, repos, operation)
        assert not repos.verification.load(operation=operation).reports
        assert _stored(m347, revision.calculation_revision_id, operation=operation) == revision
        assert _verification_events(m347) == []


@pytest.mark.parametrize("earlier_draft_write", [False, True], ids=["refusal-only", "approved-draft-retained"])
def test_standalone_cas_conflict_settles_the_confirmed_effect(
    m347: _M347, *, earlier_draft_write: bool, operation: PinnedAuthorityOperation
) -> None:
    revision = _calculate(m347.work_unit)
    original_invoices = m347.invoices.load(operation=operation)
    if not earlier_draft_write:
        _rekey_invoice(m347, operation=operation)

    def factory(
        bucket_id: str,
        *,
        operation: PinnedAuthorityOperation,
        mutation_writer: Callable[[Callable[[], None]], None] | None = None,
    ) -> VerificationRepositoryBundle:
        repos = build_verification_repository_bundle(bucket_id, operation=operation, mutation_writer=mutation_writer)

        def mutate_then_commit(unit: SecureObjectWriteUnit, draft_revision_id: str, epoch: str) -> None:
            if earlier_draft_write:
                _rekey_invoice(m347, operation=operation)
            else:
                m347.invoices.save(original_invoices, operation=operation)
            repos.commit_publication(unit, draft_revision_id, epoch)

        return replace(repos, commit_publication=mutate_then_commit)

    executor = ModeloWorkVerifyExecutor(
        certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
        operator_scope_ports=_OPERATOR_SCOPE_PORTS,
        profile_resolver=lambda _operation, as_of=None: workflow_profile(),
        verification_repository_bundle_factory=factory,
    )
    request = OperationRequest[ModeloWorkVerifyRequest](
        definition_id=MODELO_WORK_VERIFY_OPERATION_DEFINITION_ID,
        subject_ref=m347.work_unit.work_unit_id,
        payload=ModeloWorkVerifyRequest(calculation_revision_id=revision.calculation_revision_id, actor="operator"),
    )
    events = RecordingEvents()
    operands = RecordingOperands("synthetic-verify-result")
    fence = CommitFence()
    settings = ready_clave_settings(TAX_ID)
    with (
        bundled_indexed_authority().operation() as operation,
        override_settings(
            cadrumo_auth_provider=settings.cadrumo_auth_provider,
            cadrumo_clave_movil_dni_nie=settings.cadrumo_clave_movil_dni_nie,
        ),
    ):
        context = executor_context(
            MODELO_WORK_VERIFY_OPERATION_DEFINITION_ID,
            profile_id=_BUCKET,
            operation=operation,
            cancellation=fence,
            events=events,
            operands=operands,
        )
        with pytest.raises(SecureObjectRevisionConflictError):
            asyncio.run(executor.execute(request, context))
        reports = VerificationReportCatalogueRepository(bucket_id=_BUCKET, objects=m347.objects)
        assert not reports.load(operation=operation).reports

    assert events.effects == [
        OperationEffect.UNKNOWN,
        OperationEffect.PARTIAL if earlier_draft_write else OperationEffect.NONE,
    ]
    assert not fence.active
    assert not operands.stored
    assert (
        bool(tuple(ModeloDraftRepository(bucket_id=_BUCKET, objects=m347.objects).iter_drafts())) is earlier_draft_write
    )
    assert _stored(m347, revision.calculation_revision_id, operation=operation) == revision
    assert _verification_events(m347) == []


def test_quickfile_rechecks_the_rekey_inside_publication_authority(
    m347: _M347, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    fence = CommitFence()
    original_gate = verification_module.run_revision_workflow_gate
    workflow_finished = False

    def gate_then_rekey(**kwargs) -> WorkflowResult:
        nonlocal workflow_finished
        assert not fence.active
        result = original_gate(**kwargs)
        assert _rekey_invoice(m347, operation=operation).invoice_id != m347.first.invoice_id
        workflow_finished = True
        return result

    def factory(
        *, profile_id: UUID, operation: PinnedAuthorityOperation, mutation_writer: Callable[[Callable[[], None]], None]
    ) -> QuickfileOperationPorts:
        ports = build_quickfile_operation_ports(
            profile_id=profile_id, operation=operation, mutation_writer=mutation_writer
        )

        def source_epoch() -> str:
            assert fence.active is workflow_finished
            return ports.verification.publication_source_epoch()

        def commit(unit: SecureObjectWriteUnit, draft_revision_id: str, epoch: str) -> None:
            assert fence.active
            ports.verification.commit_publication(unit, draft_revision_id, epoch)

        return replace(
            ports,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            verification=replace(ports.verification, publication_source_epoch=source_epoch, commit_publication=commit),
        )

    monkeypatch.setattr(verification_module, "run_revision_workflow_gate", gate_then_rekey)
    output = tmp_path / "synthetic-export.txt"
    result = _quickfile(m347, output, fence, factory)
    projection = result.projection
    assert projection.stopped_at_stage is QuickfileStage.VERIFY, projection.stages
    assert projection.stages[-1].status is QuickfileStageStatus.SKIPPED
    assert projection.verification_report is not None, projection.stages[-2]
    assert not output.exists()
    reports = VerificationReportCatalogueRepository(bucket_id=_BUCKET, objects=m347.objects)
    (report,) = reports.load().reports.values()
    assert _drift_counts(report) == (0, 1, 1)
    assert not report.granted_verificado_completo
    assert (
        m347.calculations.load(operation=operation).revisions[report.calculation_revision_id].state
        is CalculationRevisionState.BORRADOR
    )


def test_quickfile_verifies_the_profile_edited_after_ports_are_built(
    m347: _M347, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    verified_values: list[bool | None] = []
    workflow_values: list[bool | None] = []
    evaluate = verification_module.collect_verification_gate_findings
    run_gate = verification_module.run_revision_workflow_gate

    def factory(
        *, profile_id: UUID, operation: PinnedAuthorityOperation, mutation_writer: Callable[[Callable[[], None]], None]
    ) -> QuickfileOperationPorts:
        before_edit = build_quickfile_operation_ports(
            profile_id=profile_id, operation=operation, mutation_writer=mutation_writer
        )
        before_edit_taxpayer = taxpayer_profile_from_record(
            before_edit.profile.record, schema=operation.profile_schema(), authority=operation
        )
        assert before_edit_taxpayer.colegio_concertado is False
        # Quickfile's own taxpayer stays the one captured before the edit.
        monkeypatch.setattr(
            quickfile_operation_module, "taxpayer_profile_from_record", lambda *_args, **_kwargs: before_edit_taxpayer
        )
        upsert_test_profile_facts(_BUCKET, (UserProfileFact(path="withholding.colegio_concertado", value=True),))
        current = build_quickfile_operation_ports(
            profile_id=profile_id, operation=operation, mutation_writer=mutation_writer
        )
        # Calculate against the new record.
        return replace(
            current,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
        )

    def collect(**kwargs):
        verified_values.append(kwargs["workflow_profile"].colegio_concertado)
        return evaluate(**kwargs)

    def run(**kwargs) -> WorkflowResult:
        workflow_values.append(kwargs["profile"].colegio_concertado)
        return run_gate(**kwargs)

    monkeypatch.setattr(verification_module, "collect_verification_gate_findings", collect)
    monkeypatch.setattr(verification_module, "run_revision_workflow_gate", run)
    result = _quickfile(m347, tmp_path / "synthetic-profile-edit.txt", CommitFence(), factory)

    assert verified_values == [True, True], result.projection.stages
    assert workflow_values == [True]


def _quickfile(
    m347: _M347, output: Path, fence: CommitFence, ports_factory: QuickfileOperationPortsFactory
) -> QuickfileExecutionResult:
    operands = RecordingOperands("synthetic-quickfile-result")
    request = OperationRequest[QuickfileRequest](
        definition_id=QUICKFILE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET),
        payload=QuickfileRequest(
            profile_id=UUID(_BUCKET),
            modelo=str(m347.work_unit.modelo),
            period=PublicPeriod.from_period(m347.work_unit.period),
            output_path=str(output),
            actor="synthetic-operator",
            inputs=QuickfileCalculationInputs(),
        ),
    )
    settings = ready_clave_settings(TAX_ID)
    with (
        bundled_indexed_authority().operation() as operation,
        override_settings(
            cadrumo_auth_provider=settings.cadrumo_auth_provider,
            cadrumo_clave_movil_dni_nie=settings.cadrumo_clave_movil_dni_nie,
        ),
    ):
        context = executor_context(
            QUICKFILE_OPERATION_DEFINITION_ID,
            profile_id=_BUCKET,
            operation=operation,
            cancellation=fence,
            events=RecordingEvents(),
            operands=operands,
        )
        asyncio.run(QuickfileExecutor(ports_factory).execute(request, context))

    (result,) = operands.stored
    assert isinstance(result, QuickfileExecutionResult)
    return result


def test_m347_removal_is_reported_and_recalculating_gives_the_worked_figure(
    m347: _M347, operation: PinnedAuthorityOperation
) -> None:
    revision = _calculate(m347.work_unit)
    assert _supplier_importe(revision) == Decimal("6050.00")

    remove_catalogue_invoice(
        bucket_id=_BUCKET,
        invoice_id=m347.second.invoice_id,
        ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET, operation=operation),
    )

    report = _verify_m347(m347, revision)
    assert _drift_counts(report) == (0, 1, 0)
    assert report.granted_verificado_completo is False
    assert (
        _stored(m347, revision.calculation_revision_id, operation=operation).state is CalculationRevisionState.BORRADOR
    )
    # A finding only: the stored figure stands until the operator recalculates.
    assert _supplier_importe(_stored(m347, revision.calculation_revision_id, operation=operation)) == Decimal("6050.00")

    recalculated = _calculate(m347.work_unit, clock=_later())
    assert _supplier_importe(recalculated) == Decimal("3025.00")
    assert _verify_m347(m347, recalculated).granted_verificado_completo is True


def test_m347_untouched_draft_is_granted_and_a_sealed_revision_leaves_the_invoice_writable(
    m347: _M347, operation: PinnedAuthorityOperation
) -> None:
    """The control for every refusal here, and the limit of the gate.

    A grant seals the revision and verify then returns its report unchanged. The
    invoice catalogue is data the calculation read, so removing an invoice is a
    write the revision does not hold.
    """
    revision = _calculate(m347.work_unit)
    granted = _verify_m347(m347, revision)
    assert granted.granted_verificado_completo is True
    assert not _with_key(granted, _DRIFT_KEY)

    sealed = m347.calculations.load(operation=operation).revisions[revision.calculation_revision_id]
    remove_catalogue_invoice(
        bucket_id=_BUCKET,
        invoice_id=m347.second.invoice_id,
        ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET, operation=operation),
    )
    assert m347.second.invoice_id not in m347.invoices.load(operation=operation).invoices
    assert m347.calculations.load(operation=operation).revisions[revision.calculation_revision_id] == sealed


def _seal_m347(m347: _M347) -> CalculationRevision:
    """A verified M347 whose file can be written: the supplier's filing name is stated."""
    with bundled_indexed_authority().operation() as operation:
        record_counterparty_filing_name(
            bucket_id=_BUCKET,
            tax_identifier=_SUPPLIER,
            filing_name=DeclaredPartyFilingName(kind=DeclaredPartyKind.ENTITY, razon_social="PROVEEDOR GRANDE SL"),
            asserted_by="operator",
            asserted_at=_T0,
            repository=CounterpartyEstablishmentRepository(objects=m347.objects),
            operation=operation,
        )
    revision = _calculate(m347.work_unit)
    assert _verify_m347(m347, revision).granted_verificado_completo is True
    return revision


def _export_m347(revision: CalculationRevision, output: Path) -> None:
    with bundled_indexed_authority().operation() as operation:
        export_modelo_revision(
            ModeloExportCommand(
                calculation_revision_id=revision.calculation_revision_id, output_path=output, actor="operator"
            ),
            workflow_profile=workflow_profile(),
            export_ports=modelo_export_ports_for_test(bucket_id=_BUCKET),
            clock=_later(),
            operation=operation,
        )


def _filing_state(m347: _M347) -> ModeloWorkbenchFilingStateReadV1:
    """The declaration as the workbench reads it, through the ports production binds."""
    with bundled_indexed_authority().operation() as operation:
        return read_modelo_workbench_filing_state(
            m347.work_unit.work_unit_id,
            bucket_id=_BUCKET,
            ports=build_modelo_workbench_read_ports(_BUCKET, operation),
            operation=operation,
            language=OutputLanguage.EN,
        )


def _form_findings(state: ModeloWorkbenchFilingStateReadV1, key: str) -> list[ModeloVerificationFinding]:
    return [issue.finding for issue in state.load.summary.issues if issue.finding.message_locale_key == key]


def _remove_second_invoice(m347: _M347, operation: PinnedAuthorityOperation) -> None:
    remove_catalogue_invoice(
        bucket_id=_BUCKET,
        invoice_id=m347.second.invoice_id,
        ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET, operation=operation),
    )


def test_a_verified_revision_whose_invoices_did_not_change_exports_and_its_form_reports_nothing(
    m347: _M347, tmp_path: Path
) -> None:
    revision = _seal_m347(m347)
    output = tmp_path / "unchanged-347.txt"

    _export_m347(revision, output)

    assert output.stat().st_size > 0
    state = _filing_state(m347)
    assert not _form_findings(state, _DRIFT_KEY)
    assert not state.load.summary.calculation_out_of_date


def test_a_verified_revision_whose_invoice_was_removed_is_refused_by_export_and_reported_by_its_form(
    m347: _M347, tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    revision = _seal_m347(m347)
    _remove_second_invoice(m347, operation)
    output = tmp_path / "changed-347.txt"

    with pytest.raises(ModeloExportEvidenceMissingError) as refused:
        _export_m347(revision, output)

    assert refused.value.translated_message == "application.modelo.errors.export_invoice_drift"
    context = refused.value.context
    assert context is not None
    assert (context["changed_count"], context["removed_count"], context["added_count"]) == (0, 1, 0)
    assert not output.exists()

    state = _filing_state(m347)
    (finding,) = _form_findings(state, _DRIFT_KEY)
    assert finding.severity is ModeloVerificationFindingSeverity.BLOCKING
    assert state.next_step is not None
    assert state.next_step.action is ModeloFormNextAction.RECALCULATE


def test_a_verified_revision_without_a_fingerprint_still_exports(
    m347: _M347, tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """What its invoices were is unknown, which verify disclosed and never held a grant for."""
    revision = _seal_m347(m347)
    sealed = _stored(m347, revision.calculation_revision_id, operation=operation)
    m347.calculations.save(
        upsert_calculation_revision(
            m347.calculations.load(operation=operation),
            sealed.model_copy(update={"invoice_fingerprint": None}),
            authority=operation,
        ),
        operation=operation,
    )
    _remove_second_invoice(m347, operation)
    output = tmp_path / "unknown-347.txt"

    _export_m347(revision, output)

    assert output.stat().st_size > 0


def test_recalculating_a_verified_revision_whose_invoice_edit_moved_no_figure_lets_it_be_verified_and_exported(
    m347: _M347, tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """The figures repeat, so the id repeats: the revision is a draft again and its new grant exports."""
    revision = _seal_m347(m347)
    update_catalogue_invoice(
        bucket_id=_BUCKET,
        invoice_id=m347.first.invoice_id,
        patch=CatalogueInvoicePatch(payment_status=PaymentStatus.PENDING),
        ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET, operation=operation),
        occurred_at=_T1,
        authority=operation,
    )
    output = tmp_path / "again-347.txt"
    with pytest.raises(ModeloExportEvidenceMissingError):
        _export_m347(revision, output)

    recalculated = _calculate(m347.work_unit, clock=_later())

    assert recalculated.calculation_revision_id == revision.calculation_revision_id
    stored = _stored(m347, revision.calculation_revision_id, operation=operation)
    assert stored.state is CalculationRevisionState.BORRADOR
    assert _verify_m347(m347, recalculated).granted_verificado_completo is True
    _export_m347(revision, output)
    assert output.stat().st_size > 0


def test_recalculating_a_verified_revision_whose_records_did_not_change_leaves_it_verified(
    m347: _M347, operation: PinnedAuthorityOperation
) -> None:
    revision = _seal_m347(m347)
    sealed = _stored(m347, revision.calculation_revision_id, operation=operation)

    _calculate(m347.work_unit, clock=_later())

    assert _stored(m347, revision.calculation_revision_id, operation=operation) == sealed


def test_a_filed_revision_whose_invoice_was_removed_exports_as_filed_and_its_form_opens_the_amendment(
    m347: _M347, operation: PinnedAuthorityOperation
) -> None:
    revision = _seal_m347(m347)
    sealed = _stored(m347, revision.calculation_revision_id, operation=operation)
    filed = sealed.model_copy(
        update={"state": CalculationRevisionState.PRESENTADO, "filed_at": _later(), "filed_by": "operator"}
    )
    _remove_second_invoice(m347, operation)
    ports = build_calculation_action_ports(bucket_id=_BUCKET, operation=operation)
    reads = SealedSourceReads(
        transactions=ports.transaction_repository,
        invoices=m347.invoices,
        observations=ports.observation_repository,
        filings=ports.filing_repository,
    )

    require_sources_current_for_export(filed, m347.work_unit, reads=reads, operation=operation)
    (finding,) = sealed_source_drift_findings(filed, m347.work_unit, reads=reads, operation=operation)

    assert finding.message_locale_key == INVOICES_SUPERSEDED_FILED_KEY
    assert finding.severity is ModeloVerificationFindingSeverity.WARNING
    assert finding_door_action_id(finding) == "operator.modelo.work.amend"


def test_m347_blocked_draft_cannot_be_exported_or_filed(
    m347: _M347, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    revision = _calculate(m347.work_unit)
    remove_catalogue_invoice(
        bucket_id=_BUCKET,
        invoice_id=m347.second.invoice_id,
        ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET, operation=operation),
    )
    report = _verify_m347(m347, revision)
    assert report.granted_verificado_completo is False
    output = tmp_path / "refused-347.txt"

    with bundled_indexed_authority().operation() as operation, pytest.raises(CadrumoError) as refused:
        export_modelo_revision(
            ModeloExportCommand(
                calculation_revision_id=revision.calculation_revision_id,
                output_path=output,
                actor="operator",
            ),
            workflow_profile=workflow_profile(),
            export_ports=modelo_export_ports_for_test(bucket_id=_BUCKET),
            clock=_later(),
            operation=operation,
        )
    assert "export_revision_state_refused" in str(refused.value.translated_message)
    assert not output.exists()


def test_m347_addition_is_reported(m347: _M347, authority_operation: PinnedAuthorityOperation) -> None:
    revision = _calculate(m347.work_unit)

    added = _invoice("P-003", issued_at=date(_YEAR, 5, 5))
    m347.invoices.save(
        build_invoice_catalogue((*m347.invoices.load(operation=authority_operation).values(), added)),
        operation=authority_operation,
    )
    assert _drift_counts(_verify_m347(m347, revision)) == (0, 0, 1)


def test_m347_invoice_of_another_year_is_out_of_scope(
    m347: _M347, authority_operation: PinnedAuthorityOperation
) -> None:
    revision = _calculate(m347.work_unit)
    other_year = _invoice("P-OTHER", issued_at=date(_YEAR + 1, 2, 10))
    m347.invoices.save(
        build_invoice_catalogue((*m347.invoices.load(operation=authority_operation).values(), other_year)),
        operation=authority_operation,
    )
    assert _verify_m347(m347, revision).granted_verificado_completo is True


@pytest.mark.parametrize(
    "patch",
    [
        CatalogueInvoicePatch(counterparty_name="OTRO NOMBRE SL"),
        CatalogueInvoicePatch(retention_rate=Decimal("0.15"), retention_amount=Decimal("375.00")),
        CatalogueInvoicePatch(payment_status=PaymentStatus.PENDING),
    ],
    ids=["counterparty", "retention", "payment_status"],
)
def test_m347_material_edit_is_reported(
    m347: _M347, patch: CatalogueInvoicePatch, operation: PinnedAuthorityOperation
) -> None:
    revision = _calculate(m347.work_unit)
    update_catalogue_invoice(
        bucket_id=_BUCKET,
        invoice_id=m347.first.invoice_id,
        patch=patch,
        ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET, operation=operation),
        occurred_at=_T1,
        authority=operation,
    )
    assert _drift_counts(_verify_m347(m347, revision)) == (1, 0, 0)


@pytest.mark.parametrize(
    "patch",
    [
        CatalogueInvoicePatch(notes="llamar al proveedor"),
        CatalogueInvoicePatch(series="A"),
        CatalogueInvoicePatch(payment_id="f" * 64),
    ],
    ids=["notes", "series", "payment_id"],
)
def test_m347_display_only_edit_is_not_drift(
    m347: _M347, patch: CatalogueInvoicePatch, operation: PinnedAuthorityOperation
) -> None:
    revision = _calculate(m347.work_unit)
    update_catalogue_invoice(
        bucket_id=_BUCKET,
        invoice_id=m347.first.invoice_id,
        patch=patch,
        ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET, operation=operation),
        occurred_at=_T1,
        authority=operation,
    )
    assert not _with_key(_verify_m347(m347, revision), _DRIFT_KEY)


def test_an_edit_that_moves_no_figure_clears_on_recalculation(m347: _M347, operation: PinnedAuthorityOperation) -> None:
    """Payment status moves no Modelo 347 figure, so the id repeats and the pin must follow."""
    revision = _calculate(m347.work_unit)
    update_catalogue_invoice(
        bucket_id=_BUCKET,
        invoice_id=m347.first.invoice_id,
        patch=CatalogueInvoicePatch(payment_status=PaymentStatus.PENDING),
        ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET, operation=operation),
        occurred_at=_T1,
        authority=operation,
    )
    assert _with_key(_verify_m347(m347, revision), _DRIFT_KEY)

    recalculated = _calculate(m347.work_unit, clock=_later())

    assert recalculated.calculation_revision_id == revision.calculation_revision_id
    assert not _with_key(_verify_m347(m347, recalculated), _DRIFT_KEY)


def test_old_revision_reports_no_fingerprint_and_keeps_its_identity_and_digests(
    m347: _M347, operation: PinnedAuthorityOperation
) -> None:
    fingerprinted = _calculate(m347.work_unit)
    assert fingerprinted.invoice_fingerprint is not None
    identity = derive_calculation_revision_id_from_revision(fingerprinted)

    old = fingerprinted.model_copy(update={"invoice_fingerprint": None})
    assert derive_calculation_revision_id_from_revision(old) == identity
    dumped = old.model_dump(mode="json")
    assert "invoice_fingerprint" not in dumped
    # What a build without the field would have digested: the same dump, key absent.
    assert calculation_head_digest(old) == calculation_head_digest(
        fingerprinted.model_copy(update={"invoice_fingerprint": None})
    )
    with_key_dropped = fingerprinted.model_dump(mode="json")
    del with_key_dropped["invoice_fingerprint"]
    assert with_key_dropped == dumped

    m347.calculations.save(
        upsert_calculation_revision(m347.calculations.load(operation=operation), old, authority=operation),
        operation=operation,
    )
    stored = _stored(m347, old.calculation_revision_id, operation=operation)
    assert stored.invoice_fingerprint is None

    remove_catalogue_invoice(
        bucket_id=_BUCKET,
        invoice_id=m347.second.invoice_id,
        ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET, operation=operation),
    )
    report = _verify_m347(m347, stored)
    (finding,) = _with_key(report, _ABSENT_KEY)
    assert finding.severity is ModeloVerificationFindingSeverity.WARNING
    assert not _with_key(report, _DRIFT_KEY)


def test_fingerprint_round_trips_through_the_encrypted_store(m347: _M347, operation: PinnedAuthorityOperation) -> None:
    revision = _calculate(m347.work_unit)
    stored = _stored(m347, revision.calculation_revision_id, operation=operation)
    fingerprint = stored.invoice_fingerprint
    assert fingerprint is not None
    assert fingerprint == revision.invoice_fingerprint
    assert {row.invoice_id for row in fingerprint.rows} == {
        m347.first.invoice_id,
        m347.second.invoice_id,
    }
    # Only digests sit on the record: no figure, name or tax id.
    dumped = fingerprint.model_dump_json()
    assert _SUPPLIER not in dumped
    assert "PROVEEDOR" not in dumped
    assert "2500" not in dumped


def test_m303_invoice_moved_out_of_the_period_registers_and_back_in_clears(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=IRENE_BUCKET) as profile:
        objects = profile.repository
        invoices = InvoiceCatalogueRepository(bucket_id=IRENE_BUCKET, objects=objects)
        # A sale no seeded movement pays: an unlinked movement with the same
        # figures would be the same operation counted twice, a blocking finding.
        sale_invoice = _invoice(
            "V-001",
            kind=InvoiceKind.ISSUED,
            issued_at=date(2026, 2, 15),
            bucket_id=IRENE_BUCKET,
            base=Decimal("400.00"),
            iva=Decimal("84.00"),
        ).model_copy(
            update={
                "operation_date": date(2026, 2, 15),
                "operation_date_role": operation_performed_role(authority=operation),
            }
        )
        invoices.save(build_invoice_catalogue((sale_invoice,)), operation=operation)
        with bundled_indexed_authority().operation() as operation:
            revision, *_ = calculate_irene_revision(objects, operation=operation)
        assert revision.invoice_fingerprint is not None
        assert [row.invoice_id for row in revision.invoice_fingerprint.rows] == [sale_invoice.invoice_id]

        def verify() -> VerificationReport:
            return _verify(revision.calculation_revision_id, bucket_id=IRENE_BUCKET, objects=objects)

        assert not _with_key(verify(), _DRIFT_KEY)

        ports = build_catalogue_lifecycle_ports(bucket_id=IRENE_BUCKET, operation=operation)
        update_catalogue_invoice(
            bucket_id=IRENE_BUCKET,
            invoice_id=sale_invoice.invoice_id,
            patch=CatalogueInvoicePatch(operation_date=date(2026, 4, 2)),
            ports=ports,
            occurred_at=_T1,
            authority=operation,
        )
        assert _drift_counts(verify()) == (0, 1, 0)

        update_catalogue_invoice(
            bucket_id=IRENE_BUCKET,
            invoice_id=sale_invoice.invoice_id,
            patch=CatalogueInvoicePatch(operation_date=date(2026, 2, 16)),
            ports=ports,
            occurred_at=_T1,
            authority=operation,
        )
        assert _drift_counts(verify()) == (1, 0, 0)


def test_m303_second_quarter_invoice_addition_does_not_touch_the_first(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=IRENE_BUCKET) as profile:
        objects = profile.repository
        with bundled_indexed_authority().operation() as operation:
            revision, *_ = calculate_irene_revision(objects, operation=operation)
        invoices = InvoiceCatalogueRepository(bucket_id=IRENE_BUCKET, objects=objects)
        invoices.save(
            build_invoice_catalogue(
                (_invoice("V-Q2", kind=InvoiceKind.ISSUED, issued_at=date(2026, 5, 2), bucket_id=IRENE_BUCKET),)
            ),
            operation=authority_operation,
        )
        report = _verify(revision.calculation_revision_id, bucket_id=IRENE_BUCKET, objects=objects)
        assert not _with_key(report, _DRIFT_KEY)

        invoices.save(
            build_invoice_catalogue(
                (
                    *invoices.load(operation=authority_operation).values(),
                    _invoice("V-Q1", kind=InvoiceKind.ISSUED, issued_at=date(2026, 2, 2), bucket_id=IRENE_BUCKET),
                )
            ),
            operation=authority_operation,
        )
        report = _verify(revision.calculation_revision_id, bucket_id=IRENE_BUCKET, objects=objects)
        assert _drift_counts(report) == (0, 0, 1)


def test_m303_paying_movement_reclassified_after_calculation_registers_as_invoice_drift(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """The invoice is the IVA source and its paying movement only payment evidence, yet the
    movement's recorded deduction classification is what lets the invoice's cuota be
    deducted. The movement is no ledger source, so the invoice anchor must see it move.
    """
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=IRENE_BUCKET) as profile:
        objects = profile.repository
        sale = iva_transaction(
            "irene-sale-linked", direction=TransactionDirection.INCOMING, taxable_base=Decimal("1000.00")
        )
        purchase = iva_transaction(
            "irene-purchase-linked", direction=TransactionDirection.OUTGOING, taxable_base=Decimal("5000.00")
        )
        purchase_invoice = _invoice(
            "P-LINK",
            issued_at=purchase.raw.booked_date,
            bucket_id=IRENE_BUCKET,
            base=Decimal("5000.00"),
            iva=Decimal("1050.00"),
        ).model_copy(update={"linked_transaction_ids": (purchase.transaction_id,)})
        purchase = purchase.model_copy(update={"invoice_id": purchase_invoice.invoice_id})
        InvoiceCatalogueRepository(bucket_id=IRENE_BUCKET, objects=objects).save(
            build_invoice_catalogue((purchase_invoice,)), operation=authority_operation
        )
        with bundled_indexed_authority().operation() as operation:
            revision, *_, tx_repo = calculate_irene_revision(objects, operation=operation, rows=(sale, purchase))
        # The sale carries its own figures; the purchase is the invoice's payment, not a source.
        assert revision.source_transaction_ids == (sale.transaction_id,)
        assert revision.ledger_filing_snapshot is not None
        assert [row.transaction_id for row in revision.ledger_filing_snapshot.rows] == [sale.transaction_id]
        assert revision.invoice_fingerprint is not None
        assert [row.invoice_id for row in revision.invoice_fingerprint.rows] == [purchase_invoice.invoice_id]

        def verify() -> VerificationReport:
            return _verify(revision.calculation_revision_id, bucket_id=IRENE_BUCKET, objects=objects)

        assert not _with_key(verify(), _DRIFT_KEY)
        work_unit = WorkUnitCatalogueRepository(objects=objects).load().work_units[revision.work_unit_id]
        with bundled_indexed_authority().operation() as operation:
            registry_revision = operation.revision(work_unit.modelo, work_unit.revision_id)
        # A digest of the version before cannot see the paying movement, so it cannot prove the draft current.
        assert fingerprint_scope_is_narrower(
            revision.invoice_fingerprint.model_copy(update={"field_set_version": 4}),
            revision=registry_revision,
            work_unit=work_unit,
            criteria=declared_imputation_criteria(None),
            authority=operation,
        )
        assert not fingerprint_scope_is_narrower(
            revision.invoice_fingerprint,
            revision=registry_revision,
            work_unit=work_unit,
            criteria=declared_imputation_criteria(None),
            authority=operation,
        )

        # Above the art. 108 escaso-valor bound the invoice is no deduction authority of its own:
        # only the movement's recorded classification lets its cuota be deducted.
        reclassified = purchase.model_copy(update={"deduction_fact_kind": None, "deduction_provenance": None})
        tx_repo.save(
            TransactionCatalogue.from_transactions((sale, reclassified), authority=authority_operation),
            operation=authority_operation,
        )
        assert _drift_counts(verify()) == (1, 0, 0)

        # Independent of the anchor: calculating again from the moved movement is refused.
        with pytest.raises(CadrumoError) as refused:
            calculate_irene(work_unit)
        assert refused.value.context is not None
        assert refused.value.context["reason"] == "invoice_deduction_family_unresolved"


def test_m130_scope_under_cash_is_the_invoices_linked_to_a_contributor(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """Under cash, income evidence reads a retention only through the row the invoice is linked to."""
    criteria = ImputationCriteria(facts=cash_criterion_facts(2026))
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        contributor = "a" * 64
        linked = _invoice("V-LINK", kind=InvoiceKind.ISSUED, issued_at=date(2026, 2, 2)).model_copy(
            update={"linked_transaction_ids": (contributor,)}
        )
        unlinked = _invoice("V-LOOSE", kind=InvoiceKind.ISSUED, issued_at=date(2026, 2, 3))
        invoices = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository)
        invoices.save(build_invoice_catalogue((linked, unlinked)), operation=authority_operation)
        ports = build_invoice_catalogue_read_ports(bucket_id=_BUCKET)
        with bundled_indexed_authority().operation() as operation:
            period = Period.from_year_and_code(2026, "1T")
            revision = operation.snapshot("130", filing_year=2026, period="1T").revision
            work_unit = WorkUnit.model_construct(
                bucket_id=_BUCKET, modelo="130", filing_year=2026, period=period, revision_id=revision.id
            )
            snapshot = capture_invoice_fingerprint(
                work_unit=work_unit,
                revision=revision,
                contributors=frozenset({contributor}),
                ports=ports,
                criteria=criteria,
                captured_at=_T1,
                authority=operation,
            )
            assert snapshot is not None
            assert [row.invoice_id for row in snapshot.rows] == [linked.invoice_id]

            invoices.save(
                build_invoice_catalogue((linked.model_copy(update={"retention_amount": Decimal("150.00")}), unlinked)),
                operation=operation,
            )
            verdict = evaluate_invoice_fingerprint(
                snapshot,
                work_unit=work_unit,
                revision=revision,
                contributors=frozenset({contributor}),
                ports=ports,
                criteria=criteria,
                authority=operation,
            )
    assert verdict.changed == (linked.invoice_id,)


def test_m369_exterior_period_scope_has_no_issue_date_span(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """An exterior period scopes by devengo in its quarter, not by a calendar span of its own."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        oss = {
            "oss_ioss_regime": OssIossRegime("union_scheme"),
            "oss_transaction_kind": TransactionKind("oss_union_services"),
        }
        inside = _invoice("OSS-1", kind=InvoiceKind.ISSUED, issued_at=date(2026, 2, 2)).model_copy(update=oss)
        other_quarter = _invoice("OSS-2", kind=InvoiceKind.ISSUED, issued_at=date(2026, 5, 2)).model_copy(update=oss)
        domestic = _invoice("V-1", kind=InvoiceKind.ISSUED, issued_at=date(2026, 2, 3))
        invoices = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository)
        invoices.save(build_invoice_catalogue((inside, other_quarter, domestic)), operation=authority_operation)
        with bundled_indexed_authority().operation() as operation:
            revision = operation.snapshot("369", filing_year=2026, period="EXT-1T").revision
            work_unit = WorkUnit.model_construct(
                bucket_id=_BUCKET,
                modelo="369",
                filing_year=2026,
                period=Period.from_year_and_code(2026, "EXT-1T"),
                revision_id=revision.id,
            )
            snapshot = capture_invoice_fingerprint(
                work_unit=work_unit,
                revision=revision,
                contributors=frozenset(),
                ports=build_invoice_catalogue_read_ports(bucket_id=_BUCKET),
                criteria=declared_imputation_criteria(None),
                captured_at=_T1,
                authority=operation,
            )
    assert snapshot is not None
    assert [row.invoice_id for row in snapshot.rows] == [inside.invoice_id]


def _base_invoice() -> Invoice:
    return _invoice("P-001", issued_at=date(_YEAR, 2, 10))


def _edited(update: dict[str, object]) -> Invoice:
    """Apply a field update, where a ``line.`` key edits the invoice's only line."""
    base = _base_invoice()
    line_update = {key.removeprefix("line."): value for key, value in update.items() if key.startswith("line.")}
    invoice_update = {key: value for key, value in update.items() if not key.startswith("line.")}
    if line_update:
        invoice_update["lines"] = (base.lines[0].model_copy(update=line_update),)
    return base.model_copy(update=invoice_update)


@pytest.mark.parametrize(
    "update",
    [
        {"kind": InvoiceKind.ISSUED},
        {"issued_at": date(_YEAR, 2, 11)},
        {"operation_date": date(_YEAR, 2, 11)},
        {"payment_status": PaymentStatus.PENDING},
        {"counterparty_name": "OTRO SL"},
        {"counterparty_tax_id": "B00010157"},
        {"counterparty_country": "FR"},
        {"base_total": Decimal("2500.01")},
        {"iva_total": Decimal("525.01")},
        {"grand_total": Decimal("3025.01")},
        {"currency": "USD"},
        {"fx_rate": Decimal("0.9")},
        {"linked_transaction_ids": ("b" * 64,)},
        {"is_subvencion_ayuda": True},
        {"outside_economic_activity": False},
        {"retention_amount": Decimal("1")},
        {"recargo_amount": Decimal("1")},
        {"suplido_amount": Decimal("1")},
        {"collected_on_behalf_of_tax_id": "B00010157"},
        {"collected_on_behalf_of_name": "BENEFICIARIO"},
        {"rectifies_invoice_number": "P-000"},
        {"line.subtotal": Decimal("2400.00")},
        {"line.iva_amount": Decimal("500.00")},
    ],
    ids=lambda update: next(iter(update)),
)
def test_every_calculation_fact_moves_the_row_digest(
    update: dict[str, object], authority_operation: PinnedAuthorityOperation
) -> None:
    assert invoice_row_fingerprint(_edited(update), authority=authority_operation) != invoice_row_fingerprint(
        _base_invoice(), authority=authority_operation
    )


@pytest.mark.parametrize(
    "update",
    [
        {"notes": "nota"},
        {"series": "A"},
        {"issuer_address": "Calle Mayor 1"},
        {"recipient_address": "Calle Menor 2"},
        {"exemption_reference": "art. 20"},
        {"payment_id": "pago"},
        {"retention_rate": Decimal("0.15")},
        {"fx_rate_date": date(_YEAR, 2, 10)},
        {"fx_rate_source": "BCE"},
        {"updated_at": _T1},
        {"line.description": "Otro texto"},
    ],
    ids=lambda update: next(iter(update)),
)
def test_display_facts_do_not_move_the_row_digest(
    update: dict[str, object], authority_operation: PinnedAuthorityOperation
) -> None:
    assert invoice_row_fingerprint(_edited(update), authority=authority_operation) == invoice_row_fingerprint(
        _base_invoice(), authority=authority_operation
    )


def test_a_paying_movement_fact_the_iva_screen_reads_moves_the_current_digest_and_no_older_one(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    movement = iva_transaction("paying", direction=TransactionDirection.OUTGOING, taxable_base=Decimal("2500.00"))
    invoice = _base_invoice().model_copy(update={"linked_transaction_ids": (movement.transaction_id,)})
    unclassified = movement.model_copy(update={"deduction_fact_kind": None, "deduction_provenance": None})
    assert invoice_row_fingerprint(
        invoice, paying_movements=(movement,), authority=authority_operation
    ) != invoice_row_fingerprint(invoice, paying_movements=(unclassified,), authority=authority_operation)
    assert invoice_row_fingerprint(
        invoice, paying_movements=(movement,), authority=authority_operation
    ) != invoice_row_fingerprint(invoice, authority=authority_operation)
    assert invoice_row_fingerprint(
        invoice, field_set_version=4, paying_movements=(movement,), authority=authority_operation
    ) == (
        invoice_row_fingerprint(
            invoice, field_set_version=4, paying_movements=(unclassified,), authority=authority_operation
        )
    )
    relabelled = movement.model_copy(update={"raw": movement.raw.model_copy(update={"description": "otro"})})
    assert invoice_row_fingerprint(
        invoice, paying_movements=(relabelled,), authority=authority_operation
    ) == invoice_row_fingerprint(invoice, paying_movements=(movement,), authority=authority_operation)


def test_the_number_a_correction_names_moves_the_current_digest_and_no_older_one(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """Renumbering decides which invoice a correction reduces, so the current digest holds it."""
    edited = _edited({"invoice_number": "P-999"})
    assert invoice_row_fingerprint(edited, authority=authority_operation) != invoice_row_fingerprint(
        _base_invoice(), authority=authority_operation
    )
    assert invoice_row_fingerprint(
        edited, field_set_version=3, authority=authority_operation
    ) == invoice_row_fingerprint(_base_invoice(), field_set_version=3, authority=authority_operation)


def test_a_stored_older_version_keeps_reading_its_own_fields(authority_operation: PinnedAuthorityOperation) -> None:
    """A version-1 digest is what a stored draft holds, so what version 2 adds must not move it."""
    edited = _edited({"rectifies_invoice_number": "P-000"})
    assert invoice_row_fingerprint(
        edited, field_set_version=1, authority=authority_operation
    ) == invoice_row_fingerprint(_base_invoice(), field_set_version=1, authority=authority_operation)
    assert invoice_row_fingerprint(
        edited, field_set_version=2, authority=authority_operation
    ) != invoice_row_fingerprint(_base_invoice(), field_set_version=2, authority=authority_operation)


def test_digest_is_canonical_over_decimal_scale_and_order(authority_operation: PinnedAuthorityOperation) -> None:
    base = _base_invoice()
    line = base.lines[0]
    rescaled = base.model_copy(
        update={
            "base_total": Decimal("2500.0"),
            "lines": (line.model_copy(update={"iva_amount": Decimal("525.000")}),),
        }
    )
    assert invoice_row_fingerprint(rescaled, authority=authority_operation) == invoice_row_fingerprint(
        base, authority=authority_operation
    )

    other_line = line.model_copy(update={"subtotal": Decimal("1.00"), "iva_amount": Decimal("0.21")})
    forward = base.model_copy(update={"lines": (line, other_line), "linked_transaction_ids": ("a", "b")})
    backward = base.model_copy(update={"lines": (other_line, line), "linked_transaction_ids": ("b", "a")})
    assert invoice_row_fingerprint(forward, authority=authority_operation) == invoice_row_fingerprint(
        backward, authority=authority_operation
    )

    first = InvoiceRowFingerprint(invoice_id="a" * 64, fingerprint="c" * 64)
    second = InvoiceRowFingerprint(invoice_id="b" * 64, fingerprint="d" * 64)
    assert invoice_snapshot_fingerprint((first, second)) == invoice_snapshot_fingerprint((second, first))


def test_unknown_field_set_version_is_refused(authority_operation: PinnedAuthorityOperation) -> None:
    with pytest.raises(ModeloValidationError):
        invoice_row_fingerprint(_base_invoice(), field_set_version=99, authority=authority_operation)
