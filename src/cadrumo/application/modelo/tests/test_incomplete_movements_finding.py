"""The check warns of the movements a calculation left out as incomplete, on any declaration, and refuses nothing.

The persisted issues are the ones the source resolvers write. The finding is
rendered through the real catalogue in each language.
"""

from __future__ import annotations

import pytest

from ....core.aggregation import BindingSourceKind
from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.modelos.calculation_revision_sources import CalculationSourceIssue
from ....domain.modelos.verification_report import ModeloVerificationFinding, ModeloVerificationFindingSeverity
from ....domain.transactions.models import TransactionCatalogue
from ..finding_message_text import finding_message_text
from ..preconditions import ModeloPreconditionFailure
from ..verification_iva_evidence import append_iva_selected_scope_evidence_finding
from ..work_form_findings import finding_action_locale_key
from .test_unrecordable_deduction_documents import Transactions, work_and_target

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_KEY = "application.modelo.findings.ledger_movement_incomplete"
_FIRST, _SECOND = "a" * 64, "b" * 64


def _issue(transaction_id: str, source: BindingSourceKind) -> CalculationSourceIssue:
    return CalculationSourceIssue(
        reason="ledger_movement_incomplete",
        binding_source=source,
        message="ledger movement left out as incomplete: missing_taxable_base",
        source_ref=f"transaction:{transaction_id}",
    )


def _verify(
    issues: tuple[CalculationSourceIssue, ...], operation: PinnedAuthorityOperation
) -> tuple[list[ModeloVerificationFinding], dict[int, ModeloPreconditionFailure]]:
    repository = Transactions(bucket_id="13000000-0000-4000-8000-000000000303", catalogue=TransactionCatalogue())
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
    return findings, failures


@pytest.mark.parametrize(
    "source",
    [
        BindingSourceKind.LEDGER_IVA_AGGREGATION,
        BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION,
        BindingSourceKind.LEDGER_RENTA_GASTOS_PAGO_FRACCIONADO_AGGREGATION,
        BindingSourceKind.LEDGER_RENTA_GASTOS_ESTIMACION_DIRECTA_AGGREGATION,
    ],
)
def test_an_incomplete_movement_warns_whichever_ledger_left_it_out(
    source: BindingSourceKind, operation: PinnedAuthorityOperation
) -> None:
    findings, failures = _verify((_issue(_FIRST, source), _issue(_SECOND, source)), operation)

    (finding,) = findings
    assert finding.message_locale_key == _KEY
    assert finding.severity is ModeloVerificationFindingSeverity.WARNING
    assert finding.message_facts["transaction_count"] == 2
    assert failures == {}
    assert finding_action_locale_key(finding) == "application.modelo.work_form.finding_action.complete_entry"


def test_a_movement_two_ledgers_leave_out_is_counted_once(operation: PinnedAuthorityOperation) -> None:
    findings, _failures = _verify(
        (
            _issue(_FIRST, BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION),
            _issue(_FIRST, BindingSourceKind.LEDGER_RENTA_GASTOS_PAGO_FRACCIONADO_AGGREGATION),
        ),
        operation,
    )

    (finding,) = findings
    assert finding.message_facts["transaction_count"] == 1
    assert finding.message_facts["source_ref_ids"] == f"transaction:{_FIRST}"


@pytest.mark.parametrize("language", list(OutputLanguage))
def test_the_warning_reads_in_words_without_any_id(
    language: OutputLanguage, operation: PinnedAuthorityOperation
) -> None:
    findings, _failures = _verify((_issue(_FIRST, BindingSourceKind.LEDGER_IVA_AGGREGATION),), operation)

    text = finding_message_text(findings[0], language)
    assert _FIRST not in text, text
    assert "_" not in text, text
