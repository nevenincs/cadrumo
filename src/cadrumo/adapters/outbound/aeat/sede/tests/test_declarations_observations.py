"""Adapter contract tests for filed-declaration selection, page-shape context and observations."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ......application.live.expedientes_ports import ExpedientesDeclaration
from ......core.casilla_id import CasillaId, validated_casilla_id
from ......core.config import Settings
from ......core.period import Period
from ......core.time.clock import MADRID_TZ
from ......domain.calculations.registry.export import resolve_export_layout
from ......domain.calculations.registry.export_parse import parse_export_payload
from ......domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...browser.factory import opened_browser_page, shared_playwright_runtime
from ...browser.profile import Profile
from ...tests.browser_builds import link_installed_browser
from ..declarations import EJERCICIO_OPTION_RE, MODELO_OPTION_RE, combobox_option_texts, select_combobox_value
from ..declarations_diagnostics import declarations_page_shape_context
from ..declarations_listbox import parse_listbox, parse_presented_at
from ..declarations_observations import (
    registry_observation_from_filed_declaration,
    verify_submitted_file_context,
    with_derived_303_compensation_available_observation,
)
from ..declarations_remote import extract_csv_from_url
from ..errors import SedeParseError, SedeValidationError
from .declarations_register_test_support import aeat_sede_fixture
from .declarations_support import (
    COTEJO_QUERY_URL,
    DECLARATIONS_LISTING_URL,
    FIXTURE_ROOT,
    declaration_row,
    declarations_select_authoritative_declaration,
    filed_observation,
    modelo_130_snapshot,
    modelo_snapshot,
    submitted_file_payload,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]

_YEAR = filing_year_envelope().horizon


_M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA: CasillaId = validated_casilla_id(
    "iva.compensacion-pendiente-periodos-anteriores"
)
_M303_COMPENSACION_APLICADA_CASILLA: CasillaId = validated_casilla_id("iva.compensacion-aplicada-periodo")
_M303_POSTERIOR_CASILLA: CasillaId = validated_casilla_id("iva.compensacion-pendiente-periodos-posteriores")
_M303_RESULTADO_CASILLA: CasillaId = validated_casilla_id("iva.resultado")
_M303_GENERADA_CASILLA: CasillaId = validated_casilla_id("iva.compensacion-generada-periodo")
_M303_DISPONIBLE_CASILLA: CasillaId = validated_casilla_id("iva.compensacion-disponible-fin-periodo")
_M303_PRINTED_COMPENSATION_REFERENCE_CASILLA: CasillaId = validated_casilla_id("87")


def test_authoritative_declaration_selection_uses_latest_alta_row_for_duplicate_period() -> None:
    older = declaration_row(
        ejercicio=_YEAR,
        expediente_id=f"{_YEAR}30313521426G",
        presented_at=datetime(_YEAR, 3, 27, 17, 31, 56, tzinfo=UTC),
    )
    newer = declaration_row(
        ejercicio=_YEAR,
        expediente_id=f"{_YEAR}30313521428B",
        presented_at=datetime(_YEAR, 3, 28, 13, 4, 47, tzinfo=UTC),
    )

    selected = declarations_select_authoritative_declaration(
        (older, newer),
        modelo="303",
        ejercicio=_YEAR,
        period="3T",
        context="previous-filing requirement",
    )

    assert selected.expediente_id == f"{_YEAR}30313521428B"


def test_declarations_page_shape_context_redacts_url_query_and_input_values() -> None:
    html = """
    <html>
      <head><title>Consulta de declaraciones presentadas</title></head>
      <body>
        <label>Modelo (*)</label>
        <label>Ejercicio (*)</label>
        <button class="z-button">Buscar</button>
        <input type="hidden" name="session" value="QUERY-CANARY" />
        <div class="z-listbox">
          <div class="z-listheader">Expediente</div>
          <div class="z-listitem"><div class="z-listcell">ROW-CANARY</div></div>
        </div>
      </body>
    </html>
    """

    context = declarations_page_shape_context(
        html,
        landing_url=f"{DECLARATIONS_LISTING_URL}?token=QUERY-CANARY",
        stage="post_buscar",
        modelo="303",
        ejercicio=_YEAR,
    )

    assert context["landing_url"] == DECLARATIONS_LISTING_URL
    assert context["has_modelo_label"] is True
    assert context["has_ejercicio_label"] is True
    assert context["has_buscar_button"] is True
    assert context["listbox_count"] == 1
    assert context["listitem_count"] == 1
    assert "QUERY-CANARY" not in str(context)
    assert "ROW-CANARY" not in str(context)
    assert context["raw_sha256"]


def test_declarations_page_shape_context_carries_page_text_so_the_leak_assertion_can_fire() -> None:
    """Positive control for the two ``not in str(context)`` assertions above.

    Both pass for two unrelated reasons they cannot tell apart: because
    something redacted the value, or because the shape reader never reads that
    part of the page at all. ``QUERY-CANARY`` sits in an ``input``'s ``value``
    and ``ROW-CANARY`` in a ``z-listcell``; the reader carries neither, so on
    their own those assertions are evidence about the reader's field selection,
    not about redaction, and they would read exactly the same if page text
    could never reach ``str(context)`` by any route.

    This is what makes them evidence. The canary is placed where the reader
    does carry text verbatim through ``bounded_text`` -- the ``title`` and the
    ``z-listheader`` -- and the assertion is inverted: it must be PRESENT. The
    listheader is the deliberate choice over any other carried field, because
    it is the nearest neighbour of the ``z-listcell`` the sibling watches: the
    two sit in the same widget, and the whole claim is that the boundary
    between them is real. A change that stopped list text reaching the context
    reds this test at the moment the sibling's pass would have gone vacuous,
    rather than silently.

    It pins a CHANNEL, not a permission. Column headings and the page title are
    deliberately recorded in a shape diagnostic; row cells and input values
    deliberately are not.
    """
    html = """
    <html>
      <head><title>TITLE-CANARY</title></head>
      <body>
        <div class="z-listbox">
          <div class="z-listheader">HEADER-CANARY</div>
          <div class="z-listitem"><div class="z-listcell">row text</div></div>
        </div>
      </body>
    </html>
    """

    context = declarations_page_shape_context(
        html,
        landing_url=DECLARATIONS_LISTING_URL,
        stage="post_buscar",
        modelo="303",
        ejercicio=_YEAR,
    )

    assert "TITLE-CANARY" in str(context)
    assert "HEADER-CANARY" in str(context)
    assert context["list_headers"] == ("HEADER-CANARY",)


def test_declarations_page_shape_context_field_set_is_closed() -> None:
    """The guard for ``ROW-CANARY``, which no witness can supply.

    The witness above works for ``QUERY-CANARY`` because the reader carries
    title and header text and can therefore be shown to surface page text at
    all. It cannot be written for ``ROW-CANARY``: nothing here carries
    ``z-listcell`` text, so there is no channel to demonstrate, and
    ``assert "ROW-CANARY" not in str(context)`` is a permanent statement about
    which fields this reader selects rather than about redaction. Chasing it
    with another witness would only restate the confusion.

    The regression it is really standing guard over is someone adding a field
    that does carry row text -- a cell projection, a first-row sample, a
    matched-expediente echo -- and the instrument for that is a closed field
    set, not a canary. Adding a key reds this test and forces the author to say
    what the new field carries.

    The sibling wallet reader gets this for free: ``_WalletPageShape`` is a
    ``TypedDict``, so its shape cannot grow unnoticed. This one returns a bare
    ``dict[str, object]`` built from an inline literal, so it can. The reader
    with no structural guard is precisely the one whose leak assertion watches a
    channel that does not exist.
    """
    context = declarations_page_shape_context(
        "<html><head><title>t</title></head><body></body></html>",
        landing_url=DECLARATIONS_LISTING_URL,
        stage="post_buscar",
    )

    assert set(context) == {
        "stage",
        "modelo",
        "ejercicio",
        "landing_url",
        "title",
        "has_modelo_label",
        "has_ejercicio_label",
        "has_buscar_button",
        "has_no_results_text",
        "listbox_count",
        "listitem_count",
        "comboitem_count",
        "table_count",
        "form_count",
        "buttons",
        "list_headers",
        "raw_sha256",
    }


def test_modelo_303_filed_observation_derives_compensation_available() -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        observation = filed_observation(
            modelo="303",
            ejercicio=_YEAR,
            period="4T",
            casilla_values={
                _M303_POSTERIOR_CASILLA: Decimal("0"),
                _M303_RESULTADO_CASILLA: Decimal("-258.02"),
            },
        )

        derived = with_derived_303_compensation_available_observation(
            observation, operation=_authority_operation_for_test
        )
        registry_observation = registry_observation_from_filed_declaration(
            derived, operation=_authority_operation_for_test
        )
        registry_casillas = {
            casilla.id: casilla
            for casilla in modelo_snapshot(
                "303", filing_year=_YEAR, period="4T", operation=_authority_operation_for_test
            ).revision.casillas
        }

        assert {casilla.casilla_id: casilla.value for casilla in derived.casillas}[_M303_DISPONIBLE_CASILLA] == "258.02"
        assert registry_observation.casilla_values[_M303_DISPONIBLE_CASILLA] == Decimal("258.02")
        observation_by_id = {casilla.casilla_id: casilla for casilla in registry_observation.observations}
        available_observation = observation_by_id[_M303_DISPONIBLE_CASILLA]
        registry_casilla = registry_casillas[_M303_DISPONIBLE_CASILLA]
        assert available_observation.legal_refs == registry_casilla.legal_refs
        assert available_observation.source_refs == registry_casilla.source_refs
        derived_value = next(casilla for casilla in derived.casillas if casilla.casilla_id == _M303_DISPONIBLE_CASILLA)
        assert derived_value.source_artefact_kind == "derived_carry_policy"


def test_modelo_303_filed_observation_derives_compensation_available_from_registry_formula() -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        observation = filed_observation(
            modelo="303",
            ejercicio=_YEAR,
            period="4T",
            casilla_values={
                _M303_POSTERIOR_CASILLA: Decimal("10.00"),
                _M303_RESULTADO_CASILLA: Decimal("-999.99"),
                _M303_GENERADA_CASILLA: Decimal("2.50"),
            },
        )

        derived = with_derived_303_compensation_available_observation(
            observation, operation=_authority_operation_for_test
        )

        derived_value = next(casilla for casilla in derived.casillas if casilla.casilla_id == _M303_DISPONIBLE_CASILLA)
        assert derived_value.value == "12.50"
        assert derived_value.source_artefact_kind == "derived_registry_formula"
        assert derived_value.source_locator == (f"formula:{_M303_POSTERIOR_CASILLA}+{_M303_GENERADA_CASILLA}")


def test_registry_observation_from_filed_declaration_refuses_noncanonical_casilla_ids() -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        observation = filed_observation(
            modelo="303",
            ejercicio=_YEAR,
            period="4T",
            casilla_values={_M303_PRINTED_COMPENSATION_REFERENCE_CASILLA: Decimal("0")},
        )

        with pytest.raises(SedeParseError, match=r"canonical casilla\.id"):
            registry_observation_from_filed_declaration(observation, operation=_authority_operation_for_test)


class TestParseListbox:
    """Verify :func:`parse_listbox` extracts typed ExpedientesDeclaration rows from the post-Buscar HTML."""

    def test_modelo_100_listbox_fixture_parses_one_row(self) -> None:
        """Assert the Modelo 100 listbox fixture parses to a single fully-populated row."""
        # The one captured listbox page is for one ejercicio, which its file name records.
        (fixture,) = (
            path
            for path in FIXTURE_ROOT.glob("declaraciones-modelo-100-*.html")
            if path.stem.removeprefix("declaraciones-modelo-100-").isdigit()
        )
        ejercicio = int(fixture.stem.removeprefix("declaraciones-modelo-100-"))
        html = fixture.read_text(encoding="utf-8")
        rows = parse_listbox(html, modelo="100", ejercicio=ejercicio).rows
        assert len(rows) == 1
        row = rows[0]
        assert row.modelo == "100"
        assert row.ejercicio == ejercicio
        assert row.expediente_id == f"{ejercicio}10013522222A"
        assert row.period == Period.from_year_and_code(ejercicio, "0A")
        assert row.estado == "ALTA"
        # The row prints its presentation instant after its estado, day first.
        printed = re.search(r"ALTA (\d{2})/(\d{2})/(\d{4}) (\d{2}):(\d{2}):(\d{2})", html)
        assert printed is not None
        day, month, year, hour, minute, second = (int(part) for part in printed.groups())
        assert row.presented_at == datetime(year, month, day, hour, minute, second, tzinfo=MADRID_TZ)
        assert row.justificante_link_text == "Ver"
        assert row.archive_link_text == "Ver"
        assert row.declaration_copy_link_text is None
        assert row.mode == "read"

    def test_declaration_row_refuses_period_year_mismatch(self) -> None:
        with pytest.raises(ValueError, match=r"period\.filing_year must match ejercicio"):
            ExpedientesDeclaration(
                modelo="130",
                ejercicio=_YEAR,
                period=Period.from_year_and_code(_YEAR - 1, "1T"),
                expediente_id=f"{_YEAR}10013522222A",
                estado="ALTA",
                presented_at=datetime(_YEAR, 4, 20, 10, 0, 0, tzinfo=UTC),
                justificante_link_text="Ver",
            )

    def test_declaration_copy_column_is_classified_separately(self) -> None:
        html = f"""
            <div class="z-listbox">
              <tr class="z-listhead">
                <th class="z-listheader"><div>Desistir</div></th>
                <th class="z-listheader"><div>Tipo de solicitud</div></th>
                <th class="z-listheader"><div>Observaciones</div></th>
                <th class="z-listheader"><div>Expediente</div></th>
                <th class="z-listheader"><div>Periodo</div></th>
                <th class="z-listheader"><div>Estado</div></th>
                <th class="z-listheader"><div>Fecha y Hora de presentación</div></th>
                <th class="z-listheader"><div>Copia de la declaración</div></th>
                <th class="z-listheader"><div>Obtención de Justificante</div></th>
                <th class="z-listheader"><div>Descarga fichero presentado</div></th>
              </tr>
              <tr class="z-listitem">
                <td class="z-listcell"><div></div></td>
                <td class="z-listcell"><div></div></td>
                <td class="z-listcell"><div></div></td>
                <td class="z-listcell"><div>{_YEAR}10013522222A</div></td>
                <td class="z-listcell"><div>1T</div></td>
                <td class="z-listcell"><div>ALTA</div></td>
                <td class="z-listcell"><div>20/04/{_YEAR} 10:00:00</div></td>
                <td class="z-listcell"><button>Ver</button></td>
                <td class="z-listcell"><button>Ver</button></td>
                <td class="z-listcell"><button>Ver</button></td>
              </tr>
            </div>
        """
        rows = parse_listbox(html, modelo="130", ejercicio=_YEAR).rows

        assert len(rows) == 1
        row = rows[0]
        assert row.declaration_copy_link_text == "Ver"
        assert row.declaration_copy_cell_index == 7
        assert row.justificante_cell_index == 8
        assert row.archive_cell_index == 9

    def test_header_without_submitted_file_does_not_infer_archive_column(self) -> None:
        html = f"""
            <div class="z-listbox">
              <tr class="z-listhead">
                <th class="z-listheader"><div>Desistir</div></th>
                <th class="z-listheader"><div>Tipo de solicitud</div></th>
                <th class="z-listheader"><div>Observaciones</div></th>
                <th class="z-listheader"><div>Expediente</div></th>
                <th class="z-listheader"><div>Periodo</div></th>
                <th class="z-listheader"><div>Estado</div></th>
                <th class="z-listheader"><div>Fecha y Hora de presentación</div></th>
                <th class="z-listheader"><div>Copia de la declaración</div></th>
                <th class="z-listheader"><div>Obtención de Justificante</div></th>
              </tr>
              <tr class="z-listitem">
                <td class="z-listcell"><div></div></td>
                <td class="z-listcell"><div></div></td>
                <td class="z-listcell"><div></div></td>
                <td class="z-listcell"><div>{_YEAR}10013522222A</div></td>
                <td class="z-listcell"><div>1T</div></td>
                <td class="z-listcell"><div>ALTA</div></td>
                <td class="z-listcell"><div>20/04/{_YEAR} 10:00:00</div></td>
                <td class="z-listcell"><button>Ver</button></td>
                <td class="z-listcell"><button>Ver</button></td>
              </tr>
            </div>
        """
        row = parse_listbox(html, modelo="130", ejercicio=_YEAR).rows[0]

        assert row.declaration_copy_link_text == "Ver"
        assert row.archive_link_text is None
        assert row.archive_cell_index is None

    def test_no_results_returns_empty_tuple(self) -> None:
        """Assert the AEAT 'no results' listbox shape parses to the empty tuple."""
        # Synthesise the no-results listbox shape inline.
        html = """
            <div class="z-listbox">
              <table class="z-listbox-body">
                <tr class="z-listitem">
                  <td class="z-listcell">
                    <div class="z-listcell-content">
                      No se han encontrado resultados para la consulta realizada.
                    </div>
                  </td>
                </tr>
              </table>
            </div>
        """
        rows = parse_listbox(html, modelo="130", ejercicio=_YEAR).rows
        assert rows == ()

    def test_missing_listbox_raises_parse_error(self) -> None:
        """Assert HTML without a listbox raises :exc:`SedeParseError`."""
        with pytest.raises(SedeParseError, match=r"listbox|missing|parse"):
            parse_listbox("<html><body>not a listbox</body></html>", modelo="100", ejercicio=_YEAR)

    def test_missing_listbox_is_tagged_external_shape_changed(self) -> None:
        """A page with no ``.z-listbox`` container is a portal-drift outcome, not a bare parse error."""
        with pytest.raises(SedeParseError) as exc_info:
            parse_listbox("<html><body>not a listbox</body></html>", modelo="100", ejercicio=_YEAR)
        assert exc_info.value.failure_mode == "external_shape_changed"
        assert exc_info.value.context is not None
        assert exc_info.value.context["modelo"] == "100"
        assert exc_info.value.context["ejercicio"] == _YEAR

    def test_missing_justificante_column_is_tagged_external_shape_changed(self) -> None:
        """AEAT dropping/renaming the justificante column is a portal-drift outcome."""
        html = """
            <div class="z-listbox">
              <div class="z-listheader">Tipo</div>
              <div class="z-listheader">Estado</div>
            </div>
        """
        with pytest.raises(SedeParseError) as exc_info:
            parse_listbox(html, modelo="303", ejercicio=_YEAR)
        assert exc_info.value.failure_mode == "external_shape_changed"
        assert exc_info.value.context is not None
        assert exc_info.value.context["modelo"] == "303"
        assert exc_info.value.context["ejercicio"] == _YEAR

    def test_malformed_timestamp_cell_is_refused_without_echoing_cell_text(self) -> None:
        """A shifted grid can put taxpayer text in the timestamp column; the refusal must not carry it."""
        leaked_cell = "X0001004S SINTETICO APELLIDO"
        html = f"""
            <div class="z-listbox">
              <tr class="z-listhead">
                <th class="z-listheader"><div>Desistir</div></th>
                <th class="z-listheader"><div>Tipo de solicitud</div></th>
                <th class="z-listheader"><div>Observaciones</div></th>
                <th class="z-listheader"><div>Expediente</div></th>
                <th class="z-listheader"><div>Periodo</div></th>
                <th class="z-listheader"><div>Estado</div></th>
                <th class="z-listheader"><div>Fecha y Hora de presentación</div></th>
                <th class="z-listheader"><div>Copia de la declaración</div></th>
                <th class="z-listheader"><div>Obtención de Justificante</div></th>
                <th class="z-listheader"><div>Descarga fichero presentado</div></th>
              </tr>
              <tr class="z-listitem">
                <td class="z-listcell"><div></div></td>
                <td class="z-listcell"><div></div></td>
                <td class="z-listcell"><div></div></td>
                <td class="z-listcell"><div>{_YEAR}10013599999Z</div></td>
                <td class="z-listcell"><div>1T</div></td>
                <td class="z-listcell"><div>ALTA</div></td>
                <td class="z-listcell"><div>{leaked_cell}</div></td>
                <td class="z-listcell"><button>Ver</button></td>
                <td class="z-listcell"><button>Ver</button></td>
                <td class="z-listcell"><button>Ver</button></td>
              </tr>
            </div>
        """
        with pytest.raises(SedeParseError) as exc_info:
            parse_listbox(html, modelo="130", ejercicio=_YEAR)
        assert _exception_chain_disclosures(exc_info.value, leaked_cell) == []


def _exception_chain_disclosures(error: BaseException, text: str) -> list[str]:
    """Every place ``text`` survives on ``error`` or anything reachable through its cause/context chain.

    Each exception is inspected through its rendered message, its ``args``, its
    structured ``context``, its ``translated_message`` and its ``__notes__``. A
    suppressed context (``raise ... from None``) is still walked, because the
    exception object keeps it.
    """
    disclosures: list[str] = []
    seen: set[int] = set()
    pending: list[BaseException] = [error]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        surfaces = {
            "str": str(current),
            "args": repr(current.args),
            "context": repr(getattr(current, "context", None)),
            "translated_message": repr(getattr(current, "translated_message", None)),
            "notes": repr(getattr(current, "__notes__", ())),
        }
        disclosures.extend(
            f"{type(current).__name__}.{surface}" for surface, rendered in surfaces.items() if text in rendered
        )
        pending.extend(link for link in (current.__cause__, current.__context__) if link is not None)
    return disclosures


_PLANTED_CELL = "Y0001007D SINTETICO NOMBRE"
_REDACTED_REFUSAL = "presented_at could not be parsed"


def _refusal_raised_from_none() -> SedeParseError:
    try:
        try:
            raise SedeValidationError(f"unexpected presented_at shape: {_PLANTED_CELL!r}")
        except SedeValidationError:
            raise SedeParseError(_REDACTED_REFUSAL) from None
    except SedeParseError as refusal:
        return refusal


def _refusal_raised_from_cause() -> SedeParseError:
    try:
        try:
            raise SedeValidationError(f"unexpected presented_at shape: {_PLANTED_CELL!r}")
        except SedeValidationError as cause:
            raise SedeParseError(_REDACTED_REFUSAL) from cause
    except SedeParseError as refusal:
        return refusal


def _refusal_with_planted_context() -> SedeParseError:
    return SedeParseError(_REDACTED_REFUSAL, context={"cell": _PLANTED_CELL})


def _refusal_with_planted_translated_message() -> SedeParseError:
    return SedeParseError(_REDACTED_REFUSAL, translated_message=_PLANTED_CELL)


def _refusal_with_planted_note() -> SedeParseError:
    refusal = SedeParseError(_REDACTED_REFUSAL)
    refusal.add_note(f"cell={_PLANTED_CELL}")
    return refusal


class TestExceptionChainDisclosure:
    """Prove the chain walk detects every leak shape a plausible refusal could keep."""

    @pytest.mark.parametrize(
        ("build_refusal", "expected_surface"),
        [
            (_refusal_raised_from_none, "SedeValidationError.str"),
            (_refusal_raised_from_cause, "SedeValidationError.str"),
            (_refusal_with_planted_context, "SedeParseError.context"),
            (_refusal_with_planted_translated_message, "SedeParseError.translated_message"),
            (_refusal_with_planted_note, "SedeParseError.notes"),
        ],
        ids=["from-none-context", "explicit-cause", "context", "translated-message", "note"],
    )
    def test_each_leak_shape_is_detected(
        self, build_refusal: Callable[[], SedeParseError], expected_surface: str
    ) -> None:
        refusal = build_refusal()
        assert isinstance(refusal, SedeParseError)
        assert expected_surface in _exception_chain_disclosures(refusal, _PLANTED_CELL)

    def test_a_redacted_refusal_discloses_nothing(self) -> None:
        refusal = SedeParseError(
            _REDACTED_REFUSAL,
            context={"modelo": "130", "ejercicio": _YEAR},
            translated_message="adapters.sede.errors.parse_failed",
        )
        refusal.add_note("column=presented_at")
        assert _exception_chain_disclosures(refusal, _PLANTED_CELL) == []


class TestParsePresentedAt:
    """The Spanish ``dd/mm/YYYY hh:mm:ss`` cell names a peninsular wall clock.

    The sede prints presentation times in peninsular official time without an
    offset (Ley 39/2015 art. 31), so the parsed instant is that reading
    converted from Europe/Madrid, not the printed digits stamped with UTC.
    """

    def test_canonical_shape(self) -> None:
        """A winter reading is one hour ahead of UTC (CET)."""
        result = parse_presented_at(f"01/02/{_YEAR} 19:15:34")
        assert result == datetime(_YEAR, 2, 1, 19, 15, 34, tzinfo=MADRID_TZ)
        assert result == datetime(_YEAR, 2, 1, 18, 15, 34, tzinfo=UTC)
        assert result.astimezone(MADRID_TZ).date() == date(_YEAR, 2, 1)

    def test_a_summer_reading_uses_the_summer_offset(self) -> None:
        """A CEST reading is two hours ahead of UTC."""
        result = parse_presented_at(f"20/07/{_YEAR} 19:15:34")
        assert result == datetime(_YEAR, 7, 20, 17, 15, 34, tzinfo=UTC)

    def test_a_late_evening_reading_keeps_its_spanish_civil_date(self) -> None:
        """The reading a filing-plazo comparison turns on.

        Stamping the printed digits with UTC put 23:30 peninsular time at
        23:30Z, which reads back as 01:30 on the NEXT Spanish day -- reporting
        a declaration presented on the last day of a filing window as presented
        the day after it closed.
        """
        result = parse_presented_at(f"20/04/{_YEAR} 23:30:00")
        assert result == datetime(_YEAR, 4, 20, 21, 30, 0, tzinfo=UTC)
        assert result.astimezone(MADRID_TZ).date() == date(_YEAR, 4, 20)

    def test_invalid_shape_raises_registered_validation_error(self) -> None:
        """Assert ISO-style timestamps are rejected with the registered sede error."""
        with pytest.raises(SedeValidationError, match=r"unexpected presented_at shape"):
            parse_presented_at(f"{_YEAR}-02-01 19:15:34")

    def test_partial_match_rejected(self) -> None:
        """Assert a date-only string (no time component) is rejected."""
        with pytest.raises(SedeValidationError, match=r"unexpected presented_at shape"):
            parse_presented_at(f"01/02/{_YEAR}")


def _combobox_html(label_text: str, labels: tuple[str, ...]) -> str:
    """Render one ZK-shaped combobox whose options record their own index when clicked."""
    items = "".join(
        f'<div class="z-comboitem-text" onclick="window.selectedIndex = {index}">{label}</div>'
        for index, label in enumerate(labels)
    )
    return f'<main><span>{label_text}</span><a class="z-combobox-button" href="#">abrir</a>{items}</main>'


class TestSearchOptionSelection:
    """Verify AEAT combobox selection picks the exact offered value and never another one."""

    @pytest.mark.asyncio
    async def test_unavailable_ejercicio_option_returns_false_without_selecting_another_year(
        self,
        tmp_path: Path,
    ) -> None:
        settings = Settings(cadrumo_storage_root=tmp_path)
        link_installed_browser(settings)
        profile = Profile(name="test-declarations")
        async with (
            shared_playwright_runtime() as playwright,
            opened_browser_page(playwright, settings, profile) as (page, _context),
        ):
            await page.set_content(
                f"""
                <main>
                  <span>Ejercicio (*)</span>
                  <a class="z-combobox-button" href="#">abrir</a>
                  <div class="z-comboitem-text" onclick="window.selectedYear = this.textContent.trim()">{_YEAR - 2}</div>
                  <div class="z-comboitem-text" onclick="window.selectedYear = this.textContent.trim()">{_YEAR - 1}</div>
                </main>
                """,
            )

            selected = await select_combobox_value(
                page,
                label_text="Ejercicio (*)",
                option_pattern=EJERCICIO_OPTION_RE,
                option_match=str(_YEAR),
            )
            selected_year = await page.evaluate("window.selectedYear ?? null")

        assert selected is False
        assert selected_year is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("label_text", "option_pattern", "option_match", "substring_needle", "labels", "expected_index", "lookalike"),
        [
            pytest.param(
                "Modelo (*)",
                MODELO_OPTION_RE,
                "303",
                "303 -",
                ("-- Seleccione --", "322 - IVA. GRUPO DE ENTIDADES. MODELO 303 - INDIVIDUAL", "303 - IVA"),
                2,
                1,
                id="description-naming-the-modelo-is-not-the-modelo",
            ),
            pytest.param(
                "Modelo (*)",
                MODELO_OPTION_RE,
                "30",
                "30 -",
                ("130 - IRPF. PAGO FRACCIONADO", "30 - SINTETICO"),
                1,
                0,
                id="shorter-code-never-matches-longer-code",
            ),
            pytest.param(
                "Ejercicio (*)",
                EJERCICIO_OPTION_RE,
                str(_YEAR),
                str(_YEAR),
                (f"ATF - ANEXO {_YEAR}", str(_YEAR - 1), str(_YEAR)),
                2,
                0,
                id="label-naming-the-year-is-not-the-year",
            ),
            pytest.param(
                "Modelo (*)",
                MODELO_OPTION_RE,
                "341",
                "341 -",
                ("322 - IVA. MODELO 341 - OTRO", "341 - DECLARACION", "341 - DECLARACION"),
                1,
                0,
                id="identical-duplicate-labels-collapse-to-the-first",
            ),
            pytest.param(
                "Modelo (*)",
                MODELO_OPTION_RE,
                "303",
                "303 -",
                ("322 - IVA. MODELO 303 - INDIVIDUAL",),
                None,
                0,
                id="absent-modelo-is-not-replaced-by-a-lookalike",
            ),
        ],
    )
    async def test_selection_picks_the_exact_parsed_option_not_a_substring_lookalike(
        self,
        tmp_path: Path,
        label_text: str,
        option_pattern: re.Pattern[str],
        option_match: str,
        substring_needle: str,
        labels: tuple[str, ...],
        expected_index: int | None,
        lookalike: int,
    ) -> None:
        settings = Settings(cadrumo_storage_root=tmp_path)
        link_installed_browser(settings)
        profile = Profile(name="test-declarations")
        async with (
            shared_playwright_runtime() as playwright,
            opened_browser_page(playwright, settings, profile) as (page, _context),
        ):
            await page.set_content(_combobox_html(label_text, labels))
            substring_pick = (
                await page.locator(".z-comboitem-text").filter(has_text=substring_needle).first.text_content()
            )
            selected = await select_combobox_value(
                page,
                label_text=label_text,
                option_pattern=option_pattern,
                option_match=option_match,
            )
            clicked_index = await page.evaluate("window.selectedIndex ?? null")

        assert substring_pick == labels[lookalike], "the fixture must place a lookalike the old substring match picks"
        assert selected is (expected_index is not None)
        assert clicked_index == expected_index

    @pytest.mark.asyncio
    async def test_distinct_labels_for_one_code_are_refused_without_a_click(self, tmp_path: Path) -> None:
        settings = Settings(cadrumo_storage_root=tmp_path)
        link_installed_browser(settings)
        profile = Profile(name="test-declarations")
        async with (
            shared_playwright_runtime() as playwright,
            opened_browser_page(playwright, settings, profile) as (page, _context),
        ):
            await page.set_content(_combobox_html("Modelo (*)", ("303 - IVA. AUTOLIQUIDACION", "303 - IVA. OTRA")))

            with pytest.raises(SedeParseError, match="refusing to guess"):
                await select_combobox_value(
                    page,
                    label_text="Modelo (*)",
                    option_pattern=MODELO_OPTION_RE,
                    option_match="303",
                )
            clicked_index = await page.evaluate("window.selectedIndex ?? null")

        assert clicked_index is None

    @pytest.mark.asyncio
    async def test_real_register_modelos_select_by_code_including_the_twice_listed_one(self, tmp_path: Path) -> None:
        labels = combobox_option_texts(aeat_sede_fixture("declaraciones-modelo-100-2022"))
        settings = Settings(cadrumo_storage_root=tmp_path)
        link_installed_browser(settings)
        profile = Profile(name="test-declarations")
        async with (
            shared_playwright_runtime() as playwright,
            opened_browser_page(playwright, settings, profile) as (page, _context),
        ):
            await page.set_content(_combobox_html("Modelo (*)", labels))

            for code in ("14A", "174", "303", "341"):
                selected = await select_combobox_value(
                    page,
                    label_text="Modelo (*)",
                    option_pattern=MODELO_OPTION_RE,
                    option_match=code,
                )
                clicked_index = await page.evaluate("window.selectedIndex ?? null")

                assert selected is True
                assert clicked_index == next(
                    index for index, label in enumerate(labels) if label.split("\xa0")[0] == code
                )


class TestExtractCsvFromUrl:
    """Verify cotejo-URL CSV extraction validates the AEAT shape strictly."""

    _COTEJO = f"{COTEJO_QUERY_URL}?CSV="

    def test_canonical_csv(self) -> None:
        """Assert a canonical 16-character CSV extracts cleanly."""
        assert extract_csv_from_url(f"{self._COTEJO}S3RASL6U73H49Y83") == "S3RASL6U73H49Y83"

    def test_missing_csv_param_raises(self) -> None:
        """Assert a URL without a CSV query parameter raises :exc:`SedeParseError`."""
        with pytest.raises(SedeParseError, match="missing CSV"):
            extract_csv_from_url(DECLARATIONS_LISTING_URL)

    def test_lowercase_csv_rejected(self) -> None:
        """Assert a lowercase CSV value is rejected (AEAT only emits uppercase)."""
        # AEAT only emits uppercase CSV; lowercase indicates a
        # malformed response or attacker-crafted URL.
        with pytest.raises(SedeParseError, match="does not match AEAT shape"):
            extract_csv_from_url(f"{self._COTEJO}lowercaseinvalid")

    def test_too_short_csv_rejected(self) -> None:
        """Assert a CSV shorter than the AEAT minimum is rejected."""
        with pytest.raises(SedeParseError, match="does not match AEAT shape"):
            extract_csv_from_url(f"{self._COTEJO}AB12")

    def test_maximum_length_csv_extracts(self) -> None:
        """The audited 32-character maximum remains a valid AEAT CSV."""
        assert extract_csv_from_url(f"{self._COTEJO}{'A' * 32}") == "A" * 32

    def test_csv_longer_than_the_maximum_is_rejected(self) -> None:
        """Assert a 33-character CSV is rejected rather than truncated."""
        with pytest.raises(SedeParseError, match="does not match AEAT shape"):
            extract_csv_from_url(f"{self._COTEJO}{'A' * 33}")

    def test_csv_with_special_chars_rejected(self) -> None:
        """Assert a CSV containing path-traversal characters is rejected."""
        with pytest.raises(SedeParseError, match="does not match AEAT shape"):
            extract_csv_from_url(f"{self._COTEJO}AAAA1234../../etc")

    def test_multiple_csv_values_rejected(self) -> None:
        """Assert multiple CSV query parameter values are rejected."""
        # AEAT never repeats the CSV parameter; multiple values
        # indicate a malformed response or an attacker-crafted URL.
        with pytest.raises(SedeParseError, match="2 CSV values"):
            extract_csv_from_url(f"{self._COTEJO}AAAA1234&CSV=BBBB5678")


class TestSubmittedFileContext:
    """Verify submitted files are bound to the declaration row context."""

    def test_period_mismatch_raises_parse_error(self) -> None:
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            snapshot = modelo_130_snapshot(operation=_authority_operation_for_test)
            resolved = resolve_export_layout(snapshot)
            parsed = parse_export_payload(resolved.layout, submitted_file_payload())
            declaration = ExpedientesDeclaration(
                modelo="130",
                ejercicio=snapshot.snapshot_ref.modelo_year,
                period=Period.from_year_and_code(snapshot.snapshot_ref.modelo_year, "2T"),
                expediente_id=f"{snapshot.snapshot_ref.modelo_year}10013522222A",
                estado="ALTA",
                presented_at=datetime(snapshot.snapshot_ref.modelo_year, 7, 1, 10, 0, 0, tzinfo=UTC),
                justificante_link_text="Ver",
                archive_link_text="Ver",
            )

            with pytest.raises(SedeParseError, match="does not match declaration"):
                verify_submitted_file_context(resolved.fields_by_id, parsed.fields, declaration=declaration)
