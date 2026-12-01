"""The review package's readable summary, read back from a real built archive.

Each test builds a package through :func:`build_review_package` against the
published authority and reads the archive the way a gestor would: the summary
member first, in the operator's language, naming the return, its boxes and the
movements it rests on without any internal identifier.
"""

from __future__ import annotations

import json
import re
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ....core.casilla_id import validated_casilla_id
from ....core.corpus_manifest.manifest import build_corpus_bundle
from ....core.external_constants import OutputLanguage
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.bindings import CasillaObservation
from ....domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.invoices.enums import PaymentStatus
from ....domain.invoices.models import Invoice
from ....domain.invoices.tests.catalogue_support import consulting_invoice
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.invoice_fingerprint import InvoiceFingerprintSnapshot, InvoiceRowFingerprint
from ....domain.modelos.ledger_filing_snapshot import LedgerEvidenceRow, LedgerFilingEvidence
from ....domain.modelos.work_unit import WorkUnit, WorkUnitState, derive_work_unit_id
from ..review_package import ReviewPackageIntegrityError, build_review_package, verify_review_package
from ..review_package_summary import ReviewPackageTaxpayer

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_NOW = datetime(_YEAR, 4, 20, 9, 30, tzinfo=UTC)
#: A computed 303 box the published registry declares with a money value.
_BASE_CASILLA = validated_casilla_id("28", surface="test_review_package_summary")
_DRAFT_BYTES = b"FICHERO-BOE-BYTES-FOR-REVIEW-PACKAGE-SUMMARY-TEST"
_BUCKET = "bucket-review-package-summary"
_HEX_ID = re.compile(r"[0-9a-f]{32,}")
_TAXPAYER = ReviewPackageTaxpayer(tax_id="00000000T", name="Ana Ejemplo")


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
        source_refs=("test-review-package-summary",),
    )
    return LedgerFilingEvidence(snapshot_fingerprint="b" * 64, rows=(row,), captured_at=_NOW)


def _revision(
    work_unit: WorkUnit,
    evidence: LedgerFilingEvidence | None,
    invoice_fingerprint: InvoiceFingerprintSnapshot | None = None,
) -> CalculationRevision:
    revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit.work_unit_id,
        input_values_by_casilla_id={},
        binding_overrides={},
        casilla_values={_BASE_CASILLA: Decimal("100.00")},
        source_transaction_ids=(),
        filing_instance_evidence=None,
        source_provenance=(),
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
                source_refs=("test-review-package-summary",),
            ),
        ),
        ledger_filing_evidence=evidence,
        invoice_fingerprint=invoice_fingerprint,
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
) -> Path:
    work_unit = _work_unit()
    output = tmp_path / f"package-{language.value}.zip"
    build_review_package(
        revision=_revision(work_unit, evidence, invoice_fingerprint),
        work_unit=work_unit,
        draft_bytes=_DRAFT_BYTES,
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
    return [name for name in archive.namelist() if name != "corpus.manifest.json"]


def test_summary_is_the_first_member_and_reads_without_identifiers(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    invoice = _invoice(authority_operation)
    package = _build(
        tmp_path,
        authority_operation,
        language=OutputLanguage.ES,
        evidence=_evidence(invoice.invoice_id),
        invoices={invoice.invoice_id: invoice},
    )

    with zipfile.ZipFile(package) as archive:
        members = _file_members(archive)
        summary = archive.read(members[0]).decode("utf-8")
        descriptor = json.loads(archive.read("package-info.json"))

    assert members[0] == "00 Resumen.txt"
    assert sorted(members, key=str.casefold)[0] == "00 Resumen.txt"
    assert "Paquete de revisión · Modelo 303" in summary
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
    assert "draft.fichero-boe" in summary
    assert _HEX_ID.search(summary) is None
    assert _BUCKET not in summary
    assert "VERIFICADO_COMPLETO" not in summary
    assert "OUTGOING" not in summary
    assert "bucket_id" not in descriptor
    assert descriptor["package_info_version"] == 2
    assert verify_review_package(package, operation=authority_operation).is_clean


def test_summary_follows_the_operator_language(tmp_path: Path, authority_operation: PinnedAuthorityOperation) -> None:
    package = _build(tmp_path, authority_operation, language=OutputLanguage.EN, evidence=None, invoices={})

    with zipfile.ZipFile(package) as archive:
        members = _file_members(archive)
        summary = archive.read(members[0]).decode("utf-8")

    assert members[0] == "00 Summary.txt"
    assert "Review package · " in summary
    assert "Status: Check complete" in summary
    assert "This return is not based on movements from your records." in summary


def test_a_linked_invoice_missing_from_the_catalogue_is_said_not_shown_as_an_id(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    package = _build(
        tmp_path, authority_operation, language=OutputLanguage.ES, evidence=_evidence("c" * 64), invoices={}
    )

    with zipfile.ZipFile(package) as archive:
        summary = archive.read(_file_members(archive)[0]).decode("utf-8")

    evidence_line = next(line for line in summary.splitlines() if "Material de oficina" in line)
    assert "factura vinculada que ya no está en tu catálogo" in evidence_line
    assert "Banco origen" in evidence_line
    assert "c" * 64 not in summary


def test_empty_ledger_evidence_is_not_claimed(tmp_path: Path, authority_operation: PinnedAuthorityOperation) -> None:
    empty = LedgerFilingEvidence(snapshot_fingerprint="b" * 64, rows=(), captured_at=_NOW)
    package = _build(tmp_path, authority_operation, language=OutputLanguage.ES, evidence=empty, invoices={})

    with zipfile.ZipFile(package) as archive:
        descriptor = json.loads(archive.read("package-info.json"))

    assert descriptor["has_ledger_evidence"] is False


def test_a_version_one_descriptor_naming_the_profile_still_verifies(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    built = _build(tmp_path, authority_operation, language=OutputLanguage.ES, evidence=None, invoices={})
    with zipfile.ZipFile(built) as archive:
        members = {name: archive.read(name) for name in _file_members(archive)}
    descriptor = json.loads(members["package-info.json"])
    descriptor["package_info_version"] = 1
    descriptor["bucket_id"] = _BUCKET
    members["package-info.json"] = json.dumps(descriptor).encode("utf-8")
    earlier = tmp_path / "earlier.zip"
    build_corpus_bundle(members, corpus_root_name="review-package:earlier", output_path=earlier, generated_at=_NOW)

    verification = verify_review_package(earlier, operation=authority_operation)

    assert verification.is_clean
    assert verification.manifest.package_info_version == 1
    assert verification.manifest.work_unit_id == descriptor["work_unit_id"]


def test_a_later_descriptor_naming_the_profile_is_refused(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    built = _build(tmp_path, authority_operation, language=OutputLanguage.ES, evidence=None, invoices={})
    with zipfile.ZipFile(built) as archive:
        members = {name: archive.read(name) for name in _file_members(archive)}
    descriptor = json.loads(members["package-info.json"])
    descriptor["bucket_id"] = _BUCKET
    members["package-info.json"] = json.dumps(descriptor).encode("utf-8")
    forged = tmp_path / "forged.zip"
    build_corpus_bundle(members, corpus_root_name="review-package:forged", output_path=forged, generated_at=_NOW)

    with pytest.raises(ReviewPackageIntegrityError):
        verify_review_package(forged, operation=authority_operation)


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
    package = _build(
        tmp_path,
        authority_operation,
        language=OutputLanguage.ES,
        evidence=empty,
        invoices={invoice.invoice_id: invoice},
        invoice_fingerprint=fingerprint,
    )

    with zipfile.ZipFile(package) as archive:
        summary = archive.read(_file_members(archive)[0]).decode("utf-8")
        descriptor = json.loads(archive.read("package-info.json"))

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
    assert descriptor["has_ledger_evidence"] is False
