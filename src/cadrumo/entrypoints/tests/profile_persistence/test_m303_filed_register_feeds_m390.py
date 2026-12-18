"""A filed Modelo 303 fichero imported over local quarters puts the filed figures in force for the Modelo 390.

Each quarter is calculated, verified and exported through the real exporter;
that fichero is what the taxpayer filed. A sale booked afterwards changes the
local calculation, so the quarter's own figures and the filed ones disagree.
Importing the filed fichero leaves the filed figures in force, and the annual
summary folds them, not the later local ones.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.inbound.reconciliation_parser import InboundReconciliationEvidenceParser
from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_verification_reports import VerificationReportCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.tests.modelo_export_ports_support import modelo_export_ports_for_test
from cadrumo.adapters.persistence.profile.tests.secure_objects_fixture import secure_objects
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.modelo.action_errors import M303FilingEvidenceError
from cadrumo.application.modelo.export import export_modelo_revision
from cadrumo.application.modelo.export_contracts import ModeloExportCommand
from cadrumo.application.modelo.external_import_actions import import_external_filing_evidence
from cadrumo.application.modelo.filed_record_source import (
    head_filing_instance_evidence,
    import_filing_instance_evidence,
    read_filed_record_source,
)
from cadrumo.application.modelo.filing_chain_reconciliation import FilingReconciliationOutcome
from cadrumo.application.modelo.reconciliation_parsing import bind_reconciliation_evidence_parser
from cadrumo.application.modelo.verification_actions import verify_modelo_revision_with_preconditions
from cadrumo.application.modelo.work_lifecycle import create_work_unit
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.core.period import Period
from cadrumo.core.prior_domiciliation_election import PriorDomiciliationElection
from cadrumo.domain.attachments.protocols import AttachmentStoreProtocol
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.modelos.filing_record import ExternalEvidenceKind
from cadrumo.domain.modelos.work_unit import WorkUnit
from cadrumo.domain.transactions.enums import TransactionDirection
from cadrumo.domain.transactions.ledger_walk import every_transaction
from cadrumo.domain.transactions.models import TransactionCatalogue
from cadrumo.tests.env_scope import ready_clave_settings

from .m303_annual_ledger_support import (
    BUCKET_ID,
    IRENE_QUARTER_FACTS,
    T0,
    YEAR,
    iva_transaction,
    persist_year_of_invoices,
    product_software_identity,
)
from .m303_m390_chain_support import (
    DEVENGADA_TOTAL,
    FILE_AT,
    M390_DEVENGADA,
    OPERATOR_SCOPE_PORTS,
    QUARTER_ORDER,
    TAX_ID,
    bucket_id,
    calculate_m303_quarter_revision,
    calculate_m390_annual,
    store_profile,
    verification_ports,
    workflow_profile,
)
from .verification_repository_support import build_test_certificate_secret_backend_factory

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

__all__ = ["bucket_id", "secure_objects"]

#: The sale booked after each quarter was filed, which the local calculation then counts.
_LATE_SALE_BASE = Decimal("100.00")
_LATE_SALE_IVA = Decimal("21.00")


def _export_filed_quarter(secure_objects: SecureObjectRepository, revision_id: str, output: Path) -> None:
    """Verify and export one quarter: the fichero is what the taxpayer files."""
    wu_repo = WorkUnitCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects)
    cr_repo = CalculationRevisionCatalogueRepository(objects=secure_objects)
    filing_repo = ModeloRecordCatalogueRepository(objects=secure_objects)
    vr_repo = VerificationReportCatalogueRepository(objects=secure_objects)
    event_repo = BucketEventHistoryRepository(objects=secure_objects)
    tx_repo = TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects)
    with bundled_indexed_authority().operation() as operation:
        report = verify_modelo_revision_with_preconditions(
            revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            verification_repositories=verification_ports(
                operation=operation,
                work_repo=wu_repo,
                calc_repo=cr_repo,
                filing_repo=filing_repo,
                verification_repo=vr_repo,
                event_repo=event_repo,
                tx_repo=tx_repo,
            ),
            actor="operator",
            workflow_profile=workflow_profile(),
            settings=ready_clave_settings(TAX_ID),
            clock=FILE_AT,
            operator_scope_ports=OPERATOR_SCOPE_PORTS,
            operation=operation,
        ).report
        assert report.granted_verificado_completo is True, report.findings
        export_modelo_revision(
            ModeloExportCommand(
                calculation_revision_id=revision_id,
                output_path=output,
                actor="operator",
                prior_domiciliation_election=PriorDomiciliationElection.KEEP,
            ),
            workflow_profile=workflow_profile(),
            export_ports=modelo_export_ports_for_test(
                product_software_identity=product_software_identity(),
                bucket_id=BUCKET_ID,
                taxpayer_tax_id=TAX_ID,
                secure_objects=secure_objects,
                work_unit=wu_repo,
                calculation=cr_repo,
                filing=filing_repo,
                verification=vr_repo,
                bucket_event=event_repo,
            ),
            operation=operation,
            clock=FILE_AT,
        )


def _book_late_sale(
    secure_objects: SecureObjectRepository, period: str, *, operation: PinnedAuthorityOperation
) -> None:
    repository = TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects)
    late = iva_transaction(
        f"late-sale-{period}",
        direction=TransactionDirection.INCOMING,
        taxable_base=_LATE_SALE_BASE,
        iva_amount=_LATE_SALE_IVA,
        period=period,
    )
    repository.save(
        TransactionCatalogue.from_transactions(
            (*every_transaction(repository, operation=operation).values(), late), authority=operation
        ),
        operation=operation,
    )


def _no_attestation_store(_bucket_id: str) -> AttachmentStoreProtocol:
    raise AssertionError("a filing answer the head or the file settles opens no attestation store")


def _import_fichero(
    secure_objects: SecureObjectRepository,
    work_unit: WorkUnit,
    fichero: Path,
    *,
    period: str,
    operation: PinnedAuthorityOperation,
):
    """Import the filed fichero as the filing-record import executor does."""
    calculation_repository = CalculationRevisionCatalogueRepository(objects=secure_objects)
    reference = f"CSV-SYNTH-{YEAR}-{period}"
    with bind_reconciliation_evidence_parser(InboundReconciliationEvidenceParser()):
        source = read_filed_record_source(
            fichero,
            work_unit=work_unit,
            evidence_kind=ExternalEvidenceKind.AEAT_CSV_REGISTER,
            evidence_reference_id=reference,
            tax_id=TAX_ID,
            operation=operation,
        )
    return import_external_filing_evidence(
        work_unit_id=work_unit.work_unit_id,
        casilla_values=source.casilla_values,
        source_lexical_values_by_casilla_id=source.source_lexicals,
        source_headers=source.headers,
        filing_instance_evidence=import_filing_instance_evidence(
            work_unit,
            headers=source.headers,
            supplied=None,
            replayed=head_filing_instance_evidence(
                work_unit, calculation_repository=calculation_repository, operation=operation
            ),
            attachment_store_factory=_no_attestation_store,
            operation=operation,
        ),
        evidence_kind=ExternalEvidenceKind.AEAT_CSV_REGISTER,
        evidence_reference_id=reference,
        expected_tax_id=TAX_ID,
        work_unit_repository=WorkUnitCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects),
        calculation_repository=calculation_repository,
        filing_repository=ModeloRecordCatalogueRepository(objects=secure_objects),
        bucket_event_repository=BucketEventHistoryRepository(objects=secure_objects),
        observation_repository=CalculationObservationRepository(objects=secure_objects),
        operation=operation,
    )


def test_filed_ficheros_imported_over_changed_quarters_feed_the_annual_summary(
    secure_objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    store_profile(secure_objects)
    # Plain domestic quarters, so each verifies on the invoices it books alone.
    persist_year_of_invoices(
        secure_objects, facts_by_period=IRENE_QUARTER_FACTS, authority=operation, operation=operation
    )
    filed_devengada = Decimal("0")
    local_devengada = Decimal("0")
    for period in QUARTER_ORDER:
        _work_unit, filed = calculate_m303_quarter_revision(secure_objects, period=period, operation=operation)
        fichero = tmp_path / f"modelo-303-{YEAR}-{period}.txt"
        _export_filed_quarter(secure_objects, filed.calculation_revision_id, fichero)
        filed_devengada += Decimal(filed.casilla_values[DEVENGADA_TOTAL])

        _book_late_sale(secure_objects, period, operation=operation)
        work_unit, local = calculate_m303_quarter_revision(secure_objects, period=period, operation=operation)
        assert Decimal(local.casilla_values[DEVENGADA_TOTAL]) == (
            Decimal(filed.casilla_values[DEVENGADA_TOTAL]) + _LATE_SALE_IVA
        )
        local_devengada += Decimal(local.casilla_values[DEVENGADA_TOTAL])

        imported = _import_fichero(secure_objects, work_unit, fichero, period=period, operation=operation)
        assert imported.reconciliation.outcome is FilingReconciliationOutcome.APPENDED
        assert imported.filing_record.external_evidence is not None

    annual = calculate_m390_annual(secure_objects, operation=operation)
    assert Decimal(annual.casilla_values[M390_DEVENGADA]) == filed_devengada
    assert filed_devengada != local_devengada


def test_a_filed_303_stating_no_joint_answer_over_a_quarter_never_calculated_is_refused_naming_the_calculation(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    store_profile(secure_objects)
    snapshot = operation.snapshot("303", filing_year=YEAR, period="1T")
    work_unit = create_work_unit(
        bucket_id=BUCKET_ID,
        modelo="303",
        filing_year=YEAR,
        period=Period.from_year_and_code(YEAR, "1T"),
        revision_id=snapshot.revision.id,
        ports=WorkLifecyclePorts(
            work_unit_repository=WorkUnitCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects),
            bucket_event_repository=BucketEventHistoryRepository(objects=secure_objects),
        ),
        clock=T0,
        operation=operation,
    )

    with pytest.raises(M303FilingEvidenceError) as refused:
        import_filing_instance_evidence(
            work_unit,
            headers=(),
            supplied=None,
            replayed=head_filing_instance_evidence(
                work_unit,
                calculation_repository=CalculationRevisionCatalogueRepository(objects=secure_objects),
                operation=operation,
            ),
            attachment_store_factory=_no_attestation_store,
            operation=operation,
        )

    failure = refused.value.precondition_failure
    assert failure is not None
    assert failure.verdict.action is not None
    assert failure.verdict.action.action_id == "operator.modelo.work.calculate_joint_return"
