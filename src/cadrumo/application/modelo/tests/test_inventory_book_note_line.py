"""A Modelo 100 held back for a missing inventory book says which book, for which year, and where to keep it.

Reproduction: a self-employed filer in estimacion directa with ledger income and
expenses and no inventory book saw the whole declaration blocked by "the records
this figure depends on are not ready yet", which named no record. The inventory
resolver is right to hold the Anexo D rows back (a missing book is an unanswered
question, not a zero), so the fix is the note itself: it names the stock book and
the ejercicio, and the place in the ledger where the book is added or closed.

Real behaviour: the published Modelo 100 revision of every supported year that
authors the inventory rows, the real inventory resolver over an empty book store,
and the real editor read model and issue lines.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.aggregation import BindingSourceKind
from ....core.external_constants import SUPPORTED_OUTPUT_LANGUAGES, OutputLanguage
from ....core.i18n.render import tr
from ....core.modelo_work_progress_state import ModeloWorkProgressState
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import supported_exercises_with_projection
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.contribuyente.inventory.records import InventoryLedgerDocument
from ....domain.modelos.calculation_revision_sources import CalculationNoteFact, CalculationNoteSentence
from ...aggregation.inventory import InventorySourceResolver
from ...aggregation.source_mesh import CalculationSourceContext, CalculationSourceDiagnostic
from ...aggregation.tests.inventory_source_support import closed_no_stock_ledger
from ...aggregation.tests.withholding_filer_profile_support import published_work_profile_declaring_activities
from ..calculation_notes import note_fact_text
from ..work_form import build_modelo_work_form
from ..work_form_findings import ModeloFormAttention
from ..work_form_issue_lines import form_issue_lines
from ..work_review import ModeloWorkProgress, ModeloWorkReview, build_modelo_work_review_casillas

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_MODELO, _PERIOD = "100", "0A"
_WORK_UNIT = "d" * 64


class _Books:
    def __init__(self, document: InventoryLedgerDocument | None = None) -> None:
        self.document = document or InventoryLedgerDocument(ledgers=())

    def load(self) -> InventoryLedgerDocument:
        return self.document


def _inventory_years() -> tuple[int, ...]:
    """Every supported Modelo 100 exercise, projected one included, whose published revision holds the rows."""
    years = tuple(
        year
        for year in supported_exercises_with_projection(_MODELO)
        if any(
            binding.source is BindingSourceKind.INVENTORY
            for binding in published_snapshot(_MODELO, filing_year=year, period=_PERIOD).revision.bindings
        )
    )
    assert years, "the registry authors the Anexo D inventory rows for at least one supported year"
    return years


def _context(year: int) -> CalculationSourceContext:
    with bundled_indexed_authority().operation() as operation:
        return CalculationSourceContext(
            bucket_id="operator",
            modelo=_MODELO,
            filing_year=year,
            period=Period.from_year_and_code(year, _PERIOD),
            revision=published_snapshot(_MODELO, filing_year=year, period=_PERIOD).revision,
            profile=published_work_profile_declaring_activities(1),
            operation=operation,
        )


def _missing_book_note(year: int) -> CalculationSourceDiagnostic:
    (diagnostic,) = InventorySourceResolver(inventory_repository=_Books()).resolve(_context(year)).diagnostics
    return diagnostic


def _issue_line(operation: PinnedAuthorityOperation, year: int, diagnostic: CalculationSourceDiagnostic):
    snapshot = published_snapshot(_MODELO, filing_year=year, period=_PERIOD)
    rows = build_modelo_work_review_casillas(snapshot=snapshot, revision=None, operation=operation)
    review = ModeloWorkReview(
        bucket_id="13000000-0000-4000-8000-000000000215",
        modelo=_MODELO,
        filing_year=year,
        period=Period.from_year_and_code(year, _PERIOD),
        registry_revision_id=snapshot.revision.id,
        work_unit_id=_WORK_UNIT,
        calculation_revision_id=None,
        lifecycle_state=None,
        verification_outcome=None,
        progress=ModeloWorkProgress(state=ModeloWorkProgressState.UNDEFINED),
        casillas=rows,
        findings=(),
        blockers=(),
    )
    form = build_modelo_work_form(
        review=review,
        snapshot=snapshot,
        layout=operation.snapshot_form_layout(snapshot),
        revision=None,
        permitted_surface=None,
        entered_casilla_ids=frozenset(),
        overridden_binding_ids=frozenset(),
        language=OutputLanguage.ES,
        calculation_diagnostics=(diagnostic,),
        authority=operation,
    )
    (line,) = [line for line in form_issue_lines(form, OutputLanguage.ES) if line.from_calculation]
    return line


@pytest.mark.parametrize("year", _inventory_years())
def test_the_missing_book_note_names_the_stock_book_its_year_and_where_to_keep_it(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    diagnostic = _missing_book_note(year)

    assert diagnostic.reason == "source_domain_not_ready"
    assert diagnostic.fact == CalculationNoteFact.of(CalculationNoteSentence.INVENTORY_BOOK_MISSING, year=year)

    line = _issue_line(operation, year, diagnostic)

    assert line.level is ModeloFormAttention.BLOCKS
    assert f"libro de existencias de {year}" in line.message, line.message
    assert "Libro › Activos › Existencias" in line.message, line.message
    assert "cierre a cero" in line.message, line.message
    # The kind of note still explains it, after the record it names.
    assert line.detail == tr("application.modelo.calc_diagnostic.source_domain_not_ready.what", locale="es")


@pytest.mark.parametrize("language", SUPPORTED_OUTPUT_LANGUAGES)
def test_every_language_names_the_year_of_the_missing_book(language: str) -> None:
    for year in _inventory_years():
        fact = _missing_book_note(year).fact
        assert fact is not None
        text = note_fact_text(fact, locale=language)
        assert str(year) in text, text
        assert "{" not in text, text


def test_the_book_the_note_asks_for_closed_at_zero_answers_the_rows() -> None:
    """Following the remedy for a filer who held no stock clears the note and proves the rows zero."""
    for year in _inventory_years():
        result = InventorySourceResolver(
            inventory_repository=_Books(InventoryLedgerDocument(ledgers=(closed_no_stock_ledger(year),)))
        ).resolve(_context(year))

        assert result.diagnostics == (), year
        assert result.unresolved_binding_ids == (), year
        assert set(result.row_binding_values.values()) == {Decimal("0.00")}, year
