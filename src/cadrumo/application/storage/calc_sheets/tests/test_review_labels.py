"""Required review copy resolves in one locale or refuses missing wording."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

from .....core.external_constants import OutputLanguage
from .....core.i18n.render import MissingTranslationError, override_locales_root
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....export.review_snapshot import CalculationReviewSelection, ReviewSnapshotContent, seal_review_snapshot
from ..records import TabName
from ..review_labels import REVIEW_LABEL_KEYS, ReviewWorkbookLabels
from ..review_workbook import build_review_workbook
from .review_fixture import review_snapshot

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.mark.parametrize(
    ("locale", "text"),
    (
        (OutputLanguage.EN, "Your review notes"),
        (OutputLanguage.ES, "Tus notas de revisión"),
        (OutputLanguage.CA, "Les teves notes de revisió"),
        (OutputLanguage.HU, "Áttekintési jegyzeteid"),
    ),
)
def test_label_uses_exact_selected_catalogue(locale: OutputLanguage, text: str, tmp_path: Path) -> None:
    (tmp_path / f"{locale.value}.yml").write_text(
        "application:\n  storage:\n    calc_sheets:\n      review:\n        labels:\n          review: '"
        + text
        + "'\n",
        encoding="utf-8",
    )
    with override_locales_root(tmp_path):
        assert ReviewWorkbookLabels(locale)("review") == text


@pytest.mark.parametrize("raw_value", ("null", "''", "'application.storage.calc_sheets.review.labels.review'"))
def test_missing_blank_and_key_echo_copy_refuse_instead_of_humanising(raw_value: str, tmp_path: Path) -> None:
    (tmp_path / "es.yml").write_text(
        "application:\n  storage:\n    calc_sheets:\n      review:\n        labels:\n          review: "
        + raw_value
        + "\n",
        encoding="utf-8",
    )
    with override_locales_root(tmp_path), pytest.raises(MissingTranslationError):
        ReviewWorkbookLabels(OutputLanguage.ES)("review")


def test_absent_key_refuses_even_with_another_locale_authored(tmp_path: Path) -> None:
    (tmp_path / "es.yml").write_text("application: {}\n", encoding="utf-8")
    (tmp_path / "en.yml").write_text(
        "application:\n  storage:\n    calc_sheets:\n      review:\n        labels:\n          review: 'Your review notes'\n",
        encoding="utf-8",
    )
    with override_locales_root(tmp_path), pytest.raises(MissingTranslationError):
        ReviewWorkbookLabels(OutputLanguage.ES)("review")


def test_unknown_semantic_label_is_not_a_dynamic_catalogue_route() -> None:
    with pytest.raises(KeyError):
        ReviewWorkbookLabels(OutputLanguage.EN)("arbitrary_key")


@pytest.mark.parametrize("locale", tuple(OutputLanguage))
def test_all_required_review_labels_are_authored_in_packaged_catalogue(locale: OutputLanguage) -> None:
    """The real installed catalogue must resolve every consumer-declared label."""
    labels = ReviewWorkbookLabels(locale)
    for semantic_key, catalogue_key in REVIEW_LABEL_KEYS.items():
        rendered = labels(semantic_key)
        assert rendered.strip()
        assert rendered != catalogue_key
        assert not rendered.startswith("application.storage.calc_sheets.review.")


@pytest.mark.parametrize(
    ("locale", "overview", "review", "missing"),
    (
        (OutputLanguage.EN, "Review overview", "Your review notes", "File missing"),
        (
            OutputLanguage.ES,
            "Resumen de la revisión",
            "Tus notas de revisión",
            "Archivo ausente",
        ),
        (
            OutputLanguage.CA,
            "Resum de la revisió",
            "Les teves notes de revisió",
            "Fitxer absent",
        ),
        (
            OutputLanguage.HU,
            "Az áttekintés összefoglalója",
            "Áttekintési jegyzeteid",
            "A fájl hiányzik",
        ),
    ),
)
@pytest.mark.parametrize("ledger_only", (False, True))
def test_packaged_catalogues_render_real_calculation_and_ledger_plans(
    locale: OutputLanguage,
    overview: str,
    review: str,
    missing: str,
    ledger_only: bool,
    operation: PinnedAuthorityOperation,
) -> None:
    """Resolve real product copy and preserve the independently captured baseline."""
    labels = ReviewWorkbookLabels(locale)
    plan = build_review_workbook(
        review_snapshot(ledger_only=ledger_only),
        publication_id=UUID(int=2),
        exported_at=datetime(2026, 10, 5, tzinfo=UTC),
        label=labels,
        language=OutputLanguage.ES,
        authority=operation,
    )
    cells = {cell.address.qualified(): cell.value for cell in plan.value_cells}
    if ledger_only:
        assert plan.metadata.title == labels("ledger")
    else:
        # The modelo and period are named in words, as the calculation report names them.
        selection = review_snapshot().selection
        assert isinstance(selection, CalculationReviewSelection)
        year = selection.filing_year
        assert plan.metadata.title == (
            f"Modelo 303 · IVA. Autoliquidación (trimestral) · 1.er trimestre {year} · " + labels("not_captured")
        )
    assert cells["'Guía'!A1"] == overview
    # The guide opens with the export time; it states no review quality of its own.
    assert cells["'Guía'!A5"] == labels("exported_at")
    assert cells["'Entradas'!A1"] == review
    assert cells["'Entradas'!B5"] is None
    assert cells["'Evidencia'!E5"] == missing
    assert cells["'Detalle'!D5"] == '=IMPORTXML("https://example.invalid", "x")'
    # A value the movement does not state is a blank cell, as in every export.
    assert cells.get("'Detalle'!B5") is None
    assert not plan.formula_cells
    assert not plan.protected_ranges
    if ledger_only:
        assert TabName.CALCULOS not in plan.tabs
        assert cells["'Detalle'!W5"] == labels("unattributed")
    else:
        assert cells["'Cálculos'!B5"] == "29"
        assert cells["'Cálculos'!D5"] == Decimal("25.20")
        assert cells["'Detalle'!W5"] == labels("casilla") + " 29"
    visible = " ".join(str(cell.value) for cell in plan.value_cells)
    for identifier in ("a" * 12, "b" * 12, "c" * 12, "d" * 12, "e" * 12, "f" * 12, "1" * 12, "law", "official-source"):
        assert identifier not in visible


def test_spanish_review_says_stored_tokens_by_the_ledger_grid_words(operation: PinnedAuthorityOperation) -> None:
    """Direction, classification, IVA category and lifecycle read as the grid shows them, never as tokens."""
    snapshot = review_snapshot()
    original = snapshot.ledger_rows[0]
    row = type(original).model_validate(
        {
            **original.model_dump(),
            "direction": "OUTGOING",
            "business_classification": "BUSINESS",
            "iva_category": "domestic_general",
            "deduction_fact_kind": "domestic_current",
            "lifecycle_state": "ACTIVE",
            "description": "Material de oficina",
        }
    )
    content = ReviewSnapshotContent.model_validate(
        {**snapshot.model_dump(exclude={"snapshot_digest"}), "ledger_rows": (row,)}
    )
    labels = ReviewWorkbookLabels(OutputLanguage.ES)
    plan = build_review_workbook(
        seal_review_snapshot(content),
        publication_id=UUID(int=2),
        exported_at=datetime.fromtimestamp(1_780_000_000, UTC),
        label=labels,
        language=OutputLanguage.ES,
        authority=operation,
    )
    headers = {
        cell.address.column: cell.value
        for cell in plan.value_cells
        if cell.address.qualified().startswith("'Detalle'!") and cell.address.row == 4
    }
    values = {
        headers[cell.address.column]: cell.value
        for cell in plan.value_cells
        if cell.address.qualified().startswith("'Detalle'!") and cell.address.row == 5
    }
    assert values["Entrada o salida"] == "Salida"
    assert values["Clasificación empresarial"] == "Empresarial"
    assert values["Categoría de IVA"] == "Tipo general"
    assert values["Tipo de dato de deducción"] == "Operaciones interiores corrientes"
    assert values["Estado"] == "Activo"
    assert values["Descripción"] == "Material de oficina"
    assert values["Resultados guardados"] == "Casilla 29"
    guide = [cell.value for cell in plan.value_cells if cell.address.qualified().startswith("'Guía'!")]
    assert labels("finding_other") in guide
    assert not any(isinstance(value, str) and value.startswith("missing_payload") for value in guide)
