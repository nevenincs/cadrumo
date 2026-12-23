"""The movements a declaration leaves out because their facts are incomplete, and the note that names each one.

The ledger is data and always editable. A movement enters a declaration only once
it is categorised and complete for it: until then it reaches no box, withholds
nothing, and is named with what it lacks. The IVA, Renta and impatriado ledgers
read this one rule, so none refuses what another leaves out.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from enum import StrEnum
from typing import Final, Protocol

from ...core.aggregation import BindingSourceKind
from ...domain.modelos.calculation_revision_sources import CalculationNoteFact, CalculationNoteSentence
from ...domain.transactions.amount_consistency import CUOTA_FIELD, EURO_CUOTA_FIELD, EURO_RECARGO_FIELD
from ...domain.transactions.gross_validation import GROSS_NEEDS_WITHHOLDING_CATEGORY_FIELD, GROSS_TAXABLE_BASE_FIELD
from . import shared_issue_reasons
from .named_movement import NamedMovement
from .renta_imputation import ImputationUnresolved
from .source_diagnostic_reason import CalculationSourceDiagnosticReason
from .source_mesh import CalculationSourceDiagnostic


class MovementGap(StrEnum):
    """What a movement lacks to enter a declaration.

    Every value is the reason an aggregation reports the row under, or the cause
    it is placed in no ejercicio, except the three that say which field of an
    inconsistent movement to look at.
    """

    UNCATEGORISED = shared_issue_reasons.UNCATEGORISED_MOVEMENT
    UNCLASSIFIED = shared_issue_reasons.UNCLASSIFIED_BUSINESS_STATE
    ACTIVITY_MARK_UNREVIEWED = "activity_marked_pending_annual_review"
    TAXABLE_BASE = shared_issue_reasons.MISSING_TAXABLE_BASE
    IVA_AMOUNT = "missing_iva_amount"
    IVA_RATE = "missing_iva_rate"
    IVA_RATE_UNSUPPORTED = "unsupported_iva_rate"
    EUR_VALUE = shared_issue_reasons.UNSUPPORTED_CURRENCY
    EUR_FIGURES = "missing_eur_tax_substrate"
    DEDUCTION_KIND = "missing_deduction_classification"
    DEDUCTION_KIND_INADMISSIBLE = "inadmissible_deduction_classification"
    CUOTA_ON_ZERO_RATED = "cuota_on_zero_rated_row"
    RATE_ON_ZERO_CUOTA_CATEGORY = "non_zero_rate_on_zero_cuota_category"
    RECARGO = "recargo_departs_from_published_rate"
    CATEGORY_FOR_DIRECTION = "non_arising_category_for_invoice_side"
    COUNTERPARTY_IDENTIFICATION = "missing_counterparty_identification_state"
    COUNTERPARTY_IDENTIFICATION_DOMESTIC = "domestic_identification_on_intra_community_transaction"
    COUNTERPARTY_COUNTRY = "missing_counterparty_establishment_on_export"
    COUNTERPARTY_COUNTRY_IN_EU = "eu_member_state_on_export_transaction"
    CASH_ACCOUNTING_EVIDENCE = "cash_accounting_evidence_incoherent"
    SPENDING_CATEGORY = shared_issue_reasons.MISSING_CATEGORY
    SPENDING_CATEGORY_UNKNOWN = shared_issue_reasons.UNKNOWN_CATEGORY
    HOME_OFFICE_SHARE = shared_issue_reasons.MISSING_USAGE_RATIO
    OWNERSHIP_SHARE = shared_issue_reasons.MISSING_OWNERSHIP_SHARE
    ACCRUAL_DATE = ImputationUnresolved.ACCRUAL_UNKNOWN.value
    ACCRUAL_DATE_CONFLICT = ImputationUnresolved.ACCRUAL_CONFLICT.value
    SUBSIDY_SCHEDULE = ImputationUnresolved.CAPITAL_SUBSIDY_SCHEDULE_UNKNOWN.value
    CONTRADICTS_INVOICE = "contradicts_linked_invoice"
    MATCHES_UNLINKED_INVOICE = "movement_invoice_double_count"
    INVOICE_BASE_UNUSABLE = "linked_invoice_unusable"
    BEFORE_ACTIVITY_START = "before_activity_start"
    INVOICE_AMOUNT_DIFFERS = "amount_mismatch"
    INVOICE_PAID_BY_SEVERAL = "partial_or_multi_transaction_purchase_invoice_evidence"
    INCONSISTENT_TAXABLE_BASE = "inconsistent_taxable_base"
    INCONSISTENT_IVA_AMOUNT = "inconsistent_iva_amount"
    INCONSISTENT_EURO_IVA_AMOUNT = "inconsistent_iva_amount_eur"
    INCONSISTENT_EURO_RECARGO_AMOUNT = "inconsistent_recargo_amount_eur"
    INCONSISTENT_IRPF_CATEGORY = "inconsistent_irpf_category"


_GAP_BY_INCONSISTENT_FIELD: Final[dict[str, MovementGap]] = {
    GROSS_TAXABLE_BASE_FIELD: MovementGap.INCONSISTENT_TAXABLE_BASE,
    CUOTA_FIELD: MovementGap.INCONSISTENT_IVA_AMOUNT,
    EURO_CUOTA_FIELD: MovementGap.INCONSISTENT_EURO_IVA_AMOUNT,
    EURO_RECARGO_FIELD: MovementGap.INCONSISTENT_EURO_RECARGO_AMOUNT,
    GROSS_NEEDS_WITHHOLDING_CATEGORY_FIELD: MovementGap.INCONSISTENT_IRPF_CATEGORY,
}
_GAP_VALUES: Final[frozenset[str]] = frozenset(gap.value for gap in MovementGap)


LEFT_OUT_UNPLACED_CAUSES: Final[frozenset[ImputationUnresolved]] = frozenset(
    cause for cause in ImputationUnresolved if cause.value in _GAP_VALUES
)
"""The causes that say the movement itself lacks the fact that places it, so it is left out and holds no box."""


class LedgerRowIssue(Protocol):
    """An aggregation issue about one ledger row."""

    @property
    def transaction_id(self) -> str:
        """The movement the issue is about."""
        ...

    @property
    def reason(self) -> StrEnum:
        """Why the row did not enter."""
        ...

    @property
    def movement(self) -> NamedMovement | None:
        """The movement in the words a person knows it by."""
        ...

    @property
    def inconsistent_field(self) -> str | None:
        """The field to look at when the row's own amounts disagree."""
        ...


def movement_gap(issue: LedgerRowIssue) -> MovementGap | None:
    """Say what the movement lacks, or ``None`` when the issue is not about an incomplete movement."""
    if issue.inconsistent_field is not None:
        return _GAP_BY_INCONSISTENT_FIELD[issue.inconsistent_field]
    unplaced_by = getattr(issue, "unplaced_by", None)
    token = issue.reason.value if unplaced_by is None else ImputationUnresolved(unplaced_by).value
    return MovementGap(token) if token in _GAP_VALUES else None


def issues_not_left_out[IssueT: LedgerRowIssue](issues: Iterable[IssueT]) -> tuple[IssueT, ...]:
    """The issues that are about something other than an incomplete movement."""
    return tuple(issue for issue in issues if movement_gap(issue) is None)


def left_out_movement_diagnostics(
    issues: Iterable[LedgerRowIssue],
    *,
    source_kind: BindingSourceKind | str,
    resolver_id: str,
    suppressed_reasons: Collection[object] = frozenset(),
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Name each movement left out, by its date, description and amount, and what it lacks.

    The filing is complete without them, so each is a note to check and none
    withholds. A movement two rules leave out is named once, by the first.
    """
    found: dict[str, CalculationSourceDiagnostic] = {}
    for issue in issues:
        gap = movement_gap(issue)
        if gap is None or issue.movement is None or issue.reason in suppressed_reasons:
            continue
        found.setdefault(
            issue.transaction_id,
            left_out_movement_diagnostic(
                issue.transaction_id,
                issue.movement,
                gap,
                reason="ledger_movement_incomplete",
                source_kind=str(source_kind),
                resolver_id=resolver_id,
            ),
        )
    return tuple(found.values())


def left_out_movement_diagnostic(
    transaction_id: str,
    movement: NamedMovement,
    gap: MovementGap,
    *,
    reason: CalculationSourceDiagnosticReason,
    source_kind: str,
    resolver_id: str,
) -> CalculationSourceDiagnostic:
    """Build the note naming one movement and what it lacks."""
    return CalculationSourceDiagnostic(
        reason=reason,
        source_kind=source_kind,
        resolver_id=resolver_id,
        source_ref=f"transaction:{transaction_id}",
        message=f"ledger movement left out as incomplete: {gap.value}",
        fact=CalculationNoteFact.of(
            CalculationNoteSentence.LEDGER_MOVEMENT_LEFT_OUT,
            rows=(transaction_id,),
            row_date=movement.on.isoformat(),
            row_description=movement.description,
            row_amount=movement.amount,
            row_currency=movement.currency,
            movement_gap=gap.value,
        ),
    )


__all__ = [
    "LEFT_OUT_UNPLACED_CAUSES",
    "LedgerRowIssue",
    "MovementGap",
    "issues_not_left_out",
    "left_out_movement_diagnostic",
    "left_out_movement_diagnostics",
    "movement_gap",
]
