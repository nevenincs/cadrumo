"""Real-behavior tests for filed-total reconciliation in ``modelo_reconcile``.

These lock the ``reconcile-value-comparison`` contract: the reconcile compare is
no longer receipt-identity-only. Where a revision declares
``reconciliation_total_casilla_ids`` (Modelo 131 casilla ``15`` here) and a
persisted calculation revision exists, the receipt's printed total is reconciled
against the canonical ``revision.casilla_values`` result. A filed-amount
divergence is caught as a typed ``total`` diff carrying the expectation's legal
grounding — never hidden behind an identity ``matches``. Modelo 130 reconciles
its real parsed receipt against casilla ``19``, the result its record design
prints. Where no total map is declared, an explicit ``totals_not_reconciled``
advisory discloses that the filed amount was not checked, so identity-only
``matches`` is never a silent false green.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from .....application.modelo.calculation_helpers import resolve_registry_snapshot_for_work_unit
from .....application.modelo.reconciliation import (
    ReconciliationCalculationMissingError,
    ReconciliationEvidenceInvalidError,
)
from .....application.modelo.reconciliation_evidence_kind import ModeloReconciliationEvidenceKind
from .....application.modelo.reconciliation_records import (
    ModeloReconciliationDiffKind,
    ModeloReconciliationVerdict,
    list_modelo_reconciliations,
)
from .....application.workflow.persistence import workflow_state_repository
from .....core.period import Period
from .....domain.calculations.registry.authority import (
    PinnedAuthorityOperation,
    bundled_indexed_authority,
)
from .....domain.calculations.registry.schema_verification import fold_reconciliation_total_casilla_ids
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.justificante.schema import Justificante
from .....domain.modelos.work_unit import WorkUnit
from .....tests.inventory import FIXTURES_DIR
from ....inbound.justificante.parser import parse_justificante
from ...storage.tests.active_profile_isolated_backend_fixture import (
    active_profile_isolated_backend_fixture,
)
from .published_authority_support import published_authority_operation
from .reconciliation_persist_support import (
    persist_filed_revision,
    reconcile_parsed_justificante,
    seed_active_work_unit,
)

isolated_backend = active_profile_isolated_backend_fixture(profile_overrides={"identity.tax_id": "00000000T"})

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]

MODELO_130_FIXTURE = FIXTURES_DIR / "justificantes" / "modelo_130_2026Q1.pdf"
_PROFILE_TAX_ID = "00000000T"
# The Modelo 131 exercise these receipts declare, and a clock after its first quarter closes.
_M131_EXERCISE = filing_year_envelope().horizon - 1
_CLOCK = datetime(_M131_EXERCISE + 1, 4, 15, tzinfo=UTC)


def seed_work_unit(*, modelo: str, filing_year: int, period: str) -> WorkUnit:
    return seed_active_work_unit(
        modelo=modelo,
        filing_year=filing_year,
        period=period,
        operation=published_authority_operation(),
    )


def reconcile_value_comparison_persist_filed_revision(
    work_unit: WorkUnit, *, total_ingresar: Decimal, operation: PinnedAuthorityOperation
) -> None:
    """Persist a filed Modelo 131 revision whose casilla 15 carries ``total_ingresar``."""
    persist_filed_revision(work_unit, casilla_values={"15": total_ingresar}, clock=_CLOCK, operation=operation)


def receipt_for_m131(*, total_ingresar: Decimal, authority: PinnedAuthorityOperation):
    """A Modelo 131 first-quarter receipt derived from the real parsed 130 fixture."""
    parsed = parse_justificante(MODELO_130_FIXTURE, authority=authority)
    return parsed.model_copy(
        update={
            "modelo": "131",
            "ejercicio": str(_M131_EXERCISE),
            "period": Period.from_year_and_code(_M131_EXERCISE, "1T"),
            "tax_id": _PROFILE_TAX_ID,
            "total_a_ingresar": total_ingresar,
            "total_a_devolver": None,
        },
    )


def _reconcile(
    work_unit: WorkUnit,
    justificante: Justificante,
    *,
    operation: PinnedAuthorityOperation,
):
    return reconcile_parsed_justificante(
        work_unit=work_unit,
        source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
        source_ref="test://m131",
        actor="operator",
        justificante=justificante,
        operation=operation,
    )


def test_filed_total_matching_computed_result_reconciles_clean(operation: PinnedAuthorityOperation) -> None:
    work_unit = seed_work_unit(modelo="131", filing_year=_M131_EXERCISE, period="1T")
    reconcile_value_comparison_persist_filed_revision(work_unit, total_ingresar=Decimal("500.00"), operation=operation)

    report = _reconcile(
        work_unit, receipt_for_m131(total_ingresar=Decimal("500.00"), authority=operation), operation=operation
    )

    assert report.verdict is ModeloReconciliationVerdict.MATCHES
    assert not report.diffs
    # The total was actually reconciled — no "not reconciled" advisory.
    assert all(a.code != "totals_not_reconciled" for a in report.advisories)


def test_filed_amount_divergence_is_caught_as_typed_total_diff(operation: PinnedAuthorityOperation) -> None:
    """A filed amount that differs from the computed result is CAUGHT and
    represented as a typed ``total`` diff with legal grounding — not a silent
    identity ``matches``, and not merely a count."""
    work_unit = seed_work_unit(modelo="131", filing_year=_M131_EXERCISE, period="1T")
    reconcile_value_comparison_persist_filed_revision(work_unit, total_ingresar=Decimal("500.00"), operation=operation)

    report = _reconcile(
        work_unit, receipt_for_m131(total_ingresar=Decimal("999.99"), authority=operation), operation=operation
    )

    assert report.verdict is ModeloReconciliationVerdict.MISMATCHES
    total_diffs = [d for d in report.diffs if d.diff_kind is ModeloReconciliationDiffKind.TOTAL]
    assert len(total_diffs) == 1
    diff = total_diffs[0]
    assert diff.field_name == "total_ingresar"
    assert diff.work_unit_value == "500.00"
    assert diff.evidence_value == "999.99"
    # Provenance rides the divergence (aeat-calculation-grounding).
    assert "rd-439-2007:art-110" in diff.legal_refs
    assert diff.source_refs


def test_divergence_within_tolerance_does_not_flag(operation: PinnedAuthorityOperation) -> None:
    """The registry tolerance (0.01) is honoured: a one-cent gap is clean."""
    work_unit = seed_work_unit(modelo="131", filing_year=_M131_EXERCISE, period="1T")
    reconcile_value_comparison_persist_filed_revision(work_unit, total_ingresar=Decimal("500.00"), operation=operation)

    report = _reconcile(
        work_unit, receipt_for_m131(total_ingresar=Decimal("500.01"), authority=operation), operation=operation
    )

    assert report.verdict is ModeloReconciliationVerdict.MATCHES
    assert not report.diffs


def test_no_persisted_revision_is_refused_not_a_false_green(operation: PinnedAuthorityOperation) -> None:
    """With no saved calculation the filed total has nothing to be compared with: refused, not ``matches``."""
    work_unit = seed_work_unit(modelo="131", filing_year=_M131_EXERCISE, period="1T")
    # No revision persisted.
    with pytest.raises(ReconciliationCalculationMissingError) as refusal:
        _reconcile(
            work_unit, receipt_for_m131(total_ingresar=Decimal("500.00"), authority=operation), operation=operation
        )

    verdict = refusal.value.terminal_precondition_verdict
    assert verdict is not None
    assert verdict.action is not None
    assert verdict.action.action_id == "operator.modelo.work.calculate"


def _parsed_modelo_130_receipt(*, authority: PinnedAuthorityOperation):
    return parse_justificante(MODELO_130_FIXTURE, authority=authority).model_copy(update={"tax_id": _PROFILE_TAX_ID})


def _seed_modelo_130_work_unit(receipt: Justificante) -> WorkUnit:
    return seed_work_unit(
        modelo="130",
        filing_year=receipt.period.filing_year,
        period=receipt.period.registry_token,
    )


def test_modelo_130_receipt_reconciles_against_its_declared_result(operation: PinnedAuthorityOperation) -> None:
    """The real Modelo 130 receipt compares its printed total with casilla 19."""
    receipt = _parsed_modelo_130_receipt(authority=operation)
    assert receipt.total_a_ingresar is not None
    work_unit = _seed_modelo_130_work_unit(receipt)
    persist_filed_revision(
        work_unit, casilla_values={"19": abs(receipt.total_a_ingresar)}, clock=_CLOCK, operation=operation
    )

    report = _reconcile(work_unit, receipt, operation=operation)

    assert report.verdict is ModeloReconciliationVerdict.MATCHES
    assert not report.diffs
    assert all(a.code != "totals_not_reconciled" for a in report.advisories)


def test_modelo_130_receipt_disagreeing_with_its_result_is_a_typed_total_diff(
    operation: PinnedAuthorityOperation,
) -> None:
    receipt = _parsed_modelo_130_receipt(authority=operation)
    assert receipt.total_a_ingresar is not None
    printed = abs(receipt.total_a_ingresar)
    computed = printed + Decimal("100.00")
    work_unit = _seed_modelo_130_work_unit(receipt)
    persist_filed_revision(work_unit, casilla_values={"19": computed}, clock=_CLOCK, operation=operation)

    report = _reconcile(work_unit, receipt, operation=operation)

    assert report.verdict is ModeloReconciliationVerdict.MISMATCHES
    assert len(report.diffs) == 1
    diff = report.diffs[0]
    assert diff.diff_kind is ModeloReconciliationDiffKind.TOTAL
    assert diff.kind == "total_ingresar_mismatch"
    assert diff.work_unit_value == f"{computed:.2f}"
    assert diff.evidence_value == f"{printed:.2f}"
    assert "aeat-dr-130-2019-v12" in diff.source_refs


def test_modelo_130_receipt_against_a_result_without_casilla_19_is_refused(
    operation: PinnedAuthorityOperation,
) -> None:
    """A saved calculation that never produced the declared result casilla cannot confirm the receipt."""
    receipt = _parsed_modelo_130_receipt(authority=operation)
    work_unit = _seed_modelo_130_work_unit(receipt)
    persist_filed_revision(work_unit, casilla_values={"17": Decimal("1.00")}, clock=_CLOCK, operation=operation)

    with pytest.raises(ReconciliationEvidenceInvalidError) as refusal:
        _reconcile(work_unit, receipt, operation=operation)
    assert refusal.value.context is not None
    assert refusal.value.context["reason"] == "no_persisted_revision"


# A filing coordinate whose revision declares no reconciliation total.
_UNDECLARED_TOTAL_MODELO = "303"


def test_undeclared_total_map_modelo_refuses_an_identity_only_match(operation: PinnedAuthorityOperation) -> None:
    """A revision without reconciliation_total_casilla_ids discloses the filed
    total as not reconciled, never silently passed."""
    work_unit = seed_work_unit(modelo=_UNDECLARED_TOTAL_MODELO, filing_year=_M131_EXERCISE, period="1T")
    snapshot = resolve_registry_snapshot_for_work_unit(work_unit, operation=operation)
    assert not fold_reconciliation_total_casilla_ids(snapshot.revision.verification_expectations)
    persist_filed_revision(work_unit, casilla_values={}, clock=_CLOCK, operation=operation)

    receipt = receipt_for_m131(total_ingresar=Decimal("500.00"), authority=operation).model_copy(
        update={"modelo": _UNDECLARED_TOTAL_MODELO}
    )
    with pytest.raises(ReconciliationEvidenceInvalidError) as refusal:
        _reconcile(work_unit, receipt, operation=operation)
    assert refusal.value.context is not None
    assert refusal.value.context["reason"] == "map_not_declared"


def test_receipt_without_totals_cannot_match_a_saved_calculation(operation: PinnedAuthorityOperation) -> None:
    work_unit = seed_work_unit(modelo="131", filing_year=_M131_EXERCISE, period="1T")
    reconcile_value_comparison_persist_filed_revision(work_unit, total_ingresar=Decimal("500.00"), operation=operation)
    receipt = receipt_for_m131(total_ingresar=Decimal("500.00"), authority=operation).model_copy(
        update={"total_a_ingresar": None}
    )

    with pytest.raises(ReconciliationEvidenceInvalidError) as refusal:
        _reconcile(work_unit, receipt, operation=operation)
    assert refusal.value.context is not None
    assert refusal.value.context["reason"] == "receipt_has_no_total"


def test_history_persists_which_total_diverged_not_just_a_count(operation: PinnedAuthorityOperation) -> None:
    work_unit = seed_work_unit(modelo="131", filing_year=_M131_EXERCISE, period="1T")
    reconcile_value_comparison_persist_filed_revision(work_unit, total_ingresar=Decimal("500.00"), operation=operation)
    _reconcile(work_unit, receipt_for_m131(total_ingresar=Decimal("999.99"), authority=operation), operation=operation)

    state = workflow_state_repository().load()
    bucket_id = state.active_profile_bucket_id()
    assert bucket_id is not None
    with bundled_indexed_authority().operation() as operation:
        entries = list_modelo_reconciliations(
            bucket_id=bucket_id,
            operation=operation,
            work_unit_id=work_unit.work_unit_id,
        )
    assert len(entries) == 1
    entry = entries[0]
    assert entry.diff_count == 1
    # The read-back carries WHICH field diverged, not only how many.
    assert len(entry.diffs) == 1
    assert entry.diffs[0].diff_kind is ModeloReconciliationDiffKind.TOTAL
    assert entry.diffs[0].field_name == "total_ingresar"
    assert "rd-439-2007:art-110" in entry.diffs[0].legal_refs
