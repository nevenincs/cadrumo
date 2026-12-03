"""Grounding checks for the current Modelo 345 registry surface."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.facts.payloads import EventFactPayload
from cadrumo.domain.deadlines.errors import DeadlineValidationError
from cadrumo.domain.deadlines.festivos import HOLIDAY_CALENDAR_PUBLICATION_EVENT_FACT_ID, shift_deadline
from dev.registry.compiler.authority import compiled_bundled_authority

from ..compiler.corpus_catalogue import verify_source_catalogue
from ..compiler.legal_grounding import verify_legal_catalogue
from .authored_edition_support import newest_authored_edition
from .gate_support import (
    assert_deadline_window_for_filing_year,
    assert_edition_opens_at_filing_year,
    assert_sole_current_edition,
    assert_source_refs_not_stale,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("governed_fact_scope")]

# The sole current edition this grounding test reviews: the newest one the registry
# authors, whose ordenes are asserted below.
_CURRENT_EDITION = newest_authored_edition("345")

_M345_LEGAL_REFS = {
    "orden-hfp-823-2022:art-1",
    "orden-hfp-823-2022:art-2",
    "orden-hfp-823-2022:art-3",
    "orden-hfp-823-2022:art-4",
    "orden-hfp-823-2022:art-5",
    "orden-hfp-528-2023:art-unico",
    "orden-hfp-528-2023:df-unica",
    "orden-hfp-1397-2023:art-sexto",
    "orden-hfp-1397-2023:df-unica",
    "orden-hac-1504-2024:art-octavo",
    "orden-hac-1504-2024:df-unica",
    "orden-hac-1430-2025:art-septimo",
    "orden-hac-1430-2025:df-unica",
}
_M345_SOURCE_REFS = {
    "aeat-modelo-345-procedure",
    "aeat-modelo-345-deadlines",
    "aeat-dr-345-2025",
    "boe-modelo-345-base-order",
    "boe-modelo-345-2023-amendment-hfp-528",
    "boe-modelo-345-2023-amendment-hfp-1397",
    "boe-modelo-345-2024-amendment-hac-1504",
    "boe-modelo-345-2025-amendment-hac-1430",
}


def test_modelo_345_current_registry_uses_current_edition_sources_without_fake_calculation() -> None:
    authority = compiled_bundled_authority()
    modelo = authority.modelo("345")
    revision = modelo.revisions[str(_CURRENT_EDITION)]

    assert_sole_current_edition(modelo, str(_CURRENT_EDITION))
    assert modelo.calculation_class == "informative"
    assert set(modelo.legal_refs) == _M345_LEGAL_REFS
    # The MODELO additionally cites the 2022 Diseno de Registro, which the 2022
    # edition is authored from; the 2025 edition below cites only its own 2025
    # design. Asserted as the edition's set plus that one design, so a second
    # unexplained source would still be caught.
    assert set(modelo.source_refs) == _M345_SOURCE_REFS | {"boe-dr-345-2022"}

    assert revision.valid_from == date(_CURRENT_EDITION, 1, 1)
    assert_edition_opens_at_filing_year(revision, _CURRENT_EDITION)
    assert set(revision.period_selector.periods) == {"0A"}
    assert set(revision.orden_aplicabilidad) == {
        "orden-hfp-823-2022:art-1",
        "orden-hfp-823-2022:art-3",
        "orden-hfp-823-2022:art-4",
        "orden-hac-1430-2025:art-septimo",
        "orden-hac-1430-2025:df-unica",
    }
    assert set(revision.legal_refs) == _M345_LEGAL_REFS
    assert set(revision.source_refs) == _M345_SOURCE_REFS
    assert revision.casillas
    # The declarante identity (ejercicio, NIF, persona con quien relacionarse) is informational,
    # like every modelo's filing-year box; every other casilla is entered by hand.
    assert {str(casilla.id) for casilla in revision.casillas if casilla.input_kind == "informational"} == {
        "ejercicio-declaracion",
        "declarante-nif",
        "persona-relacion",
    }
    assert {casilla.input_kind for casilla in revision.casillas} == {"manual", "informational"}
    assert not revision.formulas
    assert revision.completeness_manifest is None
    assert_deadline_window_for_filing_year(revision, _CURRENT_EDITION, f"modelo-345-{_CURRENT_EDITION}-0a")
    # The window stores the NOMINAL statutory close from orden-hfp-823-2022 art. 4
    # ("entre el 1 y el 31 de enero"), not AEAT's published operational date. The
    # 31st falls on a Saturday in 2026, and the shift that derives 2 February is
    # applied on read. Both halves are asserted because storing the pre-shifted
    # date also passes a bare "operator sees 2 February" check while reporting
    # shifted=False / business_day -- a false statement that discards the
    # statutory date.
    window = next(item for item in revision.deadline_windows if item.filing_year == _CURRENT_EDITION)
    assert window.closes_on == date(_CURRENT_EDITION + 1, 1, 31)
    # The published 2026 calendar derives the 2 February close on read. For a
    # year with no published calendar the deadline layer refuses in its own
    # words and chains the fact-resolution cause. Both halves are asserted: the
    # refusal a caller sees, and the reason underneath it, so a refusal raised
    # for some other reason still reds.
    with bundled_indexed_authority().operation() as operation:
        shift = shift_deadline(window.closes_on, modelo="345", operation=operation)
        assert (shift.adjusted_close_date, shift.shifted, shift.shift_reason) == (
            date(_CURRENT_EDITION + 1, 2, 2),
            True,
            "sabado",
        )
        # The first year after the newest authored holiday calendar publication has
        # nothing to shift against.
        publications = authority.catalogues.facts.facts[HOLIDAY_CALENDAR_PUBLICATION_EVENT_FACT_ID].variants
        unpublished_year = (
            max(
                variant.payload.event_date.year
                for variant in publications
                if isinstance(variant.payload, EventFactPayload)
            )
            + 1
        )
        with pytest.raises(
            DeadlineValidationError, match=f"holiday calendar publication for {unpublished_year}"
        ) as refusal:
            shift_deadline(date(unpublished_year, 1, 29), modelo="345", operation=operation)
    assert "no variant for the exact query context" in str(refusal.value.__cause__)
    assert {ref.workbook_source for ref in revision.workbook_parity_refs} == {f"aeat-dr-345-{_CURRENT_EDITION}"}
    # "export" joined the surfaces when the modelo's export layout was authored;
    # the link set is a consequence of that, not a drift.
    assert {link.surface for link in revision.application_links} == {"deadline", "export", "filing"}
    assert {schedule.id for schedule in revision.filing_schedules} == {"modelo-345-anual"}

    assert_source_refs_not_stale(modelo, revision, {"enrolled-modelo-345-procedure", "enrolled-modelo-345-layout"})

    verify_legal_catalogue(
        {ref: authority.catalogues.legal[ref] for ref in _M345_LEGAL_REFS},
        source_root=bundled_path(),
    )
    verify_source_catalogue(bundled_path(), {ref: authority.catalogues.sources[ref] for ref in _M345_SOURCE_REFS})


def test_modelo_345_additional_data_subfields_follow_official_record_design() -> None:
    revision = compiled_bundled_authority().modelo("345").revisions[str(_CURRENT_EDITION)]
    casillas = {str(casilla.id): casilla for casilla in revision.casillas}

    expected = (
        ("plan-pensiones-denominacion", "tipo2.107-146", "text", "m345_plan_pensiones_denominacion"),
        (
            "fondo-pensiones-numero-registro",
            "tipo2.147-151",
            "text",
            "m345_fondo_pensiones_numero_registro",
        ),
        ("fondo-pensiones-nif", "tipo2.152-160", "nif", "m345_fondo_pensiones_nif"),
        ("entidad-aseguradora-nif", "tipo2.161-169", "nif", "m345_entidad_aseguradora_nif"),
        ("pias-fecha-primera-prima", "tipo2.170-177", "date", "m345_pias_fecha_primera_prima"),
        ("pias-importe-acumulado", "tipo2.178-189", "money", "m345_pias_importe_acumulado"),
        ("pepp-denominacion", "tipo2.190-229", "text", "m345_pepp_denominacion"),
        ("pepp-numero-inscripcion", "tipo2.230-269", "text", "m345_pepp_numero_inscripcion"),
        ("pepp-cuenta-subcuenta", "tipo2.270", "text", "m345_pepp_cuenta_subcuenta"),
    )

    # The design subdivides 107-160, 170-189, 190-270 and 272-320 and gives positions only to
    # their sub-fields, so a parent span is no casilla.
    assert (
        not {
            "datos-adicionales-claves-abc",
            "datos-adicionales-clave-i",
            "datos-adicionales-clave-m",
            "datos-identificativos-empleador",
        }
        & casillas.keys()
    )

    for casilla_id, number, data_type, semantic_role in expected:
        casilla = casillas[casilla_id]
        assert casilla.number == number
        assert casilla.data_type == data_type
        assert casilla.semantic_role == semantic_role
        assert "aeat-dr-345-2025" in casilla.source_refs

    assert casillas["plan-pensiones-denominacion"].constraints is not None
    assert casillas["plan-pensiones-denominacion"].constraints.max_length == 40
    assert casillas["fondo-pensiones-numero-registro"].constraints is not None
    assert casillas["fondo-pensiones-numero-registro"].constraints.max_length == 5
    assert casillas["pias-importe-acumulado"].constraints is not None
    assert casillas["pias-importe-acumulado"].constraints.sign == "non_negative"
    assert casillas["pias-importe-acumulado"].constraints.max_value == Decimal("240000")
    assert casillas["pepp-denominacion"].constraints is not None
    assert casillas["pepp-denominacion"].constraints.max_length == 40
    assert casillas["pepp-numero-inscripcion"].constraints is not None
    assert casillas["pepp-numero-inscripcion"].constraints.max_length == 40
    assert casillas["pepp-cuenta-subcuenta"].constraints is not None
    assert casillas["pepp-cuenta-subcuenta"].constraints.enum == ("C", "S")
