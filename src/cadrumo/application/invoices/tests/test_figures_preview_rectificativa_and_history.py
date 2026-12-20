"""A credit note and an invoice older than the registry previews as add judges them, and a refusal says why."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from ....core.i18n.render import tr
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authority_lease_support import private_authority_lease
from ....domain.invoices.errors import InvoiceValidationError
from ....domain.invoices.figures import FigureFindingCode, line_amount_finding
from ....domain.invoices.rule_findings import InvoiceRuleFindingCode
from ....domain.iva.schema import InvoiceKind
from ...operations.error_detail import operation_refusal_words, served_words_language
from ...operations.public_scalar import PublicDecimal
from ..catalogue_add_contracts import InvoiceAddLine, InvoiceAddRequest
from ..catalogue_add_operation import build_invoice_from_add_request
from ..figures_preview_contracts import InvoiceFiguresPreviewRequest, InvoiceFiguresPreviewResult
from ..figures_preview_operation import preview_invoice_figures
from ..figures_preview_rule_findings import rule_finding_of
from .figures_preview_support import APRIL, NoRate, preview_draft, preview_line

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_RECTIFICATION = {
    "invoice_class": "RECTIFICATIVA",
    "series": "AB",
    "invoice_number": "AB-2",
    "rectifies_invoice_number": "AB-1",
    "rectification_method": "diferencia",
    "rectification_cause": "otra_modificacion",
    "rectification_direction": "minoracion",
}


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with private_authority_lease() as leased:
        yield leased


def _preview(request: InvoiceFiguresPreviewRequest, operation: PinnedAuthorityOperation) -> InvoiceFiguresPreviewResult:
    return preview_invoice_figures(request, operation=operation, rate_provider=NoRate())


def _added_id(draft: InvoiceFiguresPreviewRequest, operation: PinnedAuthorityOperation) -> str:
    """The id add's own construction gives the draft, built from the same facts the preview read."""
    payload = InvoiceAddRequest.model_validate(
        {
            **draft.model_dump(
                include={
                    "profile_id",
                    "kind",
                    "counterparty_name",
                    "counterparty_tax_id",
                    "counterparty_country",
                    "invoice_number",
                    "issued_at",
                    "currency",
                    "iva_category",
                    "invoice_class",
                    "series",
                    "rectifies_invoice_number",
                    "rectification_method",
                    "rectification_cause",
                    "rectification_direction",
                    "document_received_on",
                }
            ),
            "lines": tuple(
                InvoiceAddLine(
                    description=str(line.description),
                    quantity=line.quantity or PublicDecimal(decimal="1"),
                    unit_price=line.unit_price or PublicDecimal(decimal="0"),
                    subtotal=line.subtotal or PublicDecimal(decimal="0"),
                    iva_rate=str(line.iva_rate),
                    iva_amount=line.iva_amount or PublicDecimal(decimal="0"),
                )
                for line in draft.lines
            ),
        }
    )
    invoice, _advisory = build_invoice_from_add_request(
        payload=payload,
        business_premises_lease=None,
        profile=str(draft.profile_id),
        authority_operation=operation,
        rate_provider=NoRate(),
    )
    return invoice.invoice_id


def _credit_note(**overrides: object) -> InvoiceFiguresPreviewRequest:
    # A received credit note for 43.23 plus 21 % IVA: base 43.23, cuota 43.23 x 0.21 = 9.0783 -> 9.08.
    line = preview_line(unit_price="43.23", subtotal="43.23", iva_amount="9.08")
    return preview_draft(line, **{**_RECTIFICATION, **overrides})


def test_a_received_credit_note_with_positive_amounts_and_its_direction_previews_as_add_accepts_it(
    operation: PinnedAuthorityOperation,
) -> None:
    draft = _credit_note(document_received_on=APRIL + timedelta(days=5))

    answer = _preview(draft, operation=operation)

    assert answer.verdict == "would_accept", answer.rule_findings
    assert answer.rule_findings == ()
    assert answer.invoice_id == _added_id(draft, operation)


def test_a_rectification_direction_the_registry_does_not_declare_is_refused_naming_its_cause(
    operation: PinnedAuthorityOperation,
) -> None:
    answer = _preview(_credit_note(rectification_direction="credit_note"), operation=operation)

    assert answer.verdict == "would_refuse"
    other = [item for item in answer.rule_findings if item.code is InvoiceRuleFindingCode.OTHER_INVOICE_RULE]
    assert len(other) == 1
    assert other[0].fields == ("rectification_direction",)
    values = {item.key: item.value for item in other[0].values}
    assert values["fields"] == "rectification_direction"
    assert "accepted values: minoracion, aumento" in str(values["cause"])


def test_a_refusal_naming_no_rule_carries_its_cause_and_fields() -> None:
    refused = InvoiceValidationError(
        "invoice_id must match the stable hash", context={"fields": ("invoice_id", "issued_at")}
    )

    finding = rule_finding_of(refused)

    assert finding.code is InvoiceRuleFindingCode.OTHER_INVOICE_RULE
    assert finding.fields == ("invoice_id", "issued_at")
    assert finding.values == {"cause": "invoice_id must match the stable hash", "fields": "invoice_id, issued_at"}


def test_a_negative_line_stays_refused_and_says_how_a_credit_note_is_recorded(
    operation: PinnedAuthorityOperation,
) -> None:
    answer = _preview(preview_draft(preview_line(unit_price="-43.23", iva_rate="RATE_0")), operation=operation)

    assert answer.verdict == "would_refuse"
    negative = [item for item in answer.findings if item.code is FigureFindingCode.LINE_AMOUNT_NEGATIVE]
    assert negative
    assert negative[0].label_key == "application.invoices.figures_preview.finding.line_amount_negative"
    refused = line_amount_finding(Decimal("-43.23"))
    assert refused is not None
    assert "invoice_class RECTIFICATIVA with positive amounts and rectification_direction minoracion" in (
        refused.message
    )
    # The preview says what add says when it refuses the same line: the served sentence of its refusal.
    draft = preview_draft(preview_line(unit_price="-43.23", subtotal="-43.23", iva_amount="0", iva_rate="RATE_0"))
    with pytest.raises((InvoiceValidationError, ValidationError)) as added:
        _added_id(draft, operation)
    served = operation_refusal_words(added.value)
    assert served is not None
    previewed = [item for item in _preview(draft, operation=operation).findings if item.code is negative[0].code]
    assert previewed
    assert previewed[0].words == served[0]
    assert previewed[0].words == tr(negative[0].label_key, locale=served_words_language().value)
    assert "RECTIFICATIVA" in previewed[0].words
    assert "minoracion" in previewed[0].words


@pytest.mark.parametrize("stated", ["rectificativa", "R1", "credit_note"])
def test_an_undeclared_class_lists_the_classes_the_registry_accepts(
    stated: str,
    operation: PinnedAuthorityOperation,
) -> None:
    answer = _preview(_credit_note(invoice_class=stated), operation=operation)

    assert answer.verdict == "would_refuse"
    undeclared = [item for item in answer.rule_findings if item.code is InvoiceRuleFindingCode.INVOICE_CLASS_UNDECLARED]
    assert len(undeclared) == 1
    accepted = {item.key: item.value for item in undeclared[0].values}["accepted"]
    assert set(str(accepted).split(", ")) == {"ORDINARIA", "SIMPLIFICADA", "RECTIFICATIVA"}


def test_an_issued_invoice_older_than_every_vocabulary_edition_previews_with_the_projection_warning(
    operation: PinnedAuthorityOperation,
) -> None:
    # Fifteen years below the registry floor lies before the first edition of every invoice
    # vocabulary (the classes are authored from RD 1619/2012's entry into force), so each projects.
    floor = operation.supported_filing_years().date_envelope().floor
    draft = preview_draft(
        preview_line(unit_price="100", subtotal="100", iva_rate="NOT_SUBJECT", iva_amount="0"),
        kind=InvoiceKind.ISSUED,
        counterparty_name="Example Ltd",
        counterparty_country="GB",
        counterparty_tax_id="GB02337236",
        invoice_number="X1",
        issued_at=floor.replace(year=floor.year - 15),
        iva_category="domestic_not_subject",
    )

    answer = _preview(draft, operation=operation)

    assert answer.verdict == "would_accept", answer.rule_findings
    projected = [item for item in answer.findings if item.code is FigureFindingCode.RATE_DATE_PROJECTED]
    assert len(projected) == 1
    assert projected[0].severity == "warning"
    assert answer.invoice_id == _added_id(draft, operation)
