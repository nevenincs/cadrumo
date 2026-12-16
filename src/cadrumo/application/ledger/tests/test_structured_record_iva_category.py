"""The application names a structured record's stated category code under its reading operation.

The structured reader carries the UNTDID 5305 code a record states and the issue
date it states; which IVA category that code names is registry data. These cases
drive the public extraction entry point with the real pinned operation and
assert the category the draft carries.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from hashlib import sha256

import pytest

from ....core.config import Settings
from ....core.document_shape import DocumentShape
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.iva.regime_legend import resolve_regime_legends
from ....domain.iva.schema import IvaCategory
from ..document_transcription import DocumentTranscription
from ..evidence_input import EvidenceInput
from ..evidence_input_ports import EvidenceInputPorts
from ..evidence_textlayer_ports import EvidenceTextLayerPorts
from ..invoice_draft_extraction import extract_invoice_draft_from_evidence
from ..invoice_draft_extraction_ports import (
    EvidenceConsentProof,
    InvoiceDraftExtractionPorts,
    SupplyNatureProposalResult,
    VisionImage,
)
from ..invoice_draft_records import InvoiceDraft
from ..invoice_extraction_authority import default_invoice_extraction_period
from ..structured_invoice_ports import StructuredInvoiceRecord

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_DATA = b"<Invoice>synthetic structured record</Invoice>"

_RECORD = StructuredInvoiceRecord(
    shape=DocumentShape.XML_UBL,
    supplier_tax_id="B00015016",
    customer_tax_id="X0001500M",
    supplier_name="Synthetic supplier",
    customer_name="Synthetic customer",
    supplier_postal_code="28013",
    customer_postal_code="28014",
    supplier_country_code="ES",
    customer_country_code="ES",
    invoice_number="synthetic-001",
    invoice_series=None,
    invoice_classification=None,
    rectifies_invoice_number=None,
    invoice_date="2026-01-01",
    issued_on=date(2026, 1, 1),
    currency="EUR",
    taxable_base=Decimal("100"),
    iva_amount=Decimal("0"),
    grand_total=Decimal("100"),
    recargo_amount=None,
    retencion_amount=None,
    suplidos_amount=None,
    iva_category_code="AE",
    regime_legend=None,
    record_text="Synthetic structured invoice",
    lines=(),
    iva_breakdown=((Decimal("0"), Decimal("100"), Decimal("0")),),
)


def _unused_document_shape_probe(data: bytes | bytearray) -> DocumentShape:
    del data
    raise AssertionError("document-shape probing is not part of this structured-record test")


def _unused_text_layer(data: bytes) -> tuple[str, ...]:
    del data
    raise AssertionError("text-layer reading is not part of this structured-record test")


def _unused_text_reader(
    _transcription: DocumentTranscription,
    _settings: Settings,
    _consent_token: EvidenceConsentProof | None,
    _authority_values: object,
) -> InvoiceDraft:
    raise AssertionError("text reading is not part of this structured-record test")


def _unused_supply_nature(
    _transcription: DocumentTranscription,
    _settings: Settings,
    _consent_token: EvidenceConsentProof | None,
) -> SupplyNatureProposalResult | None:
    raise AssertionError("supply-nature proposal is not part of this structured-record test")


def _unused_vision_reader(
    _images: tuple[VisionImage, ...],
    _prompt: str,
    _settings: Settings,
    _consent_token: EvidenceConsentProof | None,
) -> DocumentTranscription:
    raise AssertionError("vision reading is not part of this structured-record test")


def _unused_consent_binding_error(_facts: dict[str, object]) -> Exception:
    raise AssertionError("consent binding is not part of this structured-record test")


def _draft_for(record: StructuredInvoiceRecord) -> InvoiceDraft:
    evidence = EvidenceInput(
        mime_type="application/xml",
        document_shape=record.shape,
        data=_DATA,
        content_sha256=sha256(_DATA).hexdigest(),
        evidence_id="ev-structured-category",
        attachment_id=None,
    )

    def resolve_evidence_input(
        _bucket_id: str,
        _evidence_id: str | None,
        _attachment_id: str | None,
        _settings: Settings,
    ) -> EvidenceInput:
        return evidence

    def parse_structured_invoice(data: bytes, *, authority: GovernedFactSource) -> StructuredInvoiceRecord:
        del authority
        assert data == _DATA
        return record

    ports = InvoiceDraftExtractionPorts(
        resolve_evidence_input=resolve_evidence_input,
        evidence_input_ports=EvidenceInputPorts(document_shape_probe=_unused_document_shape_probe),
        text_layer_ports=EvidenceTextLayerPorts(extract_pages_text=_unused_text_layer),
        parse_structured_invoice=parse_structured_invoice,
        read_text=_unused_text_reader,
        propose_supply_nature=_unused_supply_nature,
        rasterise_pdf=lambda _data: (),
        transcribe_vision=_unused_vision_reader,
        consent_binding_error=_unused_consent_binding_error,
    )
    with bundled_indexed_authority().operation() as operation:
        legends = resolve_regime_legends(
            operation=operation, effective_date=default_invoice_extraction_period().end_date
        )
        return extract_invoice_draft_from_evidence(
            bucket_id="structured-category-bucket",
            evidence_id=evidence.evidence_id,
            ports=ports,
            operation=operation,
            legends=legends,
        )


def test_a_stated_reverse_charge_code_names_its_category_on_the_issue_date() -> None:
    """``AE`` is the UNTDID 5305 reverse-charge code, which the registry names a domestic reverse charge."""
    draft = _draft_for(_RECORD)

    assert draft.iva_category == IvaCategory("domestic_reverse_charge")


def test_a_stated_export_code_names_the_export_category() -> None:
    """``G`` is the UNTDID 5305 code for an export outside the EU."""
    draft = _draft_for(replace(_RECORD, iva_category_code="G"))

    assert draft.iva_category == IvaCategory("export_third_country_zero_rated")


@pytest.mark.parametrize("code", ["S", "ZZ"])
def test_a_code_that_names_no_special_category_leaves_the_category_unset(code: str) -> None:
    """The standard-rate code and an unknown code name no category, and none is guessed."""
    draft = _draft_for(replace(_RECORD, iva_category_code=code))

    assert draft.iva_category is None


def test_a_record_without_a_readable_issue_date_leaves_the_category_unset() -> None:
    """The category vocabulary is dated, so a code with no date to read it on names nothing."""
    draft = _draft_for(replace(_RECORD, invoice_date=None, issued_on=None))

    assert draft.iva_category is None


def test_a_record_stating_no_code_leaves_the_category_unset() -> None:
    """No stated code, no category."""
    draft = _draft_for(replace(_RECORD, iva_category_code=None))

    assert draft.iva_category is None
