"""Modelo 222, 296 and 353 exports read their declarante and group facts, or refuse naming what is unstated.

Before these readers existed both modelos fell through to the general profile and every
export refused as a terminal design fault, whatever the operator had stated. The group
facts of a 353 are now profile facts the readers require; the 296 declarante record is
read from the identity, contact and amendment facts the export already holds.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from ....core.authority_grade import RegistryAuthorityGrade
from ....core.filing_producer_key import FilingProducerKey
from ....core.modelo import Modelo
from ....core.period import Period
from ....core.result_disposition import ResultDisposition
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.cnae_classification import required_cnae_classification
from ....domain.calculations.registry.form_codes import form_for_role
from ....domain.calculations.registry.schema_exports import ExportLayoutDefinition, ExportRecordDefinition
from ....domain.calculations.registry.tests.authored_editions import (
    filing_grade_exercises,
    newest_authored_edition,
    newest_filing_grade_exercise,
    supported_authored_exercises,
)
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.filing.errors import FilingExportValidationError
from ....domain.modelos.calculation_revision import CalculationRevision
from ....domain.modelos.filing_record import FilingDeclarationKind
from ....domain.modelos.work_unit import WorkUnit, WorkUnitState, derive_work_unit_id
from ....domain.period import calculation_filing_date
from ...filing.export_producer import m222_producer_values, m296_producer_values, m353_producer_values
from ...filing.producer_snapshot import (
    AmendmentEvidence,
    DeclarationContactFacts,
    FilingProducerSnapshotError,
    build_filing_producer_snapshot,
)
from ...filing.record_field_renderer import format_field, header_field_value
from ...filing.tests.producer_snapshot_support import (
    TAXPAYER_TAX_ID,
    elections,
    producer_snapshot_presenter,
    taxpayer_identity,
)
from ..export_m202_profile import PRINCIPAL_CNAE_CLASSIFICATION_PATH, PRINCIPAL_CNAE_PATH
from ..export_m222_profile import (
    ART_40_3_ELECTION_PATH,
    CNAE_CLASSIFICATION_PATH,
    CNAE_PATH,
    COOPERATIVA_O_MULTIPLES_TIPOS_PATH,
    DOMINANTE_IDENTIFICACION_PATH,
    DOMINANTE_PAIS_PATH,
    DOMINANTE_RAZON_SOCIAL_PATH,
    INCN_DOCE_MESES_PATH,
    INCN_PERIODO_ANTERIOR_PATH,
    MARK_FACT_BY_PRODUCER_KEY,
    MULTIPLES_TIPOS_PATH,
    REPRESENTANTE_O_DOMINANTE_PATH,
    TIPO_GRAVAMEN_PATH,
    modelo_222_producer_profile,
)
from ..export_m222_profile import NORMATIVA_FORAL_PATH as M222_NORMATIVA_FORAL_PATH
from ..export_m222_profile import NUMERO_GRUPO_PATH as M222_NUMERO_GRUPO_PATH
from ..export_m296_profile import NUMERO_JUSTIFICANTE_PATH, modelo_296_producer_profile
from ..export_m353_profile import (
    NORMATIVA_FORAL_PATH,
    NUMERO_GRUPO_PATH,
    REDEME_PATH,
    REGIMEN_AVANZADO_PATH,
    modelo_353_producer_profile,
)
from ..export_periodo_impositivo import PeriodoImpositivo
from .empty_borrador_revision_support import empty_borrador_revision

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BUCKET_ID = "5d0c7e1b-3a64-4f8e-b2a9-6c1d9e4f7a30"
_AT = datetime.fromtimestamp(0, tz=UTC)
_GROUP = "0123/45"
_STATED_353 = {
    NUMERO_GRUPO_PATH: _GROUP,
    REGIMEN_AVANZADO_PATH: "true",
    REDEME_PATH: "false",
    NORMATIVA_FORAL_PATH: "false",
}
_PRIOR_RECEIPT = "2960000000017"


def _work(
    modelo: Modelo, period_code: str, *, exercise: int, grade: RegistryAuthorityGrade
) -> tuple[WorkUnit, CalculationRevision]:
    period = Period.from_year_and_code(exercise, period_code)
    snapshot = published_snapshot(modelo, filing_year=exercise, period=period_code, grade=grade)
    revision_id = str(snapshot.revision.id)
    work_unit = WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=_BUCKET_ID, modelo=modelo, filing_year=exercise, period=period, revision_id=revision_id
        ),
        bucket_id=_BUCKET_ID,
        modelo=modelo,
        filing_year=exercise,
        period=period,
        revision_id=revision_id,
        name="Group return",
        created_at=_AT,
        updated_at=_AT,
        state=WorkUnitState.BORRADOR,
    )
    return work_unit, empty_borrador_revision(work_unit, snapshot.snapshot_ref, (), at=_AT)


def _box_of_role(work_unit: WorkUnit, operation: PinnedAuthorityOperation, semantic_role: str) -> str:
    edition = operation.revision_for_context(
        str(work_unit.modelo), filing_year=work_unit.filing_year, period=work_unit.period.registry_token
    )
    (box,) = (c.id for c in edition.casillas if c.semantic_role == semantic_role)
    return str(box)


def _m353_work(
    operation: PinnedAuthorityOperation, member_result: Decimal | None, sin_actividad: str | None = None
) -> tuple[WorkUnit, CalculationRevision]:
    modelo = Modelo(form_for_role("iva.group_periodic", authority=operation))
    work_unit, revision = _work(
        modelo,
        "12",
        exercise=newest_filing_grade_exercise(modelo, "12"),
        grade=RegistryAuthorityGrade.CALCULATION,
    )
    update: dict[str, object] = {}
    if member_result is not None:
        update["casilla_values"] = {_box_of_role(work_unit, operation, "m353_resultado_total_entidades"): member_result}
    if sin_actividad is not None:
        update["input_values_by_casilla_id"] = {_box_of_role(work_unit, operation, "m353_sin_actividad"): sin_actividad}
    return work_unit, revision.model_copy(update=update)


def _m353(
    operation: PinnedAuthorityOperation,
    values: dict[str, str],
    *,
    member_result: Decimal | None = Decimal("1250.40"),
    sin_actividad: str | None = None,
):
    work_unit, revision = _m353_work(operation, member_result, sin_actividad)
    return modelo_353_producer_profile(
        work_unit=work_unit,
        revision=revision,
        profile_values=values,
        cited_producer_keys=frozenset(FilingProducerKey),
        operation=operation,
    )


def test_stated_group_facts_reach_the_353_producer_values(operation: PinnedAuthorityOperation) -> None:
    profile = _m353(operation, {**_STATED_353, NORMATIVA_FORAL_PATH: "true"})
    snapshot = build_filing_producer_snapshot(
        modelo=Modelo(form_for_role("iva.group_periodic", authority=operation)),
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=profile,
        elections=elections(ResultDisposition.INGRESO),
        amendment_evidence=None,
        refund_account=None,
        charge_account=None,
        m303_filing_facts=None,
        authority=operation,
    )
    assert m353_producer_values(snapshot.model_profile) == {
        FilingProducerKey.M353_NUMERO_GRUPO: _GROUP,
        FilingProducerKey.M353_REGIMEN_ESPECIAL_AVANZADO_ELECTED: "1",
        FilingProducerKey.M353_REGIMEN_ESPECIAL_INSCRITO_REDEME: "2",
        FilingProducerKey.M353_GRUPO_NORMATIVA_FORAL: "X",
    }


@pytest.mark.parametrize("unstated", [NUMERO_GRUPO_PATH, REGIMEN_AVANZADO_PATH, REDEME_PATH, NORMATIVA_FORAL_PATH])
def test_each_unstated_group_fact_refuses_opening_its_profile_path(
    operation: PinnedAuthorityOperation, unstated: str
) -> None:
    values = {path: value for path, value in _STATED_353.items() if path != unstated}
    with pytest.raises(FilingProducerSnapshotError) as raised:
        _m353(operation, values)
    assert raised.value.context is not None
    assert raised.value.context["profile_path"] == unstated


@pytest.mark.parametrize("member_result", [Decimal(0), None])
@pytest.mark.parametrize("sin_actividad", [None, ""])
def test_an_unmarked_period_the_calculation_does_not_prove_active_refuses(
    operation: PinnedAuthorityOperation, member_result: Decimal | None, sin_actividad: str | None
) -> None:
    with pytest.raises(FilingProducerSnapshotError) as raised:
        _m353(operation, _STATED_353, member_result=member_result, sin_actividad=sin_actividad)
    assert raised.value.context == {"fact": "decl.sin-actividad", "reason": "m353_sin_actividad_unproven"}


@pytest.mark.parametrize("member_result", [Decimal("1250.40"), Decimal("-0.01")])
def test_a_sin_actividad_mark_beside_a_nonzero_member_result_refuses(
    operation: PinnedAuthorityOperation, member_result: Decimal
) -> None:
    with pytest.raises(FilingProducerSnapshotError) as raised:
        _m353(operation, _STATED_353, member_result=member_result, sin_actividad="X")
    assert raised.value.context == {"fact": "decl.sin-actividad", "reason": "m353_sin_actividad_contradicts_result"}
    assert raised.value.translated_message == "application.filing.export.errors.m353_sin_actividad_contradicts_result"


@pytest.mark.parametrize("member_result", [Decimal(0), None])
def test_a_sin_actividad_mark_on_a_period_without_results_exports(
    operation: PinnedAuthorityOperation, member_result: Decimal | None
) -> None:
    profile = _m353(operation, _STATED_353, member_result=member_result, sin_actividad="X")
    assert profile.numero_grupo == _GROUP


#: A número de justificante of the design's form: thirteen digits, the first three 296.
_JUSTIFICANTE = "2961234567890"


def _m296_profile(
    operation: PinnedAuthorityOperation,
    amendment: AmendmentEvidence | None,
    numero_justificante: str | None = _JUSTIFICANTE,
):
    modelo = Modelo(form_for_role("irnr.withholding_annual", authority=operation))
    work_unit, _ = _work(
        modelo, "0A", exercise=newest_authored_edition(modelo), grade=RegistryAuthorityGrade.APPLICABILITY
    )
    stated = {} if numero_justificante is None else {NUMERO_JUSTIFICANTE_PATH: numero_justificante}
    profile = modelo_296_producer_profile(
        filing_year=work_unit.filing_year,
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        declaration_contact=DeclarationContactFacts(phone="600000001", full_name="CONTACTO PRUEBA ANA"),
        amendment_evidence=amendment,
        profile_values=stated,
    )
    return work_unit, profile


def _amendment(kind: FilingDeclarationKind) -> AmendmentEvidence:
    return AmendmentEvidence(kind=kind, m303_rectificativa_motive=None, original_aeat_receipt=_PRIOR_RECEIPT)


def _m296_declarante_record(operation: PinnedAuthorityOperation, exercise: int) -> ExportRecordDefinition:
    modelo = form_for_role("irnr.withholding_annual", authority=operation)
    snapshot = published_snapshot(modelo, filing_year=exercise, period="0A")
    (layout,) = snapshot.revision.export_layouts
    (record,) = (record for record in layout.records if str(record.id) == "m296-declarante")
    return record


def _m296_wire(record: ExportRecordDefinition, values: dict[FilingProducerKey, object], offset: int) -> str:
    """Render the design position ``offset`` of the shipped declarante record from the resolved values."""
    (field,) = (field for field in record.fields if field.offset == offset)
    return format_field(field, header_field_value(field, values), record=record)


def test_the_296_declarante_record_is_read_from_the_export_facts(operation: PinnedAuthorityOperation) -> None:
    work_unit, profile = _m296_profile(operation, _amendment(FilingDeclarationKind.COMPLEMENTARIA))
    values = m296_producer_values(profile)
    assert values[FilingProducerKey.M296_DEC_EJERCICIO] == str(work_unit.filing_year)
    assert values[FilingProducerKey.M296_DEC_NIF_DEL_DECLARANTE] == TAXPAYER_TAX_ID
    assert values[FilingProducerKey.M296_DEC_APELLIDOS_Y_NOMBRE_O_RAZON_SOCIAL_DEL] == taxpayer_identity().full_name
    assert values[FilingProducerKey.M296_DEC_TELEFONO] == "600000001"
    assert values[FilingProducerKey.M296_DEC_APELLIDOS_Y_NOMBRE] == "CONTACTO PRUEBA ANA"
    assert values[FilingProducerKey.M296_DEC_DECLARACION_COMPLEMENTARIA] == "C"
    assert values[FilingProducerKey.M296_DEC_DECLARACION_SUSTITUTIVA] is None
    assert values[FilingProducerKey.M296_DEC_NUMERO_IDENTIFICATIVO_DE_LA_DECLARACIO_2] == _PRIOR_RECEIPT
    assert values[FilingProducerKey.M296_DEC_NUMERO_IDENTIFICATIVO_DE_LA_DECLARACIO] == _JUSTIFICANTE


@pytest.mark.parametrize("exercise", filing_grade_exercises("296"))
def test_the_296_numero_justificante_is_written_as_stated_at_108(
    operation: PinnedAuthorityOperation, exercise: int
) -> None:
    """108-120 is the stated número de justificante, thirteen digits, unpadded and unchanged."""
    _, profile = _m296_profile(operation, None)
    record = _m296_declarante_record(operation, exercise)
    (field,) = (field for field in record.fields if field.offset == 108)
    assert field.length == 13
    assert _m296_wire(record, m296_producer_values(profile), 108) == "2961234567890"


@pytest.mark.parametrize(
    "stated",
    (None, "", "   ", "2961234567", "29612345678901", "1001234567890", "296123456789A"),
)
def test_a_296_without_a_numero_justificante_of_the_designs_form_refuses_naming_it(
    operation: PinnedAuthorityOperation, stated: str | None
) -> None:
    """The design gives no blank for 108-120, and a number of another form is not one it admits."""
    with pytest.raises(FilingProducerSnapshotError) as raised:
        _m296_profile(operation, None, numero_justificante=stated)
    assert raised.value.context == {
        "fact": "withholding.modelo_296_numero_justificante",
        "missing_profile_paths": "withholding.modelo_296_numero_justificante",
        "profile_path": "withholding.modelo_296_numero_justificante",
        "reason": "m296_profile_facts_missing",
    }
    assert raised.value.translated_message == "application.filing.export.errors.producer_fact_required"


@pytest.mark.parametrize("exercise", filing_grade_exercises("296"))
def test_the_296_soporte_is_the_telematic_constant(operation: PinnedAuthorityOperation, exercise: int) -> None:
    """Position 58 is the design's "T": the file is generated for telematic presentation."""
    (field,) = (field for field in _m296_declarante_record(operation, exercise).fields if field.offset == 58)
    assert (field.length, field.literal) == (1, "T")


@pytest.mark.parametrize("exercise", filing_grade_exercises("296"))
@pytest.mark.parametrize(
    ("kind", "complementaria", "sustitutiva", "prior"),
    (
        (None, " ", " ", "0" * 13),
        (FilingDeclarationKind.COMPLEMENTARIA, "C", " ", _PRIOR_RECEIPT),
        (FilingDeclarationKind.SUSTITUTIVA, " ", "S", _PRIOR_RECEIPT),
    ),
)
def test_the_296_amendment_marks_land_on_their_own_design_positions(
    operation: PinnedAuthorityOperation,
    exercise: int,
    kind: FilingDeclarationKind | None,
    complementaria: str,
    sustitutiva: str,
    prior: str,
) -> None:
    """121 carries "C", 122 carries "S", and 123-135 is the amended receipt or, for an original, zeros."""
    _, profile = _m296_profile(operation, None if kind is None else _amendment(kind))
    values = m296_producer_values(profile)
    record = _m296_declarante_record(operation, exercise)
    assert _m296_wire(record, values, 121) == complementaria
    assert _m296_wire(record, values, 122) == sustitutiva
    assert _m296_wire(record, values, 123) == prior


def test_a_rectificativa_296_refuses_because_the_design_declares_no_such_mark(
    operation: PinnedAuthorityOperation,
) -> None:
    with pytest.raises(FilingExportValidationError) as raised:
        _m296_profile(operation, _amendment(FilingDeclarationKind.RECTIFICATIVA))
    assert raised.value.context is not None
    assert raised.value.context["unsupported_producer_keys"] == (
        "m296.dec.declaracion_complementaria,m296.dec.declaracion_sustitutiva"
    )


def _m222_edition(operation: PinnedAuthorityOperation) -> tuple[date, frozenset[FilingProducerKey]]:
    """The newest authored Modelo 222 edition's instalment date and the producer keys its layout cites."""
    modelo = Modelo(form_for_role("sociedades.group_instalment", authority=operation))
    on, cited, _ = _m222_edition_of(operation, newest_authored_edition(modelo))
    return on, cited


def _m222_edition_of(
    operation: PinnedAuthorityOperation, exercise: int
) -> tuple[date, frozenset[FilingProducerKey], ExportLayoutDefinition]:
    """One exercise's Modelo 222 instalment date, the producer keys its layout cites, and that layout."""
    modelo = Modelo(form_for_role("sociedades.group_instalment", authority=operation))
    snapshot = published_snapshot(modelo, filing_year=exercise, period="1P", grade=RegistryAuthorityGrade.APPLICABILITY)
    (layout,) = snapshot.revision.export_layouts
    cited = frozenset(
        field.producer_key for record in layout.records for field in record.fields if field.producer_key is not None
    )
    return calculation_filing_date(Period.from_year_and_code(exercise, "1P"), authority=operation), cited, layout


def _stated_222(operation: PinnedAuthorityOperation, on: date) -> dict[str, str]:
    return {
        M222_NUMERO_GRUPO_PATH: "0042/25",
        REPRESENTANTE_O_DOMINANTE_PATH: "dominante",
        M222_NORMATIVA_FORAL_PATH: "vizcaya",
        DOMINANTE_IDENTIFICACION_PATH: "A00000000",
        DOMINANTE_PAIS_PATH: "48",
        DOMINANTE_RAZON_SOCIAL_PATH: "GRUPO PRUEBA SA",
        CNAE_PATH: "6201",
        CNAE_CLASSIFICATION_PATH: required_cnae_classification(effective_date=on, authority=operation),
        TIPO_GRAVAMEN_PATH: "25",
        MULTIPLES_TIPOS_PATH: "false",
        COOPERATIVA_O_MULTIPLES_TIPOS_PATH: "no_consta",
        **{path: "false" for path in MARK_FACT_BY_PRODUCER_KEY.values()},
        MARK_FACT_BY_PRODUCER_KEY[FilingProducerKey.M222_REGIMEN_REDUCIDA_DIMENSION]: "true",
        INCN_DOCE_MESES_PATH: "7500000.00",
        INCN_PERIODO_ANTERIOR_PATH: "800000.00",
    }


_COMUNICACION_ROLES = ("m222_comunicacion_datos_adicionales", "m222_comunicacion_variacion_composicion_grupo")
_NRS_ROLE_OF = {
    "m222_comunicacion_datos_adicionales": "m222_nrs_datos_adicionales",
    "m222_comunicacion_variacion_composicion_grupo": "m222_nrs_variacion_composicion_grupo",
}
#: Neither comunicación is made: each mark is entered as its stated blank.
_NO_COMUNICACIONES = dict.fromkeys(_COMUNICACION_ROLES, "")


def _m222_work(operation: PinnedAuthorityOperation, exercise: int, entered: dict[str, str]):
    """A Modelo 222 work unit whose saved calculation holds ``entered``, keyed by registry role."""
    modelo = Modelo(form_for_role("sociedades.group_instalment", authority=operation))
    work_unit, revision = _work(modelo, "1P", exercise=exercise, grade=RegistryAuthorityGrade.APPLICABILITY)
    boxes = {_box_of_role(work_unit, operation, role): value for role, value in entered.items()}
    return work_unit, revision.model_copy(update={"input_values_by_casilla_id": boxes})


def _m222(
    operation: PinnedAuthorityOperation,
    values: dict[str, str],
    cited: frozenset[FilingProducerKey],
    on: date,
    layout: ExportLayoutDefinition | None = None,
    comunicaciones: dict[str, str] = _NO_COMUNICACIONES,
):
    work_unit, revision = _m222_work(operation, on.year, comunicaciones)
    return modelo_222_producer_profile(
        work_unit=work_unit,
        revision=revision,
        profile_values=values,
        cited_producer_keys=cited,
        effective_date=on,
        periodo=PeriodoImpositivo(start=on.replace(month=1, day=1), prior_start=None),
        operation=operation,
        export_layout=layout,
    )


def test_a_222_work_unit_without_its_comunicaciones_entered_refuses_naming_each_box(
    operation: PinnedAuthorityOperation,
) -> None:
    on, cited = _m222_edition(operation)
    with pytest.raises(FilingProducerSnapshotError) as raised:
        _m222(operation, _stated_222(operation, on), cited, on, comunicaciones={})
    assert raised.value.context == {
        "fact": "decl.comunicacion-datos-adicionales, decl.comunicacion-variacion-grupo",
        "reason": "m222_comunicacion_unstated",
    }


@pytest.mark.parametrize("role", _COMUNICACION_ROLES)
def test_a_marked_222_comunicacion_needs_its_nrs_entered(operation: PinnedAuthorityOperation, role: str) -> None:
    on, cited = _m222_edition(operation)
    marked = {**_NO_COMUNICACIONES, role: "X"}
    with pytest.raises(FilingProducerSnapshotError) as raised:
        _m222(operation, _stated_222(operation, on), cited, on, comunicaciones=marked)
    assert raised.value.context is not None
    assert raised.value.context["reason"] == "m222_comunicacion_unstated"
    work_unit, _ = _m222_work(operation, on.year, {})
    assert raised.value.context["fact"] == _box_of_role(work_unit, operation, _NRS_ROLE_OF[role])
    with_nrs = {**marked, _NRS_ROLE_OF[role]: "NRS0000000000000000001"}
    assert _m222(operation, _stated_222(operation, on), cited, on, comunicaciones=with_nrs).numero_grupo == "0042/25"


def test_each_222_edition_writes_its_comunicaciones_from_the_work_units_own_boxes(
    operation: PinnedAuthorityOperation,
) -> None:
    # Información adicional (6): each comunicación "X o blanco", its NRS the 22 positions after it.
    modelo = Modelo(form_for_role("sociedades.group_instalment", authority=operation))
    for exercise in supported_authored_exercises(modelo):
        *_, layout = _m222_edition_of(operation, exercise)
        work_unit, _ = _m222_work(operation, exercise, {})
        edition = operation.revision_for_context(str(modelo), filing_year=exercise, period="1P")
        by_casilla = {
            field.casilla_id: field
            for record in layout.records
            for field in record.fields
            if field.casilla_id is not None
        }
        for role in _COMUNICACION_ROLES:
            mark = _box_of_role(work_unit, operation, role)
            nrs = _box_of_role(work_unit, operation, _NRS_ROLE_OF[role])
            boxes = {casilla.id: casilla for casilla in edition.casillas}
            assert boxes[mark].input_kind.value == boxes[nrs].input_kind.value == "manual"
            assert (by_casilla[mark].length, by_casilla[nrs].length) == (1, 22)
            mark_offset = by_casilla[mark].offset
            assert mark_offset is not None
            assert by_casilla[nrs].offset == mark_offset + 1


def _m222_turnover(operation: PinnedAuthorityOperation, **stated: str) -> dict[FilingProducerKey, object]:
    on, cited = _m222_edition(operation)
    values = {**_stated_222(operation, on), **{_TURNOVER_FACT[name]: value for name, value in stated.items()}}
    return m222_producer_values(_m222(operation, values, cited, on))


_TURNOVER_FACT = {
    "doce_meses": INCN_DOCE_MESES_PATH,
    "anterior": INCN_PERIODO_ANTERIOR_PATH,
    "elected": ART_40_3_ELECTION_PATH,
    "navieras": MARK_FACT_BY_PRODUCER_KEY[FilingProducerKey.M222_REGIMEN_ENTIDADES_NAVIERAS_TONELAJE],
}


@pytest.mark.parametrize(
    ("doce_meses", "above_six_million", "tramo"),
    [
        ("6000000.00", None, "0"),
        ("6000000.01", "X", "0"),
        ("9999999.99", "X", "0"),
        ("10000000.00", "X", "1"),
        ("20000000.00", "X", "2"),
        ("59999999.99", "X", "2"),
        ("60000000.00", "X", "3"),
    ],
)
def test_the_222_group_turnover_writes_the_six_million_mark_and_the_band(
    operation: PinnedAuthorityOperation, doce_meses: str, above_six_million: str | None, tramo: str
) -> None:
    # Design: "superior a 6.000.000 euros"; bands "1" (>= 10 M y < 20 M), "2" (>= 20 M y < 60 M), "3" (>= 60 M).
    values = _m222_turnover(operation, doce_meses=doce_meses, elected="false")
    assert values[FilingProducerKey.M222_CIFRA_NEGOCIOS_GRUPO_DOCE_MESES] == above_six_million
    assert values[FilingProducerKey.M222_IMPORTE_NETO_CIFRA_NEGOCIOS_TRAMO] == tramo


@pytest.mark.parametrize(
    ("stated", "modalidad"),
    [
        ({"doce_meses": "6000000.01"}, "B"),
        ({"doce_meses": "6000000.01", "elected": "false"}, "B"),
        ({"doce_meses": "6000000.00", "elected": "false"}, "A"),
        ({"doce_meses": "6000000.00", "elected": "true"}, "B"),
        ({"doce_meses": "100.00", "elected": "false", "navieras": "true"}, "B"),
    ],
)
def test_the_222_modality_is_compulsory_b_above_the_threshold_or_for_navieras_else_the_groups_option(
    operation: PinnedAuthorityOperation, stated: dict[str, str], modalidad: str
) -> None:
    assert _m222_turnover(operation, **stated)[FilingProducerKey.M222_MODALIDAD_LIQUIDACION] == modalidad


def test_an_optional_222_modality_with_no_stated_option_refuses_naming_it(operation: PinnedAuthorityOperation) -> None:
    on, cited = _m222_edition(operation)
    values = {**_stated_222(operation, on), INCN_DOCE_MESES_PATH: "6000000.00"}
    with pytest.raises(FilingProducerSnapshotError) as raised:
        _m222(operation, values, cited, on)
    assert raised.value.context is not None
    assert raised.value.context["profile_path"] == ART_40_3_ELECTION_PATH


@pytest.mark.parametrize(("anterior", "mark"), [("999999.99", "X"), ("1000000.00", None)])
def test_the_222_prior_periodo_mark_is_a_group_turnover_under_one_million(
    operation: PinnedAuthorityOperation, anterior: str, mark: str | None
) -> None:
    # Design: "importe neto de la cifra de negocios del período impositivo inmediato anterior inferior a 1 millón".
    assert (
        _m222_turnover(operation, anterior=anterior)[FilingProducerKey.M222_CIFRA_NEGOCIOS_PERIODO_ANTERIOR_TRAMO]
        == mark
    )


def test_an_unreadable_222_group_turnover_refuses_as_unstated(operation: PinnedAuthorityOperation) -> None:
    on, cited = _m222_edition(operation)
    values = {**_stated_222(operation, on), INCN_DOCE_MESES_PATH: "-5"}
    with pytest.raises(FilingProducerSnapshotError) as raised:
        _m222(operation, values, cited, on)
    assert raised.value.context is not None
    assert raised.value.context["profile_path"] == INCN_DOCE_MESES_PATH


def test_stated_group_facts_reach_the_222_producer_values(operation: PinnedAuthorityOperation) -> None:
    on, cited = _m222_edition(operation)
    profile = _m222(operation, _stated_222(operation, on), cited, on)
    values = m222_producer_values(profile)
    assert values[FilingProducerKey.M222_NUMERO_GRUPO] == "0042/25"
    assert values[FilingProducerKey.M222_REPRESENTANTE_O_DOMINANTE] == "2"
    assert values[FilingProducerKey.M222_NORMATIVA_TERRITORIO_FORAL] == "3"
    assert values[FilingProducerKey.M222_ENTIDAD_DOMINANTE_IDENTIFICACION] == "A00000000"
    assert values[FilingProducerKey.M222_ENTIDAD_DOMINANTE_PAIS_TERRITORIO_FORAL] == "48"
    assert values[FilingProducerKey.M222_ENTIDAD_DOMINANTE_RAZON_SOCIAL] == "GRUPO PRUEBA SA"
    assert values[FilingProducerKey.M222_FECHA_INICIO_PERIODO_IMPOSITIVO] == f"0101{on.year:04d}"
    assert values[FilingProducerKey.M222_CNAE_ACTIVIDAD_PRINCIPAL] == "6201"
    assert values[FilingProducerKey.M222_REGIMEN_REDUCIDA_DIMENSION] == "X"
    assert values[FilingProducerKey.M222_REGIMEN_ENTIDADES_NAVIERAS_TONELAJE] is None


def test_a_222_group_under_the_common_normativa_writes_the_blank(operation: PinnedAuthorityOperation) -> None:
    on, cited = _m222_edition(operation)
    values = {**_stated_222(operation, on), M222_NORMATIVA_FORAL_PATH: "comun"}
    profile = _m222(operation, values, cited, on)
    assert m222_producer_values(profile)[FilingProducerKey.M222_NORMATIVA_TERRITORIO_FORAL] is None


@pytest.mark.parametrize(
    "unstated",
    [
        M222_NUMERO_GRUPO_PATH,
        REPRESENTANTE_O_DOMINANTE_PATH,
        M222_NORMATIVA_FORAL_PATH,
        DOMINANTE_IDENTIFICACION_PATH,
        DOMINANTE_PAIS_PATH,
        DOMINANTE_RAZON_SOCIAL_PATH,
        CNAE_PATH,
        TIPO_GRAVAMEN_PATH,
        MULTIPLES_TIPOS_PATH,
        *MARK_FACT_BY_PRODUCER_KEY.values(),
        INCN_DOCE_MESES_PATH,
        INCN_PERIODO_ANTERIOR_PATH,
    ],
)
def test_each_unstated_222_fact_refuses_opening_its_profile_path_before_the_derived_slots(
    operation: PinnedAuthorityOperation, unstated: str
) -> None:
    on, cited = _m222_edition(operation)
    values = {path: value for path, value in _stated_222(operation, on).items() if path != unstated}
    with pytest.raises(FilingProducerSnapshotError) as raised:
        _m222(operation, values, cited, on)
    assert raised.value.context is not None
    assert raised.value.context["profile_path"] == unstated


def test_an_answer_outside_the_222_design_codes_refuses_as_unstated(operation: PinnedAuthorityOperation) -> None:
    on, cited = _m222_edition(operation)
    values = {**_stated_222(operation, on), REPRESENTANTE_O_DOMINANTE_PATH: "otro"}
    with pytest.raises(FilingProducerSnapshotError) as raised:
        _m222(operation, values, cited, on)
    assert raised.value.context is not None
    assert raised.value.context["profile_path"] == REPRESENTANTE_O_DOMINANTE_PATH


def test_the_222_group_cnae_is_never_borrowed_from_the_filers_principal_activity(
    operation: PinnedAuthorityOperation,
) -> None:
    on, cited = _m222_edition(operation)
    values = {
        **{path: value for path, value in _stated_222(operation, on).items() if path != CNAE_PATH},
        PRINCIPAL_CNAE_PATH: "6201",
        PRINCIPAL_CNAE_CLASSIFICATION_PATH: required_cnae_classification(effective_date=on, authority=operation),
    }
    with pytest.raises(FilingProducerSnapshotError) as raised:
        _m222(operation, values, cited, on)
    assert raised.value.context is not None
    assert raised.value.context["profile_path"] == CNAE_PATH


def test_a_222_group_cnae_in_another_classification_refuses_naming_it(operation: PinnedAuthorityOperation) -> None:
    on, cited = _m222_edition(operation)
    values = {**_stated_222(operation, on), CNAE_CLASSIFICATION_PATH: "clasificacion-inexistente"}
    with pytest.raises(FilingProducerSnapshotError) as raised:
        _m222(operation, values, cited, on)
    assert raised.value.context is not None
    assert raised.value.context["profile_path"] == CNAE_CLASSIFICATION_PATH


@pytest.mark.parametrize("rate", ["25", "00/25", "25/30", "15/20/25/30"])
def test_the_222_stated_rate_is_written_as_the_design_spells_it(operation: PinnedAuthorityOperation, rate: str) -> None:
    on, cited = _m222_edition(operation)
    values = {**_stated_222(operation, on), TIPO_GRAVAMEN_PATH: rate}
    profile = _m222(operation, values, cited, on)
    assert m222_producer_values(profile)[FilingProducerKey.M222_TIPO_GRAVAMEN_IMPUESTO_SOCIEDADES] == rate


@pytest.mark.parametrize("rate", ["25%", "2,5", "25.0", "veinticinco", "25/", "5"])
def test_a_222_rate_outside_the_design_spelling_refuses_naming_it(
    operation: PinnedAuthorityOperation, rate: str
) -> None:
    on, cited = _m222_edition(operation)
    values = {**_stated_222(operation, on), TIPO_GRAVAMEN_PATH: rate}
    with pytest.raises(FilingProducerSnapshotError) as raised:
        _m222(operation, values, cited, on)
    assert raised.value.context is not None
    assert raised.value.context["profile_path"] == TIPO_GRAVAMEN_PATH


def test_a_222_rate_wider_than_the_designs_slot_refuses_naming_it(operation: PinnedAuthorityOperation) -> None:
    modelo = Modelo(form_for_role("sociedades.group_instalment", authority=operation))
    for exercise in supported_authored_exercises(modelo):
        on, cited, layout = _m222_edition_of(operation, exercise)
        (width,) = {
            field.length
            for record in layout.records
            for field in record.fields
            if field.producer_key is FilingProducerKey.M222_TIPO_GRAVAMEN_IMPUESTO_SOCIEDADES
        }
        assert isinstance(width, int)
        fitting = "/".join(["25"] * ((width + 1) // 3))
        too_wide = f"{fitting}/25"
        values = {**_stated_222(operation, on), TIPO_GRAVAMEN_PATH: fitting}
        profile = _m222(operation, values, cited, on, layout)
        assert m222_producer_values(profile)[FilingProducerKey.M222_TIPO_GRAVAMEN_IMPUESTO_SOCIEDADES] == fitting
        with pytest.raises(FilingProducerSnapshotError) as raised:
            _m222(operation, {**values, TIPO_GRAVAMEN_PATH: too_wide}, cited, on, layout)
        assert raised.value.context is not None
        assert raised.value.context["profile_path"] == TIPO_GRAVAMEN_PATH


@pytest.mark.parametrize(
    ("stated", "code"), [("no_consta", "0"), ("grupo_cooperativas", "1"), ("otros_grupos_fiscales", "2")]
)
def test_each_222_edition_writes_its_own_dos_tipos_slot_from_the_stated_group_facts(
    operation: PinnedAuthorityOperation, stated: str, code: str
) -> None:
    # Designs 2019 and 2023, position 220: "0" No consta, "1" Grupo Cooperativas, "2" Otras grupos fiscales.
    # Design 2025, position 235: "Otros grupos fiscales con posibilidad de aplicar dos tipos impositivos", X o blanco.
    modelo = Modelo(form_for_role("sociedades.group_instalment", authority=operation))
    seen_coded = seen_mark = False
    for exercise in supported_authored_exercises(modelo):
        on, cited, layout = _m222_edition_of(operation, exercise)
        values = {
            **_stated_222(operation, on),
            COOPERATIVA_O_MULTIPLES_TIPOS_PATH: stated,
            MULTIPLES_TIPOS_PATH: "true",
        }
        produced = m222_producer_values(_m222(operation, values, cited, on, layout))
        if FilingProducerKey.M222_COOPERATIVA_O_MULTIPLES_TIPOS in cited:
            seen_coded = True
            assert produced[FilingProducerKey.M222_COOPERATIVA_O_MULTIPLES_TIPOS] == code
        if FilingProducerKey.M222_MULTIPLES_TIPOS_IMPOSITIVOS in cited:
            seen_mark = True
            assert produced[FilingProducerKey.M222_MULTIPLES_TIPOS_IMPOSITIVOS] == "X"
    assert seen_coded and seen_mark


def test_an_unstated_222_coded_dos_tipos_slot_refuses_where_the_design_carries_it(
    operation: PinnedAuthorityOperation,
) -> None:
    modelo = Modelo(form_for_role("sociedades.group_instalment", authority=operation))
    carrying = [
        exercise
        for exercise in supported_authored_exercises(modelo)
        if FilingProducerKey.M222_COOPERATIVA_O_MULTIPLES_TIPOS in _m222_edition_of(operation, exercise)[1]
    ]
    assert carrying
    for exercise in carrying:
        on, cited, layout = _m222_edition_of(operation, exercise)
        values = {
            path: value
            for path, value in _stated_222(operation, on).items()
            if path != COOPERATIVA_O_MULTIPLES_TIPOS_PATH
        }
        with pytest.raises(FilingProducerSnapshotError) as raised:
            _m222(operation, values, cited, on, layout)
        assert raised.value.context is not None
        assert raised.value.context["profile_path"] == COOPERATIVA_O_MULTIPLES_TIPOS_PATH
