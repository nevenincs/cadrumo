"""Narrow hard-cut contracts for invoice-backed withholding CLI capture."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
import typer
from pydantic import ValidationError

from cadrumo.application.aggregation.tests.withholding_filer_profile_support import quarterly_filer_cadence
from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource
from cadrumo.tests.withholding_zero_blocks import zeroed_withholding_blocks

from ....application.aggregation.invoice_retencion import (
    InvoiceWithholdingEvidenceRequest,
    build_invoice_withholding_capture,
)
from ....application.aggregation.withholding_recognition import (
    WithholdingIncomeKind,
    WithholdingRecipientTaxRegime,
    WithholdingRecipientTaxStatus,
)
from ....core.aggregation import RetencionClave
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.withholding_bindings import WithholdingObservation
from ....domain.invoices.enums import IvaRate, PaymentStatus, iva_rate_percentage
from ....domain.invoices.models import Invoice, InvoiceLine
from ....domain.iva.schema import InvoiceKind, IvaCategory

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]


def _invoice(authority: GovernedFactSource) -> Invoice:
    base = Decimal("1000.00")
    rate = iva_rate_percentage(IvaRate.from_registry("RATE_21"), date(2025, 3, 31), authority=authority)
    assert rate is not None
    line = InvoiceLine(
        description="Professional services",
        quantity=Decimal("1"),
        unit_price=base,
        subtotal=base,
        iva_rate=IvaRate.from_registry("RATE_21"),
        iva_amount=base * rate,
    )
    return Invoice.model_validate(
        {
            "bucket_id": "00000000-0000-4000-8000-000000000452",
            "kind": InvoiceKind.RECEIVED,
            "invoice_number": "CLI-WITHHOLDING-001",
            "issued_at": date(2025, 3, 31),
            "counterparty_name": "Resident professional SL",
            "counterparty_tax_id": "B00015016",
            "counterparty_country": "ES",
            "base_total": base,
            "iva_total": line.iva_amount,
            "grand_total": base + line.iva_amount,
            "currency": "EUR",
            "lines": (line,),
            "payment_status": PaymentStatus.PAID,
            "iva_category": IvaCategory("domestic_general"),
            "retention_rate": Decimal("0.19"),
            "retention_amount": Decimal("190.00"),
        }
    )


def _request(invoice: Invoice) -> InvoiceWithholdingEvidenceRequest:
    return InvoiceWithholdingEvidenceRequest.model_validate(
        {
            "invoice_id": invoice.invoice_id,
            "income_kind": WithholdingIncomeKind.PROFESSIONAL,
            "scheme": "actividades_profesionales",
            "recipient_tax_status": WithholdingRecipientTaxStatus.RESIDENT,
            "recipient_tax_regime": WithholdingRecipientTaxRegime.IRPF,
            "payment_event_id": "payment-q2",
            "payment_occurred_on": date(2025, 4, 2),
            "allocation_id": "allocation-q2",
            "allocated_base": Decimal("500.00"),
            "allocated_withholding": Decimal("95.00"),
            "allocated_settlement": Decimal("510.00"),
            "idempotency_key": "cli-payment-q2",
            "modelo_190_detail": _annual_detail(invoice),
        }
    )


def _capital_request(invoice: Invoice) -> InvoiceWithholdingEvidenceRequest:
    """Build the public payload for an unpaid, exigible capital allocation."""
    return InvoiceWithholdingEvidenceRequest.model_validate(
        {
            "invoice_id": invoice.invoice_id,
            "income_kind": WithholdingIncomeKind.ORDINARY_MOVABLE_CAPITAL,
            "scheme": "intereses",
            "recipient_tax_status": WithholdingRecipientTaxStatus.RESIDENT,
            "recipient_tax_regime": WithholdingRecipientTaxRegime.IRPF,
            "exigibility_event_id": "capital-exigibility-q4",
            "exigibility_occurred_on": date(2025, 12, 15),
            "allocation_id": "capital-allocation-q4",
            "allocated_base": Decimal("500.00"),
            "allocated_withholding": Decimal("95.00"),
            "allocated_settlement": Decimal("0.00"),
            "idempotency_key": "cli-capital-q4",
        }
    )


def _annual_detail(invoice: Invoice) -> WithholdingObservation:
    return WithholdingObservation(
        source_id=invoice.invoice_id,
        perceptor_tax_id=invoice.counterparty_tax_id or "",
        perceptor_legal_name=invoice.counterparty_name,
        transaction_date=date(2025, 4, 2),
        clave=RetencionClave.from_registry("G"),
        percibido_dinerario=Decimal("500.00"),
        retencion_practicada=Decimal("95.00"),
        **zeroed_withholding_blocks(),
        base_retenciones=Decimal("500.00"),
        porcentaje_retencion=Decimal("19"),
    )


def test_invoice_liability_revision_is_stable_across_unrelated_catalogue_revisions(
    operation: GovernedFactSource,
) -> None:
    """A different invoice write cannot consume or strand this invoice's capacity."""
    invoice = _invoice(authority=operation)
    first = build_invoice_withholding_capture(
        invoice,
        catalogue_revision_id="a" * 64,
        request=_request(invoice),
        applicable_year=2025,
        cadence=quarterly_filer_cadence(2025),
        authority=operation,
    )
    later = build_invoice_withholding_capture(
        invoice,
        catalogue_revision_id="b" * 64,
        request=_request(invoice),
        applicable_year=2025,
        cadence=quarterly_filer_cadence(2025),
        authority=operation,
    )

    assert first.catalogue_read_revision_id != later.catalogue_read_revision_id
    assert first.command.source_revision_id == later.command.source_revision_id
    assert first.command.liability_snapshot.source_revision_id == first.command.source_revision_id


def test_cli_evidence_shape_refuses_a_caller_authored_recognition_date(operation: GovernedFactSource) -> None:
    """The transport accepts dated events, never a derived filing coordinate."""
    invoice = _invoice(authority=operation)
    payload = _request(invoice).model_dump(mode="json") | {"recognized_on": "2025-04-02"}

    with pytest.raises(ValidationError, match="recognized_on"):
        InvoiceWithholdingEvidenceRequest.model_validate(payload)


def test_capital_cli_evidence_derives_the_123_exigibility_period_without_a_payment(
    operation: GovernedFactSource,
) -> None:
    """The public request carries evidence, never a caller-selected 123 quarter."""
    from ..modelo_aggregate_commands import parse_typed_cli_observations

    invoice = _invoice(authority=operation)
    parsed = parse_typed_cli_observations(
        [_capital_request(invoice).model_dump_json()],
        model=InvoiceWithholdingEvidenceRequest,
        flag="--received-invoice-retencion",
    )
    assert len(parsed) == 1
    request = parsed[0]
    capture = build_invoice_withholding_capture(
        invoice,
        catalogue_revision_id="a" * 64,
        request=request,
        applicable_year=2025,
        cadence=quarterly_filer_cadence(2025),
        authority=operation,
    )

    assert capture.scope.modelo == "123"
    assert capture.scope.period == Period.from_year_and_code(2025, "4T")
    evidence = capture.command.recognition_evidence
    assert evidence.exigibility is not None
    assert evidence.exigibility.event_id == "capital-exigibility-q4"
    assert evidence.payment_or_satisfaction is None


@pytest.mark.parametrize(
    ("update", "message"),
    (
        ({"payment_event_id": "half-payment"}, "payment evidence requires both event id and date"),
        ({"exigibility_occurred_on": None}, "exigibility evidence requires both event id and date"),
    ),
)
def test_capital_cli_evidence_refuses_partial_underlying_events(
    update: dict[str, object], message: str, operation: GovernedFactSource
) -> None:
    """A CLI payload cannot create an event identity without its legal date."""
    from ..modelo_aggregate_commands import parse_typed_cli_observations

    invoice = _invoice(authority=operation)
    payload = json.loads(_capital_request(invoice).model_dump_json()) | update

    with pytest.raises(typer.BadParameter, match=message) as exc_info:
        parse_typed_cli_observations(
            [json.dumps(payload)],
            model=InvoiceWithholdingEvidenceRequest,
            flag="--received-invoice-retencion",
        )

    assert isinstance(exc_info.value.__cause__, ValidationError)


def test_modelo_aggregate_module_no_longer_exposes_direct_retencion_persistence() -> None:
    """The 111/115/123 CLI module has no direct set-replace mutation helper."""
    from .. import modelo_aggregate_commands

    for helper in ("persist_retencion_observations", "persist_cli_owned_observations"):
        assert not hasattr(modelo_aggregate_commands, helper)
        assert not hasattr(modelo_aggregate_commands, f"_{helper}")


def test_modelo_aggregate_keeps_capital_out_of_the_raw_mutation_path(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The 123 transport remains gated until its annual and count contracts are complete.

    Its window is only read back, never written from invoice evidence: capital
    withholding enters through the paying ledger transaction.
    """
    from .. import modelo_aggregate_commands

    assert "123" in modelo_aggregate_commands.periodic_withholding_modelos()
    with pytest.raises(typer.BadParameter):
        modelo_aggregate_commands.refuse_m123_invoice("123", ["{}"], authority=authority_operation)
    modelo_aggregate_commands.refuse_m123_invoice("111", ["{}"], authority=authority_operation)


def test_rent_cli_evidence_refuses_missing_property_detail(operation: GovernedFactSource) -> None:
    """Public rent capture cannot create periodic evidence that strands Modelo 180."""
    invoice = _invoice(authority=operation)
    request = _request(invoice).model_copy(
        update={
            "income_kind": WithholdingIncomeKind.URBAN_RENT,
            "scheme": "arrendamiento_urbano",
        }
    )

    with pytest.raises(ValidationError, match="urban rent requires Modelo 180 property detail"):
        build_invoice_withholding_capture(
            invoice,
            catalogue_revision_id="a" * 64,
            request=request,
            applicable_year=2025,
            cadence=quarterly_filer_cadence(2025),
            authority=operation,
        )


def test_professional_cli_evidence_refuses_missing_modelo_190_detail(operation: GovernedFactSource) -> None:
    """Public 111 evidence cannot leave a totals-only annual Modelo 190 row."""
    invoice = _invoice(authority=operation)
    request = _request(invoice).model_copy(update={"modelo_190_detail": None})

    with pytest.raises(ValidationError, match="Modelo 190 annual detail"):
        build_invoice_withholding_capture(
            invoice,
            catalogue_revision_id="a" * 64,
            request=request,
            applicable_year=2025,
            cadence=quarterly_filer_cadence(2025),
            authority=operation,
        )
