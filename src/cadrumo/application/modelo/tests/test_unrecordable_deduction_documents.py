"""Each unrecordable deduction document is refused on its own native ledger facts.

The application unit fixture supplies typed transaction rows through its read
port. Real encrypted persistence and verification are covered by the owning
CLI documentary-refusal integration cases.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import override

import pytest

from ....core.aggregation import BindingSourceKind
from ....core.operator_action_enums import NoRecoveryOutcome
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope, revision_serving_period
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from ....domain.modelos.calculation_revision_sources import CalculationSourceIssue
from ....domain.modelos.verification_report import ModeloVerificationFinding
from ....domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from ....domain.transactions.date_partition import LedgerDatePartition
from ....domain.transactions.enums import TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ....domain.transactions.tests.in_memory_ledger_reads import InMemoryLedgerReads
from ..preconditions import ModeloPreconditionFailure
from ..verification_iva_evidence import append_iva_selected_scope_evidence_finding
from ..work_form_findings import finding_action_locale_key

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_YEAR = filing_year_envelope().horizon
_REVISION = str(revision_serving_period("303", _YEAR, "1T").id)
_NOW = datetime(_YEAR, 4, 2, 12, tzinfo=UTC)
_PERIOD = Period.from_year_and_code(_YEAR, "1T")


@dataclass
class Transactions(InMemoryLedgerReads):
    """Read-only typed unit fixture; a finding must never write the ledger."""

    bucket_id: str
    catalogue: TransactionCatalogue

    def exists(self, *, operation: PinnedAuthorityOperation) -> bool:
        return True

    @override
    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        return self.catalogue

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        return TransactionCatalogue.from_transactions(
            (transaction for identity in transaction_ids if (transaction := self.catalogue.get(identity)) is not None),
            authority=operation,
        )

    @override
    def load_for_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        raise AssertionError("documentary findings read addressed transaction facts")

    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        raise AssertionError("documentary findings do not run source admission")

    def save(self, catalogue: TransactionCatalogue, *, operation: PinnedAuthorityOperation) -> None:
        raise AssertionError("documentary findings cannot write transaction facts")


def _transaction(provider_id: str, kind: str | None, category: str | None, *, currency: str = "EUR") -> Transaction:
    return Transaction.model_validate(
        {
            "raw": RawTransaction(
                provider_transaction_id=provider_id,
                booked_date=date(_YEAR, 2, 15),
                amount=Decimal("242.125"),
                currency=currency,
                description="A real native description containing spaces",
                provenance=RawProvenance(
                    source_path=Path(__file__),
                    source_sha256="a" * 64,
                    source_row_index=1,
                    source_format=SourceFormat.MANUAL,
                    ingested_at=_NOW,
                    provider_name="manual",
                ),
                raw_fields={},
            ),
            "direction": TransactionDirection.OUTGOING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "deduction_fact_kind": kind,
            "iva_category": category,
        }
    )


def _issue(transaction_id: str | None) -> CalculationSourceIssue:
    return CalculationSourceIssue(
        reason="iva_selected_scope_evidence_failure",
        binding_source=BindingSourceKind.LEDGER_IVA_AGGREGATION,
        message="A selected-scope deduction lacks its required evidence",
        source_ref=None if transaction_id is None else f"transaction:{transaction_id}",
    )


def work_and_target(bucket_id: str, issues: tuple[CalculationSourceIssue, ...]) -> tuple[WorkUnit, CalculationRevision]:
    work_unit_id = derive_work_unit_id(
        bucket_id=bucket_id, modelo="303", filing_year=_YEAR, period=_PERIOD, revision_id=_REVISION
    )
    work = WorkUnit(
        work_unit_id=work_unit_id,
        bucket_id=bucket_id,
        modelo="303",
        filing_year=_YEAR,
        period=_PERIOD,
        revision_id=_REVISION,
        name="Document evidence proof",
        created_at=_NOW,
        updated_at=_NOW,
    )
    revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit_id,
        input_values_by_casilla_id={},
        binding_overrides={},
        casilla_values={},
        source_issues=issues,
        source_provenance=(),
        filing_instance_evidence=None,
    )
    target = CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id=work_unit_id,
        registry_snapshot_ref=RegistrySnapshotRef(modelo="303", revision_id=_REVISION, modelo_year=_YEAR, period="1T"),
        state=CalculationRevisionState.BORRADOR,
        input_values_by_casilla_id={},
        casilla_values={},
        source_issues=issues,
        source_provenance=(),
        filing_instance_evidence=None,
        created_at=_NOW,
        updated_at=_NOW,
    )
    return work, target


def test_unrecordable_documents_are_separate_and_every_unclassified_issue_keeps_its_general_refusal(
    operation: PinnedAuthorityOperation,
) -> None:
    """Repeated issue refs deduplicate; missing rows and unknown deductions remain blocked.

    An intra-EU acquisition's deduction is substantiated by the supplier's invoice
    under the self-assessment authority, a document the operator can record, so
    its issue keeps the general refusal rather than a separate unrecordable one.
    So is a REAGP compensation: the farmer's signed receipt (LIVA art. 97.Uno.5.º)
    is linked to the row as its purchase document, so the remedy is to attach it.
    """
    transactions = (
        _transaction("customs", "import_current", "import_third_country", currency="USD"),
        _transaction("rectification", "rectification", "domestic_general"),
        _transaction("reagp", "reagp_compensation", "reagp_compensation"),
        _transaction("intra-one", "intra_eu_current", "intra_community_acquisition_reverse_charge"),
        _transaction("intra-two", "intra_eu_current", "intra_community_acquisition_reverse_charge"),
        _transaction("domestic", "domestic_current", "domestic_general"),
        _transaction("unknown", None, None),
        _transaction("register-owned", "investment_goods_regularisation", "domestic_general"),
    )
    repository = Transactions(
        bucket_id="13000000-0000-4000-8000-000000000303",
        catalogue=TransactionCatalogue.from_transactions(transactions, authority=operation),
    )
    issues = (
        *(_issue(transaction.transaction_id) for transaction in transactions),
        _issue(transactions[0].transaction_id),
        _issue("f" * 64),
        _issue(None),
    )
    work, target = work_and_target(repository.bucket_id, issues)
    findings: list[ModeloVerificationFinding] = []
    failures: dict[int, ModeloPreconditionFailure] = {}
    append_iva_selected_scope_evidence_finding(
        work_unit=work,
        target=target,
        transaction_repository=repository,
        rectification_evidence_recordable=False,
        findings=findings,
        failures_by_finding_id=failures,
        operation=operation,
    )
    assert len(findings) == 3
    separate = {
        finding.message_facts["transaction_ids"]: finding
        for finding in findings
        if "transaction_ids" in finding.message_facts
    }
    assert set(separate) == {transaction.transaction_id for transaction in transactions[:2]}
    for transaction in transactions[:2]:
        finding = separate[transaction.transaction_id]
        assert finding.message_facts["transaction_count"] == 1
        assert finding.message_facts["transaction_date"] == "2026-02-15"
        assert finding.message_facts["transaction_amount"] == Decimal("242.125")
        assert finding.message_facts["transaction_currency"] == transaction.raw.currency
        assert finding_action_locale_key(finding) == "application.modelo.work_form.finding_action.file_another_way"
        assert failures[id(finding)].verdict.no_recovery_outcome is NoRecoveryOutcome.TERMINAL
        assert failures[id(finding)].verdict.action is None
        assert "description" not in finding.message_facts
    assert separate[transactions[0].transaction_id].message_facts["transaction_currency"] == "USD"
    general = next(finding for finding in findings if "source_ref_ids" in finding.message_facts)
    assert general.message_facts["source_ref_count"] == 7
    assert general.message_facts["unidentified_source_count"] == 1
    refs = str(general.message_facts["source_ref_ids"]).split("|")
    assert set(refs) == {f"transaction:{transaction.transaction_id}" for transaction in transactions[2:]} | {
        f"transaction:{'f' * 64}"
    }
    assert failures[id(general)].verdict.no_recovery_outcome is NoRecoveryOutcome.OPERATOR_DECISION

    assert finding_action_locale_key(general) == "application.modelo.work_form.finding_action.correct_and_recalculate"


def test_a_rectification_row_keeps_the_recoverable_finding_once_a_rectificativa_grounds_its_authority(
    operation: PinnedAuthorityOperation,
) -> None:
    """A recorded factura rectificativa is the writer of the authority fact 0085 asks for.

    The import stays terminal: no record this application writes establishes
    the customs liquidation. The rectification row's document now exists, so
    its refusal is the general one, whose remedy is to correct the row.
    """
    transactions = (
        _transaction("customs", "import_current", "import_third_country"),
        _transaction("rectification", "rectification", "domestic_general"),
    )
    repository = Transactions(
        bucket_id="13000000-0000-4000-8000-000000000303",
        catalogue=TransactionCatalogue.from_transactions(transactions, authority=operation),
    )
    issues = tuple(_issue(transaction.transaction_id) for transaction in transactions)
    work, target = work_and_target(repository.bucket_id, issues)
    findings: list[ModeloVerificationFinding] = []
    failures: dict[int, ModeloPreconditionFailure] = {}
    append_iva_selected_scope_evidence_finding(
        work_unit=work,
        target=target,
        transaction_repository=repository,
        rectification_evidence_recordable=True,
        findings=findings,
        failures_by_finding_id=failures,
        operation=operation,
    )
    terminal = {
        finding.message_facts["transaction_ids"]: finding
        for finding in findings
        if "transaction_ids" in finding.message_facts
    }
    assert set(terminal) == {transactions[0].transaction_id}
    general = next(finding for finding in findings if "source_ref_ids" in finding.message_facts)
    assert general.message_facts["source_ref_ids"] == f"transaction:{transactions[1].transaction_id}"
    assert failures[id(general)].verdict.no_recovery_outcome is NoRecoveryOutcome.OPERATOR_DECISION
