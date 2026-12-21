"""Project retained IVA supporting-authority and annual compensation evidence failures."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

from ...core.aggregation import BindingSourceKind
from ...core.iva_deduction_fact import IvaDeductionEvidenceAuthority
from ...core.operator_action_enums import ActionEvidenceProvenance
from ...domain.iva.deduction_facts import deduction_evidence_authority_for_row
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.calculation_revision_sources import CalculationSourceIssue
from ...domain.modelos.verification_report import (
    ModeloVerificationFinding,
    ModeloVerificationFindingKind,
    ModeloVerificationFindingSeverity,
)
from ...domain.modelos.work_unit import WorkUnit
from ...domain.transactions.dates import transaction_operation_date
from ...domain.transactions.models import Transaction
from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ..aggregation.iva_cuota_disagreement import CuotaDisagreement, cuota_disagreement
from .action_errors import (
    WORKFLOW_GATE_LEGAL_REFS,
)
from .preconditions import ModeloPreconditionFailure
from .verification_finding_contracts import (
    ABSENT_FACT,
    LEDGER_TRANSACTION_SOURCE_REF_PREFIX,
    MISSING_EVIDENCE_LEGAL_REFS,
    RECTIFICATION_DOCUMENT_SCENARIO,
    UNRECORDABLE_DEDUCTION_SCENARIOS,
)
from .verification_preconditions import (
    build_verification_precondition_failure,
)

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation


_SELECTED_SCOPE_EVIDENCE_REASONS = frozenset(
    {"iva_selected_scope_evidence_failure", "iva_deduction_withheld_without_document"}
)


def iva_selected_scope_evidence_issues(target: CalculationRevision) -> tuple[CalculationSourceIssue, ...]:
    """Select the persisted IVA evidence failures retained by this revision.

    A row withheld for want of an import, REAGP or rectifying document is one:
    LIVA art. 97.Uno.3.º and 5.º and art. 97.Dos make that document, not an
    invoice, what justifies its deduction, so it is refused rather than warned of.

    Parameter types: ``target`` (:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`).
    """
    return tuple(
        issue
        for issue in target.source_issues
        if issue.binding_source is BindingSourceKind.LEDGER_IVA_AGGREGATION
        and issue.reason in _SELECTED_SCOPE_EVIDENCE_REASONS
    )


def iva_deduction_withheld_without_invoice_issues(target: CalculationRevision) -> tuple[CalculationSourceIssue, ...]:
    """Select the persisted rows whose deduction the calculation withheld for want of its invoice.

    Parameter types: ``target`` (:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`).
    """
    return tuple(
        issue
        for issue in target.source_issues
        if issue.binding_source is BindingSourceKind.LEDGER_IVA_AGGREGATION
        and issue.reason == "iva_deduction_withheld_without_invoice"
    )


def iva_movement_uncategorised_issues(target: CalculationRevision) -> tuple[CalculationSourceIssue, ...]:
    """Select the persisted movements the calculation left out because they state no IVA category.

    Parameter types: ``target`` (:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`).
    """
    return tuple(
        issue
        for issue in target.source_issues
        if issue.binding_source is BindingSourceKind.LEDGER_IVA_AGGREGATION
        and issue.reason == "iva_movement_uncategorised"
    )


def _ledger_transaction_ids(issues: tuple[CalculationSourceIssue, ...]) -> set[str]:
    return {
        issue.source_ref.removeprefix(LEDGER_TRANSACTION_SOURCE_REF_PREFIX)
        for issue in issues
        if issue.source_ref is not None and issue.source_ref.startswith(LEDGER_TRANSACTION_SOURCE_REF_PREFIX)
    }


@dataclass(frozen=True, slots=True)
class UnrecordableDeductionDocument:
    """A retained invoice row whose required supporting authority cannot be recorded."""

    transaction: Transaction
    authority: IvaDeductionEvidenceAuthority
    scenario_code: str


def unrecordable_deduction_documents(
    target: CalculationRevision,
    transaction_repository: TransactionCatalogueRepositoryProtocol,
    *,
    rectification_evidence_recordable: bool,
    operation: PinnedAuthorityOperation,
) -> tuple[UnrecordableDeductionDocument, ...]:
    """Read each held-back row's registry-required supporting authority.

    Only authorities no production supporting-document writer records get a
    terminal refusal. Missing rows and unresolved authorities keep the general
    finding; removing a row never erases its persisted evidence failure.

    ``rectification_evidence_recordable`` is whether the records hold a factura
    rectificativa that grounds the ``rectification_evidence`` authority. That
    document is the authority's production writer, so where the catalogue holds
    one a rectificación de deducciones keeps the general, recoverable finding:
    the row is linked to its rectificativa rather than filed another way.

    Parameter types: ``target`` (:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`).
    """
    transaction_ids = selected_scope_transaction_ids(target)
    if not transaction_ids:
        return ()
    catalogue = transaction_repository.load_by_ids(sorted(transaction_ids), operation=operation)
    documents: list[UnrecordableDeductionDocument] = []
    for transaction_id in sorted(transaction_ids):
        transaction = catalogue.get(transaction_id)
        if transaction is None or not transaction.raw.amount.is_finite():
            continue
        authority = deduction_evidence_authority_for_row(
            kind=transaction.deduction_fact_kind,
            category=transaction.iva_category,
            effective_date=transaction_operation_date(transaction),
            authority=operation,
        )
        scenario = None if authority is None else UNRECORDABLE_DEDUCTION_SCENARIOS.get(authority.value)
        if authority is None or scenario is None:
            continue
        if scenario == RECTIFICATION_DOCUMENT_SCENARIO and rectification_evidence_recordable:
            continue
        documents.append(UnrecordableDeductionDocument(transaction, authority, scenario))
    return tuple(documents)


@dataclass(frozen=True, slots=True)
class CuotaDisagreeingDocument:
    """A retained ledger row whose recorded cuota is not its base at its tipo."""

    transaction: Transaction
    disagreement: CuotaDisagreement


def cuota_disagreeing_documents(
    target: CalculationRevision,
    transaction_repository: TransactionCatalogueRepositoryProtocol,
    *,
    excluded_transaction_ids: tuple[str, ...] = (),
    operation: PinnedAuthorityOperation,
) -> tuple[CuotaDisagreeingDocument, ...]:
    """Read each held-back row's base, tipo and cuota, keeping the rows whose cuota disagrees.

    The persisted issue carries no figures, so they are read from the ledger row
    as it stands now. A row that is gone or no longer disagrees keeps the general
    finding, since its persisted evidence failure is not erased by editing it.
    Rows named in ``excluded_transaction_ids`` have their own finding already.

    ``target`` is the :class:`CalculationRevision`, the saved calculation revision.
    """
    transaction_ids = selected_scope_transaction_ids(target) - set(excluded_transaction_ids)
    if not transaction_ids:
        return ()
    catalogue = transaction_repository.load_by_ids(sorted(transaction_ids), operation=operation)
    documents: list[CuotaDisagreeingDocument] = []
    for transaction_id in sorted(transaction_ids):
        transaction = catalogue.get(transaction_id)
        if transaction is None:
            continue
        disagreement = cuota_disagreement(transaction)
        if disagreement is not None:
            documents.append(CuotaDisagreeingDocument(transaction, disagreement))
    return tuple(documents)


def cuota_disagreement_finding(document: CuotaDisagreeingDocument) -> ModeloVerificationFinding:
    """State one row's base, tipo, expected cuota and recorded cuota under its exact ledger subject."""
    transaction = document.transaction
    disagreement = document.disagreement
    return ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.BLOCKING_RULE,
        severity=ModeloVerificationFindingSeverity.BLOCKING,
        message_locale_key="application.modelo.findings.iva_cuota_disagrees_with_rate",
        message_facts={
            "transaction_ids": transaction.transaction_id,
            "transaction_date": transaction.raw.booked_date.isoformat(),
            "base_amount": disagreement.base,
            "iva_rate_percent": (disagreement.rate * 100).normalize(),
            "expected_cuota": disagreement.expected,
            "recorded_cuota": disagreement.declared,
        },
        legal_refs=WORKFLOW_GATE_LEGAL_REFS,
    )


def general_selected_scope_evidence_issues(
    target: CalculationRevision,
    unrecordable_transaction_ids: tuple[str, ...],
) -> tuple[CalculationSourceIssue, ...]:
    """Keep evidence failures outside the separately refused unrecordable rows.

    Parameter types: ``target`` (:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`).
    """
    unrecordable_source_refs = frozenset(
        f"{LEDGER_TRANSACTION_SOURCE_REF_PREFIX}{transaction_id}" for transaction_id in unrecordable_transaction_ids
    )
    return tuple(
        issue
        for issue in iva_selected_scope_evidence_issues(target)
        if issue.source_ref not in unrecordable_source_refs
    )


def iva_selected_scope_evidence_finding(
    target: CalculationRevision,
    *,
    unrecordable_transaction_ids: tuple[str, ...] = (),
) -> ModeloVerificationFinding | None:
    """Return the blocking finding for persisted selected-scope IVA evidence failures.

    Rows named in ``unrecordable_transaction_ids`` are left to their own finding.

    Parameter types: ``target`` (:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`).
    """
    issues = general_selected_scope_evidence_issues(target, unrecordable_transaction_ids)
    if not issues:
        return None
    source_refs = tuple(issue.source_ref for issue in issues if issue.source_ref is not None)
    return ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.BLOCKING_RULE,
        severity=ModeloVerificationFindingSeverity.BLOCKING,
        message_locale_key="application.modelo.findings.iva_selected_scope_evidence_failure",
        message_facts={
            "source_ref_count": len(source_refs),
            "unidentified_source_count": len(issues) - len(source_refs),
            "source_ref_ids": "|".join(source_refs) if source_refs else ABSENT_FACT,
        },
        legal_refs=WORKFLOW_GATE_LEGAL_REFS,
    )


def iva_deduction_withheld_without_invoice_finding(
    target: CalculationRevision,
) -> ModeloVerificationFinding | None:
    """Warn of received rows whose cuota the calculation left out for want of their invoice.

    Core type: :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`.

    LIVA art. 97.Uno lets only the holder of the factura deduct, so the cuota is
    not in the deducible total and the declaration is complete without it: this
    warns that a deduction may be going unclaimed, and withholds nothing. A
    cuota counted as deducible without its invoice is a different case and stays
    blocking (``transaction_evidence_missing_deductible``).
    """
    issues = iva_deduction_withheld_without_invoice_issues(target)
    if not issues:
        return None
    source_refs = tuple(issue.source_ref for issue in issues if issue.source_ref is not None)
    return ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.ADVISORY,
        severity=ModeloVerificationFindingSeverity.WARNING,
        message_locale_key="application.modelo.findings.iva_deduction_withheld_without_invoice",
        message_facts={
            "transaction_count": len(issues),
            "source_ref_ids": "|".join(source_refs) if source_refs else ABSENT_FACT,
        },
        legal_refs=MISSING_EVIDENCE_LEGAL_REFS,
    )


def iva_movement_uncategorised_finding(target: CalculationRevision) -> ModeloVerificationFinding | None:
    """Warn of the movements the calculation left out of the IVA return because they state no IVA category.

    Core type: :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`.

    The IVA treatment of a movement decides whether and where it counts, so a
    movement stating none is not part of the return and reaches no box. The
    declaration is complete without it; this counts and names each one, so the
    check and the export restate what was left out rather than count it silently.
    """
    issues = iva_movement_uncategorised_issues(target)
    if not issues:
        return None
    source_refs = tuple(issue.source_ref for issue in issues if issue.source_ref is not None)
    return ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.ADVISORY,
        severity=ModeloVerificationFindingSeverity.WARNING,
        message_locale_key="application.modelo.findings.iva_movement_uncategorised",
        message_facts={
            "transaction_count": len(issues),
            "source_ref_ids": "|".join(source_refs) if source_refs else ABSENT_FACT,
        },
        legal_refs=WORKFLOW_GATE_LEGAL_REFS,
    )


def unrecordable_deduction_document_finding(document: UnrecordableDeductionDocument) -> ModeloVerificationFinding:
    """Keep each unsupported supporting document visible under its exact ledger subject."""
    transaction = document.transaction
    facts: dict[str, str | int | Decimal] = {
        "transaction_count": 1,
        "transaction_ids": transaction.transaction_id,
        "transaction_date": transaction.raw.booked_date.isoformat(),
        "transaction_amount": transaction.raw.amount,
        "transaction_currency": transaction.raw.currency,
        "required_evidence_authority": document.authority.value,
    }
    if document.scenario_code == "import_document_unrecordable":
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.BLOCKING_RULE,
            severity=ModeloVerificationFindingSeverity.BLOCKING,
            message_locale_key="application.modelo.findings.iva_import_document_unrecordable",
            message_facts=facts,
            legal_refs=WORKFLOW_GATE_LEGAL_REFS,
        )
    if document.scenario_code == "rectification_document_unrecordable":
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.BLOCKING_RULE,
            severity=ModeloVerificationFindingSeverity.BLOCKING,
            message_locale_key="application.modelo.findings.iva_rectification_document_unrecordable",
            message_facts=facts,
            legal_refs=WORKFLOW_GATE_LEGAL_REFS,
        )
    raise ValueError("unrecordable deduction document must identify a declared scenario")


def append_iva_selected_scope_evidence_finding(
    *,
    work_unit: WorkUnit,
    target: CalculationRevision,
    transaction_repository: TransactionCatalogueRepositoryProtocol,
    rectification_evidence_recordable: bool,
    findings: list[ModeloVerificationFinding],
    failures_by_finding_id: dict[int, ModeloPreconditionFailure],
    operation: PinnedAuthorityOperation,
) -> None:
    """Append specific and general IVA evidence refusals without dropping persisted issues.

    Parameter types: ``target`` (:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`).
    """
    documents = unrecordable_deduction_documents(
        target,
        transaction_repository,
        rectification_evidence_recordable=rectification_evidence_recordable,
        operation=operation,
    )
    unrecordable_transaction_ids = tuple(document.transaction.transaction_id for document in documents)
    cuota_documents = cuota_disagreeing_documents(
        target, transaction_repository, excluded_transaction_ids=unrecordable_transaction_ids, operation=operation
    )
    for cuota_document in cuota_documents:
        cuota_finding = cuota_disagreement_finding(cuota_document)
        findings.append(cuota_finding)
        failures_by_finding_id[id(cuota_finding)] = build_verification_precondition_failure(
            calculation_revision_id=target.calculation_revision_id,
            work_unit_id=work_unit.work_unit_id,
            condition_id="modelo.work.verify.iva_selected_scope_evidence.complete",
            scenario_id="modelo.work.verify.iva_selected_scope_evidence.cuota_disagrees_with_rate",
            evidence_id="modelo.work.verify.iva_selected_scope_evidence",
            evidence_values={
                "modelo": str(work_unit.modelo),
                "transaction_ids": cuota_document.transaction.transaction_id,
            },
            provenance=ActionEvidenceProvenance.DOMAIN_EVALUATION,
        )
    unrecordable_transaction_ids += tuple(document.transaction.transaction_id for document in cuota_documents)
    withheld_finding = iva_deduction_withheld_without_invoice_finding(target)
    if withheld_finding is not None:
        findings.append(withheld_finding)
    uncategorised_finding = iva_movement_uncategorised_finding(target)
    if uncategorised_finding is not None:
        findings.append(uncategorised_finding)
    for document in documents:
        finding = unrecordable_deduction_document_finding(document)
        findings.append(finding)
        failures_by_finding_id[id(finding)] = build_verification_precondition_failure(
            calculation_revision_id=target.calculation_revision_id,
            work_unit_id=work_unit.work_unit_id,
            condition_id="modelo.work.verify.iva_selected_scope_evidence.complete",
            scenario_id=f"modelo.work.verify.iva_selected_scope_evidence.{document.scenario_code}",
            evidence_id="modelo.work.verify.iva_selected_scope_evidence",
            evidence_values={
                "modelo": str(work_unit.modelo),
                **finding.message_facts,
            },
            provenance=ActionEvidenceProvenance.DOMAIN_EVALUATION,
        )
    finding = iva_selected_scope_evidence_finding(target, unrecordable_transaction_ids=unrecordable_transaction_ids)
    if finding is None:
        return
    findings.append(finding)
    failures_by_finding_id[id(finding)] = build_verification_precondition_failure(
        calculation_revision_id=target.calculation_revision_id,
        work_unit_id=work_unit.work_unit_id,
        condition_id="modelo.work.verify.iva_selected_scope_evidence.complete",
        scenario_id="modelo.work.verify.iva_selected_scope_evidence.unresolved",
        evidence_id="modelo.work.verify.iva_selected_scope_evidence",
        evidence_values={
            "modelo": str(work_unit.modelo),
            "source_issue_count": len(general_selected_scope_evidence_issues(target, unrecordable_transaction_ids)),
        },
        provenance=ActionEvidenceProvenance.PERSISTED_STATE,
    )


def iva_compensation_annual_source_evidence_finding(
    target: CalculationRevision,
) -> ModeloVerificationFinding | None:
    """Return the blocking finding for missing or stale required M390 partition evidence.

    Parameter types: ``target`` (:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`).
    """
    issues = tuple(
        issue
        for issue in target.source_issues
        if issue.binding_source is BindingSourceKind.IVA_COMPENSATION_ANNUAL_PARTITION
        and issue.reason == "iva_compensation_annual_source_evidence_failure"
    )
    if not issues:
        return None
    return ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.BLOCKING_RULE,
        severity=ModeloVerificationFindingSeverity.BLOCKING,
        message_locale_key="application.modelo.findings.iva_compensation_annual_source_evidence_failure",
        message_facts={"source_issue_count": len(issues)},
        legal_refs=WORKFLOW_GATE_LEGAL_REFS,
    )


def append_iva_compensation_annual_source_evidence_finding(
    *,
    work_unit: WorkUnit,
    target: CalculationRevision,
    findings: list[ModeloVerificationFinding],
    failures_by_finding_id: dict[int, ModeloPreconditionFailure],
) -> None:
    """Append the annual compensation evidence finding when its source remains unresolved.

    Parameter types: ``target`` (:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`).
    """
    finding = iva_compensation_annual_source_evidence_finding(target)
    if finding is None:
        return
    findings.append(finding)
    failures_by_finding_id[id(finding)] = build_verification_precondition_failure(
        calculation_revision_id=target.calculation_revision_id,
        work_unit_id=work_unit.work_unit_id,
        condition_id="modelo.work.verify.iva_compensation_annual_source_evidence.complete",
        scenario_id="modelo.work.verify.iva_compensation_annual_source_evidence.unresolved",
        evidence_id="modelo.work.verify.iva_compensation_annual_source_evidence",
        evidence_values={"modelo": str(work_unit.modelo)},
        provenance=ActionEvidenceProvenance.PERSISTED_STATE,
    )


def selected_scope_transaction_ids(target: CalculationRevision) -> set[str]:
    """Read exact ledger references retained by selected-scope evidence failures.

    Parameter types: ``target`` (:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`).
    """
    return _ledger_transaction_ids(iva_selected_scope_evidence_issues(target))
