"""A declaration whose state admits a calculation offers working it out beside its next step, and only then.

Every form is a Modelo 210 built by the real builder over the published
registry, in the support envelope's horizon year; the next step is the one the
form itself names, so the offer is judged against what the header already
shows.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.modelos.calculation_revision import CalculationRevisionState
from ....domain.modelos.verification_report import (
    ModeloVerificationFinding,
    ModeloVerificationFindingKind,
    ModeloVerificationFindingSeverity,
    VerificationCompletenessStatus,
)
from ..work_form_models import ModeloWorkForm
from ..work_form_next_step import ModeloFormNextAction, form_next_step
from ..work_form_recalculation import ModeloFormRecalculation, recalculation_offer, reverification_offer
from .work_form_fixture import built_form

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_HELD: dict[str, Decimal | str] = {"rendimientos_integros": Decimal("1200.00"), "tipo_renta": "01"}
_CALCULATION = "c" * 64


def _form(
    operation: PinnedAuthorityOperation,
    *,
    entered: frozenset[str],
    held: dict[str, Decimal | str] | None = None,
    lifecycle: CalculationRevisionState | None = None,
    findings: tuple[ModeloVerificationFinding, ...] = (),
    calculated: bool = False,
) -> ModeloWorkForm:
    year = filing_year_envelope().horizon
    return built_form(
        operation,
        "210",
        year,
        "0A",
        held=held,
        entered=entered,
        lifecycle=lifecycle,
        findings=findings,
        calculated=calculated,
    )


def _offer(form: ModeloWorkForm, *, filed: bool = False, ledger_held: bool = False) -> ModeloFormRecalculation | None:
    step = form_next_step(form, verified=False, filed=filed)
    return recalculation_offer(form, OutputLanguage.ES, filed=filed, next_step=step, ledger_held=ledger_held)


def _stale() -> ModeloVerificationFinding:
    return ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.STALE_CALCULATION,
        severity=ModeloVerificationFindingSeverity.BLOCKING,
        message_locale_key="application.modelo.findings.ledger_snapshot_drift",
        legal_refs=("ley-58-2003:art-119",),
    )


def test_a_calculated_declaration_whose_next_step_is_not_calculating_offers_recalculating(
    operation: PinnedAuthorityOperation,
) -> None:
    entered = _form(operation, held=_HELD, entered=frozenset(_HELD))
    calculated = entered.model_copy(update={"calculation_revision_id": _CALCULATION})
    assert form_next_step(calculated, verified=False, filed=False).action is ModeloFormNextAction.VERIFY

    offer = _offer(calculated)

    assert offer is not None
    assert offer.action is ModeloFormNextAction.RECALCULATE
    assert offer.words.strip()


def test_an_uncalculated_declaration_still_to_fill_offers_calculating_with_other_words(
    operation: PinnedAuthorityOperation,
) -> None:
    empty = _form(operation, entered=frozenset())
    assert form_next_step(empty, verified=False, filed=False).action is ModeloFormNextAction.FILL
    calculated = _form(operation, held=_HELD, entered=frozenset(_HELD)).model_copy(
        update={"calculation_revision_id": _CALCULATION}
    )

    offer = _offer(empty)
    again = _offer(calculated)

    assert offer is not None
    assert offer.action is ModeloFormNextAction.CALCULATE
    assert again is not None
    assert offer.words != again.words


def test_no_offer_where_the_next_step_already_calculates(operation: PinnedAuthorityOperation) -> None:
    entered = _form(operation, held=_HELD, entered=frozenset(_HELD))
    stale = _form(operation, entered=frozenset(), findings=(_stale(),)).model_copy(
        update={"calculation_revision_id": _CALCULATION}
    )
    assert form_next_step(entered, verified=False, filed=False).action is ModeloFormNextAction.CALCULATE
    assert form_next_step(stale, verified=False, filed=False).action is ModeloFormNextAction.RECALCULATE

    assert _offer(entered) is None
    assert _offer(stale) is None


def test_no_offer_on_a_recorded_filing_a_ledger_hold_or_rules_short_of_calculation_grade(
    operation: PinnedAuthorityOperation,
) -> None:
    filed = _form(operation, entered=frozenset(), lifecycle=CalculationRevisionState.PRESENTADO)
    calculated = _form(operation, held=_HELD, entered=frozenset(_HELD)).model_copy(
        update={"calculation_revision_id": _CALCULATION}
    )

    assert _offer(filed, filed=True) is None
    assert _offer(calculated, ledger_held=True) is None
    assert recalculation_offer(calculated, OutputLanguage.ES, filed=False, next_step=None, ledger_held=False) is None


def _check_again(form: ModeloWorkForm, *, verified: bool = False, filed: bool = False) -> bool:
    step = form_next_step(form, verified=verified, filed=filed)
    return reverification_offer(form, OutputLanguage.ES, filed=filed, next_step=step) is not None


def test_a_checked_current_calculation_offers_checking_again_beside_its_next_step(
    operation: PinnedAuthorityOperation,
) -> None:
    entered = _form(operation, held=_HELD, entered=frozenset(_HELD))
    checked = entered.model_copy(
        update={"calculation_revision_id": _CALCULATION, "verification": VerificationCompletenessStatus.COMPLETE}
    )
    step = form_next_step(checked, verified=True, filed=False)
    assert step.action is ModeloFormNextAction.EXPORT

    offer = reverification_offer(checked, OutputLanguage.ES, filed=False, next_step=step)

    assert offer is not None
    assert offer.words.strip()
    # Beside it the calculation can be worked out again too, so a checked declaration keeps both doors.
    assert recalculation_offer(checked, OutputLanguage.ES, filed=False, next_step=step, ledger_held=False) is not None


def test_no_check_again_without_a_current_calculation_where_the_step_checks_or_once_recorded(
    operation: PinnedAuthorityOperation,
) -> None:
    entered = _form(operation, held=_HELD, entered=frozenset(_HELD))
    unchecked = entered.model_copy(update={"calculation_revision_id": _CALCULATION})
    stale = _form(operation, entered=frozenset(), findings=(_stale(),)).model_copy(
        update={"calculation_revision_id": _CALCULATION}
    )
    filed = _form(operation, entered=frozenset(), lifecycle=CalculationRevisionState.PRESENTADO)
    assert form_next_step(unchecked, verified=False, filed=False).action is ModeloFormNextAction.VERIFY

    assert not _check_again(entered)
    assert not _check_again(unchecked)
    assert not _check_again(stale)
    assert not _check_again(filed, verified=True, filed=True)
    assert reverification_offer(unchecked, OutputLanguage.ES, filed=False, next_step=None) is None
