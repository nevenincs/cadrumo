"""The export archive's readable summary, read back from a real built archive.

Each test builds an archive through :func:`build_export_archive` against the
published authority and reads it the way any archive tool would: the summary
member first, in the operator's language, naming the return, its boxes and the
movements it rests on without any internal identifier.
"""

from __future__ import annotations

import re
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ....core.casilla_id import validated_casilla_id
from ....core.external_constants import OutputLanguage
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.bindings import CasillaObservation
from ....domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.calculations.registry.tests.authored_editions import (
    filing_year_envelope,
    supported_authored_exercises,
)
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.invoices.enums import PaymentStatus
from ....domain.invoices.models import Invoice
from ....domain.invoices.tests.catalogue_support import consulting_invoice
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from ....domain.modelos.calculation_revision_operator_layer import CalculationOperatorLayer
from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.invoice_fingerprint import InvoiceFingerprintSnapshot, InvoiceRowFingerprint
from ....domain.modelos.ledger_filing_snapshot import LedgerEvidenceRow, LedgerFilingEvidence, ManualFactBasisEntry
from ....domain.modelos.work_unit import WorkUnit, WorkUnitState, derive_work_unit_id
from ..calculation_report_form import report_form_reading
from ..export_archive import build_export_archive
from ..export_archive_summary import ExportArchiveTaxpayer

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_NOW = datetime(_YEAR, 4, 20, 9, 30, tzinfo=UTC)
#: A computed 303 box the published registry declares with a money value.
_BASE_CASILLA = validated_casilla_id("28", surface="test_export_archive_summary")
_FILING_BYTES = b"FICHERO-BOE-BYTES-FOR-EXPORT-ARCHIVE-SUMMARY-TEST"
_BUCKET = "bucket-export-archive-summary"
_HEX_ID = re.compile(r"[0-9a-f]{32,}")
_TAXPAYER = ExportArchiveTaxpayer(tax_id="00000000T", name="Ana Ejemplo")


def _work_unit() -> WorkUnit:
    period = Period.from_year_and_code(_YEAR, "1T")
    revision_id = published_snapshot("303", filing_year=_YEAR, period=period.registry_token).revision.id
    return WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=_BUCKET, modelo="303", filing_year=_YEAR, period=period, revision_id=revision_id
        ),
        bucket_id=_BUCKET,
        modelo=ModeloCode("303"),
        filing_year=_YEAR,
        period=period,
        revision_id=revision_id,
        name=f"303-{_YEAR}-1T",
        created_at=_NOW,
        updated_at=_NOW,
        state=WorkUnitState.BORRADOR,
    )


def _invoice(operation: PinnedAuthorityOperation) -> Invoice:
    with validating_governed_facts(operation):
        return consulting_invoice(payment_status=PaymentStatus.PAID, issued_at=date(_YEAR, 2, 3))


def _evidence(invoice_id: str | None) -> LedgerFilingEvidence:
    row = LedgerEvidenceRow(
        transaction_id="1" * 64,
        fingerprint="a" * 64,
        booked_date=f"{_YEAR}-02-10",
        amount=Decimal("121.00"),
        currency="EUR",
        direction="OUTGOING",
        business_classification="BUSINESS",
        lifecycle_state="ACTIVE",
        counterparty="Banco origen",
        description="Material de oficina",
        invoice_id=invoice_id,
        legal_refs=("ley-37-1992:art-99",),
        source_refs=("test-export-archive-summary",),
    )
    return LedgerFilingEvidence(snapshot_fingerprint="b" * 64, rows=(row,), captured_at=_NOW)


def _revision(
    work_unit: WorkUnit,
    evidence: LedgerFilingEvidence | None,
    invoice_fingerprint: InvoiceFingerprintSnapshot | None = None,
    operator_layer: CalculationOperatorLayer | None = None,
) -> CalculationRevision:
    revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit.work_unit_id,
        input_values_by_casilla_id={},
        binding_overrides={},
        casilla_values={_BASE_CASILLA: Decimal("100.00")},
        source_transaction_ids=(),
        filing_instance_evidence=None,
        source_provenance=(),
        operator_layer=operator_layer,
    )
    return CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id=work_unit.work_unit_id,
        registry_snapshot_ref=RegistrySnapshotRef(
            modelo=work_unit.modelo,
            revision_id=work_unit.revision_id,
            modelo_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
        ),
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        casilla_values={_BASE_CASILLA: Decimal("100.00")},
        observations=(
            CasillaObservation(
                casilla_id=_BASE_CASILLA,
                value=Decimal("100.00"),
                legal_refs=("ley-37-1992:art-99",),
                source_refs=("test-export-archive-summary",),
            ),
        ),
        ledger_filing_evidence=evidence,
        invoice_fingerprint=invoice_fingerprint,
        operator_layer=operator_layer,
        created_at=_NOW,
        updated_at=_NOW,
        verified_at=_NOW,
        verified_by="operator",
        filing_instance_evidence=None,
        source_provenance=(),
    )


def _build(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
    *,
    language: OutputLanguage,
    evidence: LedgerFilingEvidence | None,
    invoices: dict[str, Invoice],
    invoice_fingerprint: InvoiceFingerprintSnapshot | None = None,
    operator_layer: CalculationOperatorLayer | None = None,
) -> Path:
    work_unit = _work_unit()
    output = tmp_path / f"archive-{language.value}.zip"
    build_export_archive(
        revision=_revision(work_unit, evidence, invoice_fingerprint, operator_layer),
        work_unit=work_unit,
        filing_bytes=_FILING_BYTES,
        output_path=output,
        built_by="operator",
        operation=operation,
        invoices=invoices,
        taxpayer=_TAXPAYER,
        language=language,
        generated_at=_NOW,
    )
    return output


def _file_members(archive: zipfile.ZipFile) -> list[str]:
    return archive.namelist()


def test_summary_is_the_first_member_and_reads_without_identifiers(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    invoice = _invoice(authority_operation)
    archive_path = _build(
        tmp_path,
        authority_operation,
        language=OutputLanguage.ES,
        evidence=_evidence(invoice.invoice_id),
        invoices={invoice.invoice_id: invoice},
    )

    with zipfile.ZipFile(archive_path) as archive:
        members = _file_members(archive)
        summary = archive.read(members[0]).decode("utf-8")

    assert members[0] == "Resumen.txt"
    assert "Archivo de exportación · Modelo 303" in summary
    period_line = summary.splitlines()[2]
    assert period_line.startswith("Periodo: ")
    assert str(_YEAR) in period_line
    assert "1T" not in period_line
    assert "Estado: Comprobación completa" in summary
    assert "Contribuyente: Ana Ejemplo (00000000T)" in summary
    assert re.search(r"Casilla 28 · IVA deducible[^\r\n]*: 100,00\s?€", summary) is not None
    evidence_line = next(line for line in summary.splitlines() if "Material de oficina" in line)
    assert evidence_line.startswith("10 ")
    assert "feb" in evidence_line
    assert "Pago" in evidence_line
    assert "Factura INV-001" in evidence_line
    assert "Cliente SL" in evidence_line
    assert re.search(r"121,00\s?€$", evidence_line) is not None
    assert f"«{members[1]}»" in summary
    assert _HEX_ID.search(summary) is None
    assert _BUCKET not in summary
    assert "VERIFICADO_COMPLETO" not in summary
    assert "OUTGOING" not in summary


def test_summary_follows_the_operator_language(tmp_path: Path, authority_operation: PinnedAuthorityOperation) -> None:
    archive_path = _build(tmp_path, authority_operation, language=OutputLanguage.EN, evidence=None, invoices={})

    with zipfile.ZipFile(archive_path) as archive:
        members = _file_members(archive)
        summary = archive.read(members[0]).decode("utf-8")

    assert members[0] == "Summary.txt"
    assert "Export archive · " in summary
    assert "Status: Check complete" in summary
    assert "This return is not based on movements from your records." in summary


def test_a_linked_invoice_missing_from_the_catalogue_is_said_not_shown_as_an_id(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    archive_path = _build(
        tmp_path, authority_operation, language=OutputLanguage.ES, evidence=_evidence("c" * 64), invoices={}
    )

    with zipfile.ZipFile(archive_path) as archive:
        summary = archive.read(_file_members(archive)[0]).decode("utf-8")

    evidence_line = next(line for line in summary.splitlines() if "Material de oficina" in line)
    assert "factura que ya no está en tu catálogo" in evidence_line
    assert "Banco origen" in evidence_line
    assert "c" * 64 not in summary


def test_empty_ledger_evidence_is_not_claimed(tmp_path: Path, authority_operation: PinnedAuthorityOperation) -> None:
    empty = LedgerFilingEvidence(snapshot_fingerprint="b" * 64, rows=(), captured_at=_NOW)
    archive_path = _build(tmp_path, authority_operation, language=OutputLanguage.ES, evidence=empty, invoices={})

    with zipfile.ZipFile(archive_path) as archive:
        summary = archive.read(_file_members(archive)[0]).decode("utf-8")

    assert "Esta declaración no se basa en movimientos de tus registros." in summary.splitlines()


def test_an_invoice_sourced_return_lists_its_invoices_and_no_movements(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    invoice = _invoice(authority_operation)
    fingerprint = InvoiceFingerprintSnapshot(
        rows=(
            InvoiceRowFingerprint(invoice_id=invoice.invoice_id, fingerprint="d" * 64),
            InvoiceRowFingerprint(invoice_id="e" * 64, fingerprint="f" * 64),
        ),
        snapshot_fingerprint="9" * 64,
        captured_at=_NOW,
        field_set_version=1,
    )
    empty = LedgerFilingEvidence(snapshot_fingerprint="b" * 64, rows=(), captured_at=_NOW)
    archive_path = _build(
        tmp_path,
        authority_operation,
        language=OutputLanguage.ES,
        evidence=empty,
        invoices={invoice.invoice_id: invoice},
        invoice_fingerprint=fingerprint,
    )

    with zipfile.ZipFile(archive_path) as archive:
        summary = archive.read(_file_members(archive)[0]).decode("utf-8")

    lines = summary.splitlines()
    assert "Esta declaración no se basa en movimientos de tus registros." in lines
    heading = lines.index("Facturas en que se basa, por fecha")
    invoice_line = lines[heading + 1]
    assert invoice_line.startswith("3 feb")
    assert "Factura INV-001" in invoice_line
    assert "Cliente SL" in invoice_line
    assert re.search(r"121,00\s?€$", invoice_line) is not None
    assert lines[heading + 2] == "Facturas que ya no están en tu catálogo: 1"
    assert _HEX_ID.search(summary) is None


def test_summary_lists_boxes_in_printed_order_with_rates_in_percent(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """The boxes follow the printed form, as the report lists them, and a rate reads with its unit."""
    archive_path = _build(tmp_path, authority_operation, language=OutputLanguage.ES, evidence=None, invoices={})
    work_unit = _work_unit()
    snapshot = published_snapshot("303", filing_year=_YEAR, period=work_unit.period.registry_token)
    form = report_form_reading(
        snapshot,
        authority_operation.form_layout("303", snapshot.revision.id),
        language=OutputLanguage.ES,
        ejercicio=_YEAR,
    )

    with zipfile.ZipFile(archive_path) as archive:
        summary = archive.read(_file_members(archive)[0]).decode("utf-8")
    boxes = [match.groups() for line in summary.splitlines() if (match := re.match(r"Casilla (\S+) · .*: (.+)$", line))]
    numbers = [number for number, _value in boxes]
    printed_order = {
        form.printed_numbers[casilla_id]: placement.position
        for casilla_id, placement in form.placements.items()
        if casilla_id in form.printed_numbers
    }

    assert _BASE_CASILLA in numbers
    assert numbers == sorted(numbers, key=printed_order.__getitem__)
    rates = [value for number, value in boxes if number == "02"]
    assert rates and all(value.endswith("%") for value in rates)


def test_a_value_entered_by_hand_reads_with_its_box_concept(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """A hand-entered box names what it is, as the boxes above it do, never a bare number."""
    entry = ManualFactBasisEntry(
        casilla_id=_BASE_CASILLA,
        value="100.00",
        note="Según factura del proveedor",
        legal_refs=("ley-37-1992:art-99",),
        source_refs=("test-export-archive-summary",),
    )
    evidence = LedgerFilingEvidence(snapshot_fingerprint="b" * 64, rows=(), manual_entries=(entry,), captured_at=_NOW)
    archive_path = _build(
        tmp_path,
        authority_operation,
        language=OutputLanguage.ES,
        evidence=evidence,
        invoices={},
        operator_layer=CalculationOperatorLayer(decimal_casilla_inputs={_BASE_CASILLA: "100"}),
    )

    with zipfile.ZipFile(archive_path) as archive:
        lines = archive.read(_file_members(archive)[0]).decode("utf-8").splitlines()
    manual = lines[lines.index("Datos introducidos a mano") + 1 :]

    assert manual
    assert re.fullmatch(r"Casilla 28 · IVA deducible[^:]*: 100,00\s?€ · Según factura del proveedor", manual[0])


def test_a_figure_the_calculation_was_fed_is_not_listed_as_entered_by_hand(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """A fact-basis entry the filer never typed, such as an invoice-fed base, stays out of the hand-entered list."""
    entry = ManualFactBasisEntry(
        casilla_id=_BASE_CASILLA,
        value="100.00",
        note="",
        legal_refs=("ley-37-1992:art-99",),
        source_refs=("test-export-archive-summary",),
    )
    evidence = LedgerFilingEvidence(snapshot_fingerprint="b" * 64, rows=(), manual_entries=(entry,), captured_at=_NOW)
    archive_path = _build(tmp_path, authority_operation, language=OutputLanguage.ES, evidence=evidence, invoices={})

    with zipfile.ZipFile(archive_path) as archive:
        lines = archive.read(_file_members(archive)[0]).decode("utf-8").splitlines()

    assert "Datos introducidos a mano" not in lines
    assert any(line.startswith("Casilla 28 · ") for line in lines)


#: The 390's result box and a box its form prints before it, by the registry's casilla ids.
_M390_RESULT = validated_casilla_id("iva.anual.resultado-liquidacion", surface="test_export_archive_summary")
_M390_TOTAL_BASES = validated_casilla_id("iva.anual.total-bases-iva", surface="test_export_archive_summary")
_M303_RESULT = validated_casilla_id("71", surface="test_export_archive_summary")


def _archive_lines(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
    *,
    modelo: str,
    year: int,
    period_code: str,
    values: dict[str, Decimal],
) -> list[str]:
    """Build an archive of ``modelo`` for one period holding ``values`` and read its summary's lines."""
    period = Period.from_year_and_code(year, period_code)
    revision_id = published_snapshot(modelo, filing_year=year, period=period.registry_token).revision.id
    work_unit = WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=_BUCKET, modelo=modelo, filing_year=year, period=period, revision_id=revision_id
        ),
        bucket_id=_BUCKET,
        modelo=ModeloCode(modelo),
        filing_year=year,
        period=period,
        revision_id=revision_id,
        name=f"{modelo}-{year}-{period_code}",
        created_at=_NOW,
        updated_at=_NOW,
        state=WorkUnitState.BORRADOR,
    )
    casilla_values = {validated_casilla_id(key, surface="test_export_archive_summary"): v for key, v in values.items()}
    revision = CalculationRevision(
        calculation_revision_id=derive_calculation_revision_id(
            work_unit_id=work_unit.work_unit_id,
            input_values_by_casilla_id={},
            binding_overrides={},
            casilla_values=casilla_values,
            source_transaction_ids=(),
            filing_instance_evidence=None,
            source_provenance=(),
            operator_layer=None,
        ),
        work_unit_id=work_unit.work_unit_id,
        registry_snapshot_ref=RegistrySnapshotRef(
            modelo=work_unit.modelo, revision_id=revision_id, modelo_year=year, period=period.registry_token
        ),
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        casilla_values=casilla_values,
        observations=tuple(
            CasillaObservation(
                casilla_id=casilla_id,
                value=value,
                legal_refs=("ley-37-1992:art-99",),
                source_refs=("test-export-archive-summary",),
            )
            for casilla_id, value in casilla_values.items()
        ),
        ledger_filing_evidence=None,
        invoice_fingerprint=None,
        operator_layer=None,
        created_at=_NOW,
        updated_at=_NOW,
        verified_at=_NOW,
        verified_by="operator",
        filing_instance_evidence=None,
        source_provenance=(),
    )
    output = tmp_path / f"archive-{modelo}-{year}-{period_code}.zip"
    build_export_archive(
        revision=revision,
        work_unit=work_unit,
        filing_bytes=_FILING_BYTES,
        output_path=output,
        built_by="operator",
        operation=operation,
        invoices={},
        taxpayer=_TAXPAYER,
        language=OutputLanguage.ES,
        generated_at=_NOW,
    )
    with zipfile.ZipFile(output) as archive:
        return archive.read(_file_members(archive)[0]).decode("utf-8").splitlines()


@pytest.mark.parametrize("year", supported_authored_exercises("390"))
def test_a_390_states_its_result_when_it_is_zero(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation, year: int
) -> None:
    """A zero result is the outcome the filer reads first, so it stays while the other zeros go."""
    lines = _archive_lines(
        tmp_path,
        authority_operation,
        modelo="390",
        year=year,
        period_code="0A",
        values={_M390_TOTAL_BASES: Decimal("0.00"), _M390_RESULT: Decimal("0.00")},
    )

    result = [line for line in lines if line.startswith("Casilla 86 · ")]
    assert len(result) == 1
    assert re.search(r": 0,00\s?€$", result[0]) is not None
    assert not any(line.startswith("Casilla 33 · ") for line in lines)
    assert "Las demás casillas de la declaración valen cero." in lines


@pytest.mark.parametrize("year", supported_authored_exercises("390"))
def test_a_390_states_a_non_zero_result_once(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation, year: int
) -> None:
    """The hand-checked year's figures: total bases 1.400,00 and a result of 197,50 both read as computed."""
    lines = _archive_lines(
        tmp_path,
        authority_operation,
        modelo="390",
        year=year,
        period_code="0A",
        values={_M390_TOTAL_BASES: Decimal("1400.00"), _M390_RESULT: Decimal("197.50")},
    )

    result = [line for line in lines if line.startswith("Casilla 86 · ")]
    assert len(result) == 1
    assert re.search(r": 197,50\s?€$", result[0]) is not None
    assert any(re.search(r"^Casilla 33 · .*: 1\.400,00\s?€$", line) for line in lines)
    assert "Las demás casillas de la declaración valen cero." not in lines


def test_a_303_states_its_zero_result_box(tmp_path: Path, authority_operation: PinnedAuthorityOperation) -> None:
    """The 303's result is box 71 by its declared "tipo de declaración" rule; a zero there is stated too."""
    lines = _archive_lines(
        tmp_path,
        authority_operation,
        modelo="303",
        year=_YEAR,
        period_code="1T",
        values={_BASE_CASILLA: Decimal("0.00"), _M303_RESULT: Decimal("0.00")},
    )

    assert sum(1 for line in lines if line.startswith("Casilla 71 · ")) == 1
    assert not any(line.startswith("Casilla 28 · ") for line in lines)
