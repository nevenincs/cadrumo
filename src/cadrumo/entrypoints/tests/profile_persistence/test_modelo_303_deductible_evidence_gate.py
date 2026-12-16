"""Modelo 303 filing-grade gate for deductible IVA evidence gaps."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.entrypoints.tests.profile_persistence.verification_repository_support import (
    build_test_certificate_secret_backend_factory,
)

from ....adapters.persistence.profile.buckets import BucketEventHistoryRepository
from ....adapters.persistence.profile.calculation_observations import IvaWalletDecisionRepository
from ....adapters.persistence.profile.catalogue_creation import build_catalogue_creation_ports
from ....adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from ....adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from ....adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
from ....adapters.persistence.profile.modelos_verification_reports import VerificationReportCatalogueRepository
from ....adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from ....adapters.persistence.profile.tests.filing_report_support import seed_filing_gate_report
from ....adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from ....adapters.persistence.profile.tests.modelo_export_ports_support import modelo_export_ports_for_test
from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....adapters.persistence.profile.tests.ready_profile_support import seed_persona_profile
from ....adapters.persistence.profile.tests.secure_objects_fixture import secure_objects
from ....adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ....adapters.persistence.storage.attachment import AttachmentStore
from ....adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.aggregation.ledger_filing_snapshot import (
    compute_ledger_filing_evidence,
    compute_ledger_filing_snapshot,
)
from ....application.calculations.tests.filing_evidence import general_m303_filing_evidence
from ....application.invoices.catalogue_creation import build_catalogue_invoice, create_catalogue_invoice
from ....application.ledger.action_ports import LedgerActionPorts
from ....application.ledger.actions_manual import link_manual_transaction_invoice
from ....application.ledger.evidence import PurchaseInvoiceEvidenceService
from ....application.ledger.manual_update import attach_manual_transaction_evidence
from ....application.modelo.calculation_bucket_actions import (
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from ....application.modelo.export import export_modelo_revision
from ....application.modelo.export_contracts import ModeloExportCommand, ModeloExportEvidenceMissingError
from ....application.modelo.export_ports import ModeloExportPorts
from ....application.modelo.filing_action_ports import FilingActionPorts
from ....application.modelo.filing_actions import ModeloFilingEvidenceMissingError, file_modelo_revision
from ....application.modelo.verification_actions import verify_modelo_revision_with_preconditions
from ....application.modelo.verification_finding_contracts import ISSUED_INVOICE_SOURCE_DOCUMENT_MISSING_KEY
from ....application.modelo.verification_gate_findings import missing_evidence_findings
from ....application.modelo.verification_repository_ports import VerificationRepositoryBundle
from ....application.modelo.work_form_findings import ModeloFormIssue
from ....application.modelo.work_form_next_step import ModeloFormNextAction, form_next_step
from ....application.modelo.work_form_service import load_modelo_work_form
from ....application.modelo.work_lifecycle import create_work_unit
from ....application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from ....application.tests.operator_scope_fakes import (
    build_inward_operator_scope_ports_for_active_route,
)
from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.external_constants import OutputLanguage
from ....core.iva_deduction_fact import IvaDeductionEvidenceAuthority, IvaDeductionFactKind
from ....core.period import Period
from ....domain.attachments.enums import AttachmentKind, AttachmentSource
from ....domain.attachments.service import AttachmentBytesContent, AttachmentIngestionRequest, add_attachment
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.deadlines.models import TaxpayerProfile
from ....domain.iva.deduction_facts import IvaDeductionClassificationProvenance
from ....domain.iva.schema import InvoiceKind, IvaCategory
from ....domain.iva_compensation.reconciliation import IvaCompensationReconciliationDecision
from ....domain.modelos.calculation_repository import upsert_calculation_revision
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.verification_report import (
    ModeloVerificationFinding,
    ModeloVerificationFindingKind,
    ModeloVerificationFindingSeverity,
    VerificationCompletenessStatus,
    VerificationReport,
)
from ....domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.ledger_walk import every_transaction
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....tests.env_scope import ready_clave_settings
from ....tests.pdf_fixtures import text_pdf_bytes
from ...adapter_composition_work_ports import (
    build_calculation_action_ports,
    build_filing_action_ports,
    build_ledger_evidence_ports,
    build_verification_repository_bundle,
)
from .ledger_drift_support import raw_transaction
from .ready_profile_taxpayer import persona_tax_id
from .verification_substance_support import workflow_profile as plain_workflow_profile

_OPERATOR_SCOPE_PORTS = build_inward_operator_scope_ports_for_active_route()

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET_ID = "30300000-0000-4000-8000-000000000303"


__all__ = ["secure_objects"]


@pytest.fixture
def bucket_id() -> str:
    return _BUCKET_ID


_TAX_ID = persona_tax_id("alta.titular")
_YEAR = 2026
_PERIOD = "1T"
_T0 = datetime(2026, 1, 10, 10, 0, tzinfo=UTC)
_CALCULATED_AT = datetime(2026, 4, 5, 10, 0, tzinfo=UTC)
_VERIFIED_AT = datetime(2026, 4, 6, 10, 0, tzinfo=UTC)


def _inward_export_ports(
    *,
    objects: SecureObjectRepository,
    calculation: CalculationRevisionCatalogueRepository,
    work_unit: WorkUnitCatalogueRepository,
    filing: ModeloRecordCatalogueRepository,
    verification: VerificationReportCatalogueRepository,
    bucket_event: BucketEventHistoryRepository,
    transaction: TransactionCatalogueRepository,
) -> ModeloExportPorts:
    """Compose typed export ports over the same persisted repositories."""
    return modelo_export_ports_for_test(
        bucket_id=_BUCKET_ID,
        taxpayer_tax_id=_TAX_ID,
        secure_objects=objects,
        calculation=calculation,
        work_unit=work_unit,
        filing=filing,
        verification=verification,
        bucket_event=bucket_event,
        transaction=transaction,
    )


def _verification_ports(
    *,
    operation: PinnedAuthorityOperation,
    wu_repo: WorkUnitCatalogueRepository,
    cr_repo: CalculationRevisionCatalogueRepository,
    filing_repo: ModeloRecordCatalogueRepository,
    vr_repo: VerificationReportCatalogueRepository,
    event_repo: BucketEventHistoryRepository,
    tx_repo: TransactionCatalogueRepository,
) -> VerificationRepositoryBundle:
    """Compose the complete verification bundle over the isolated repositories."""
    return replace(
        build_verification_repository_bundle(_BUCKET_ID, operation=operation),
        work_unit=wu_repo,
        calculation=cr_repo,
        filing=filing_repo,
        verification=vr_repo,
        bucket_event=event_repo,
        transaction=tx_repo,
    )


def _filing_ports(
    *,
    operation: PinnedAuthorityOperation,
    wu_repo: WorkUnitCatalogueRepository,
    cr_repo: CalculationRevisionCatalogueRepository,
    filing_repo: ModeloRecordCatalogueRepository,
    vr_repo: VerificationReportCatalogueRepository,
    event_repo: BucketEventHistoryRepository,
) -> FilingActionPorts:
    """Compose the complete filing bundle over the isolated repositories."""
    return replace(
        build_filing_action_ports(bucket_id=_BUCKET_ID, operation=operation),
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        filing_repository=filing_repo,
        verification_repository=vr_repo,
        bucket_event_repository=event_repo,
    )


@contextmanager
def _ledger_ports(
    *,
    objects: SecureObjectRepository,
    tx_repo: TransactionCatalogueRepository,
    event_repo: BucketEventHistoryRepository,
    invoice_repo: InvoiceCatalogueRepository | None = None,
) -> Generator[LedgerActionPorts]:
    """Yield canonical ledger ports while retaining isolated test stores."""
    with ledger_ports_for_test(
        bucket_id=_BUCKET_ID,
        objects=objects,
        transaction_repository=tx_repo,
        bucket_event_repository=event_repo,
        invoice_repository=invoice_repo,
    ) as ports:
        yield ports


_IVA_RATE = Decimal("0.21")


_DEVENGADA_TOTAL: CasillaId = validated_casilla_id("iva.cuota-devengada-total")
_DEDUCIBLE_TOTAL: CasillaId = validated_casilla_id("iva.cuota-deducible-total")
_RESULTADO: CasillaId = validated_casilla_id("iva.resultado-regimen-general")


def workflow_profile() -> TaxpayerProfile:
    return plain_workflow_profile(tax_id=_TAX_ID, activity_start_date=date(_YEAR, 1, 1))


def _wallet_decision() -> IvaCompensationReconciliationDecision:
    return IvaCompensationReconciliationDecision(
        taxpayer_nif=_TAX_ID,
        target_year=_YEAR,
        target_period=Period.from_year_and_code(_YEAR, _PERIOD),
        target_registry_snapshot_ref=published_authority_operation()
        .snapshot("303", filing_year=_YEAR, period=_PERIOD)
        .snapshot_ref,
        source_registry_snapshot_refs=(),
        selected_authority="aeat_wallet",
        selected_amount=Decimal("0.00"),
        wallet_amount=Decimal("0.00"),
        local_recurrence_amount=None,
        override_amount=None,
        divergence="match",
        blocked=False,
        stale_wallet=False,
        reason_identity="first_period_zero_aeat_wallet",
        wallet_captured_at=_CALCULATED_AT,
        decided_at=_CALCULATED_AT,
    )


def iva_transaction(
    provider_id: str,
    *,
    direction: TransactionDirection,
    taxable_base: Decimal,
) -> Transaction:
    iva_amount = (taxable_base * _IVA_RATE).quantize(Decimal("0.01"))
    booked_date = date(_YEAR, 2, 15)
    return Transaction.model_validate(
        {
            "raw": raw_transaction(
                provider_id,
                booked_date=booked_date,
                amount=taxable_base + iva_amount,
            ),
            "direction": direction,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "category_id": "material_oficina",
            "taxable_base": taxable_base,
            "iva_rate": _IVA_RATE,
            "iva_amount": iva_amount,
            # The deduction CLASSIFICATION axis, not the attached document. Input
            # IVA without an exact kind and provenance is dropped by the
            # aggregation gate before it can reach a casilla, which would leave
            # the deducible total at zero and make this module measure the wrong
            # thing. The scenario under test is untouched: no purchase-invoice
            # evidence record is attached, so the verify gate still has nothing
            # to resolve and still blocks.
            "deduction_fact_kind": (
                IvaDeductionFactKind.from_registry("domestic_current")
                if direction is TransactionDirection.OUTGOING
                else None
            ),
            "deduction_provenance": (
                IvaDeductionClassificationProvenance(
                    authority=IvaDeductionEvidenceAuthority.from_registry("invoice_evidence"),
                    source_locator=f"test-invoice:{provider_id}",
                    evidence_digest="a" * 64,
                )
                if direction is TransactionDirection.OUTGOING
                else None
            ),
            "classified_at": _T0,
            "classified_by": "manual",
        },
    )


def _iva_transaction(
    provider_id: str,
    *,
    direction: TransactionDirection,
    taxable_base: Decimal,
) -> Transaction:
    """Keep the protected aggregation test's private fixture reach intact."""
    return iva_transaction(provider_id, direction=direction, taxable_base=taxable_base)


def _repositories(
    objects: SecureObjectRepository,
) -> tuple[
    WorkUnitCatalogueRepository,
    CalculationRevisionCatalogueRepository,
    ModeloRecordCatalogueRepository,
    VerificationReportCatalogueRepository,
    BucketEventHistoryRepository,
    TransactionCatalogueRepository,
]:
    return (
        WorkUnitCatalogueRepository(objects=objects),
        CalculationRevisionCatalogueRepository(objects=objects),
        ModeloRecordCatalogueRepository(objects=objects),
        VerificationReportCatalogueRepository(objects=objects),
        BucketEventHistoryRepository(objects=objects),
        TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects),
    )


def _calculate_work_unit(
    work_unit_id: str, *, bucket_id: str, decision: IvaCompensationReconciliationDecision | None = None
) -> CalculationRevision:
    with bundled_indexed_authority().operation() as operation:
        return calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit_id,
            ports=build_calculation_action_ports(bucket_id=bucket_id, operation=operation),
            actor="operator",
            binding_values={
                "modelo-303-compensacion-pendiente-anteriores": Decimal("0.00"),
                "modelo-303-autoconsumo-promotor-base": Decimal("0.00"),
            },
            iva_compensation_decision=decision,
            clock=_CALCULATED_AT,
            filing_instance_evidence=general_m303_filing_evidence(
                Period.from_year_and_code(_YEAR, _PERIOD),
                reference="test:m303-deductible-evidence-gate",
                operation=operation,
            ),
        ).revision


def _calculate_irene_revision(
    objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> tuple[
    CalculationRevision,
    Transaction,
    Transaction,
    WorkUnitCatalogueRepository,
    CalculationRevisionCatalogueRepository,
    ModeloRecordCatalogueRepository,
    VerificationReportCatalogueRepository,
    BucketEventHistoryRepository,
    TransactionCatalogueRepository,
]:
    seed_persona_profile("autonomo-alta-reciente", bucket_id=_BUCKET_ID, at=_T0)
    wu_repo, cr_repo, filing_repo, vr_repo, event_repo, tx_repo = _repositories(objects)
    sale = iva_transaction(
        "irene-sale-no-evidence",
        direction=TransactionDirection.INCOMING,
        taxable_base=Decimal("1000.00"),
    )
    purchase = iva_transaction(
        "irene-purchase-no-evidence",
        direction=TransactionDirection.OUTGOING,
        taxable_base=Decimal("200.00"),
    )
    tx_repo.save(TransactionCatalogue.from_transactions((sale, purchase), authority=operation), operation=operation)
    snapshot = published_authority_operation().snapshot("303", filing_year=_YEAR, period=_PERIOD)
    work_unit = create_work_unit(
        bucket_id=_BUCKET_ID,
        modelo="303",
        filing_year=_YEAR,
        period=Period.from_year_and_code(_YEAR, _PERIOD),
        revision_id=snapshot.revision.id,
        ports=WorkLifecyclePorts(work_unit_repository=wu_repo, bucket_event_repository=event_repo),
        clock=_T0,
        operation=operation,
    )
    decision = _wallet_decision()
    IvaWalletDecisionRepository(objects=objects, operation=operation).save_decision(decision)
    revision = _calculate_work_unit(work_unit.work_unit_id, bucket_id=work_unit.bucket_id, decision=decision)
    return revision, sale, purchase, wu_repo, cr_repo, filing_repo, vr_repo, event_repo, tx_repo


def _recalculate_after_a_ledger_write(
    revision: CalculationRevision, *, wu_repo: WorkUnitCatalogueRepository
) -> CalculationRevision:
    """Take a new baseline: the facts moved, so the draft must read them again."""
    work_unit = wu_repo.load().get(revision.work_unit_id)
    assert work_unit is not None
    with bundled_indexed_authority().operation() as operation:
        return calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            ports=build_calculation_action_ports(bucket_id=work_unit.bucket_id, operation=operation),
            actor="operator",
            binding_values={
                "modelo-303-compensacion-pendiente-anteriores": Decimal("0.00"),
                "modelo-303-autoconsumo-promotor-base": Decimal("0.00"),
            },
            clock=_CALCULATED_AT,
            filing_instance_evidence=general_m303_filing_evidence(
                work_unit.period, reference="test:m303-deductible-evidence-gate", operation=operation
            ),
        ).revision


def _persist_legacy_verified_revision(
    revision: CalculationRevision,
    *,
    cr_repo: CalculationRevisionCatalogueRepository,
    tx_repo: TransactionCatalogueRepository,
    operation: PinnedAuthorityOperation,
) -> CalculationRevision:
    catalogue = every_transaction(tx_repo, operation=operation)
    snapshot = compute_ledger_filing_snapshot(
        source_transaction_ids=revision.source_transaction_ids,
        catalogue=catalogue,
        captured_at=_VERIFIED_AT,
    )
    evidence = compute_ledger_filing_evidence(
        source_transaction_ids=revision.source_transaction_ids,
        catalogue=catalogue,
        snapshot_fingerprint=snapshot.snapshot_fingerprint,
        captured_at=_VERIFIED_AT,
        legal_refs=tuple(dict.fromkeys(str(ref) for obs in revision.observations for ref in obs.legal_refs)),
        source_refs=tuple(dict.fromkeys(str(ref) for obs in revision.observations for ref in obs.source_refs)),
    )
    legacy = revision.model_copy(
        update={
            "state": CalculationRevisionState.VERIFICADO_COMPLETO,
            "verified_at": _VERIFIED_AT,
            "verified_by": "legacy-operator",
            "ledger_filing_snapshot": snapshot,
            "ledger_filing_evidence": evidence,
            "updated_at": _VERIFIED_AT,
        },
    )
    cr_repo.save(
        upsert_calculation_revision(cr_repo.load(operation=operation), legacy, authority=operation), operation=operation
    )
    return legacy


def _assert_blocked_report_carries_both_severities(report) -> None:
    assert report.granted_verificado_completo is False
    assert report.completeness_status is VerificationCompletenessStatus.BLOCKED
    blocking = [
        finding for finding in report.findings if finding.severity is ModeloVerificationFindingSeverity.BLOCKING
    ]
    warning = [finding for finding in report.findings if finding.severity is ModeloVerificationFindingSeverity.WARNING]
    assert blocking != []
    assert warning != []


def _evidence_findings_of(report: VerificationReport, revision: CalculationRevision) -> list[ModeloVerificationFinding]:
    expected_source_refs = tuple(dict.fromkeys(ref for obs in revision.observations for ref in obs.source_refs))
    evidence_findings = [
        finding
        for finding in report.findings
        if finding.source_refs == expected_source_refs
        and finding.kind in {ModeloVerificationFindingKind.BLOCKING_RULE, ModeloVerificationFindingKind.ADVISORY}
    ]
    assert evidence_findings
    assert all(finding.source_refs == expected_source_refs for finding in evidence_findings)
    assert all("deductible_iva_evidence" not in finding.source_refs for finding in evidence_findings)
    assert all("output_iva_evidence" not in finding.source_refs for finding in evidence_findings)
    assert all(
        "_" not in source_ref and "-" in source_ref
        for finding in evidence_findings
        for source_ref in finding.source_refs
    )
    return evidence_findings


def _assert_evidence_findings_split_blocking_and_advisory(evidence_findings) -> None:
    # The deductible finding is BLOCKING while the output side stays an
    # ADVISORY; each remains factual and has no persisted recovery prose.
    assert any(finding.kind is ModeloVerificationFindingKind.BLOCKING_RULE for finding in evidence_findings)
    assert any(finding.kind is ModeloVerificationFindingKind.ADVISORY for finding in evidence_findings)
    assert all("next_action" not in finding.model_dump(mode="json") for finding in evidence_findings)


def _assert_evidence_projections(verification, evidence_findings) -> None:
    evidence_projections = tuple(
        projection for projection in verification.finding_preconditions if projection.finding in evidence_findings
    )
    assert len(evidence_projections) == len(evidence_findings)
    assert all(
        projection.precondition_failure is not None
        and projection.precondition_failure.scenario_id == "modelo.work.verify.deductible_iva_evidence.missing"
        and projection.precondition_failure.verdict.action is None
        and projection.precondition_failure.verdict.no_recovery_outcome is not None
        for projection in evidence_projections
        if projection.finding.severity is ModeloVerificationFindingSeverity.BLOCKING
    )
    assert all(
        projection.precondition_failure is None
        for projection in evidence_projections
        if projection.finding.severity is ModeloVerificationFindingSeverity.WARNING
    )


def test_modelo_303_verify_blocks_on_deductible_gap_and_only_warns_on_the_output_gap(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    """A deductible gap refuses the grant; an output gap stays advisory.

    This inverts the previous expectation deliberately. The condition used to be
    advisory here and a hard refusal at export and local filing, so verify froze
    a gap-carrying bundle onto a revision that could then never be exported and,
    because the revision id is content-addressed over tax facts that an evidence
    attach does not change, could never be superseded either. Blocking at verify
    is what makes that state unreachable instead of merely unexportable.

    The output side is NOT promoted, and the asymmetry is the point: deducting
    input IVA requires the factura, while no CLI path mints issued-invoice
    evidence, so blocking output IVA would refuse a taxpayer who cannot comply.
    """
    revision, sale, purchase, wu_repo, cr_repo, filing_repo, vr_repo, event_repo, tx_repo = _calculate_irene_revision(
        secure_objects,
        operation=operation,
    )

    assert revision.casilla_values[_DEVENGADA_TOTAL] == sale.iva_amount
    assert revision.casilla_values[_DEDUCIBLE_TOTAL] == purchase.iva_amount
    assert sale.iva_amount is not None
    assert purchase.iva_amount is not None
    assert revision.casilla_values[_RESULTADO] == sale.iva_amount - purchase.iva_amount

    with bundled_indexed_authority().operation() as operation:
        verification = verify_modelo_revision_with_preconditions(
            revision.calculation_revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            actor="operator",
            workflow_profile=workflow_profile(),
            settings=ready_clave_settings(_TAX_ID),
            verification_repositories=_verification_ports(
                operation=operation,
                wu_repo=wu_repo,
                cr_repo=cr_repo,
                filing_repo=filing_repo,
                vr_repo=vr_repo,
                event_repo=event_repo,
                tx_repo=tx_repo,
            ),
            clock=_VERIFIED_AT,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        )
    report = verification.report

    _assert_blocked_report_carries_both_severities(report)
    evidence_findings = _evidence_findings_of(report, revision)
    _assert_evidence_findings_split_blocking_and_advisory(evidence_findings)
    _assert_evidence_projections(verification, evidence_findings)
    # The load-bearing half: a blocked verify must leave NO frozen bundle and a
    # still-open draft. If either moved, the operator would be locked out of the
    # target exactly as before, and the promotion would have changed the message
    # rather than the outcome.
    stored = cr_repo.load(operation=operation).get(revision.calculation_revision_id)
    assert stored is not None
    assert stored.state is CalculationRevisionState.BORRADOR
    assert stored.ledger_filing_evidence is None


def test_modelo_303_verify_uses_attached_purchase_invoice_evidence(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        revision, _sale, purchase, wu_repo, cr_repo, filing_repo, vr_repo, event_repo, tx_repo = (
            _calculate_irene_revision(profile.repository, operation=operation)
        )
        invoice = tmp_path / "supplier-invoice.pdf"
        invoice.write_bytes(text_pdf_bytes(("synthetic factura",)))
        evidence = PurchaseInvoiceEvidenceService(
            ports=build_ledger_evidence_ports(bucket_id=_BUCKET_ID),
        ).add(bucket_id=_BUCKET_ID, source_path=invoice)

        with _ledger_ports(objects=profile.repository, tx_repo=tx_repo, event_repo=event_repo) as ports:
            attached = attach_manual_transaction_evidence(
                bucket_id=_BUCKET_ID,
                transaction_id=purchase.transaction_id,
                purchase_invoice_evidence_id=evidence.record.evidence_id,
                actor="operator",
                ports=ports,
                occurred_at=_VERIFIED_AT,
                operation=operation,
            )

        assert attached.transaction.purchase_invoice_evidence_id == evidence.record.evidence_id
        reloaded = every_transaction(tx_repo, operation=operation).get(purchase.transaction_id)
        assert reloaded is not None
        assert reloaded.purchase_invoice_evidence_id == evidence.record.evidence_id
        assert (
            _recalculate_after_a_ledger_write(revision, wu_repo=wu_repo).calculation_revision_id
            == revision.calculation_revision_id
        )

        with bundled_indexed_authority().operation() as operation:
            report = verify_modelo_revision_with_preconditions(
                revision.calculation_revision_id,
                certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                actor="operator",
                workflow_profile=workflow_profile(),
                settings=ready_clave_settings(_TAX_ID),
                verification_repositories=_verification_ports(
                    operation=operation,
                    wu_repo=wu_repo,
                    cr_repo=cr_repo,
                    filing_repo=filing_repo,
                    vr_repo=vr_repo,
                    event_repo=event_repo,
                    tx_repo=tx_repo,
                ),
                clock=_VERIFIED_AT,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=operation,
            ).report

        assert report.granted_verificado_completo is True
        assert report.completeness_status is VerificationCompletenessStatus.COMPLETE
        assert not any(
            finding.message_locale_key == "application.modelo.findings.transaction_evidence_missing_deductible"
            for finding in report.findings
        )
        stored = cr_repo.load(operation=operation).get(revision.calculation_revision_id)
        assert stored is not None
        assert stored.ledger_filing_evidence is not None
        purchase_rows = [
            row for row in stored.ledger_filing_evidence.rows if row.transaction_id == purchase.transaction_id
        ]
        assert len(purchase_rows) == 1
        assert purchase_rows[0].purchase_invoice_evidence_id == evidence.record.evidence_id


def test_a_linked_invoice_blocks_until_its_factura_is_stored_then_verifies_and_files(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """A received invoice deducts on its stored factura, not on its typed row.

    The invoice is minted through :func:`create_catalogue_invoice`, the catalogue
    writer that runs RD 1619/2012 art. 6 content validation, and linked to its
    payment through :func:`link_manual_transaction_invoice`. Its lines are the
    revision's IVA source. Verification blocks while no document belongs to the
    invoice (LIVA art. 97) and names the invoice to open; once the document is
    stored with it, the same revision verifies complete and files.
    """
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        revision, _sale, purchase, wu_repo, cr_repo, filing_repo, vr_repo, event_repo, tx_repo = (
            _calculate_irene_revision(profile.repository, operation=operation)
        )

        invoice_repo = InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=profile.repository)
        catalogue_ports = build_catalogue_creation_ports(bucket_id=_BUCKET_ID, operation=operation)
        with bundled_indexed_authority().operation() as operation:
            invoice = build_catalogue_invoice(
                bucket_id=_BUCKET_ID,
                kind=InvoiceKind.RECEIVED,
                counterparty_name="Proveedor Ejemplo SL",
                counterparty_tax_id="B00015016",
                counterparty_country="ES",
                iva_category=IvaCategory("domestic_general"),
                invoice_number="F2026-0042",
                issued_at=date(_YEAR, 2, 15),
                taxable_base=Decimal("200.00"),
                iva_rate=Decimal("21"),
                currency="EUR",
                rate_provider=catalogue_ports.rate_provider,
                operation=operation,
            )
        created = create_catalogue_invoice(
            invoice=invoice,
            ports=catalogue_ports,
        )

        with _ledger_ports(
            objects=profile.repository,
            tx_repo=tx_repo,
            event_repo=event_repo,
            invoice_repo=invoice_repo,
        ) as ports:
            linked = link_manual_transaction_invoice(
                bucket_id=_BUCKET_ID,
                transaction_id=purchase.transaction_id,
                invoice_id=created.invoice.invoice_id,
                actor="operator",
                ports=ports,
                occurred_at=_VERIFIED_AT,
                operation=operation,
            )

        linked_transaction = linked.transactions.get(purchase.transaction_id)
        assert linked_transaction is not None
        assert linked_transaction.invoice_id == created.invoice.invoice_id
        assert linked_transaction.purchase_invoice_evidence_id is None
        reloaded = every_transaction(tx_repo, operation=operation).get(purchase.transaction_id)
        assert reloaded is not None
        assert reloaded.invoice_id == created.invoice.invoice_id
        # An invoice entered in the period after the calculation moves the invoice
        # baseline, so the draft reads the catalogue again before it can be verified.
        revision = _recalculate_after_a_ledger_write(revision, wu_repo=wu_repo)

        # The invoice joined the period after the calculation read its invoices,
        # so the draft is calculated again from the catalogue that now holds it.
        revision = _calculate_work_unit(revision.work_unit_id, bucket_id=_BUCKET_ID)

        def verify() -> VerificationReport:
            with bundled_indexed_authority().operation() as operation:
                return verify_modelo_revision_with_preconditions(
                    revision.calculation_revision_id,
                    certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                    actor="operator",
                    workflow_profile=workflow_profile(),
                    settings=ready_clave_settings(_TAX_ID),
                    verification_repositories=_verification_ports(
                        operation=operation,
                        wu_repo=wu_repo,
                        cr_repo=cr_repo,
                        filing_repo=filing_repo,
                        vr_repo=vr_repo,
                        event_repo=event_repo,
                        tx_repo=tx_repo,
                    ),
                    clock=_VERIFIED_AT,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    operation=operation,
                ).report

        # A typed invoice row is not the factura LIVA art. 97 deducts on: until
        # its document is stored with it, the deduction it declares blocks.
        blocked = verify()
        assert blocked.granted_verificado_completo is False
        missing = [
            finding
            for finding in blocked.findings
            if finding.message_locale_key == "application.modelo.findings.invoice_source_document_missing"
        ]
        assert [(finding.severity, finding.message_facts["invoice_id"]) for finding in missing] == [
            (ModeloVerificationFindingSeverity.BLOCKING, created.invoice.invoice_id)
        ]

        add_attachment(
            AttachmentStore(objects=profile.repository),
            content=AttachmentBytesContent(data=text_pdf_bytes(("synthetic factura F2026-0042",))),
            request=AttachmentIngestionRequest(
                kind=AttachmentKind.INVOICE_PDF,
                source=AttachmentSource.LOCAL_FILE,
                source_reference="operator-evidence",
                mime_type="application/pdf",
                captured_at=_VERIFIED_AT,
                bucket_id=_BUCKET_ID,
                link_invoice_ids=(created.invoice.invoice_id,),
            ),
        )

        report = verify()
        assert report.granted_verificado_completo is True
        assert report.completeness_status is VerificationCompletenessStatus.COMPLETE
        assert not any(
            finding.message_locale_key
            in {
                "application.modelo.findings.transaction_evidence_missing_deductible",
                "application.modelo.findings.invoice_source_document_missing",
            }
            for finding in report.findings
        )

        # The invoice, not its payment, is what the revision declared: the paying
        # movement is no calculation source, so the frozen ledger evidence holds no
        # row for it that filing could find unsupported.
        stored = cr_repo.load(operation=operation).get(revision.calculation_revision_id)
        assert stored is not None
        assert stored.ledger_filing_evidence is not None
        assert purchase.transaction_id not in {row.transaction_id for row in stored.ledger_filing_evidence.rows}

        with bundled_indexed_authority().operation() as operation:
            filed = file_modelo_revision(
                revision.calculation_revision_id,
                approved_verification_report_id=report.verification_report_id,
                certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                actor="operator",
                workflow_profile=workflow_profile(),
                ports=_filing_ports(
                    operation=operation,
                    wu_repo=wu_repo,
                    cr_repo=cr_repo,
                    filing_repo=filing_repo,
                    vr_repo=vr_repo,
                    event_repo=event_repo,
                ),
                clock=_VERIFIED_AT,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=operation,
            ).record
        assert filed is not None
        assert tuple(filing_repo.load(operation=operation).values()) != ()


def test_an_issued_invoice_without_its_copy_warns_until_its_document_is_stored(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """An issued invoice that is the IVA source keeps the output-evidence advisory.

    The sale is paid by a linked movement, so the invoice, not the movement, is
    what the revision declares. RD 1619/2012 art. 2 makes the issued factura the
    output document: while the records hold no document for it, verification
    warns and names the invoice, without blocking; once its copy is stored with
    it, the warning goes. The warning names the invoice by number, date and
    total, and leads to that invoice, as a received one does.
    """
    output_key = ISSUED_INVOICE_SOURCE_DOCUMENT_MISSING_KEY
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        revision, sale, _purchase, wu_repo, cr_repo, filing_repo, vr_repo, event_repo, tx_repo = (
            _calculate_irene_revision(profile.repository, operation=operation)
        )
        invoice_repo = InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=profile.repository)
        catalogue_ports = build_catalogue_creation_ports(bucket_id=_BUCKET_ID, operation=operation)
        with bundled_indexed_authority().operation() as operation:
            invoice = build_catalogue_invoice(
                bucket_id=_BUCKET_ID,
                kind=InvoiceKind.ISSUED,
                counterparty_name="Cliente Ejemplo SL",
                counterparty_tax_id="B00015016",
                counterparty_country="ES",
                iva_category=IvaCategory("domestic_general"),
                invoice_number="V-0001",
                issued_at=date(_YEAR, 2, 10),
                taxable_base=Decimal("1000.00"),
                iva_rate=Decimal("21"),
                currency="EUR",
                rate_provider=catalogue_ports.rate_provider,
                operation=operation,
            )
        created = create_catalogue_invoice(invoice=invoice, ports=catalogue_ports)
        with _ledger_ports(
            objects=profile.repository, tx_repo=tx_repo, event_repo=event_repo, invoice_repo=invoice_repo
        ) as ports:
            link_manual_transaction_invoice(
                bucket_id=_BUCKET_ID,
                transaction_id=sale.transaction_id,
                invoice_id=created.invoice.invoice_id,
                actor="operator",
                ports=ports,
                occurred_at=_VERIFIED_AT,
                operation=operation,
            )
        revision = _recalculate_after_a_ledger_write(revision, wu_repo=wu_repo)
        revision = _calculate_work_unit(revision.work_unit_id, bucket_id=_BUCKET_ID)
        assert sale.transaction_id not in revision.source_transaction_ids

        def verify() -> VerificationReport:
            with bundled_indexed_authority().operation() as operation:
                return verify_modelo_revision_with_preconditions(
                    revision.calculation_revision_id,
                    certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                    actor="operator",
                    workflow_profile=workflow_profile(),
                    settings=ready_clave_settings(_TAX_ID),
                    verification_repositories=_verification_ports(
                        operation=operation,
                        wu_repo=wu_repo,
                        cr_repo=cr_repo,
                        filing_repo=filing_repo,
                        vr_repo=vr_repo,
                        event_repo=event_repo,
                        tx_repo=tx_repo,
                    ),
                    clock=_VERIFIED_AT,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    operation=operation,
                ).report

        warned = verify()
        output = [finding for finding in warned.findings if finding.message_locale_key == output_key]
        assert [(finding.kind, finding.severity, finding.message_facts["invoice_id"]) for finding in output] == [
            (
                ModeloVerificationFindingKind.ADVISORY,
                ModeloVerificationFindingSeverity.WARNING,
                created.invoice.invoice_id,
            )
        ]
        named = output[0].message_facts
        assert (
            named["invoice_number"],
            named["invoice_date"],
            named["invoice_total"],
            named["invoice_currency"],
        ) == ("V-0001", date(_YEAR, 2, 10).isoformat(), Decimal("1210.00"), "EUR")
        issue = ModeloFormIssue(finding=output[0])
        assert issue.open_invoice_id == created.invoice.invoice_id
        assert issue.action_locale_key == "application.modelo.work_form.finding_action.attach_invoice_document"

        add_attachment(
            AttachmentStore(objects=profile.repository),
            content=AttachmentBytesContent(data=text_pdf_bytes(("synthetic factura V-0001",))),
            request=AttachmentIngestionRequest(
                kind=AttachmentKind.INVOICE_PDF,
                source=AttachmentSource.LOCAL_FILE,
                source_reference="operator-evidence",
                mime_type="application/pdf",
                captured_at=_VERIFIED_AT,
                bucket_id=_BUCKET_ID,
                link_invoice_ids=(created.invoice.invoice_id,),
            ),
        )
        assert not any(finding.message_locale_key == output_key for finding in verify().findings)


def test_a_blocked_verify_is_recoverable_by_attaching_recalculating_and_verifying_again(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """The recovery the whole promotion rests on: block, attach, recalculate, grant.

    The sibling test above attaches BEFORE the first verify, which was the only
    ordering that ever worked. This one drives the ordering an operator actually
    reaches: verify first, hit the refusal, then fix it. It is the case that was
    a permanent dead end before the promotion, because verify granted over the
    gap and froze a bundle onto a revision whose content-addressed id an evidence
    attach cannot change.

    It also pins that the idempotent re-verify guard does not fire here. That
    guard keys on a non-BORRADOR state, so a blocked revision must stay BORRADOR
    for the second verify to do real work rather than return the first report.

    Evidence is a watched fact, so verifying straight after the attach reports
    drift. Recalculating the same figures keeps the content-addressed id and moves
    only the draft's baseline, which is what leaves the path recoverable.
    """
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        revision, _sale, purchase, wu_repo, cr_repo, filing_repo, vr_repo, event_repo, tx_repo = (
            _calculate_irene_revision(profile.repository, operation=operation)
        )

        def _verify() -> VerificationReport:
            with bundled_indexed_authority().operation() as operation:
                return verify_modelo_revision_with_preconditions(
                    revision.calculation_revision_id,
                    certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                    actor="operator",
                    workflow_profile=workflow_profile(),
                    settings=ready_clave_settings(_TAX_ID),
                    verification_repositories=_verification_ports(
                        operation=operation,
                        wu_repo=wu_repo,
                        cr_repo=cr_repo,
                        filing_repo=filing_repo,
                        vr_repo=vr_repo,
                        event_repo=event_repo,
                        tx_repo=tx_repo,
                    ),
                    clock=_VERIFIED_AT,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    operation=operation,
                ).report

        blocked = _verify()
        assert blocked.granted_verificado_completo is False
        assert blocked.completeness_status is VerificationCompletenessStatus.BLOCKED
        after_block = cr_repo.load(operation=operation).get(revision.calculation_revision_id)
        assert after_block is not None
        assert after_block.state is CalculationRevisionState.BORRADOR
        assert after_block.ledger_filing_evidence is None

        invoice = tmp_path / "supplier-invoice.pdf"
        invoice.write_bytes(text_pdf_bytes(("synthetic factura",)))
        evidence = PurchaseInvoiceEvidenceService(
            ports=build_ledger_evidence_ports(bucket_id=_BUCKET_ID),
        ).add(bucket_id=_BUCKET_ID, source_path=invoice)
        with _ledger_ports(objects=profile.repository, tx_repo=tx_repo, event_repo=event_repo) as ports:
            attach_manual_transaction_evidence(
                bucket_id=_BUCKET_ID,
                transaction_id=purchase.transaction_id,
                purchase_invoice_evidence_id=evidence.record.evidence_id,
                actor="operator",
                ports=ports,
                occurred_at=_VERIFIED_AT,
                operation=operation,
            )

        drifted = _verify()
        assert drifted.granted_verificado_completo is False
        assert any("drift" in finding.message_locale_key for finding in drifted.findings)
        recalculated = _recalculate_after_a_ledger_write(revision, wu_repo=wu_repo)
        assert recalculated.calculation_revision_id == revision.calculation_revision_id

        granted = _verify()
        assert granted.granted_verificado_completo is True
        assert granted.completeness_status is VerificationCompletenessStatus.COMPLETE
        assert granted.verification_report_id != blocked.verification_report_id

        settled = cr_repo.load(operation=operation).get(revision.calculation_revision_id)
        assert settled is not None
        assert settled.state is CalculationRevisionState.VERIFICADO_COMPLETO
        assert settled.ledger_filing_evidence is not None
        purchase_rows = [
            row for row in settled.ledger_filing_evidence.rows if row.transaction_id == purchase.transaction_id
        ]
        assert len(purchase_rows) == 1
        assert purchase_rows[0].purchase_invoice_evidence_id == evidence.record.evidence_id
        # The revision id never moved. That is the point of ruling against
        # folding evidence into identity: no calculation differs, so no new
        # revision was needed to carry the fix.
        assert settled.calculation_revision_id == revision.calculation_revision_id


def test_the_form_offers_the_check_again_once_evidence_is_attached_after_a_blocked_check(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """A blocked check whose movements gained evidence since is offered again, not resolved.

    The stored report still lists the missing factura it found, but the
    movement it read has changed: only checking again says whether that
    finding still stands. The form serves the check, follows each step it
    serves, and arrives at a granted verification.
    """
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        revision, _sale, purchase, wu_repo, cr_repo, filing_repo, vr_repo, event_repo, tx_repo = (
            _calculate_irene_revision(profile.repository, operation=operation)
        )

        def _verify() -> VerificationReport:
            with bundled_indexed_authority().operation() as pinned:
                return verify_modelo_revision_with_preconditions(
                    revision.calculation_revision_id,
                    certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                    actor="operator",
                    workflow_profile=workflow_profile(),
                    settings=ready_clave_settings(_TAX_ID),
                    verification_repositories=_verification_ports(
                        operation=pinned,
                        wu_repo=wu_repo,
                        cr_repo=cr_repo,
                        filing_repo=filing_repo,
                        vr_repo=vr_repo,
                        event_repo=event_repo,
                        tx_repo=tx_repo,
                    ),
                    clock=_VERIFIED_AT,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    operation=pinned,
                ).report

        def _next() -> ModeloFormNextAction:
            unit = wu_repo.load().get(revision.work_unit_id)
            assert unit is not None
            with bundled_indexed_authority().operation() as pinned:
                loaded = load_modelo_work_form(
                    unit.bucket_id,
                    unit.modelo,
                    unit.filing_year,
                    unit.period,
                    operation=pinned,
                    work_unit_repository=wu_repo,
                    calculation_repository=cr_repo,
                    verification_repository=vr_repo,
                    admission=None,
                    language=OutputLanguage.EN,
                    transactions=tx_repo,
                )
            return form_next_step(loaded.form, verified=loaded.verified, filed=loaded.filed).action

        assert _verify().completeness_status is VerificationCompletenessStatus.BLOCKED
        assert _next() is ModeloFormNextAction.RESOLVE

        invoice = tmp_path / "supplier-invoice.pdf"
        invoice.write_bytes(text_pdf_bytes(("synthetic factura",)))
        evidence = PurchaseInvoiceEvidenceService(
            ports=build_ledger_evidence_ports(bucket_id=_BUCKET_ID),
        ).add(bucket_id=_BUCKET_ID, source_path=invoice)
        with _ledger_ports(objects=profile.repository, tx_repo=tx_repo, event_repo=event_repo) as ports:
            attach_manual_transaction_evidence(
                bucket_id=_BUCKET_ID,
                transaction_id=purchase.transaction_id,
                purchase_invoice_evidence_id=evidence.record.evidence_id,
                actor="operator",
                ports=ports,
                occurred_at=_VERIFIED_AT,
                operation=operation,
            )

        assert _next() is ModeloFormNextAction.VERIFY
        # Evidence is a watched fact, so the check reports the calculation stale.
        assert _verify().granted_verificado_completo is False
        assert _next() is ModeloFormNextAction.RECALCULATE
        _recalculate_after_a_ledger_write(revision, wu_repo=wu_repo)
        assert _next() is ModeloFormNextAction.VERIFY
        granted = _verify()
        assert granted.completeness_status is VerificationCompletenessStatus.COMPLETE
        assert _next() is not ModeloFormNextAction.VERIFY


def _work_unit() -> WorkUnit:
    period = Period.from_year_and_code(_YEAR, _PERIOD)
    revision_id = "2026-y-siguientes"
    modelo = ModeloCode("303")
    return WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=_BUCKET_ID,
            modelo=modelo,
            filing_year=_YEAR,
            period=period,
            revision_id=revision_id,
        ),
        bucket_id=_BUCKET_ID,
        modelo=modelo,
        filing_year=_YEAR,
        period=period,
        revision_id=revision_id,
        name="303 evidence gate",
        created_at=_T0,
        updated_at=_T0,
    )


def test_output_iva_evidence_hint_is_advisory_and_names_current_cli_limit(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects)
    sale = iva_transaction(
        "irene-sale-no-evidence",
        direction=TransactionDirection.INCOMING,
        taxable_base=Decimal("1000.00"),
    )
    tx_repo.save(TransactionCatalogue.from_transactions((sale,), authority=operation), operation=operation)
    work_unit = _work_unit()
    filing_instance_evidence = general_m303_filing_evidence(
        work_unit.period, reference="test:m303-deductible-evidence", operation=operation
    )
    revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit.work_unit_id,
        input_values_by_casilla_id={},
        binding_overrides={},
        relation_overrides={},
        casilla_values={},
        source_transaction_ids=(sale.transaction_id,),
        filing_instance_evidence=filing_instance_evidence,
        source_provenance=(),
    )
    revision = CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id=work_unit.work_unit_id,
        registry_snapshot_ref=RegistrySnapshotRef(
            modelo=work_unit.modelo,
            revision_id=work_unit.revision_id,
            modelo_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
        ),
        state=CalculationRevisionState.BORRADOR,
        source_transaction_ids=(sale.transaction_id,),
        created_at=_T0,
        updated_at=_T0,
        filing_instance_evidence=filing_instance_evidence,
        source_provenance=(),
    )

    findings = missing_evidence_findings(
        target=revision,
        work_unit=work_unit,
        transaction_repository=tx_repo,
        operation=operation,
    )

    assert len(findings) == 1
    finding = findings[0]
    assert finding.kind is ModeloVerificationFindingKind.ADVISORY
    assert finding.severity is ModeloVerificationFindingSeverity.WARNING
    assert "next_action" not in finding.model_dump(mode="json")


def test_modelo_303_export_refuses_legacy_verified_deductible_iva_missing_evidence(
    secure_objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    revision, _sale, _purchase, wu_repo, cr_repo, filing_repo, vr_repo, event_repo, tx_repo = _calculate_irene_revision(
        secure_objects, operation=operation
    )
    legacy = _persist_legacy_verified_revision(revision, cr_repo=cr_repo, tx_repo=tx_repo, operation=operation)
    output_path = tmp_path / "modelo-303.txt"

    with (
        pytest.raises(ModeloExportEvidenceMissingError) as exc_info,
        bundled_indexed_authority().operation() as operation,
    ):
        export_modelo_revision(
            ModeloExportCommand(
                calculation_revision_id=legacy.calculation_revision_id,
                output_path=output_path,
                actor="operator",
            ),
            workflow_profile=workflow_profile(),
            export_ports=_inward_export_ports(
                objects=secure_objects,
                calculation=cr_repo,
                work_unit=wu_repo,
                filing=filing_repo,
                verification=vr_repo,
                bucket_event=event_repo,
                transaction=tx_repo,
            ),
            operation=operation,
        )

    assert exc_info.value.context is not None
    assert exc_info.value.context["reason"] == "deductible_iva_evidence_missing"
    failure = exc_info.value.precondition_failure
    assert failure is not None
    assert failure.identity == (
        "modelo.export",
        "modelo.export.deductible_iva_evidence.present",
        "modelo.export.deductible_iva_evidence.missing",
    )
    assert failure.verdict.no_recovery_outcome is not None
    assert not output_path.exists()
    assert not output_path.with_name(output_path.name + ".tmp").exists()


def test_modelo_303_internal_file_refuses_legacy_verified_deductible_iva_missing_evidence(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    revision, _sale, _purchase, wu_repo, cr_repo, filing_repo, vr_repo, event_repo, tx_repo = _calculate_irene_revision(
        secure_objects,
        operation=operation,
    )
    legacy = _persist_legacy_verified_revision(revision, cr_repo=cr_repo, tx_repo=tx_repo, operation=operation)
    # Supply this isolated filing-gate fixture's matching approval without
    # claiming that a fresh verifier would grant its intentionally stale facts.
    report_id = seed_filing_gate_report(legacy, vr_repo)

    with (
        pytest.raises(ModeloFilingEvidenceMissingError) as exc_info,
        bundled_indexed_authority().operation() as operation,
    ):
        file_modelo_revision(
            legacy.calculation_revision_id,
            approved_verification_report_id=report_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            actor="operator",
            workflow_profile=workflow_profile(),
            ports=_filing_ports(
                operation=operation,
                wu_repo=wu_repo,
                cr_repo=cr_repo,
                filing_repo=filing_repo,
                vr_repo=vr_repo,
                event_repo=event_repo,
            ),
            clock=_VERIFIED_AT,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        )

    assert exc_info.value.context is not None
    assert exc_info.value.context["reason"] == "deductible_iva_evidence_missing"
    failure = exc_info.value.precondition_failure
    assert failure is not None
    assert failure.identity == (
        "modelo.work.file",
        "modelo.work.file.deductible_iva_evidence.present",
        "modelo.work.file.deductible_iva_evidence.missing",
    )
    assert failure.verdict.no_recovery_outcome is not None
    assert tuple(filing_repo.load(operation=operation).values()) == ()
