"""Whether the ledger movements and invoices behind a sealed declaration still say what it read.

The ledger and the invoice catalogue are data and always writable, so a write
never asks a declaration anything. The declaration answers here, when its form is
read or its file is about to be exported, through the comparisons verify runs on
a draft: a verify that already sealed the revision returns its report unchanged.
Beside :mod:`.profile_drift_gate`, which answers the same for profile facts.

Core types: :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from ...domain.modelos.calculation_revision import CalculationRevisionState
from ..aggregation.renta_imputation import ImputationCriteria, declared_imputation_criteria
from ..invoices.catalogue_reads_ports import InvoiceCatalogueReader, InvoiceCatalogueReadPorts
from ..operations.error_detail import served_words_language
from .export_contracts import ModeloExportEvidenceMissingError
from .imputation_filings import imputation_filings_from_repositories
from .invoice_drift_gate import INVOICES_CHANGED_KEY, sealed_invoice_drift_finding
from .ledger_drift_gate import sealed_ledger_drift_finding
from .lifecycle_view_refusal_doors import unit_calculate_verdict
from .period_wording import filing_period_words
from .profile_readiness_gate import load_modelo_work_profile

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.modelos.calculation_revision import CalculationRevision
    from ...domain.modelos.protocols import ModeloRecordCatalogueRepositoryProtocol
    from ...domain.modelos.verification_report import ModeloVerificationFinding
    from ...domain.modelos.work_unit import WorkUnit
    from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
    from ..calculations.observations_repository import CalculationObservationRepositoryProtocol

_COMPARED_STATES: Final = frozenset({CalculationRevisionState.VERIFICADO_COMPLETO, CalculationRevisionState.PRESENTADO})
"""A superseded filing is not compared: the later filing answers for the period."""

_EXPORT_LEDGER_DRIFT_KEY = "application.modelo.errors.export_ledger_drift"
_EXPORT_INVOICE_DRIFT_KEY = "application.modelo.errors.export_invoice_drift"
_EXPORT_INVOICES_UNPROVEN_KEY = "application.modelo.errors.export_invoice_comparison_unproven"


@dataclass(frozen=True, slots=True)
class SealedSourceReads:
    """The profile's stores a sealed revision's movements and invoices are compared with."""

    transactions: TransactionCatalogueRepositoryProtocol
    invoices: InvoiceCatalogueReader
    observations: CalculationObservationRepositoryProtocol
    filings: ModeloRecordCatalogueRepositoryProtocol


def sealed_source_drift_findings(
    target: CalculationRevision, work_unit: WorkUnit, *, reads: SealedSourceReads, operation: PinnedAuthorityOperation
) -> tuple[ModeloVerificationFinding, ...]:
    """What changed in the ledger and the invoices under a sealed revision since it read them.

    A verified revision is blocked, as verify blocks a draft, and recovers by being
    calculated and verified again. A filed one carries warnings whose door is the
    amendment.

    Parameter types: ``target`` (:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`).
    """
    if target.state not in _COMPARED_STATES:
        return ()
    ledger = sealed_ledger_drift_finding(target, work_unit, transactions=reads.transactions, operation=operation)
    invoices = _invoice_finding(target, work_unit, reads=reads, operation=operation)
    return tuple(finding for finding in (ledger, invoices) if finding is not None)


def require_sources_current_for_export(
    revision: CalculationRevision, work_unit: WorkUnit, *, reads: SealedSourceReads, operation: PinnedAuthorityOperation
) -> None:
    """Refuse to export a verified revision whose movements or invoices changed since it read them.

    A filed revision is exported as filed.

    Parameter types: ``revision`` (:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`).

    Raises:
        ModeloExportEvidenceMissingError: The figures no longer rest on the records
            as they are; calculating again reads the current ones.
    """
    if revision.state is not CalculationRevisionState.VERIFICADO_COMPLETO:
        return
    ledger = sealed_ledger_drift_finding(revision, work_unit, transactions=reads.transactions, operation=operation)
    if ledger is not None:
        raise _refusal(revision, work_unit, ledger, _EXPORT_LEDGER_DRIFT_KEY, reason="ledger_drift")
    invoices = _invoice_finding(revision, work_unit, reads=reads, operation=operation)
    if invoices is None:
        return
    if invoices.message_locale_key == INVOICES_CHANGED_KEY:
        raise _refusal(revision, work_unit, invoices, _EXPORT_INVOICE_DRIFT_KEY, reason="invoice_drift")
    raise _refusal(revision, work_unit, invoices, _EXPORT_INVOICES_UNPROVEN_KEY, reason="invoice_comparison_unproven")


def _invoice_finding(
    target: CalculationRevision, work_unit: WorkUnit, *, reads: SealedSourceReads, operation: PinnedAuthorityOperation
) -> ModeloVerificationFinding | None:
    def criteria() -> ImputationCriteria:
        profile = load_modelo_work_profile(
            bucket_id=work_unit.bucket_id, profile_decode_context=operation.profile_decode_context()
        )
        return declared_imputation_criteria(
            None if profile is None else profile.record,
            imputation_filings_from_repositories(
                bucket_id=work_unit.bucket_id,
                year=work_unit.filing_year,
                observation_repository=reads.observations,
                filing_repository=reads.filings,
                authority=operation,
            ),
        )

    return sealed_invoice_drift_finding(
        target,
        work_unit,
        ports=InvoiceCatalogueReadPorts(invoice_reader=reads.invoices, transaction_reader=reads.transactions),
        criteria=criteria,
        authority=operation,
    )


def _refusal(
    revision: CalculationRevision, work_unit: WorkUnit, finding: ModeloVerificationFinding, key: str, *, reason: str
) -> ModeloExportEvidenceMissingError:
    context: dict[str, str | int] = {
        **{name: value for name, value in finding.message_facts.items() if isinstance(value, str | int)},
        "calculation_revision_id": revision.calculation_revision_id,
        "period_words": filing_period_words(work_unit.period, locale=served_words_language().value),
        "reason": reason,
    }
    return ModeloExportEvidenceMissingError(
        translated_message=key,
        context=context,
        precondition_verdict=unit_calculate_verdict("export_source_records", work_unit.work_unit_id),
    )


__all__ = ["SealedSourceReads", "require_sources_current_for_export", "sealed_source_drift_findings"]
