"""The offline modelo workbook a person receives reads in words, in their language.

The subject is the delivered ``.xlsx``: the application entry builds the plan from
the published authority, the real offline materializer writes it, and every
assertion reads the bytes back. Expected headings are written out per language
here rather than read from the catalogue the code resolves them from, so a key
that resolves to the wrong wording fails.
"""

from __future__ import annotations

import re
from io import BytesIO
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook
from openpyxl.workbook.workbook import Workbook

from .....application.storage.calc_sheets.engine import build_export_plan
from .....application.storage.calc_sheets.records import TabName
from .....application.storage.calc_sheets.workbook_export import (
    WorkbookSnapshotResolver,
    export_modelo_workbook,
    resolve_published_snapshot,
)
from .....core.config import override_settings
from .....core.period import Period
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.ids import ModeloId
from .....domain.calculations.registry.schema import RegistrySnapshot
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..calc_sheets_xlsx import materialize_export_plan

pytestmark = [pytest.mark.integration, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_YEAR = filing_year_envelope().horizon
_PERIOD = "1T"

_HEADINGS: dict[str, dict[TabName, tuple[str, ...]]] = {
    "es": {
        TabName.ENTRADAS: ("Origen", "Casilla", "Concepto", "Valor"),
        TabName.CALCULOS: ("Origen", "Casilla", "Concepto", "Valor"),
        TabName.PROVENANCE: ("Concepto", "Normativa", "Fuente oficial"),
        TabName.EVIDENCIA: (
            "Concepto",
            "Importe",
            "Moneda",
            "Base imponible",
            "Tipo de IVA",
            "Cuota de IVA",
            "Contraparte",
            "Cambio a euros",
            "Importe en euros",
            "Valor declarado",
            "Normativa",
            "Fuente oficial",
            "Origen del dato",
            "Explicación",
        ),
    },
    "en": {
        TabName.ENTRADAS: ("Source", "Casilla", "Concept", "Value"),
        TabName.CALCULOS: ("Source", "Casilla", "Concept", "Value"),
        TabName.PROVENANCE: ("Concept", "Legal basis", "Official source"),
        TabName.EVIDENCIA: (
            "Concept",
            "Amount",
            "Currency",
            "Taxable base",
            "IVA rate",
            "IVA amount",
            "Counterparty",
            "Exchange rate to euros",
            "Amount in euros",
            "Declared value",
            "Legal basis",
            "Official source",
            "Where the value comes from",
            "Explanation",
        ),
    },
}
_WORKING_DOCUMENT = {
    "es": "Documento de trabajo. No acredita la presentación de una declaración.",
    "en": "Working document. It does not prove that a return was filed.",
}
_INPUT_ORIGIN = {"es": "Dato de entrada", "en": "Input value"}
_ENGLISH_ONLY = ("Transaction ID", "Attachment IDs", "Document link IDs", "Snapshot fingerprint", "Registry SHA")


def _snapshot_resolver(operation: PinnedAuthorityOperation) -> WorkbookSnapshotResolver:
    def resolve(modelo: ModeloId, period: Period) -> RegistrySnapshot:
        return resolve_published_snapshot(modelo, period, operation=operation)

    return resolve


def _export(modelo: str, language: str, operation: PinnedAuthorityOperation) -> bytes:
    with override_settings(cadrumo_output_language=language):
        return export_modelo_workbook(
            modelo=modelo,
            period=Period.from_year_and_code(_YEAR, _PERIOD),
            materializer=materialize_export_plan,
            snapshot_resolver=_snapshot_resolver(operation),
            authority=operation,
        ).payload


def _row(book: Workbook, tab: TabName, row: int) -> tuple[object, ...]:
    values = next(book[tab.value].iter_rows(min_row=row, max_row=row, values_only=True))
    return tuple(value for value in values if value not in (None, ""))


def _texts(book: Workbook) -> list[str]:
    return [
        value
        for sheet in book.worksheets
        for row in sheet.iter_rows(values_only=True)
        for value in row
        if isinstance(value, str) and not value.startswith("=")
    ]


@pytest.mark.parametrize("language", ["es", "en"])
@pytest.mark.parametrize("modelo", ["130", "303"])
def test_delivered_workbook_headings_are_words_in_the_operator_language(
    modelo: str, language: str, operation: PinnedAuthorityOperation
) -> None:
    book = load_workbook(BytesIO(_export(modelo, language, operation)))

    for tab, expected in _HEADINGS[language].items():
        assert _row(book, tab, 1) == expected, tab
    assert _row(book, TabName.GUIDE, 3) == (_WORKING_DOCUMENT[language],)
    assert _row(book, TabName.ENTRADAS, 2)[0] == _INPUT_ORIGIN[language]


@pytest.mark.parametrize("modelo", ["130", "303"])
def test_delivered_workbook_carries_no_identifier_digest_or_engine_stamp(
    modelo: str, operation: PinnedAuthorityOperation
) -> None:
    snapshot = resolve_published_snapshot(modelo, Period.from_year_and_code(_YEAR, _PERIOD), operation=operation)
    engine_plan = build_export_plan(snapshot, authority=operation)
    internal = (
        {binding.id for binding in snapshot.revision.bindings}
        | {parameter.id for parameter in snapshot.revision.parameters}
        | {formula.id for formula in snapshot.revision.formulas}
    )
    payload = _export(modelo, "es", operation)
    book = load_workbook(BytesIO(payload))
    texts = _texts(book)

    with ZipFile(BytesIO(payload)) as archive:
        assert "docProps/custom.xml" not in archive.namelist()
        xml = "\n".join(archive.read(name).decode("utf-8") for name in archive.namelist() if name.endswith(".xml"))
    assert "cadrumo_" not in xml
    assert engine_plan.metadata.registry_sha not in xml
    assert engine_plan.metadata.engine_version not in xml
    assert not [text for text in texts if re.search(r"\b[0-9a-f]{16,64}\b", text)]
    assert not [text for text in texts if any(token in text for token in _ENGLISH_ONLY)]
    assert not [text for text in texts if text in internal]
    # The casilla column names the AEAT box printed on the form, never an internal casilla key.
    boxes = [
        str(cell.value)
        for tab in (TabName.ENTRADAS, TabName.CALCULOS)
        for cell in book[tab.value]["B"][1:]
        if cell.value not in (None, "")
    ]
    assert boxes
    assert not [box for box in boxes if "-" in box or "_" in box]
