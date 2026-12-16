"""The real Modelo 100 estimate refuses a calculated quarter that cannot give its final result, and serves its step.

A first-quarter Modelo 130 whose expenses the records cannot place is calculated and stored without box 02,
and so without its final result, box 19: the estimate has nothing to read from it. While several quarters
lack a box, the refusal names the earliest; once the expense's accrual date is stated and the quarter is
calculated again, the estimate runs and carries the quarter's own box 19. Each case runs the production
calculation or seeding and the production projection service over an isolated encrypted profile, and the
refusal is published through the same error-detail builder the supervisor uses for a stopped operation.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.application.ledger.manual_update import update_manual_transaction_fields
from cadrumo.application.ledger.models import ManualLedgerTransactionPatch
from cadrumo.application.modelo.edit_models import (
    ModeloBindingEditIntentV1,
    ModeloEditBindingAddressV1,
    ModeloEditBindingIntentKind,
)
from cadrumo.application.modelo.projection import (
    ModeloProjectQuarterIncompleteError,
    ModeloProjectServiceResult,
    project_modelo_100_from_m130,
)
from cadrumo.application.modelo.work_form_field_vocabulary import address_key
from cadrumo.application.modelo.work_form_service import load_modelo_work_form
from cadrumo.application.operations.error_detail import OperationErrorDetailV1, build_operation_error_detail
from cadrumo.application.operations.next_step import OperationOpenWorkStepV1
from cadrumo.core.config import override_settings
from cadrumo.core.external_constants import SUPPORTED_OUTPUT_LANGUAGES, OutputLanguage
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.tests.authored_editions import newest_filing_grade_exercise
from cadrumo.domain.transactions.ledger_walk import every_transaction
from cadrumo.entrypoints.adapter_composition import profile_adapter_composition
from cadrumo.entrypoints.ledger_action_composition import compose_ledger_action_ports
from cadrumo.entrypoints.tests.modelo_operator_work_storage import SeededOperatorWork, seeded_operator_work

from .m130_unplaced_expense_support import (
    SALE_BASE,
    UNPLACED_EXPENSES_CASILLA,
    UNPLACED_PAYMENT,
    accrual_criterion,
    keep_unplaced_expense_quarter,
)
from .projection_m130_seeding_support import QuarterSeeding, run_projection

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

#: The carries a later quarter reads from the year's earlier quarters (boxes 05 and 15).
_EARLIER_QUARTER_CARRIES = ("modelo-130-resultados-negativos-anteriores", "modelo-130-pagos-fraccionados-anteriores")


def _served(refusal: BaseException, language: str) -> OperationErrorDetailV1:
    with override_settings(cadrumo_output_language=language):
        detail = build_operation_error_detail(refusal)
    assert detail is not None
    assert detail.refusal_words is not None and detail.refusal_words_language is OutputLanguage(language)
    return detail


def _expenses_label(work: SeededOperatorWork, language: str) -> str:
    """The label the quarter's own form gives the expenses the records could not place, in ``language``."""
    unit = work.work_unit
    ports = work.ports
    loaded = load_modelo_work_form(
        unit.bucket_id,
        unit.modelo,
        unit.filing_year,
        unit.period,
        operation=work.operation,
        work_unit_repository=ports.work_unit_repository,
        calculation_repository=ports.calculation_repository,
        verification_repository=ports.verification_repository,
        admission=None,
        language=OutputLanguage(language),
        borrador_snapshots=ports.borrador_snapshot_repository,
        bucket_events=ports.bucket_event_repository,
        activity_assets=ports.activity_asset_history_repository,
        credit_resolutions=ports.credit_resolution_reader,
    )
    (field,) = (
        field for field in loaded.form.fields() if address_key(field.address) == ("casilla", UNPLACED_EXPENSES_CASILLA)
    )
    assert field.box is None
    return field.label.text


def _estimate(work: SeededOperatorWork) -> ModeloProjectServiceResult:
    return project_modelo_100_from_m130(
        year=work.work_unit.filing_year,
        ccaa=None,
        bucket_id=work.work_unit.bucket_id,
        ports=work.ports,
        operation=work.operation,
    )


def _state_the_expense_accrual(work: SeededOperatorWork, *, operation: PinnedAuthorityOperation) -> None:
    """State the accrual date of the quarter's undocumented payment, the day it was paid, through the ledger edit."""
    catalogue = every_transaction(work.ports.transaction_repository, operation=operation)
    (expense,) = (row for row in catalogue.transactions.values() if row.raw.description == UNPLACED_PAYMENT)
    bucket_id = work.work_unit.bucket_id
    update_manual_transaction_fields(
        bucket_id=bucket_id,
        transaction_id=expense.transaction_id,
        patch=ManualLedgerTransactionPatch(accrual_date=expense.raw.booked_date),
        actor="operator",
        source_command="aeat app ledger update",
        ports=compose_ledger_action_ports(bucket_id=bucket_id, operation=work.operation),
    )


def _answer_earlier_quarters(work: SeededOperatorWork) -> None:
    """State a later quarter's carries from the earlier quarters of the year as none."""
    applied = work.apply(
        binding=tuple(
            ModeloBindingEditIntentV1(
                address=ModeloEditBindingAddressV1(binding_id=binding_id),
                kind=ModeloEditBindingIntentKind.SET_OVERRIDE_VALUE,
                value="0",
            )
            for binding_id in _EARLIER_QUARTER_CARRIES
        )
    )
    assert applied.refusal is None


def _refused_in(
    work: SeededOperatorWork, language: str
) -> tuple[ModeloProjectQuarterIncompleteError, OperationErrorDetailV1]:
    """The refusal the estimate raises when asked in ``language``, and how the supervisor publishes it."""
    with override_settings(cadrumo_output_language=language):
        with pytest.raises(ModeloProjectQuarterIncompleteError) as refused:
            project_modelo_100_from_m130(
                year=work.work_unit.filing_year,
                ccaa=None,
                bucket_id=work.work_unit.bucket_id,
                ports=work.ports,
                operation=work.operation,
            )
        return refused.value, _served(refused.value, language)


def test_a_quarter_whose_expenses_cannot_be_placed_is_refused_naming_what_is_open(tmp_path: Path) -> None:
    year = newest_filing_grade_exercise("130", "1T")
    with (
        profile_adapter_composition(),
        seeded_operator_work(
            tmp_path,
            modelo="130",
            filing_year=year,
            period_code="1T",
            extra_facts=(accrual_criterion(year),),
        ) as quarter,
    ):
        keep_unplaced_expense_quarter(quarter, operation=pinned_operation_for_tests())
        head = quarter.recalculate()
        # The calculation really stored the quarter without its final result, so the refusal is not a stand-in.
        assert head.casilla_values["01"] == SALE_BASE
        assert "19" not in head.casilla_values

        words: dict[str, str] = {}
        offers: dict[str, str] = {}
        for language in SUPPORTED_OUTPUT_LANGUAGES:
            refusal, detail = _refused_in(quarter, language)
            # It names exactly the box a person still has to give, in the form's words: the expenses the records
            # could not place, and none of the boxes that failed only because that one did.
            assert refusal.context is not None
            assert refusal.context["inputs"] == _expenses_label(quarter, language)
            assert detail.error_code == "REFUSED_MODELO_PROJECT_QUARTER_INCOMPLETE"
            assert detail.message_key == "application.modelo.projection_words.quarter_incomplete"
            sentence = detail.refusal_words
            assert sentence is not None
            # No amount of the quarter is repeated, and no internal token leaks.
            assert not re.search(r"2[.,]?000", sentence)
            assert "`" not in sentence and "--" not in sentence and "aeat" not in sentence.lower()
            words[language] = sentence
            step = detail.next_step
            # The very declaration whose form states what is open.
            assert isinstance(step, OperationOpenWorkStepV1)
            assert step.work_unit_id == quarter.work_unit_id
            assert "130" in step.words and str(year) in step.words
            offers[language] = step.words
            # The step survives the stored detail's round trip, as the relay releases it.
            assert OperationErrorDetailV1.model_validate_json(detail.model_dump_json()).next_step == step
        assert len(set(words.values())) == len(SUPPORTED_OUTPUT_LANGUAGES)
        assert len(set(offers.values())) == len(SUPPORTED_OUTPUT_LANGUAGES)
        assert all("projection failed" not in sentence.lower() for sentence in words.values())


def test_the_refusal_names_the_earliest_quarter_that_lacks_a_box(tmp_path: Path) -> None:
    year = newest_filing_grade_exercise("130", "1T")
    with (
        profile_adapter_composition(),
        seeded_operator_work(
            tmp_path,
            modelo="130",
            filing_year=year,
            period_code="1T",
            extra_facts=(accrual_criterion(year),),
        ) as first,
    ):
        keep_unplaced_expense_quarter(first, operation=pinned_operation_for_tests())
        # The second quarter is calculated first, so storage order does not put the first quarter ahead.
        second = first.sibling("2T")
        _answer_earlier_quarters(second)
        assert "19" not in second.recalculate().casilla_values
        assert "19" not in first.recalculate().casilla_values

        refusal, detail = _refused_in(first, "en")
        assert refusal.context is not None
        assert refusal.context["inputs"] == _expenses_label(first, "en")
        step = detail.next_step
        assert isinstance(step, OperationOpenWorkStepV1)
        assert step.work_unit_id == first.work_unit_id != second.work_unit_id
        assert "1st quarter" in step.words


def test_stating_the_open_expense_lets_the_estimate_run(tmp_path: Path) -> None:
    year = newest_filing_grade_exercise("130", "1T")
    with (
        profile_adapter_composition(),
        seeded_operator_work(
            tmp_path,
            modelo="130",
            filing_year=year,
            period_code="1T",
            extra_facts=(accrual_criterion(year),),
        ) as quarter,
    ):
        keep_unplaced_expense_quarter(quarter, operation=pinned_operation_for_tests())
        quarter.recalculate()
        with pytest.raises(ModeloProjectQuarterIncompleteError):
            _estimate(quarter)

        _state_the_expense_accrual(quarter, operation=pinned_operation_for_tests())
        head = quarter.recalculate()

        result = _estimate(quarter)
        assert result.quarters_filed == 1 and result.quarters_available == ("1T",)
        # The quarter's own final result is the paid instalment the estimate carries, not a stand-in zero.
        assert head.casilla_values["19"] == result.m130_accumulated.pagos_fraccionados


def test_a_stored_quarter_whose_form_names_nothing_open_is_still_refused_with_the_step_that_opens_it(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """A calculation stored without its result box, over a form that marks nothing failed, names no box."""
    with pytest.raises(ModeloProjectQuarterIncompleteError) as refused:
        run_projection(tmp_path, operation, ccaa=None, quarter=QuarterSeeding.WITHOUT_RESULT)

    words: dict[str, str] = {}
    for language in SUPPORTED_OUTPUT_LANGUAGES:
        detail = _served(refused.value, language)
        assert detail.error_code == "REFUSED_MODELO_PROJECT_QUARTER_INCOMPLETE"
        assert detail.message_key == "application.modelo.projection_words.quarter_incomplete_unnamed"
        assert isinstance(detail.next_step, OperationOpenWorkStepV1)
        assert detail.refusal_words is not None
        words[language] = detail.refusal_words
    assert len(set(words.values())) == len(SUPPORTED_OUTPUT_LANGUAGES)
