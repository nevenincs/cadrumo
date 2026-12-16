"""Real registry acceptance for the shared form compiler, using fictional data."""

from __future__ import annotations

import calendar
import sys
from contextlib import AbstractContextManager
from datetime import date
from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import load_workbook

from cadrumo.adapters.outbound.workbook.calc_sheets_xlsx import materialize_export_plan
from cadrumo.application.modelo.work_form_context_values import form_context_value
from cadrumo.application.modelo.work_form_records import saved_form_records
from cadrumo.application.storage.calc_sheets.engine import build_export_plan
from cadrumo.application.storage.calc_sheets.form_workbook import add_form_workbook
from cadrumo.application.storage.calc_sheets.layout import plan_layout
from cadrumo.application.storage.calc_sheets.records import TabName
from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.core.config import override_settings
from cadrumo.core.i18n.render import lookup_translation, tr
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import (
    IndexedRegistryAuthority,
    PinnedAuthorityOperation,
    ValidatedRegistryAuthority,
)
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.formula_expression import evaluate_expression
from cadrumo.domain.calculations.registry.formula_runtime_ops import UnresolvedFormulaDependencyError
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo.domain.calculations.registry.schema_form_layouts import (
    FormContextFieldBlock,
    FormLayoutReviewState,
    FormPageCondition,
    FormRepeatingGroupBlock,
)
from cadrumo.domain.calculations.registry.tests.authored_editions import (
    filing_grade_exercises,
    filing_year_envelope,
    open_ended_revision,
    revision_covering,
    split_exercise_revisions,
)

from .. import workbook_demo, workbook_demo_formula_inputs
from ..compiler import authority as compiler_authority
from ..compiler.authority import compiled_bundled_authority
from ..workbook_demo import build_demonstration_plan, build_m303_demonstration_plan
from ..workbook_demo_cases import DemoCase, demo_cases
from ..workbook_demo_formula_graph import scenario_leaves
from ..workbook_demo_formula_inputs import m303_formula_inputs
from ..workbook_demo_inputs import demonstration_inputs, demonstration_text_bindings
from ..workbook_demo_m303 import m303_demonstration_facts
from ..workbook_demo_records import (
    annual_capital_records,
    annual_employment_records,
    annual_rent_records,
    financial_asset_records,
    member_attribution_records,
)
from .authored_edition_support import newest_authored_edition
from .workbook_demo_oracle_support import expected_result, numeric_inputs

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

#: The exercises modelo 390 authors a filing-grade edition of from the support floor up; each is its own edition.
_M390_YEARS = filing_grade_exercises("390")


def test_390_demo_preserves_live_annual_totals_and_unknown_detail(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    case = next(case for case in demo_cases(authority=governed_fact_scope) if case.modelo == "390")
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    assert case.authority_grade is RegistryAuthorityGrade.APPLICABILITY
    inputs, bindings = demonstration_inputs(snapshot, case, authority=governed_fact_scope)
    values = numeric_inputs(inputs)
    expected = {
        "iva.anual.total-bases-iva": "48000",
        "iva.anual.total-bases-cuotas-iva": "10080",
        "iva.anual.soportado.interiores.base": "16000",
        "iva.anual.soportado.interiores": "3360",
        "iva.anual.resultado-liquidacion": "6720",
        "iva.anual.volumen.total": "48000",
    }
    for target, amount in expected.items():
        assert target not in values
        assert expected_result(snapshot, values, bindings, target) == Decimal(amount)
        assert any(cell.casilla_id == target and cell.address.tab is TabName.FORM for cell in plan.formula_cells)
    changed = {**values, "iva.anual.repercutido.tipo-21.cuota": Decimal("10290")}
    assert expected_result(snapshot, changed, bindings, "iva.anual.resultado-liquidacion") == Decimal("6930")
    assert plan.guide and "El detalle de las deducciones" in plan.guide.paragraphs[0]
    assert "iva.anual.deducible.interiores-corrientes.tipo-21.base" not in values


@pytest.mark.parametrize("year", _M390_YEARS)
def test_390_identity_page_uses_year_and_keeps_unprovided_identity_unknown(
    year: int, operation: PinnedAuthorityOperation, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    snapshot, plan = build_demonstration_plan(
        DemoCase("390", str(revision_covering("390", year).id), None, None, filing_year=year, period="0A"),
        authority=governed_fact_scope,
    )
    page = next(page for page in snapshot.revision.form_layouts[0].pages if page.id == "pag-1")
    fields = {
        block.id: block
        for section in page.sections
        for block in section.blocks
        if isinstance(block, FormContextFieldBlock)
    }
    assert form_context_value(snapshot, fields["year"], authority=operation) == year
    for key in ("nif", "surname", "given-name", "prior-receipt"):
        assert form_context_value(snapshot, fields[key], authority=operation) is None
    values = [cell.value for cell in plan.value_cells if cell.address.tab is TabName.FORM]
    assert "NIF" in values
    assert "Apellidos o razón social" in values
    assert "Número identificativo de la declaración anterior" in values
    assert Decimal(year) in values
    assert "Sin dato" in values
    assert not any(value == "12345678Z" for value in values)


@pytest.mark.parametrize("year", _M390_YEARS)
@pytest.mark.parametrize("section_id", ("3-activities", "4-representante-personas-juridicas"))
def test_390_first_page_grids_preserve_independent_live_cells(
    year: int, section_id: str, operation: PinnedAuthorityOperation, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    snapshot = workbook_demo.demonstration_snapshot(
        DemoCase("390", str(revision_covering("390", year).id), None, None, filing_year=year, period="0A"),
        authority=governed_fact_scope,
    )
    page = next(page for page in snapshot.revision.form_layouts[0].pages if page.id == "pag-1")
    grid = next(section for section in page.sections if section.id == section_id).blocks[0]
    assert grid.kind == "grid"
    layout = plan_layout(snapshot.revision)
    source = build_export_plan(snapshot, authority=operation)
    seeded = {}
    for index, row in enumerate(grid.rows):
        if section_id == "3-activities":
            figures = (
                f"Arrendamiento ficticio {index + 1}: locales comerciales destinados "
                "al ejercicio de actividades económicas.",
                "A01",
                "8612",
            )
        else:
            figures = (
                ("Ana Ejemplo", "Luis Ejemplo", "Eva Ejemplo"),
                ("12345678Z", "00000000T", None),
                ("01012024", "02012024", "03012024"),
                ("Notaría ficticia primera", "Notaría ficticia segunda", "Notaría ficticia tercera"),
            )[index]
        for cell, value in zip(row.cells, figures, strict=True):
            assert cell.binding_id is not None
            seeded[layout.binding_cells[cell.binding_id]] = value
    source = source.model_copy(
        update={
            "value_cells": tuple(
                cell.model_copy(update={"value": seeded[cell.address]}) if cell.address in seeded else cell
                for cell in source.value_cells
            )
        }
    )
    rendered = add_form_workbook(source, snapshot, authority=operation)
    workbook = load_workbook(BytesIO(materialize_export_plan(rendered)), data_only=False)
    for address, value in seeded.items():
        assert workbook[address.tab.value].cell(address.row, address.column).value == value
    rows = []
    for row in grid.rows:
        projected = []
        for cell in row.cells:
            assert cell.binding_id is not None
            address = layout.binding_cells[cell.binding_id]
            matches = [
                item
                for item in rendered.formula_cells
                if item.address.tab is TabName.FORM
                and item.formula == f'IF(ISBLANK({address.qualified()}),"Sin dato",{address.qualified()})'
            ]
            assert len(matches) == 1
            projected.append(matches[0])
            assert (
                workbook[TabName.FORM.value].cell(matches[0].address.row, matches[0].address.column).value
                == "=" + matches[0].formula
            )
        assert len({cell.address.row for cell in projected}) == 1
        assert [cell.address.column for cell in projected] == [6, 8, 10]
        rows.append(projected[0].address.row)
    assert len(set(rows)) == (6 if section_id == "3-activities" else 4)
    if section_id == "3-activities":
        assert all(
            next(h.height_pixels for h in rendered.row_heights if h.tab is TabName.FORM and h.row == row) > 44
            for row in rows
        )


@pytest.mark.parametrize("year", _M390_YEARS)
def test_390_prorrata_keeps_each_description_with_its_five_live_fields(
    year: int, operation: PinnedAuthorityOperation, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    snapshot = workbook_demo.demonstration_snapshot(
        DemoCase("390", str(revision_covering("390", year).id), None, None, filing_year=year, period="0A"),
        authority=governed_fact_scope,
    )
    page = next(page for page in snapshot.revision.form_layouts[0].pages if page.id == "pag-7")
    section = next(s for s in page.sections if s.id == "12-prorratas")
    layout = plan_layout(snapshot.revision)
    seeded = {}
    groups = []
    for index in range(5):
        description, grid = section.blocks[2 * index : 2 * index + 2]
        assert description.kind == "field" and description.binding_id is not None
        assert grid.kind == "grid"
        assert all(cell.casilla_id is not None for cell in grid.rows[0].cells)
        cells = [
            layout.binding_cells[description.binding_id],
            *(layout.address_for(cell.casilla_id) for cell in grid.rows[0].cells if cell.casilla_id is not None),
        ]
        values = (
            f"Actividad ficticia {index + 1}",
            f"0{index + 11}",
            Decimal(1000 * index),
            Decimal(500 * index),
            "G",
            None if index == 4 else Decimal(50),
        )
        addresses = []
        for address, value in zip(cells, values, strict=True):
            seeded[address] = value
            addresses.append(address)
        groups.append(addresses)
    source = build_export_plan(snapshot, authority=operation)
    source = source.model_copy(
        update={
            "value_cells": tuple(
                cell.model_copy(update={"value": seeded[cell.address]}) if cell.address in seeded else cell
                for cell in source.value_cells
            )
        }
    )
    rendered = add_form_workbook(source, snapshot, authority=operation)
    workbook = load_workbook(BytesIO(materialize_export_plan(rendered)), data_only=False)
    previous_row = 0
    for addresses in groups:
        targets = []
        for address in addresses:
            assert workbook[address.tab.value][address.a1].value == seeded[address]
            formula = f'IF(ISBLANK({address.qualified()}),"Sin dato",{address.qualified()})'
            matches = [c for c in rendered.formula_cells if c.address.tab is TabName.FORM and c.formula == formula]
            assert len(matches) == 1
            target = matches[0].address
            assert workbook[TabName.FORM.value][target.a1].value == "=" + formula
            targets.append(target)
        assert previous_row < targets[0].row < targets[1].row
        assert len({target.row for target in targets[1:]}) == 1
        assert len({target.column for target in targets[1:]}) == 5
        previous_row = targets[1].row


def test_303_early_2024_demo_omits_year_end_facts_and_pages(operation: PinnedAuthorityOperation) -> None:
    early, _late = split_exercise_revisions("303", early_period="2T", late_period="3T")
    case = next(
        case
        for case in demo_cases(authority=compiled_bundled_authority())
        if case.modelo == "303" and case.revision == early.id
    )
    snapshot, plan = build_m303_demonstration_plan(case)
    assert snapshot.period == "2T"
    saved, _ = m303_demonstration_facts(snapshot, operation=operation)
    assert saved.filing_instance_evidence is not None
    assert saved.filing_instance_evidence.m303 is not None
    assert saved.filing_instance_evidence.m303.exonerado_390 is None
    assert saved.filing_instance_evidence.m303.annual_volume_nonzero is None
    assert saved.created_at.date() == date(early.valid_from.year, 6, 30)
    inputs, bindings = m303_formula_inputs(snapshot, case)
    values = numeric_inputs(inputs)
    assert "80" not in values
    assert expected_result(snapshot, values, bindings, "71") == Decimal("1680")
    assert any(cell.casilla_id == "71" and cell.address.tab is TabName.FORM for cell in plan.formula_cells)
    assert not any(cell.casilla_id == "88" and cell.address.tab is TabName.FORM for cell in plan.formula_cells)
    form_values = {cell.value for cell in plan.value_cells if cell.address.tab is TabName.FORM}
    assert "Ana Ejemplo · persona ficticia" in form_values
    assert "8612" not in form_values


@pytest.mark.usefixtures("operation")
@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_303_demo_renders_saved_facts_and_live_registry_totals(year: int) -> None:
    case = next(
        case
        for case in demo_cases(authority=compiled_bundled_authority())
        if case.modelo == "303" and case.filing_year == year and case.period == "4T"
    )
    snapshot, plan = build_m303_demonstration_plan(case)
    inputs, bindings = m303_formula_inputs(snapshot, case)
    values = numeric_inputs(inputs)
    assert expected_result(snapshot, values, bindings, "71") == Decimal("1680")
    assert expected_result(snapshot, values, bindings, "88") == Decimal("48000")
    assert expected_result(snapshot, {**values, "iva.repercutido.general": Decimal("2730")}, bindings, "71") == Decimal(
        "1890"
    )
    form_values = {cell.value for cell in plan.value_cells if cell.address.tab is TabName.FORM}
    assert {"12345678Z", "Ana Ejemplo · persona ficticia", "Solo régimen general", "A01", "8612"} <= form_values
    assert "Presentador ficticio" not in form_values
    assert "fictional:workbook-303:annual-activity" not in form_values
    assert any(cell.casilla_id == "71" and cell.address.tab is TabName.FORM for cell in plan.formula_cells)
    assert plan.guide and "no se recalculan al editar las cifras" in plan.guide.paragraphs[0]
    explanation = next(height for height in plan.row_heights if height.tab is TabName.GUIDE and height.row == 3)
    assert explanation.height_pixels >= 160


def test_303_build_holds_one_published_lease_and_never_compiles(monkeypatch: pytest.MonkeyPatch) -> None:
    compiled = compiled_bundled_authority()
    case = next(case for case in demo_cases(authority=compiled) if case.modelo == "303")
    leases: list[IndexedRegistryAuthority] = []
    compiles: list[None] = []
    real_lease = IndexedRegistryAuthority.lease_operation
    real_compile = compiler_authority.compiled_bundled_authority

    def counted_lease(self: IndexedRegistryAuthority) -> AbstractContextManager[PinnedAuthorityOperation]:
        leases.append(self)
        return real_lease(self)

    def counted_compile() -> ValidatedRegistryAuthority:
        compiles.append(None)
        return real_compile()

    monkeypatch.setattr(IndexedRegistryAuthority, "lease_operation", counted_lease)
    for module in tuple(sys.modules.values()):
        if getattr(module, "compiled_bundled_authority", None) is real_compile:
            monkeypatch.setattr(module, "compiled_bundled_authority", counted_compile)
    snapshot, plan = build_demonstration_plan(case, authority=compiled)
    assert snapshot.modelo.id == "303"
    assert plan.value_cells
    assert len(leases) == 1
    assert compiles == []


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """Parametrize demo-case tests lazily at collection time rather than import time.

    The cases resolve against the compiled authored authority the demonstrations themselves read.
    """
    name = metafunc.definition.name
    authority = compiled_bundled_authority()
    if name == "test_303_annual_volume_matches_every_printed_addition_and_deduction":
        metafunc.parametrize(
            ("revision", "year", "period"),
            [
                (case.revision, case.filing_year, case.period)
                for case in demo_cases(authority=authority)
                if case.modelo == "303"
            ],
        )
        return
    if name in {
        "test_194_summary_and_form_share_five_transactions",
        "test_193_expense_rows_do_not_leak_into_recipient_sections",
        "test_190_sections_keep_recipient_identity_and_unknown_circumstances",
        "test_189_valuation_is_not_invented_from_nominal_value",
        "test_184_member_amounts_are_saved_declarations_not_invented_formulas",
        "test_180_saved_recipients_remain_separate_and_missing_fields_unknown",
        "test_136_context_is_generated_from_inputs_and_payment_remains_unknown",
        "test_202_regime_details_do_not_invent_unavailable_profile_values",
    }:
        modelo = name.split("_", 2)[1]
        metafunc.parametrize(
            "case",
            [case for case in demo_cases(authority=authority) if case.modelo == modelo],
            ids=lambda c: c.revision,
        )
    elif name == "test_historical_222_keeps_its_year_rates_and_group_adjustments":
        metafunc.parametrize(
            "case",
            [
                c
                for c in demo_cases(authority=authority)
                if c.modelo == "222" and c.filing_year < newest_authored_edition("222")
            ],
            ids=lambda c: c.revision,
        )
    elif name == "test_202_historical_rate_rows_do_not_import_later_rates":
        metafunc.parametrize(
            "case",
            [
                c
                for c in demo_cases(authority=authority)
                if c.modelo == "202" and c.revision != str(open_ended_revision("202").id)
            ],
            ids=lambda c: c.revision,
        )
    elif name == "test_current_registry_generates_form_geometry_and_xlsx":
        metafunc.parametrize("case", demo_cases(authority=authority), ids=lambda case: case.modelo)
    elif name == "test_fictional_form_projects_only_declared_identity_facts":
        metafunc.parametrize(
            "case",
            [
                case
                for case in demo_cases(authority=authority)
                if case.modelo in {"111", "115", "117", "123", "126", "128", "130", "131", "216"}
            ],
            ids=lambda case: f"{case.modelo}-{case.revision}",
        )


def test_303_annual_volume_matches_every_printed_addition_and_deduction(
    revision: str, year: int, period: str, operation: PinnedAuthorityOperation
) -> None:
    snapshot = operation.snapshot("303", filing_year=year, period=period, revision_id=revision)
    # Independently transcribed from BOE-A-2021-10509 p75946,
    # 2022-19290 p158999, 2024-16129 p99219 and 2026-1761 p12132.
    additions = (80, 81, 93, 94, 83, 84, 125, 126, 127, 128, 86, 95, 96, 97, 98)
    deductions = (79, 99)
    inputs = {str(box): Decimal("100") for box in (*additions, *deductions)}
    assert expected_result(snapshot, inputs, {}, "88") == Decimal("1300")
    for box in additions:
        assert expected_result(snapshot, {**inputs, str(box): Decimal("107")}, {}, "88") == Decimal("1307")
    for box in deductions:
        assert expected_result(snapshot, {**inputs, str(box): Decimal("107")}, {}, "88") == Decimal("1293")
    assert expected_result(snapshot, dict.fromkeys(inputs, Decimal("0")), {}, "88") == Decimal("0")
    expression = next(f.expression for f in snapshot.revision.formulas if f.target_casilla_id == "88")
    for omitted in inputs:
        with pytest.raises(UnresolvedFormulaDependencyError):
            evaluate_expression(
                expression,
                operation=operation,
                values={box: value for box, value in inputs.items() if box != omitted},
                binding_values={},
                parameters={},
                date_context={},
                relation_values={},
                unresolved_relation_ids=frozenset(),
                unresolved_casilla_ids={omitted},
                operand_refs=[],
                operand_casilla_refs=[],
                operand_values=[],
            )


def test_322_form_uses_printed_calculations_and_independent_activity_description(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    case = next(case for case in demo_cases(authority=governed_fact_scope) if case.modelo == "322")
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    inputs, bindings = demonstration_inputs(snapshot, case, authority=governed_fact_scope)
    values = numeric_inputs(inputs)
    for box, expected in (
        ("38", "2100"),
        ("62", "420"),
        ("63", "1700"),
        ("65", "1700"),
        ("68", "1650"),
        ("70", "1500"),
        ("88", "10000"),
    ):
        assert expected_result(snapshot, values, bindings, box) == Decimal(expected)
    assert "70" not in values
    assert "actividad.principal.codigo" not in {str(value.casilla_id) for value in inputs.values}
    assert any(cell.value == "Distribución de carburantes · ejemplo ficticio" for cell in plan.value_cells)
    assert any(cell.value == "Entidad ficticia del grupo Ejemplo" for cell in plan.value_cells)
    assert any(cell.address.tab is TabName.FORM for cell in plan.formula_cells)
    zero_boxes = {str(n) for n in (153, 154, 155, 162, 163, 164, 165, 166, 167, 168, 169, 170, 171, 172, 173)}
    zero_rules = {rule.casilla_id: rule for rule in plan.cell_constraints if rule.casilla_id in zero_boxes}
    assert set(zero_rules) == zero_boxes
    assert all(rule.min_value == rule.max_value == Decimal("0") for rule in zero_rules.values())
    assert all(rule.address.tab is TabName.ENTRADAS for rule in zero_rules.values())


def test_194_summary_and_form_share_five_transactions(
    case: DemoCase, operation: PinnedAuthorityOperation, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    with validating_governed_facts(governed_fact_scope):
        saved = financial_asset_records(snapshot)
        inputs, bindings = demonstration_inputs(snapshot, case, authority=governed_fact_scope)
    values = numeric_inputs(inputs)
    assert values == {"01": Decimal("2"), "04": Decimal("3")}
    for box, expected in (("02", "125"), ("03", "23.75"), ("05", "50")):
        assert expected_result(snapshot, values, bindings, box) == Decimal(expected)
    observed: dict[int, dict[str, object]] = {}
    for page in snapshot.revision.form_layouts[0].pages:
        for section in page.sections:
            for block in section.blocks:
                if not isinstance(block, FormRepeatingGroupBlock):
                    continue
                columns = tuple(column.casilla_id for column in block.columns)
                known, rows = saved_form_records(
                    snapshot=snapshot, revision=saved, block=block, column_casillas=columns, authority=operation
                )
                assert known and len(rows) == 5
                for row in rows:
                    for column, value in zip(columns, row.values, strict=True):
                        assert column is not None
                        observed.setdefault(row.index, {})[str(column)] = value
    assert len({row["perc.nif"] for row in observed.values()}) == 1
    bases: list[Decimal] = []
    retentions: list[Decimal] = []
    for row in observed.values():
        base, retention = row["perc.base"], row["perc.retenciones"]
        assert isinstance(base, Decimal) and isinstance(retention, Decimal)
        bases.append(base)
        retentions.append(retention)
    assert sorted(bases) == [
        Decimal("-40"),
        Decimal("-10"),
        Decimal("0"),
        Decimal("25"),
        Decimal("100"),
    ]
    assert sum(retentions) == Decimal("23.75")
    form_values = [cell.value for cell in plan.value_cells if cell.address.tab is TabName.FORM]
    assert "Entidad financiera ficticia Ejemplo" in form_values
    assert "Perceptora ficticia Ejemplo" in form_values
    assert "Presentador ficticio" not in form_values


def test_193_expense_rows_do_not_leak_into_recipient_sections(
    case: DemoCase, operation: PinnedAuthorityOperation, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    saved = annual_capital_records(snapshot)
    for page in snapshot.revision.form_layouts[0].pages:
        for section in page.sections:
            for block in section.blocks:
                if not isinstance(block, FormRepeatingGroupBlock):
                    continue
                columns = tuple(column.casilla_id for column in block.columns)
                known, rows = saved_form_records(
                    snapshot=snapshot, revision=saved, block=block, column_casillas=columns, authority=operation
                )
                assert known
                expected_rows = [1] if block.export_record_id == "modelo-193-gastos" else [1, 2]
                assert [row.index for row in rows] == expected_rows
                for row in rows:
                    for column, value in zip(columns, row.values, strict=True):
                        if column in {"perc.nif-representante", "gasto.nif-representante"}:
                            assert value is None
                        if column == "gasto.importe":
                            assert value == Decimal("25")
    inputs, bindings = demonstration_inputs(snapshot, case, authority=governed_fact_scope)
    values = numeric_inputs(inputs)
    assert expected_result(snapshot, values, bindings, "decl.base-total") == Decimal("3000")
    _, withholding = scenario_leaves(snapshot, "decl.retenciones-total")
    assert len(withholding) == 1
    changed = {**bindings, next(iter(withholding)): Decimal("600")}
    assert expected_result(snapshot, values, changed, "decl.retenciones-total") == Decimal("600")
    assert expected_result(snapshot, values, changed, "decl.base-total") == Decimal("3000")
    form_values = [cell.value for cell in plan.value_cells if cell.address.tab is TabName.FORM]
    assert "Perceptor ficticio A" in form_values and "Perceptor ficticio B" in form_values
    assert "Empresa ficticia Ejemplo" in form_values and "B00015016" in form_values
    assert "00000000T" not in form_values and "Presentador ficticio" not in form_values
    assert "08" in form_values


def test_190_sections_keep_recipient_identity_and_unknown_circumstances(
    case: DemoCase, operation: PinnedAuthorityOperation, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    revision = annual_employment_records(snapshot)
    sections = snapshot.revision.form_layouts[0].pages[1].sections
    values_by_recipient: dict[int, dict[str, object]] = {}
    for section in sections:
        for block in section.blocks:
            assert isinstance(block, FormRepeatingGroupBlock)
            columns = tuple(column.casilla_id for column in block.columns)
            known, rows = saved_form_records(
                snapshot=snapshot, revision=revision, block=block, column_casillas=columns, authority=operation
            )
            assert known and [row.index for row in rows] == [1, 2]
            for row in rows:
                for column, value in zip(columns, row.values, strict=True):
                    assert column is not None
                    values_by_recipient.setdefault(row.index, {})[str(column)] = value
            assert saved_form_records(
                snapshot=snapshot, revision=None, block=block, column_casillas=columns, authority=operation
            ) == (
                False,
                (),
            )
    assert [
        (v["perc.nombre"], v["perc.provincia"], v["perc.percepcion-dineraria"]) for v in values_by_recipient.values()
    ] == [
        ("Persona ficticia A", "28", Decimal("24000")),
        ("Persona ficticia B", "08", Decimal("18000")),
    ]
    assert all(v["perc.nif-representante-legal"] is None for v in values_by_recipient.values())
    inputs, bindings = demonstration_inputs(snapshot, case, authority=governed_fact_scope)
    assert expected_result(snapshot, numeric_inputs(inputs), bindings, "decl.percepciones-total") == Decimal("42000")
    form_values = [c.value for c in plan.value_cells if c.address.tab is TabName.FORM]
    assert "Persona ficticia A" in form_values and "Persona ficticia B" in form_values
    assert "Empresa ficticia Ejemplo" in form_values
    assert "B00015016" in form_values
    assert case.filing_year in form_values
    assert "Presentador ficticio" not in form_values
    assert "00000000T" not in form_values
    assert "08" in form_values
    assert not any("modelo-190-perceptor-row" in str(value) for value in form_values)
    assert plan.metadata.registry_sha not in "\n".join(str(v) for v in form_values)


def test_189_valuation_is_not_invented_from_nominal_value(
    case: DemoCase, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    assert not snapshot.revision.formulas
    inputs = {c.casilla_id: c for c in plan.value_cells if c.address.tab is TabName.ENTRADAS}
    mirrors = {c.casilla_id: c for c in plan.formula_cells if c.address.tab is TabName.FORM}
    assert inputs["ejercicio-declaracion"].value == Decimal(case.filing_year)
    assert inputs["codigo-provincia"].value == "08"
    assert inputs["numero-valores"].value == Decimal("10")
    assert inputs["nominal-unitario-valores"].value == Decimal("100")
    assert inputs["valoracion"].value == inputs["valoracion-total"].value == Decimal("1500")
    assert inputs["valoracion"].address.qualified() in mirrors["valoracion"].formula
    assert inputs["nominal-unitario-valores"].address.qualified() not in mirrors["valoracion"].formula
    assert inputs["valoracion"].address.qualified() not in mirrors["valoracion-total"].formula
    for identifier in ("persona-relacion", "numero-justificante", "identificacion-valores", "codigo-pais"):
        assert inputs[identifier].value is None
    assert {c.id for c in snapshot.revision.casillas} <= set(mirrors)
    assert not any(c.address.tab is TabName.CALCULOS for c in plan.formula_cells)


def test_188_recipient_projection_preserves_codes_and_independent_declared_values(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    case = next(case for case in demo_cases(authority=governed_fact_scope) if case.modelo == "188")
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    assert not snapshot.revision.formulas
    inputs = {c.casilla_id: c for c in plan.value_cells if c.address.tab is TabName.ENTRADAS}
    mirrors = {c.casilla_id: c for c in plan.formula_cells if c.address.tab is TabName.FORM}
    assert inputs["perceptor.provincia"].value == "08"
    assert inputs["perceptor.porcentaje-retencion"].value == Decimal("19")
    assert inputs["perceptor.representante-nif"].value is None
    assert inputs["perceptor.renta-vitalicia-fecha"].value is None
    assert inputs["decl.ejercicio"].value == Decimal(case.filing_year)
    assert inputs["decl.nombre"].value == "Aseguradora ficticia Ejemplo"
    for identifier in ("numero-justificante", "justificante-anterior", "telefono", "complementaria", "sustitutiva"):
        assert inputs[f"decl.{identifier}"].value is None
        assert inputs[f"decl.{identifier}"].address.qualified() in mirrors[f"decl.{identifier}"].formula
    assert inputs["perceptor.retenciones"].address.qualified() in mirrors["perceptor.retenciones"].formula
    assert inputs["03"].address.qualified() in mirrors["03"].formula
    assert inputs["perceptor.retenciones"].address.qualified() not in mirrors["03"].formula
    assert not any(c.address.tab is TabName.CALCULOS for c in plan.formula_cells)


def test_188_code_constraints_reach_xlsx_even_when_input_is_unknown(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    case = next(case for case in demo_cases(authority=governed_fact_scope) if case.modelo == "188")
    _, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    workbook = load_workbook(BytesIO(materialize_export_plan(plan)), data_only=False)
    for identifier, allowed in (
        ("perceptor.modalidad", ("1", "2")),
        ("perceptor.clave", ("B",)),
        ("perceptor.renta-vitalicia-clave", ("A", "B")),
    ):
        constraint = next(c for c in plan.cell_constraints if c.casilla_id == identifier)
        assert constraint.allowed_values == allowed
        validation = next(
            v for v in workbook["Entradas"].data_validations.dataValidation if constraint.address.a1 in v.sqref
        )
        assert validation.type == "custom"
        assert validation.errorStyle == "stop"
        assert constraint.text_validation_formula() == validation.formula1
        assert "valores admitidos" in constraint.grounding_message()


def test_188_empty_annuity_identifier_keeps_its_24_character_limit_in_xlsx(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    case = next(case for case in demo_cases(authority=governed_fact_scope) if case.modelo == "188")
    _, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    constraint = next(c for c in plan.cell_constraints if c.casilla_id == "perceptor.renta-vitalicia-identificacion")
    assert constraint.max_length == 24
    assert "24 caracteres" in constraint.grounding_message()
    workbook = load_workbook(BytesIO(materialize_export_plan(plan)), data_only=False)
    validation = next(
        v for v in workbook["Entradas"].data_validations.dataValidation if constraint.address.a1 in v.sqref
    )
    assert workbook["Entradas"][constraint.address.a1].value is None
    assert f"LEN({constraint.address.a1})<=24" in validation.formula1


def test_185_three_months_keep_independent_sources_and_affiliation_zeros(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    case = next(case for case in demo_cases(authority=governed_fact_scope) if case.modelo == "185")
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    assert snapshot.filing_year == filing_year_envelope().horizon and not snapshot.revision.formulas
    inputs = {c.casilla_id: c for c in plan.value_cells if c.address.tab is TabName.ENTRADAS}
    mirrors = {c.casilla_id: c for c in plan.formula_cells if c.address.tab is TabName.FORM}
    for suffix, days in (("", "31"), ("-1", "28"), ("-2", "15")):
        target = f"declarado.dias-alta-mes{suffix}"
        assert inputs[target].value == Decimal(days)
        assert inputs[target].address.qualified() in mirrors[target].formula
    assert inputs["declarado.numero-afiliacion"].value == "000000000001"
    assert inputs["decl.periodo"].value == "03"
    assert inputs["decl.numero-justificante"].value is None
    assert not any(c.address.tab is TabName.CALCULOS for c in plan.formula_cells)


def test_181_compact_date_has_a_human_projection_without_changing_source(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    case = next(case for case in demo_cases(authority=governed_fact_scope) if case.modelo == "181")
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    assert not snapshot.revision.formulas
    source = next(
        c for c in plan.value_cells if c.address.tab is TabName.ENTRADAS and c.casilla_id == "fecha-operacion"
    )
    assert source.value == "20240115"
    date_cell = next(
        c for c in plan.formula_cells if c.address.tab is TabName.FORM and c.casilla_id == "fecha-operacion"
    )
    assert source.address.qualified() in date_cell.formula
    assert '"dd/mm/yyyy"' in date_cell.formula and '"yyyymmdd"' in date_cell.formula
    assert "Fecha no válida" in date_cell.formula
    identifier = next(
        c for c in plan.formula_cells if c.address.tab is TabName.FORM and c.casilla_id == "identificacion-operacion"
    )
    assert "DATE(" not in identifier.formula


def test_184_member_amounts_are_saved_declarations_not_invented_formulas(
    case: DemoCase, operation: PinnedAuthorityOperation, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    assert not snapshot.revision.formulas
    with validating_governed_facts(governed_fact_scope):
        revision = member_attribution_records(snapshot)
    block = snapshot.revision.form_layouts[0].pages[2].sections[0].blocks[0]
    assert isinstance(block, FormRepeatingGroupBlock)
    columns = tuple(column.casilla_id for column in block.columns)
    known, rows = saved_form_records(
        snapshot=snapshot, revision=revision, block=block, column_casillas=columns, authority=operation
    )
    assert known and len(rows) == 2
    values = [dict(zip(columns, row.values, strict=True)) for row in rows]
    assert [(v["tipo3.miembro-nombre"], v["tipo3.porcentaje-participacion"], v["tipo3.importe"]) for v in values] == [
        ("Miembro ficticio A", Decimal("60"), Decimal("3600")),
        ("Miembro ficticio B", Decimal("40"), Decimal("2400")),
    ]
    assert values[1]["tipo3.codigo-provincia"] == "08"
    assert all(v["tipo3.clave-pais"] is None for v in values)
    assert all(v["tipo3.referencia-catastral"] is None for v in values)
    form = [cell.value for cell in plan.value_cells if cell.address.tab is TabName.FORM]
    assert "Comunidad ficticia Ejemplo" in form and "E00010256" in form
    assert "Miembro ficticio A" in form and "Miembro ficticio B" in form
    formats = {directive.address: directive.pattern for directive in plan.number_formats}
    amounts = [
        cell
        for cell in plan.value_cells
        if cell.address.tab is TabName.FORM and cell.value in (Decimal("3600"), Decimal("2400"))
    ]
    assert len(amounts) == 2
    assert all(formats[cell.address] == '#,##0.00" €"' for cell in amounts)
    shares = [
        cell
        for cell in plan.value_cells
        if cell.address.tab is TabName.FORM and cell.value in (Decimal("60"), Decimal("40"))
    ]
    assert len(shares) == 2
    assert all(formats[cell.address] == "0.00####" for cell in shares)
    assert not any(c.address.tab is TabName.CALCULOS for c in plan.formula_cells)
    assert any("no cambian al editar la renta" in paragraph for paragraph in plan.guide.paragraphs)
    excluded = {"decl.tipo-soporte", "tipo2.tipo-hoja", "tipo3.tipo-hoja"}
    assert not any(str(c.casilla_id) in excluded for c in (*plan.value_cells, *plan.formula_cells))


@pytest.mark.parametrize(
    "raw, expected", [("0", Decimal("0")), ("-125.50", Decimal("-125.50")), ("NaN", None), ("invalid", None)]
)
def test_184_saved_amount_uses_numeric_casilla_despite_text_wire_slot(
    raw: str,
    expected: Decimal | None,
    operation: PinnedAuthorityOperation,
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    case = next(case for case in demo_cases(authority=governed_fact_scope) if case.modelo == "184")
    snapshot, _ = build_demonstration_plan(case, authority=governed_fact_scope)
    with validating_governed_facts(governed_fact_scope):
        revision = member_attribution_records(snapshot)
    bindings = {binding: dict(values) for binding, values in revision.row_binding_values.items()}
    bindings["modelo-184-member-row-base-assigned"]["1"] = raw
    revision = revision.model_copy(update={"row_binding_values": bindings})
    block = snapshot.revision.form_layouts[0].pages[2].sections[0].blocks[0]
    assert isinstance(block, FormRepeatingGroupBlock)
    columns = tuple(column.casilla_id for column in block.columns)
    known, rows = saved_form_records(
        snapshot=snapshot, revision=revision, block=block, column_casillas=columns, authority=operation
    )
    assert known and len(rows) == 2
    assert rows[0].values[columns.index("tipo3.importe")] == expected
    assert rows[1].values[columns.index("tipo3.importe")] == Decimal("2400")


def test_180_saved_recipients_remain_separate_and_missing_fields_unknown(
    case: DemoCase, operation: PinnedAuthorityOperation, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    revision = annual_rent_records(snapshot)
    block = snapshot.revision.form_layouts[0].pages[1].sections[0].blocks[0]
    assert isinstance(block, FormRepeatingGroupBlock)
    columns = tuple(column.casilla_id for column in block.columns)
    known, rows = saved_form_records(
        snapshot=snapshot, revision=revision, block=block, column_casillas=columns, authority=operation
    )
    assert known and [row.index for row in rows] == [1, 2]
    values = [dict(zip(columns, row.values, strict=True)) for row in rows]
    assert [(row["perc.nombre"], row["perc.base"], row["perc.retenciones"]) for row in values] == [
        ("Arrendador ficticio A", Decimal("12000"), Decimal("2280")),
        ("Arrendador ficticio B", Decimal("6000"), Decimal("1140")),
    ]
    assert all(row["perc.referencia-catastral"] is None for row in values)
    assert all(row["perc.nif-representante-legal"] is None for row in values)
    assert [row["perc.provincia"] for row in values] == ["28", "08"]
    assert [row["perc.inmueble-provincia"] for row in values] == ["28", "08"]
    # Omitting the saved channel must not invent records from aggregate totals.
    assert saved_form_records(
        snapshot=snapshot, revision=None, block=block, column_casillas=columns, authority=operation
    ) == (False, ())
    form = [cell.value for cell in plan.value_cells if cell.address.tab is TabName.FORM]
    assert "Arrendador ficticio A" in form and "Arrendador ficticio B" in form
    assert "Ana Ejemplo" in form and case.filing_year in form
    assert Decimal("12000") in form and Decimal("6000") in form
    assert "08" in form
    formats = {directive.address: directive.pattern for directive in plan.number_formats}
    money = [
        cell
        for cell in plan.value_cells
        if cell.address.tab is TabName.FORM
        and cell.value in (Decimal("12000"), Decimal("6000"), Decimal("2280"), Decimal("1140"))
    ]
    assert len(money) == 4
    assert all(formats[cell.address] == '#,##0.00" €"' for cell in money)
    codes = [cell for cell in plan.value_cells if cell.address.tab is TabName.FORM and cell.value == "08"]
    assert len(codes) == 2 and all(formats[cell.address] == "@" for cell in codes)
    assert not any("[78]" in str(value) or "[114]" in str(value) for value in form)
    assert not any("modelo-180-perceptor-row" in str(value) for value in form)
    assert any("no modifica ni vuelve a sumar" in paragraph for paragraph in plan.guide.paragraphs)


@pytest.mark.parametrize("modelo", ["117", "126", "128", "222"])
def test_demonstration_does_not_promote_calculation_authority_to_filing(
    modelo: str, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    case = next(case for case in demo_cases(authority=governed_fact_scope) if case.modelo == modelo)
    assert case.authority_grade is RegistryAuthorityGrade.CALCULATION
    with pytest.raises(RegistryValidationError, match="cannot satisfy the requested 'filing'"):
        governed_fact_scope.snapshot(
            modelo, filing_year=case.filing_year, period=case.period, revision_id=case.revision
        )


def test_authored_131_activity_table_has_live_readable_bound_cells() -> None:
    authority = compiled_bundled_authority()
    historical = revision_covering("131", filing_year_envelope().floor)
    assert historical.valid_to is not None
    year = historical.valid_to.year
    snapshot = authority.snapshot("131", filing_year=year, period="4T", revision_id=str(historical.id))
    fictional_values = {
        "epigrafe": "659.4",
        "rendimiento-neto": Decimal("20000"),
        "porcentaje": Decimal("2"),
        "resultado": Decimal("400"),
    }
    with override_settings(cadrumo_output_language="es"), validating_governed_facts(authority):
        plan = build_export_plan(snapshot, authority=authority)
        layout = plan_layout(snapshot.revision, bracket_filter_date=date(year, 12, 31))
        supplied = {
            layout.binding_cells[f"modelo-131.page1.actividad-1-{key}"]: value
            for key, value in fictional_values.items()
        }
        plan = plan.model_copy(
            update={
                "value_cells": tuple(
                    cell.model_copy(update={"value": supplied[cell.address]}) if cell.address in supplied else cell
                    for cell in plan.value_cells
                )
            }
        )
        plan = add_form_workbook(plan, snapshot, authority=authority)
    workbook = load_workbook(BytesIO(materialize_export_plan(plan)), data_only=False)
    form_formulas = [cell for cell in plan.formula_cells if cell.address.tab is TabName.FORM]
    projected = []
    for address, value in supplied.items():
        assert workbook[address.tab.value].cell(address.row, address.column).value == value
        mirrors = [cell for cell in form_formulas if address.qualified() in cell.formula]
        assert len(mirrors) == 1
        projected.append(mirrors[0].address)
    assert len({address.row for address in projected}) == 1
    assert len({address.column for address in projected}) == 4
    text = "\n".join(str(cell.value) for cell in plan.value_cells)
    assert "Actividad 1: epígrafe IAE" in text
    assert "m131-modulos-coeficientes" not in text
    assert plan.metadata.registry_sha not in text


def _assert_232_related_party_values(values: dict[str, Decimal | str | bool | None]) -> None:
    assert values["vinculada-1-importe"] == Decimal("250000")
    assert values["vinculada-2-importe"] == Decimal("175000")
    assert values["vinculada-1-ingreso-pago"] == "I"
    assert values["vinculada-2-ingreso-pago"] == "P"
    assert values["vinculada-1-fjo"] == values["vinculada-2-fjo"] == "J"
    assert "vinculada-3-importe" not in values


def _assert_232_rows_are_separate(plan) -> None:
    mirrors = {
        str(cell.casilla_id): cell.address
        for cell in plan.formula_cells
        if cell.address.tab is TabName.FORM and (cell.casilla_id is not None and cell.casilla_id)
    }
    for i in (1, 2):
        assert mirrors[f"vinculada-{i}-nif"].row == mirrors[f"vinculada-{i}-importe"].row
    assert mirrors["vinculada-1-importe"].row != mirrors["vinculada-2-importe"].row


def _assert_232_text_discloses_declared_data_only(plan) -> None:
    text = "\n".join(str(cell.value) for cell in plan.value_cells)
    assert "no calcula una cuota tributaria" in text
    assert "Datos declarados" in text
    assert "I: ingreso · P: pago" in text
    assert "Importe sin IVA (€)" in text
    assert "Renta antes de la reducción, sin IVA (€)" in text
    assert "Escenario de cálculo" not in text
    # The declared period is the scenario's filing year, read from the plan.
    year = plan.metadata.filing_year
    assert f"{year}-01-01" in text
    assert f"{year}-12-31" in text
    assert plan.metadata.registry_sha not in text
    assert "dr23201" not in text


def test_232_populated_related_parties_remain_separate_rows(governed_fact_scope: ValidatedRegistryAuthority) -> None:
    case = next(case for case in demo_cases(authority=governed_fact_scope) if case.modelo == "232")
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    assert case.result_casilla is None
    assert not snapshot.revision.formulas
    inputs, _ = demonstration_inputs(snapshot, case, authority=governed_fact_scope)
    values = {item.casilla_id: item.value for item in inputs.values}
    _assert_232_related_party_values(values)
    _assert_232_rows_are_separate(plan)
    _assert_232_text_discloses_declared_data_only(plan)
    workbook = load_workbook(BytesIO(materialize_export_plan(plan)), data_only=False)
    for casilla, expected in values.items():
        source = next(
            cell for cell in plan.value_cells if cell.casilla_id == casilla and cell.address.tab is TabName.ENTRADAS
        )
        assert workbook[source.address.tab.value].cell(source.address.row, source.address.column).value == expected


_M232_YEAR = filing_year_envelope().floor


@pytest.mark.parametrize(
    "code,expected",
    [
        ("0A", (date(_M232_YEAR, 1, 1), date(_M232_YEAR, 12, 31))),
        ("4T", (date(_M232_YEAR, 10, 1), date(_M232_YEAR, 12, 31))),
        ("02", (date(_M232_YEAR, 2, 1), date(_M232_YEAR, 2, calendar.monthrange(_M232_YEAR, 2)[1]))),
        ("1P", (None, None)),
        (None, (None, None)),
    ],
)
def test_232_date_context_uses_bound_period_and_never_guesses_event_dates(
    code, expected, operation: PinnedAuthorityOperation
) -> None:
    snapshot = compiled_bundled_authority().snapshot("232", filing_year=_M232_YEAR, period="0A")
    # Exercise the shared date resolver with synthetic alternate periods;
    # this does not admit those periods for a Modelo 232 filing.
    snapshot = snapshot.model_copy(
        update={"filing_period": Period.from_year_and_code(_M232_YEAR, code) if code else None}
    )
    fields = {
        block.id: block
        for page in snapshot.revision.form_layouts[0].pages
        for section in page.sections
        for block in section.blocks
        if isinstance(block, FormContextFieldBlock)
    }
    assert (
        tuple(form_context_value(snapshot, fields[key], authority=operation) for key in ("period_start", "period_end"))
        == expected
    )


def _assert_122_input_rows_hide_context_fields(plan, text: str) -> None:
    by_id = {
        c.casilla_id: c.address.row
        for c in plan.value_cells
        if c.address.tab is TabName.ENTRADAS and c.role == "operator_input"
    }
    numbers = {
        c.address.row: c.value for c in plan.value_cells if c.address.tab is TabName.ENTRADAS and c.address.column == 2
    }
    assert "decl.pagina-complementaria" not in by_id
    assert "decl.tipo-declaracion" not in by_id
    assert "Indicador de página complementaria" not in text
    assert "Tipo de declaración: clave del resultado" not in text
    assert numbers[by_id["resultado.a-ingresar"]] == "595"
    assert numbers[by_id["familia-numerosa.deduccion"]] == "588"


def test_122_uses_annual_frame_and_discloses_manual_result(governed_fact_scope: ValidatedRegistryAuthority) -> None:
    case = next(case for case in demo_cases(authority=governed_fact_scope) if case.modelo == "122")
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    assert case.period == snapshot.period == "0A"
    assert case.authority_grade is RegistryAuthorityGrade.APPLICABILITY
    result = next(c for c in snapshot.revision.casillas if c.id == "resultado.a-ingresar")
    assert result.formula is None
    inputs, _ = demonstration_inputs(snapshot, case, authority=governed_fact_scope)
    values = numeric_inputs(inputs)
    assert values["resultado.a-ingresar"] == Decimal("300")
    assert values["familia-numerosa.abono-anticipado"] - values["familia-numerosa.deduccion"] == Decimal("300")
    assert not any(c.casilla_id == result.id and c.address.tab is TabName.CALCULOS for c in plan.formula_cells)
    text = "\n".join(str(c.value) for c in plan.value_cells)
    assert "no se recalcula automáticamente" in text
    assert "diseño de 2018" in text
    assert "12345678Z" in text
    assert "Ana" in text
    assert "Ejemplo" in text
    form_text = "\n".join(str(c.value) for c in plan.value_cells if c.address.tab is TabName.FORM)
    assert "Regularización de deducciones · diseño de 2018 · EJEMPLO FICTICIO" in form_text, form_text
    _assert_122_input_rows_hide_context_fields(plan, text)


def test_136_context_is_generated_from_inputs_and_payment_remains_unknown(
    case: DemoCase, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    inputs, _ = demonstration_inputs(snapshot, case, authority=governed_fact_scope)
    supplied = {item.casilla_id: item.value for item in inputs.values}
    expected = {
        "declarante-nif": "12345678Z",
        "declarante-nombre": "Ana Ejemplo",
        "provincia-residencia-irpf": "28",
        "fecha-cobro-premio": f"{case.filing_year}-12-20",
        "ejercicio-declaracion": Decimal(case.filing_year),
        "periodo-declaracion": "4T",
        "organizador-denominacion": "Organizador ficticio",
        "organizador-pais": "Francia",
        "organizador-codigo-pais": "FR",
        "loteria-apuesta-denominacion": "Sorteo ficticio de diciembre",
        "fecha-celebracion": f"{case.filing_year}-12-15",
        "precio-unitario": Decimal("20"),
    }
    workbook = load_workbook(BytesIO(materialize_export_plan(plan)), data_only=False)
    for identifier, value in expected.items():
        assert supplied[identifier] == value
        source = next(c for c in plan.value_cells if c.casilla_id == identifier and c.role == "operator_input")
        assert source.value == value
        assert workbook[source.address.tab.value].cell(source.address.row, source.address.column).value == value
        mirrors = [c for c in plan.formula_cells if c.address.tab is TabName.FORM and c.casilla_id == identifier]
        assert len(mirrors) == 1
        assert f"ISBLANK({source.address.qualified()})" in mirrors[0].formula
    for identifier in ("09", "forma-pago", "iban", "justificante-anterior"):
        assert identifier not in supplied
        source = next(c for c in plan.value_cells if c.casilla_id == identifier and c.role == "operator_input")
        assert source.value is None


def _assert_145_is_a_communication_not_a_calculation(snapshot, plan, case: DemoCase) -> None:
    assert not snapshot.revision.formulas
    assert case.period == "comunicacion"
    assert all(c.casilla_id != "comunicacion.pagina-complementaria" for c in plan.value_cells)
    assert all(c.casilla_id != "comunicacion.pagina-complementaria" for c in plan.formula_cells)
    form_text = [str(c.value) for c in plan.value_cells if c.address.tab is TabName.FORM]
    assert not any("Escenario de cálculo" in value for value in form_text)
    assert not any("comunicacion" in value for value in form_text)


def _assert_145_spanish_caption_and_guide(snapshot, *, authority: PinnedAuthorityOperation) -> None:
    raw_plan = build_export_plan(snapshot, authority=authority)
    assert raw_plan.guide is not None
    assert tr("application.storage.calc_sheets.engine.guide.pull_command") not in raw_plan.guide.paragraphs
    with override_settings(cadrumo_output_language="en"):
        spanish_form = add_form_workbook(raw_plan, snapshot, authority=authority)
    # The form mirrors the official Spanish design; the guide speaks the operator's language.
    caption = tr("application.storage.calc_sheets.form.communication_caption", locale="es")
    guide = tr(
        "application.storage.calc_sheets.form.communication_guide", locale="en", inputs_tab=TabName.ENTRADAS.value
    )
    assert any(c.address.tab is TabName.FORM and c.value == caption for c in spanish_form.value_cells)
    assert any(c.address.tab is TabName.GUIDE and c.value == guide for c in spanish_form.value_cells)


def test_145_family_cells_reference_distinct_inputs_and_do_not_invent_receipt(
    operation: PinnedAuthorityOperation,
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    case = next(case for case in demo_cases(authority=governed_fact_scope) if case.modelo == "145")
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    inputs, _ = demonstration_inputs(snapshot, case, authority=governed_fact_scope)
    _assert_145_is_a_communication_not_a_calculation(snapshot, plan, case)
    _assert_145_spanish_caption_and_guide(snapshot, authority=operation)
    workbook = load_workbook(BytesIO(materialize_export_plan(plan)), data_only=False)
    for supplied in inputs.values:
        source = next(c for c in plan.value_cells if c.casilla_id == supplied.casilla_id and c.role == "operator_input")
        assert (
            workbook[source.address.tab.value].cell(source.address.row, source.address.column).value == supplied.value
        )
        mirrors = [
            c for c in plan.formula_cells if c.address.tab is TabName.FORM and c.casilla_id == supplied.casilla_id
        ]
        assert len(mirrors) == 1
        assert f"ISBLANK({source.address.qualified()})" in mirrors[0].formula
    for identifier in ("comunicacion.firma-tipo", "acuse-recibo.empresa-entidad", "descendiente-3.anio-nacimiento"):
        source = next(c for c in plan.value_cells if c.casilla_id == identifier and c.role == "operator_input")
        assert source.value is None
    assert plan.guide and "no reproduce íntegramente el formulario vigente" in plan.guide.paragraphs[0]


def test_202_four_rate_rows_feed_the_result_independently(governed_fact_scope: ValidatedRegistryAuthority) -> None:
    case = next(case for case in demo_cases(authority=governed_fact_scope) if case.modelo == "202")
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    inputs, bindings = demonstration_inputs(snapshot, case, authority=governed_fact_scope)
    values = numeric_inputs(inputs)
    for target, expected in (("22", "1000"), ("25", "3000"), ("63", "6000"), ("66", "10000")):
        assert expected_result(snapshot, values, bindings, target) == Decimal(expected)
        assert len([c for c in plan.formula_cells if c.address.tab is TabName.FORM and c.casilla_id == target]) == 1
    changed = {**values, "64": Decimal("44000")}
    assert expected_result(snapshot, changed, bindings, "34") == Decimal("20200")
    assert expected_result(snapshot, changed, bindings, "63") == Decimal("6000")
    assert values["19"] == Decimal("100000")
    assert plan.guide and "cuatro porcentajes son ficticios" in plan.guide.paragraphs[0]


def test_222_preserves_pre_group_adjustments_in_live_result_formulas(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    case = next(case for case in demo_cases(authority=governed_fact_scope) if case.modelo == "222")
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    inputs, bindings = demonstration_inputs(snapshot, case, authority=governed_fact_scope)
    values = numeric_inputs(inputs)
    assert "19" not in values
    assert values["04"] == Decimal("0")
    assert expected_result(snapshot, values, bindings, "19") == Decimal("100000")
    assert expected_result(snapshot, values, bindings, "34") == Decimal("19200")
    assert expected_result(snapshot, {**values, "57": Decimal("300")}, bindings, "34") == Decimal("19500")
    assert expected_result(snapshot, {**values, "43": Decimal("300")}, bindings, "34") == Decimal("18900")
    assert expected_result(snapshot, {**values, "64": Decimal("44000")}, bindings, "34") == Decimal("20200")
    for identifier in ("57", "43", "64", "34"):
        assert len([c for c in plan.formula_cells if c.address.tab is TabName.FORM and c.casilla_id == identifier]) == 1
    assert plan.guide and "no aporta un perfil del grupo fiscal" in plan.guide.paragraphs[0]
    assert values["decl.ejercicio"] == Decimal(case.filing_year)
    assert not any(c.casilla_id == "decl.tipo-declaracion" for c in (*plan.value_cells, *plan.formula_cells))
    assert not any("clave del resultado" in str(c.value) for c in plan.value_cells)


def test_historical_222_keeps_its_year_rates_and_group_adjustments(
    case: DemoCase, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    inputs, bindings = demonstration_inputs(snapshot, case, authority=governed_fact_scope)
    values = numeric_inputs(inputs)
    calculated = {str(c.id) for c in snapshot.revision.casillas if c.formula is not None}
    assert not calculated & set(values)
    assert values["04"] == Decimal("30000")
    assert expected_result(snapshot, values, bindings, "19") == Decimal("30000")
    assert expected_result(snapshot, values, bindings, "23") == Decimal("20000")
    assert values["decl.ejercicio"] == Decimal(case.filing_year)
    assert expected_result(snapshot, values, bindings, "34") == Decimal("3200")
    assert expected_result(snapshot, {**values, "57": Decimal("300")}, bindings, "34") == Decimal("3500")
    assert expected_result(snapshot, {**values, "43": Decimal("300")}, bindings, "34") == Decimal("2900")
    assert not {"61", "62", "63", "64", "65", "66", "67"} & set(values)
    assert not any(c.casilla_id == "decl.tipo-declaracion" for c in (*plan.value_cells, *plan.formula_cells))
    assert plan.guide and "dos porcentajes son ficticios" in plan.guide.paragraphs[0]


def test_202_regime_details_do_not_invent_unavailable_profile_values(
    case: DemoCase, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    section = next(s for s in snapshot.revision.form_layouts[0].pages[0].sections if s.id == "datos-adicionales")
    form_cells = [c for c in plan.value_cells if c.address.tab is TabName.FORM]
    for block in section.blocks:
        assert isinstance(block, FormContextFieldBlock)
        label = lookup_translation(block.heading_key, locale="es")
        assert label is not None
        label_cell = next(c for c in form_cells if c.value == label)
        value_cell = next(c for c in form_cells if c.address.row == label_cell.address.row and c.address.column == 9)
        assert value_cell.value == "Sin dato"
        for locale in ("en", "ca", "hu"):
            assert lookup_translation(block.heading_key, locale=locale) is not None


def test_202_historical_rate_rows_do_not_import_later_rates(
    case: DemoCase, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    inputs, bindings = demonstration_inputs(snapshot, case, authority=governed_fact_scope)
    values = numeric_inputs(inputs)
    assert expected_result(snapshot, values, bindings, "34") == Decimal("3200")
    assert expected_result(snapshot, {**values, "23": Decimal("22000")}, bindings, "34") == Decimal("3500")
    assert not {"61", "62", "63", "64", "65", "66", "67"} & {str(c.casilla_id) for c in plan.formula_cells}
    assert plan.guide and "dos porcentajes son ficticios" in plan.guide.paragraphs[0]


def test_demo_and_oracle_refuse_calculated_input_overrides(
    monkeypatch: pytest.MonkeyPatch, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    case = next(c for c in demo_cases(authority=governed_fact_scope) if c.modelo == "222")
    snapshot, _ = build_demonstration_plan(case, authority=governed_fact_scope)
    inputs, bindings = demonstration_inputs(snapshot, case, authority=governed_fact_scope)
    with pytest.raises(ValueError, match="oracle inputs cannot override"):
        expected_result(snapshot, {**numeric_inputs(inputs), "19": Decimal("100000")}, bindings, "34")
    leaves, binding_ids = scenario_leaves(snapshot, "34")
    monkeypatch.setattr(workbook_demo_formula_inputs, "scenario_leaves", lambda *_: (leaves | {"34"}, binding_ids))
    with pytest.raises(ValueError, match="demonstration inputs cannot override"):
        demonstration_inputs(snapshot, case, authority=governed_fact_scope)


def test_current_registry_generates_form_geometry_and_xlsx(
    case: DemoCase, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    snapshot, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    assert plan.tabs[0] == TabName.FORM
    assert plan.merged_ranges
    form_text = [str(cell.value) for cell in plan.value_cells if cell.address.tab == TabName.FORM]
    assert any("EJEMPLO FICTICIO" in value for value in form_text)
    generated = "application.storage.calc_sheets.form.layout_note_generated"
    reviewed = "application.storage.calc_sheets.form.layout_note_reviewed"
    shown, withheld = (
        (generated, reviewed)
        if snapshot.revision.form_layouts[0].review.state is FormLayoutReviewState.GENERATED
        else (reviewed, generated)
    )
    # The note for the layout's own review state is printed, and the other one is not.
    assert lookup_translation(shown, locale="es") in form_text
    assert lookup_translation(withheld, locale="es") not in form_text
    for page in snapshot.revision.form_layouts[0].pages:
        heading = lookup_translation(page.heading_key, locale="es") or page.official_heading
        if heading is not None and heading:
            applicable = not (
                page.condition is FormPageCondition.PERIOD_RESTRICTED
                and snapshot.filing_period is not None
                and snapshot.filing_period.code not in page.condition_periods
            )
            assert any(heading in value for value in form_text) is applicable, (heading, form_text)
    workbook = load_workbook(BytesIO(materialize_export_plan(plan)), data_only=False)
    form = workbook[TabName.FORM.value]
    assert len(form.merged_cells.ranges) == len([r for r in plan.merged_ranges if r.tab == TabName.FORM])
    for formula in plan.formula_cells:
        assert workbook[formula.address.tab.value].cell(formula.address.row, formula.address.column).value == (
            "=" + formula.formula
        )
    if case.modelo == "349":
        assert "Empresa ficticia A" in form_text
        assert "Empresa ficticia B" in form_text
        assert "12000" in form_text
        assert "4500" in form_text
        assert len(plan.row_sets) == 2
    elif case.result_casilla is not None:
        if case.modelo == "303":
            inputs, bindings = m303_formula_inputs(snapshot, case)
            text_bindings = demonstration_text_bindings(snapshot, case)
        else:
            with validating_governed_facts(governed_fact_scope):
                inputs, bindings = demonstration_inputs(snapshot, case, authority=governed_fact_scope)
                text_bindings = demonstration_text_bindings(snapshot, case)
        values = numeric_inputs(inputs)
        assert not {str(c.id) for c in snapshot.revision.casillas if c.formula is not None} & set(values)
        assert (
            expected_result(snapshot, values, bindings, case.result_casilla, text_bindings=text_bindings)
            == case.expected_result
        )


@pytest.mark.usefixtures("operation")
def test_fictional_303_does_not_turn_unrelated_unknown_inputs_into_zero() -> None:
    case = next(case for case in demo_cases(authority=compiled_bundled_authority()) if case.modelo == "303")
    snapshot, plan = build_m303_demonstration_plan(case)
    inputs, _ = m303_formula_inputs(snapshot, case)
    supplied = inputs.by_casilla_id()
    unseeded = [
        cell
        for cell in plan.value_cells
        if cell.role == "operator_input" and cell.casilla_id is not None and cell.casilla_id not in supplied
    ]
    assert unseeded
    assert all(cell.value is None for cell in unseeded)


def test_fictional_form_projects_only_declared_identity_facts(
    case: DemoCase, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    _, plan = build_demonstration_plan(case, authority=governed_fact_scope)
    form_values = [cell.value for cell in plan.value_cells if cell.address.tab is TabName.FORM]
    assert "12345678Z" in form_values
    if case.modelo in {"123", "216"} and case.revision == str(open_ended_revision(case.modelo).id):
        assert "Ana Ejemplo" in form_values
    else:
        assert "Ana" in form_values
        assert "Ejemplo" in form_values
    assert "Presentador ficticio" not in form_values
    assert "00000000T" not in form_values
    assert case.filing_year in form_values
    assert case.period in form_values


def test_216_nonwithheld_income_changes_its_totals_without_changing_amount_payable(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    case = next(case for case in demo_cases(authority=governed_fact_scope) if case.modelo == "216")
    snapshot, _ = build_demonstration_plan(case, authority=governed_fact_scope)
    inputs, bindings = demonstration_inputs(snapshot, case, authority=governed_fact_scope)
    values = numeric_inputs(inputs)
    assert expected_result(snapshot, values, bindings, "16") == Decimal("3")
    assert expected_result(snapshot, values, bindings, "19") == Decimal("2000")
    values["14"] = Decimal("4")
    values["17"] = Decimal("2500")
    assert expected_result(snapshot, values, bindings, "16") == Decimal("6")
    assert expected_result(snapshot, values, bindings, "19") == Decimal("4000")
    assert expected_result(snapshot, values, bindings, "21") == Decimal("1800")


def test_fictional_130_recalculates_after_an_income_change(governed_fact_scope: ValidatedRegistryAuthority) -> None:
    first_case = demo_cases(authority=governed_fact_scope)[0]
    snapshot, _ = build_demonstration_plan(first_case, authority=governed_fact_scope)
    inputs, bindings = demonstration_inputs(snapshot, first_case, authority=governed_fact_scope)
    text_bindings = demonstration_text_bindings(snapshot, first_case)
    values = numeric_inputs(inputs)
    values["01"] += Decimal("100")
    assert expected_result(snapshot, values, bindings, "19", text_bindings=text_bindings) == Decimal("6393")
