"""A document path needs no host directory when it is absolute, and is refused when it cannot be placed."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from cadrumo.application.inventory.registered_evidence_operation import InventoryEvidenceAddRequest
from cadrumo.application.invoices.document_attach_operation import InvoiceDocumentAttachRequest
from cadrumo.application.ledger.evidence import admit_evidence_file
from cadrumo.application.ledger.evidence_add_operation import LedgerEvidenceAddRequest
from cadrumo.application.ledger.evidence_errors import PurchaseInvoiceEvidenceInputError
from cadrumo.application.ledger.evidence_ingestion_contracts import LedgerEvidenceBatchRequest
from cadrumo.application.ledger.evidence_probe_operation import LedgerEvidenceProbeRequest
from cadrumo.domain.iva.schema import InvoiceKind

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.fixture
def document(tmp_path: Path) -> Path:
    path = tmp_path / "factura.pdf"
    path.write_bytes(b"%PDF-1.4\n")
    return path


def test_an_absolute_path_with_no_directory_is_admitted(document: Path) -> None:
    resolved, _kind = admit_evidence_file(str(document), None)

    assert resolved == document.resolve()


def test_a_relative_path_with_no_directory_is_refused_never_read_from_the_worker_directory(
    document: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(document.parent)

    with pytest.raises(PurchaseInvoiceEvidenceInputError) as refused:
        admit_evidence_file(document.name, None)

    assert refused.value.context is not None
    assert refused.value.context["source_path"] == document.name


def test_a_relative_path_with_an_absolute_directory_is_admitted_as_before(document: Path) -> None:
    resolved, _kind = admit_evidence_file(document.name, document.parent)

    assert resolved == document.resolve()


def test_every_request_that_names_a_file_takes_no_directory(document: Path) -> None:
    profile = uuid4()
    path = str(document)

    assert LedgerEvidenceAddRequest(profile_id=profile, source_path=path).source_directory is None
    assert LedgerEvidenceProbeRequest(profile_id=profile, source_path=path).source_directory is None
    assert InventoryEvidenceAddRequest(profile_id=profile, source_path=path).source_directory is None
    assert InvoiceDocumentAttachRequest(profile_id=profile, invoice_id="i", source_path=path).source_directory is None
    assert (
        LedgerEvidenceBatchRequest(profile_id=profile, sources=(path,), direction=InvoiceKind.RECEIVED).source_directory
        is None
    )


def test_a_batch_with_no_directory_refuses_a_relative_source() -> None:
    with pytest.raises(ValueError, match="absolute source directory"):
        LedgerEvidenceBatchRequest(profile_id=uuid4(), sources=("facturas/a.pdf",), direction=InvoiceKind.RECEIVED)


def test_a_directory_with_no_document_path_is_refused() -> None:
    with pytest.raises(ValueError, match="needs one"):
        InvoiceDocumentAttachRequest(
            profile_id=uuid4(), invoice_id="i", evidence_id="e", source_directory=str(Path.cwd())
        )
