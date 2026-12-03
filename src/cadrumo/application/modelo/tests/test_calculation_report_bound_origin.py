"""A box a source fills says which kind of source it read, and a zero it found nothing for never reads as imported.

A filer who imported nothing reads a report whose source-fed boxes hold zero:
the 303's boxes [165], [153] and [170] are fed by the ledger's IVA totals. Each
such row says the records held nothing for it, a figure says where it came
from, and a box no source filled says so, in every language.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from ....core.aggregation import BindingSourceKind, CalculationSourceLineageRole
from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.schema_input_kind import InputKind
from ....domain.filing.schema import ModeloValueKind
from ..calculation_report import (
    CalculationReportRowRole,
    CalculationReportValueState,
    ModeloCalculationReportRow,
    ModeloCalculationReportSourceProvenance,
    report_catalogue_text,
)
from ..calculation_summary_presentation import INPUT_ORIGIN_LOCALE_KEYS, calculation_summary_row_origin
from ..work_form_field_vocabulary import ModeloFormOrigin
from ..work_form_wording import origin_words_key
from .calculation_report_fixture import ZERO_CASILLA, build_fixture_report

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_IMPORTED = origin_words_key(ModeloFormOrigin.IMPORTED)


def _trace(source: BindingSourceKind) -> ModeloCalculationReportSourceProvenance:
    return ModeloCalculationReportSourceProvenance(
        resolver_id="ledger-iva",
        resolved_binding_source=source,
        contributor_source_kind=source.value,
        lineage_role=CalculationSourceLineageRole.PRIMARY,
        source_ref_digest="ledger:hmac-sha256:" + "a" * 64,
    )


def _bound_row(
    operation: PinnedAuthorityOperation,
    *,
    value: Decimal | None,
    state: CalculationReportValueState = CalculationReportValueState.VALUE,
    traces: tuple[ModeloCalculationReportSourceProvenance, ...] = (),
) -> ModeloCalculationReportRow:
    report, _ = build_fixture_report(operation)
    row = next(row for row in report.rows if row.casilla_id == ZERO_CASILLA)
    return row.model_copy(
        update={
            "declared_input_kind": InputKind.BOUND,
            "row_role": CalculationReportRowRole.INPUT,
            "realised_kind": ModeloValueKind.EMPTY if value is None else ModeloValueKind.INHERITED,
            "value_state": state,
            "value": value,
            "source_provenance": traces,
            "fixed_by_design": False,
        }
    )


def _origin(row: ModeloCalculationReportRow, language: OutputLanguage = OutputLanguage.ES) -> str:
    return calculation_summary_row_origin(row, language, entered=False)


def test_a_zero_the_records_held_nothing_for_says_so(*, operation: PinnedAuthorityOperation) -> None:
    row = _bound_row(operation, value=Decimal(0), traces=(_trace(BindingSourceKind.LEDGER_IVA_AGGREGATION),))

    assert _origin(row) == "Nada en tus registros, queda en 0"
    for language in OutputLanguage:
        assert _origin(row, language) != report_catalogue_text(_IMPORTED, language), language


def test_a_zero_with_no_trace_says_nothing_supplied_it(*, operation: PinnedAuthorityOperation) -> None:
    row = _bound_row(operation, value=Decimal(0))

    assert _origin(row) == "Nada en tus datos, queda en 0"


def test_a_figure_from_the_records_names_them(*, operation: PinnedAuthorityOperation) -> None:
    row = _bound_row(operation, value=Decimal("120.00"), traces=(_trace(BindingSourceKind.LEDGER_IVA_AGGREGATION),))

    assert _origin(row) == "De tus registros"


def test_a_box_no_source_filled_says_it_is_not_imported(*, operation: PinnedAuthorityOperation) -> None:
    absent = _bound_row(operation, value=None, state=CalculationReportValueState.ABSENT)
    not_applicable = _bound_row(operation, value=None, state=CalculationReportValueState.NOT_APPLICABLE)

    assert _origin(absent) == "Aún sin importar"
    assert _origin(not_applicable) == "No aplica"


def test_every_input_origin_is_worded_in_every_language() -> None:
    for language in OutputLanguage:
        for key in INPUT_ORIGIN_LOCALE_KEYS:
            words = report_catalogue_text(key, language)
            assert words and "{" not in words, (language, key)


def test_a_zero_from_every_kind_of_source_is_worded_as_nothing_found(*, operation: PinnedAuthorityOperation) -> None:
    row = _bound_row(operation, value=Decimal(0))
    for source in BindingSourceKind:
        traced = row.model_copy(update={"source_provenance": (_trace(source),)})
        for language in OutputLanguage:
            assert _origin(traced, language) != report_catalogue_text(_IMPORTED, language), (source, language)
