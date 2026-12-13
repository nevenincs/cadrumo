"""Tests for the bulk CSV/XLSX invoice import application service.

:func:`~application.invoices.import_invoices_from_rows` delegates every row's
write to :func:`~application.invoices.create_catalogue_invoice` -- the sole
sanctioned :class:`~domain.invoices.Invoice` writer
(``aeat-architecture-boundaries``) -- and never persists a row
itself. These tests exercise its parsing and partial-success policy through
the application-owned :class:`~application.invoices.catalogue_creation_ports.CatalogueCreationPorts`
fake. Encrypted catalogue integration lives in the profile-adapter test seam.

See Also:
    :class:`~application.invoices.BulkInvoiceImportRow`
        Typed per-row boundary the tests validate before persistence.
    :func:`~application.invoices.read_bulk_invoice_import_rows`
        CSV/XLSX reader whose extension and column validation are covered here.
    :func:`~entrypoints.cli._ledger_business_invoice_cli.catalogue_import`
        CLI wrapper that feeds operator files into this application service.
"""

from __future__ import annotations

import zipfile
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import Workbook
from pydantic import ValidationError

from ....core.hashing import sha256_hex
from ....domain.buckets.event import BucketEvent
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.invoices.errors import InvoiceValidationError
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import InvoiceKind
from ....domain.transactions.raw_transaction import SourceFormat
from ....tests.xls_fixtures import XlsFormula, xls_workbook_bytes
from .. import bulk_import
from ..bulk_import import (
    BulkInvoiceImportRow,
    import_invoices_from_rows,
    read_bulk_invoice_import_source,
    read_protected_invoice_workbook,
)
from ..catalogue_creation import create_catalogue_invoice
from ..catalogue_creation_ports import CatalogueCreationPorts
from .catalogue_creation_fakes import in_memory_catalogue_creation_ports

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_BUCKET_ID = "29292929-2929-4292-8292-292929292929"
_CIF = "B00010157"


@contextmanager
def _in_memory_ports() -> Generator[CatalogueCreationPorts]:
    yield in_memory_catalogue_creation_ports()


def _csv_source(text: str, tmp_path: Path):
    """Read *text* through the real reader, so tests exercise the production path."""
    csv_path = tmp_path / "bulk.csv"
    csv_path.write_text(text, encoding="utf-8")
    return read_bulk_invoice_import_source(csv_path)


def test_bulk_invoice_row_model_requires_all_mandatory_fields() -> None:
    """The typed row model enforces every required field via pydantic, not a bare dict."""
    with pytest.raises(ValidationError):
        BulkInvoiceImportRow.model_validate({})


def test_import_invoices_from_rows_refuses_malformed_row_names_field(
    tmp_path: Path, authority_operation: object
) -> None:
    """A malformed row (bad date) is refused naming its row number and field; valid rows still import."""
    del authority_operation
    with _in_memory_ports() as ports:
        rows = _csv_source(
            "counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,iva_rate\n"
            f"{_CIF},Papeleria Sol SL,BULK-C-001,2026-05-01,100.00,21\n"
            f"{_CIF},Papeleria Sol SL,BULK-C-002,not-a-date,50.00,10\n",
            tmp_path,
        )
        with bundled_indexed_authority().operation() as operation:
            result = import_invoices_from_rows(
                rows,
                bucket_id=_BUCKET_ID,
                kind=InvoiceKind.RECEIVED,
                declared_country="ES",
                ports=ports,
                operation=operation,
            )

        assert result.created == 1
        assert len(result.refused) == 1
        failure = result.refused[0]
        assert failure.row_number == 3
        assert failure.field == "invoice_date"


def test_import_invoices_from_rows_refuses_unsupported_iva_rate(tmp_path: Path) -> None:
    """An IVA percentage outside the closed slot taxonomy refuses that row, not the whole batch."""
    with _in_memory_ports() as ports:
        rows = _csv_source(
            "counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,iva_rate\n"
            f"{_CIF},Papeleria Sol SL,BULK-D-001,2026-05-01,100.00,13\n",
            tmp_path,
        )
        with bundled_indexed_authority().operation() as operation:
            result = import_invoices_from_rows(
                rows,
                bucket_id=_BUCKET_ID,
                kind=InvoiceKind.RECEIVED,
                declared_country="ES",
                ports=ports,
                operation=operation,
            )
        assert result.created == 0
        assert len(result.refused) == 1
        assert result.refused[0].field == "invoice"


def test_import_refuses_the_spanish_thousands_amount_instead_of_reading_it_as_cents(tmp_path: Path) -> None:
    """``1.234`` written by a gestor must refuse, not silently become one euro twenty-three.

    This is the shape a bare ``Decimal`` reads without complaint, because
    ``1.234`` is legal syntax for a different number. A gestor writing Spanish
    means one thousand two hundred and thirty-four euros; the old parser
    stored ``Decimal('1.234')`` and the invoice reached Modelo 303/390 a
    thousandfold light, as a wrong number rather than as any kind of failure.

    The row is refused naming its own field so the operator fixes the source.
    Reinterpreting it as ``1234`` is deliberately NOT the behaviour: the same
    text is a valid fractional amount under the grammar the file might
    equally be written in, and guessing between them would trade a loud
    refusal for a quiet reinterpretation of somebody's tax base.
    """
    with _in_memory_ports() as ports:
        rows = _csv_source(
            "counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,iva_rate\n"
            f"{_CIF},Papeleria Sol SL,BULK-ES-001,2026-05-01,1.234,21\n",
            tmp_path,
        )
        with bundled_indexed_authority().operation() as operation:
            result = import_invoices_from_rows(
                rows,
                bucket_id=_BUCKET_ID,
                kind=InvoiceKind.RECEIVED,
                declared_country="ES",
                ports=ports,
                operation=operation,
            )

        assert result.created == 0
        assert len(result.refused) == 1
        assert result.refused[0].field == "taxable_base"


@pytest.mark.parametrize(
    "taxable_base",
    (
        pytest.param("1.234,56", id="grouped-with-comma-decimal"),
        pytest.param("1234,56", id="bare-comma-decimal"),
        pytest.param("1.234", id="dot-grouped-thousands"),
    ),
)
def test_import_refuses_every_spanish_amount_grammar(taxable_base: str, tmp_path: Path) -> None:
    """No Spanish-written amount is silently accepted under the euro grammar.

    The three spellings a Spanish spreadsheet actually produces are asserted
    together because only one of them ever misbehaved: the comma forms always
    raised, and testing those alone would have proved nothing about the one
    that did not. That asymmetry is exactly how the defect shipped.
    """
    with _in_memory_ports() as ports:
        rows = _csv_source(
            "counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,iva_rate\n"
            f'{_CIF},Papeleria Sol SL,BULK-ES-002,2026-05-01,"{taxable_base}",21\n',
            tmp_path,
        )
        with bundled_indexed_authority().operation() as operation:
            result = import_invoices_from_rows(
                rows,
                bucket_id=_BUCKET_ID,
                kind=InvoiceKind.RECEIVED,
                declared_country="ES",
                ports=ports,
                operation=operation,
            )

        assert result.created == 0
        assert [failure.field for failure in result.refused] == ["taxable_base"]


def test_the_amount_refusal_teaches_the_grammar_it_wants(tmp_path: Path) -> None:
    """The refusal names the accepted form, not just that the value was rejected.

    An operator who typed ``1.234`` meaning one thousand two hundred and
    thirty-four euros has not made a typo — they wrote their own language
    correctly into a field that wanted a different grammar. Telling them only
    that the value is invalid leaves them to guess which of the two readings
    the field disagreed with, and the likeliest guess is that the amount is
    wrong rather than the notation.
    """
    with _in_memory_ports() as ports:
        rows = _csv_source(
            "counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,iva_rate\n"
            f"{_CIF},Papeleria Sol SL,BULK-ES-005,2026-05-01,1.234,21\n",
            tmp_path,
        )
        with bundled_indexed_authority().operation() as operation:
            result = import_invoices_from_rows(
                rows,
                bucket_id=_BUCKET_ID,
                kind=InvoiceKind.RECEIVED,
                declared_country="ES",
                ports=ports,
                operation=operation,
            )

        reason = result.refused[0].reason
        assert "1234.56" in reason, "the refusal must show a correctly-written amount"
        assert "decimal separator" in reason
        assert "1.234" in reason, "the refusal must echo what the operator actually wrote"


@pytest.mark.usefixtures("authority_operation")
def test_import_still_accepts_the_canonical_euro_amount(tmp_path: Path) -> None:
    """The refusal above is specific: a canonical dot-decimal amount still imports.

    Without this, a parser that refused every amount would pass the Spanish
    tests while breaking every real import.
    """
    with _in_memory_ports() as ports:
        rows = _csv_source(
            "counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,iva_rate\n"
            f"{_CIF},Papeleria Sol SL,BULK-ES-003,2026-05-01,1234.56,21\n",
            tmp_path,
        )
        with bundled_indexed_authority().operation() as operation:
            result = import_invoices_from_rows(
                rows,
                bucket_id=_BUCKET_ID,
                kind=InvoiceKind.RECEIVED,
                declared_country="ES",
                ports=ports,
                operation=operation,
            )

        assert result.refused == ()
        assert result.created == 1


def test_bulk_import_attaches_canonical_source_provenance_to_accepted_invoice(
    tmp_path: Path,
    authority_operation: object,
) -> None:
    """Accepted rows retain basename, file digest, and their one-based row only."""
    del authority_operation
    csv_path = tmp_path / "nested" / "invoices.csv"
    csv_path.parent.mkdir()
    csv_path.write_text(
        "counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,iva_rate\n"
        f"{_CIF},Papeleria Sol SL,BULK-PROV-001,2026-05-01,100.00,21\n",
        encoding="utf-8",
    )

    source = read_bulk_invoice_import_source(csv_path)
    source_provenance = source.rows[0].provenance
    assert source_provenance is not None
    assert source_provenance.source_path == Path("invoices.csv")
    assert source_provenance.source_sha256 == sha256_hex(csv_path.read_bytes())
    assert source_provenance.source_row_index == 2

    with _in_memory_ports() as ports:
        with bundled_indexed_authority().operation() as operation:
            result = import_invoices_from_rows(
                source,
                bucket_id=_BUCKET_ID,
                kind=InvoiceKind.RECEIVED,
                declared_country="ES",
                ports=ports,
                operation=operation,
            )
        assert result.created == 1
        invoice = next(iter(ports.invoice_repository.load().invoices.values()))

    assert invoice.provenance == source_provenance
    provenance_payload = invoice.provenance.model_dump(mode="json") if invoice.provenance else {}
    assert set(provenance_payload) == {
        "source_path",
        "source_sha256",
        "source_row_index",
        "source_format",
        "ingested_at",
        "provider_name",
    }
    assert str(tmp_path) not in str(provenance_payload)
    assert "raw_fields" not in provenance_payload


def test_bulk_import_without_source_identity_keeps_manual_invoice_provenance_empty(
    tmp_path: Path,
    authority_operation: object,
) -> None:
    """Source rows assembled by callers remain valid and do not invent provenance."""
    del authority_operation
    source = _csv_source(
        "counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,iva_rate\n"
        f"{_CIF},Papeleria Sol SL,BULK-PROV-002,2026-05-01,100.00,21\n",
        tmp_path,
    )
    source = source.model_copy(
        update={
            "rows": tuple(row.model_copy(update={"provenance": None}) for row in source.rows),
        },
    )

    with _in_memory_ports() as ports:
        with bundled_indexed_authority().operation() as operation:
            result = import_invoices_from_rows(
                source,
                bucket_id=_BUCKET_ID,
                kind=InvoiceKind.RECEIVED,
                declared_country="ES",
                ports=ports,
                operation=operation,
            )
        assert result.created == 1
        invoice = next(iter(ports.invoice_repository.load().invoices.values()))

    assert invoice.provenance is None


@pytest.mark.usefixtures("authority_operation")
def test_import_keeps_an_already_numeric_workbook_cell_unjudged(tmp_path: Path) -> None:
    """A numeric XLSX cell carries the workbook's representation, not the operator's grammar.

    The euro-grammar cap applies to text a person wrote. A spreadsheet
    formula can yield a float with more precision than a euro carries, and
    that precision is the workbook's doing; holding it to the typed-text
    grammar would refuse rows that never passed through anyone's keyboard.
    """
    xlsx_path = tmp_path / "invoices.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(
        ["counterparty_nif", "counterparty_name", "invoice_number", "invoice_date", "taxable_base", "iva_rate"],
    )
    sheet.append([_CIF, "Papeleria Sol SL", "BULK-ES-004", "2026-05-01", 1000 / 3, 21])
    workbook.save(xlsx_path)

    with _in_memory_ports() as ports:
        rows = read_bulk_invoice_import_source(xlsx_path)
        with bundled_indexed_authority().operation() as operation:
            result = import_invoices_from_rows(
                rows,
                bucket_id=_BUCKET_ID,
                kind=InvoiceKind.RECEIVED,
                declared_country="ES",
                ports=ports,
                operation=operation,
            )

        assert result.refused == ()
        assert result.created == 1


def test_read_bulk_invoice_import_rows_reads_csv_and_xlsx_identically(tmp_path: Path) -> None:
    """The delimited and XLSX readers yield the same row content and identity."""
    csv_path = tmp_path / "invoices.csv"
    csv_path.write_text(
        "counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,iva_rate\n"
        f"{_CIF},Papeleria Sol SL,BULK-E-001,2026-05-01,100.00,21\n",
        encoding="utf-8",
    )
    xlsx_path = tmp_path / "invoices.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(
        ["counterparty_nif", "counterparty_name", "invoice_number", "invoice_date", "taxable_base", "iva_rate"],
    )
    sheet.append([_CIF, "Papeleria Sol SL", "BULK-E-001", "2026-05-01", 100.00, 21])
    workbook.save(xlsx_path)
    tsv_path = tmp_path / "invoices.tsv"
    tsv_path.write_text(
        "counterparty_nif\tcounterparty_name\tinvoice_number\tinvoice_date\ttaxable_base\tiva_rate\n"
        f"{_CIF}\tPapeleria Sol SL\tBULK-E-001\t2026-05-01\t100.00\t21\n",
        encoding="utf-8",
    )

    csv_source = read_bulk_invoice_import_source(csv_path)
    xlsx_source = read_bulk_invoice_import_source(xlsx_path)
    tsv_source = read_bulk_invoice_import_source(tsv_path)

    assert len(csv_source.rows) == 1
    assert len(xlsx_source.rows) == 1
    csv_values = csv_source.rows[0].values
    xlsx_values = xlsx_source.rows[0].values
    assert csv_values["invoice_number"] == xlsx_values["invoice_number"] == "BULK-E-001"
    # The two readers legitimately hand back different CELL types for the same
    # figure -- csv yields the text "100.00", openpyxl yields the number 100 --
    # and the claim here is that the VALUES agree regardless. Narrowed to what
    # Decimal accepts rather than to one type, so the comparison stays the
    # cross-format one and does not quietly become a type assertion.
    csv_base, xlsx_base = csv_values["taxable_base"], xlsx_values["taxable_base"]
    assert isinstance(csv_base, str | int | float | Decimal)
    assert isinstance(xlsx_base, str | int | float | Decimal)
    assert Decimal(csv_base) == Decimal(xlsx_base)

    csv_provenance = csv_source.rows[0].provenance
    xlsx_provenance = xlsx_source.rows[0].provenance
    tsv_provenance = tsv_source.rows[0].provenance
    assert csv_provenance is not None
    assert xlsx_provenance is not None
    assert tsv_provenance is not None
    assert csv_provenance.source_path == Path("invoices.csv")
    assert xlsx_provenance.source_path == Path("invoices.xlsx")
    assert tsv_provenance.source_path == Path("invoices.tsv")
    assert csv_provenance.source_sha256 == sha256_hex(csv_path.read_bytes())
    assert xlsx_provenance.source_sha256 == sha256_hex(xlsx_path.read_bytes())
    assert tsv_provenance.source_sha256 == sha256_hex(tsv_path.read_bytes())
    assert csv_provenance.source_row_index == xlsx_provenance.source_row_index == 2
    assert tsv_provenance.source_row_index == 2
    assert csv_provenance.source_format is SourceFormat.CSV
    assert xlsx_provenance.source_format is SourceFormat.XLSX
    assert tsv_provenance.source_format is SourceFormat.CSV


def _protected_workbook_bytes(*rows: list[object]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(
        ["counterparty_nif", "counterparty_name", "invoice_number", "invoice_date", "taxable_base", "iva_rate"]
    )
    for row in rows:
        sheet.append(row)
    with BytesIO() as data:
        workbook.save(data)
        return data.getvalue()


@pytest.mark.usefixtures("authority_operation")
def test_protected_workbook_applies_same_dates_amounts_and_duplicate_identity(tmp_path: Path) -> None:
    year = filing_year_envelope().horizon
    data = _protected_workbook_bytes(
        [_CIF, "Synthetic supplier", "SYN-ONE", date(year, 5, 1), 123.45, 21],
        [_CIF, "Synthetic supplier", "SYN-TWO", "SYNTHETIC-PRIVATE-DATE", 50, 21],
        [_CIF, "Synthetic supplier", "SYN-THREE", date(year, 5, 2), "1.234", 21],
        [_CIF, "Synthetic supplier", "SYN-FOUR", datetime(year, 5, 1, 12, 0), 50, 21],
    )
    digest = sha256_hex(data)
    source = read_protected_invoice_workbook(bytearray(data), expected_sha256=digest, operator_roles={}, preview=False)
    path = tmp_path / "same-book.xlsx"
    path.write_bytes(data)
    file_source = read_bulk_invoice_import_source(path)
    assert source.source_sha256 == file_source.source_sha256 == digest
    assert [row.values for row in source.rows] == [row.values for row in file_source.rows]

    with _in_memory_ports() as ports:
        with bundled_indexed_authority().operation() as operation:
            result = import_invoices_from_rows(
                source,
                bucket_id=_BUCKET_ID,
                kind=InvoiceKind.RECEIVED,
                declared_country="ES",
                ports=ports,
                protected=True,
                operation=operation,
            )
        assert result.created == 1
        assert [(row.row_number, row.field) for row in result.refused] == [
            (3, "invoice_date"),
            (4, "taxable_base"),
            (5, "invoice_date"),
        ]
        assert "SYNTHETIC-PRIVATE-DATE" not in result.model_dump_json()
        with bundled_indexed_authority().operation() as operation:
            file_result = import_invoices_from_rows(
                file_source,
                bucket_id=_BUCKET_ID,
                kind=InvoiceKind.RECEIVED,
                declared_country="ES",
                ports=ports,
                operation=operation,
            )
        assert file_result.created == 0
        assert file_result.skipped_duplicate == 1


@pytest.mark.usefixtures("authority_operation")
def test_protected_workbook_continues_after_a_concurrent_duplicate(monkeypatch: pytest.MonkeyPatch) -> None:
    issued_on = date(filing_year_envelope().horizon, 5, 1)
    raced_row: list[object] = [_CIF, "Synthetic supplier", "RACE-DUPLICATE", issued_on, 50, 21]
    data = _protected_workbook_bytes(
        [_CIF, "Synthetic supplier", "RACE-FIRST", issued_on, 100, 21],
        raced_row,
        [_CIF, "Synthetic supplier", "RACE-INVALID", "bad date", 50, 21],
        raced_row,
        [_CIF, "Synthetic supplier", "RACE-LAST", issued_on, 200, 21],
    )
    source = read_protected_invoice_workbook(
        bytearray(data), expected_sha256=sha256_hex(data), operator_roles={}, preview=False
    )
    ports = in_memory_catalogue_creation_ports()
    commit = ports.audit_commit.add_with_event
    raced = False

    def interleave_commit(invoice: Invoice, event: BucketEvent) -> bool:
        nonlocal raced
        if not raced and invoice.invoice_number == "RACE-DUPLICATE":
            raced = True
            # Another writer stores the same invoice between this row's check and its write.
            create_catalogue_invoice(invoice=invoice, ports=ports, actor="concurrent-import")
        return commit(invoice, event)

    monkeypatch.setattr(ports.audit_commit, "add_with_event", interleave_commit)

    with bundled_indexed_authority().operation() as operation:
        result = import_invoices_from_rows(
            source,
            bucket_id=_BUCKET_ID,
            kind=InvoiceKind.RECEIVED,
            declared_country="ES",
            ports=ports,
            protected=True,
            operation=operation,
        )
    invoices = {
        invoice.invoice_number: invoice.invoice_id for invoice in ports.invoice_repository.load().invoices.values()
    }
    assert (result.rows, result.created, result.skipped_duplicate) == (5, 2, 2)
    assert [(row.row_number, row.field) for row in result.refused] == [(4, "invoice_date")]
    assert result.created_invoice_ids == (invoices["RACE-FIRST"], invoices["RACE-LAST"])

    with bundled_indexed_authority().operation() as operation:
        repeated = import_invoices_from_rows(
            source,
            bucket_id=_BUCKET_ID,
            kind=InvoiceKind.RECEIVED,
            declared_country="ES",
            ports=ports,
            protected=True,
            operation=operation,
        )
    assert (repeated.rows, repeated.created, repeated.skipped_duplicate) == (5, 0, 4)
    assert repeated.created_invoice_ids == () and repeated.refused == result.refused
    events = tuple(ports.event_repository.load().events.values())
    assert len(events) == 3 and {event.object_id for event in events} == set(invoices.values())
    assert [event.actor for event in events if event.object_id == invoices["RACE-DUPLICATE"]] == ["concurrent-import"]


def test_protected_workbook_refuses_wrong_digest_and_malformed_bytes_without_payload() -> None:
    malformed = bytearray(b"SYNTHETIC-PRIVATE-MALFORMED-WORKBOOK")
    with pytest.raises(InvoiceValidationError, match="submitted digest"):
        read_protected_invoice_workbook(malformed, expected_sha256="e" * 64, operator_roles={}, preview=False)
    with pytest.raises(InvoiceValidationError, match="unreadable or exceeds") as refusal:
        read_protected_invoice_workbook(malformed, expected_sha256=None, operator_roles={}, preview=True)
    assert "SYNTHETIC-PRIVATE" not in str(refusal.value)
    assert refusal.value.__suppress_context__


def test_protected_workbook_bounds_upload_and_expanded_archive(monkeypatch: pytest.MonkeyPatch) -> None:
    data = _protected_workbook_bytes([_CIF, "Synthetic supplier", "SYN-ONE", None, 50, 21])
    content = bytearray(data)
    with monkeypatch.context() as limits:
        limits.setattr(bulk_import, "PROTECTED_DOCUMENT_MAX_BYTES", len(data) - 1)
        with pytest.raises(InvoiceValidationError, match="exceeds the supported bounds"):
            read_protected_invoice_workbook(content, expected_sha256=None, operator_roles={}, preview=True)
    with monkeypatch.context() as limits:
        limits.setattr(bulk_import, "_PROTECTED_WORKBOOK_EXPANDED_MAX_BYTES", len(data))
        with pytest.raises(InvoiceValidationError, match="exceeds the supported bounds"):
            read_protected_invoice_workbook(content, expected_sha256=None, operator_roles={}, preview=True)


def test_protected_workbook_refuses_formula_without_repeating_it() -> None:
    data = _protected_workbook_bytes([_CIF, "Synthetic supplier", "SYN-ONE", None, '=LEN("SYNTHETIC-PRIVATE")', 21])
    with pytest.raises(InvoiceValidationError, match="formula cell") as refusal:
        read_protected_invoice_workbook(bytearray(data), expected_sha256=None, operator_roles={}, preview=True)
    assert "SYNTHETIC-PRIVATE" not in str(refusal.value)


def test_read_bulk_invoice_import_source_reads_file_bytes_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The source reader reads each supported input once before parsing it."""
    csv_path = tmp_path / "once.csv"
    csv_path.write_text(
        "counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,iva_rate\n"
        f"{_CIF},Papeleria Sol SL,BULK-ONCE-001,2026-05-01,100.00,21\n",
        encoding="utf-8",
    )
    original_read_bytes = Path.read_bytes
    read_count = 0

    def counted_read_bytes(path: Path) -> bytes:
        nonlocal read_count
        read_count += 1
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", counted_read_bytes)
    source = read_bulk_invoice_import_source(csv_path)

    assert read_count == 1
    assert source.rows[0].provenance is not None


def test_read_bulk_invoice_import_rows_rejects_unknown_extension(tmp_path: Path) -> None:
    """An unsupported file extension refuses before any row is read."""
    bad_path = tmp_path / "invoices.txt"
    bad_path.write_text("counterparty_nif\n", encoding="utf-8")
    with pytest.raises(InvoiceValidationError):
        read_bulk_invoice_import_source(bad_path)


@pytest.mark.usefixtures("authority_operation")
def test_an_unrecognised_column_is_reported_and_the_file_still_imports(tmp_path: Path) -> None:
    """An unknown column is reported, never a refusal.

    This assertion was inverted. The importer used to refuse the whole file for
    one column it did not know, so a book carrying every required field plus one
    extra imported nothing. The column must be reported and the rows must land.
    """
    csv_path = tmp_path / "invoices.csv"
    csv_path.write_text(
        "counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,bogus\n"
        f"{_CIF},Papeleria Sol SL,BULK-F-001,2026-05-01,100.00,xyz\n",
        encoding="utf-8",
    )
    source = read_bulk_invoice_import_source(csv_path)

    assert [column.header for column in source.resolution.unmapped_columns] == ["bogus"]
    assert len(source.rows) == 1
    assert "bogus" not in source.rows[0].values

    with _in_memory_ports() as ports:
        with bundled_indexed_authority().operation() as operation:
            result = import_invoices_from_rows(
                source,
                bucket_id=_BUCKET_ID,
                kind=InvoiceKind.RECEIVED,
                declared_country="ES",
                ports=ports,
                operation=operation,
            )
        assert result.created == 1
        assert result.refused == ()


def test_a_file_with_no_column_for_a_required_field_still_refuses(tmp_path: Path) -> None:
    """Positive control for the refusal that remains: no taxable base, no import.

    Removing the refuse-whole on unknown columns must not remove the refusal for
    a file that genuinely cannot supply a required field. Without this, the test
    above would pass equally against an importer that never refuses anything.
    """
    csv_path = tmp_path / "invoices.csv"
    csv_path.write_text(
        "counterparty_nif,counterparty_name,invoice_number,invoice_date\n"
        f"{_CIF},Papeleria Sol SL,BULK-F-002,2026-05-01\n",
        encoding="utf-8",
    )
    with pytest.raises(InvoiceValidationError, match="taxable_base"):
        read_bulk_invoice_import_source(csv_path)


def _workbook_with_stale_cached_formula(tmp_path: Path) -> Path:
    """Write a book whose taxable_base cell states ``=500*2`` but caches ``7.77``.

    This is the shape a spreadsheet application saves when a sheet is edited
    somewhere else and stored without recalculating: the formula and the number
    beside it disagree. openpyxl cannot author the pair, so the cached value is
    injected into the sheet XML directly -- the file is a real xlsx either way,
    and what it exercises is exactly what a real stale book would.
    """
    authored = tmp_path / "authored.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(
        ["counterparty_nif", "counterparty_name", "invoice_number", "invoice_date", "taxable_base", "iva_rate"],
    )
    sheet.append([_CIF, "Papeleria Sol SL", "BULK-ES-005", "2026-05-01", "=500*2", 21])
    workbook.save(authored)

    stale = tmp_path / "stale.xlsx"
    with zipfile.ZipFile(authored) as source, zipfile.ZipFile(stale, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            payload = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                payload = payload.replace(b"<f>500*2</f>", b"<f>500*2</f><v>7.77</v>")
            target.writestr(item, payload)
    return stale


def test_import_refuses_a_workbook_whose_cached_value_disagrees_with_its_formula(tmp_path: Path) -> None:
    """A stale cached value must be refused, never read as the taxable base.

    The discriminating case. A book whose formulas were never computed reads as
    a blank and would be refused by the amount grammar even with no formula
    guard at all, so it cannot tell a working guard from a missing one. Here the
    cached number is present, well-formed, and wrong: ``7.77`` sits beside a
    formula stating ``1000``. Read, it becomes the invoice's taxable base and
    reaches Modelo 303/390 as a wrong figure with nothing anywhere reporting a
    failure -- which is the whole reason a cached value is not an accepted
    financial figure.
    """
    stale = _workbook_with_stale_cached_formula(tmp_path)

    with pytest.raises(InvoiceValidationError) as exc_info:
        read_bulk_invoice_import_source(stale)

    assert "formula cached values are not accepted" in str(exc_info.value)
    assert "7.77" not in str(exc_info.value)


def test_import_refuses_an_uncomputed_formula_naming_the_formula_not_the_amount(tmp_path: Path) -> None:
    """An uncomputed formula is refused for being a formula, not for being blank.

    openpyxl authors formulas with no cached value, so this book is the one a
    non-spreadsheet tool produces. Before the formula guard the cell read as
    ``None`` and the row was refused by the decimal grammar, telling the
    operator to write the amount with a dot as the decimal separator while they
    looked at a perfectly good ``=500*2``. The guard has to fire first for the
    refusal to name the real cause.
    """
    xlsx_path = tmp_path / "uncomputed.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(
        ["counterparty_nif", "counterparty_name", "invoice_number", "invoice_date", "taxable_base", "iva_rate"],
    )
    sheet.append([_CIF, "Papeleria Sol SL", "BULK-ES-006", "2026-05-01", "=500*2", 21])
    workbook.save(xlsx_path)

    with pytest.raises(InvoiceValidationError) as exc_info:
        read_bulk_invoice_import_source(xlsx_path)

    message = str(exc_info.value)
    assert "formula cached values are not accepted" in message
    assert "decimal separator" not in message


# ---------------------------------------------------------------------------
# Counterparty country: recordable-but-blank refuses, unanswerable is declared
# ---------------------------------------------------------------------------

# A minimal accounting export: the shape every fixture above already uses, and
# the shape a book that predates any country column has. It can state no
# country for any row, which is what makes it the unanswerable case rather
# than a blank-cell one.
_EXPORT_WITHOUT_COUNTRY_COLUMN = (
    "counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,iva_rate\n"
    f"{_CIF},Papeleria Sol SL,BULK-CTY-001,2026-05-01,100.00,21\n"
)

# The same export from a book that DOES carry the column, with one EU supplier
# whose country the export left empty -- the row-level omission.
_EXPORT_WITH_COUNTRY_COLUMN_ONE_BLANK = (
    "counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,iva_rate,country_code\n"
    f"{_CIF},Papeleria Sol SL,BULK-CTY-010,2026-05-01,100.00,21,ES\n"
    "DE811907980,Papier Nord GmbH,BULK-CTY-011,2026-05-02,200.00,21,\n"
)


def test_import_refuses_a_file_that_can_state_no_country_at_all(tmp_path: Path) -> None:
    """A book with no country column is refused once, before any row is read.

    Inferring Spain here would silently reclassify a foreign supplier as
    domestic, and the invoice source resolver routes IVA on exactly that
    comparison. Refusing per-row instead would emit one identical failure per
    row and bury the single fact the operator needs.
    """
    with _in_memory_ports() as ports:
        source = _csv_source(_EXPORT_WITHOUT_COUNTRY_COLUMN, tmp_path)

        with (
            bundled_indexed_authority().operation() as operation,
            pytest.raises(InvoiceValidationError, match="country"),
        ):
            import_invoices_from_rows(
                source, bucket_id=_BUCKET_ID, kind=InvoiceKind.RECEIVED, ports=ports, operation=operation
            )


@pytest.mark.usefixtures("authority_operation")
def test_a_declared_country_lets_a_book_without_the_column_import(tmp_path: Path) -> None:
    """Positive control: the same file imports once the operator states a country.

    Without this the refusal above is indistinguishable from an importer that
    refuses this file for some unrelated reason, and the recourse the refusal
    names would be unproven.
    """
    with _in_memory_ports() as ports:
        source = _csv_source(_EXPORT_WITHOUT_COUNTRY_COLUMN, tmp_path)

        with bundled_indexed_authority().operation() as operation:
            result = import_invoices_from_rows(
                source,
                bucket_id=_BUCKET_ID,
                kind=InvoiceKind.RECEIVED,
                declared_country="ES",
                ports=ports,
                operation=operation,
            )

        assert result.created == 1
        assert result.refused == ()


@pytest.mark.usefixtures("authority_operation")
def test_a_blank_country_cell_refuses_only_its_own_row(tmp_path: Path) -> None:
    """A file that HAS the column is not refused whole; the blank row is.

    This is the recordable-but-blank class: the book demonstrably can carry the
    fact, so an empty cell is an omission specific to that row. Partial-success
    semantics keep every row that did state a country.
    """
    with _in_memory_ports() as ports:
        source = _csv_source(_EXPORT_WITH_COUNTRY_COLUMN_ONE_BLANK, tmp_path)

        with bundled_indexed_authority().operation() as operation:
            result = import_invoices_from_rows(
                source, bucket_id=_BUCKET_ID, kind=InvoiceKind.RECEIVED, ports=ports, operation=operation
            )

        assert result.created == 1
        assert [(f.row_number, f.field) for f in result.refused] == [(3, "country_code")]


_XLS_HEADER: list[object] = [
    "counterparty_nif",
    "counterparty_name",
    "invoice_number",
    "invoice_date",
    "taxable_base",
    "iva_rate",
]


def test_an_xls_book_reads_and_imports_like_the_same_xlsx_book(
    tmp_path: Path,
    authority_operation: object,
) -> None:
    """An Excel 97-2003 book yields the XLSX reader's values, row identity and an accepted invoice."""
    del authority_operation
    rows: list[list[object]] = [_XLS_HEADER, [_CIF, "Papeleria Sol SL", "BULK-XLS-001", "2026-05-01", 100.0, 21]]
    xls_path = tmp_path / "invoices.xls"
    xls_path.write_bytes(xls_workbook_bytes([("Invoices", rows)]))
    xlsx_path = tmp_path / "invoices.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    for row in rows:
        sheet.append(row)
    workbook.save(xlsx_path)

    xls_source = read_bulk_invoice_import_source(xls_path)
    xlsx_source = read_bulk_invoice_import_source(xlsx_path)

    assert [row.values for row in xls_source.rows] == [row.values for row in xlsx_source.rows]
    provenance = xls_source.rows[0].provenance
    assert provenance is not None
    assert provenance.source_path == Path("invoices.xls")
    assert provenance.source_sha256 == sha256_hex(xls_path.read_bytes())
    assert provenance.source_row_index == 2
    assert provenance.source_format is SourceFormat.XLS
    with _in_memory_ports() as ports:
        with bundled_indexed_authority().operation() as operation:
            result = import_invoices_from_rows(
                xls_source,
                bucket_id=_BUCKET_ID,
                kind=InvoiceKind.RECEIVED,
                declared_country="ES",
                ports=ports,
                operation=operation,
            )
        assert result.created == 1
        invoice = next(iter(ports.invoice_repository.load().invoices.values()))
    assert invoice.provenance == provenance
    assert invoice.invoice_number == "BULK-XLS-001"


def test_an_xls_formula_cell_refuses_the_book_like_xlsx(tmp_path: Path) -> None:
    """A formula's cached result in an .xls book is refused, never read as the taxable base."""
    xls_path = tmp_path / "formula.xls"
    xls_path.write_bytes(
        xls_workbook_bytes(
            [
                (
                    "Invoices",
                    [_XLS_HEADER, [_CIF, "Papeleria Sol SL", "BULK-XLS-002", "2026-05-01", XlsFormula(9000), 21]],
                )
            ]
        )
    )

    with pytest.raises(InvoiceValidationError) as refused:
        read_bulk_invoice_import_source(xls_path)

    assert refused.value.translated_message == "application.invoices.bulk_import.errors.formula_cell"
    context = refused.value.context
    assert context is not None
    assert (context["row"], context["column"]) == ("2", "5")


def test_an_unreadable_xls_book_refuses_as_an_unreadable_table(tmp_path: Path) -> None:
    """Bytes that are not an Excel 97-2003 workbook refuse before any row is read."""
    xls_path = tmp_path / "broken.xls"
    xls_path.write_bytes(b"not a workbook")

    with pytest.raises(InvoiceValidationError) as refused:
        read_bulk_invoice_import_source(xls_path)

    assert refused.value.translated_message == "application.invoices.bulk_import.errors.unreadable_table"


def _retention_rate_row(rate: str, tmp_path: Path):
    """Return the real import result for one received row stating a retención rate."""
    rows = _csv_source(
        "counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,iva_rate,retencion_amount,retencion_rate\n"
        f"{_CIF},Papeleria Sol SL,BULK-R-001,2026-05-01,100.00,21,1.00,{rate}\n",
        tmp_path,
    )
    with _in_memory_ports() as ports, bundled_indexed_authority().operation() as operation:
        return import_invoices_from_rows(
            rows,
            bucket_id=_BUCKET_ID,
            kind=InvoiceKind.RECEIVED,
            declared_country="ES",
            ports=ports,
            operation=operation,
        )


def test_a_bare_retention_rate_of_one_is_refused_as_ambiguous(tmp_path: Path, authority_operation: object) -> None:
    """``1`` is one per cent or the whole, so the row is refused naming the rate column."""
    del authority_operation

    result = _retention_rate_row("1", tmp_path)

    assert result.created == 0
    assert [failure.field for failure in result.refused] == ["retencion_rate"]


def test_a_marked_retention_rate_of_one_is_one_per_cent(tmp_path: Path, authority_operation: object) -> None:
    """``1%`` names points unambiguously and reads as the fraction one hundredth."""
    del authority_operation

    result = _retention_rate_row("1%", tmp_path)

    assert result.refused == ()
    assert result.created == 1
