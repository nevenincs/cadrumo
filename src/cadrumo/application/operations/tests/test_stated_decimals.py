"""A decimal a request states is read one way or refused, in every family of requests that carries one."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import date
from decimal import Decimal

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError, field_validator

from ....core.decimal.request_text import ThousandsReadingError
from ....core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ....core.request_faults import request_faults
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.contribuyente.inventory.records import MovementRecord
from ....domain.contribuyente.inventory.valuation import inventory_acquisition_fingerprint
from ....domain.invoices.models import derive_invoice_id
from ....domain.iva.schema import InvoiceKind
from ....domain.modelos.calculation_revision_identity import detail_row_amount_text
from ....domain.renta.actividad_asset.disposal import ActivityAssetDisposal, ActivityAssetDisposalReason
from ...actividad_asset.activity_asset_contracts import ActivityAssetDisposalCalculateRequest
from ...actividad_asset.operation_dtos import ActivityAssetDisposalSnapshot
from ...inventory.registered_requests import (
    InventoryAcquisitionCostRequest,
    InventoryCreateRequest,
    InventoryMovementAddRequest,
)
from ...invoices.catalogue_add_contracts import InvoiceAddRequest
from ...invoices.catalogue_update_operation import InvoiceUpdateValues
from ...invoices.figures_preview_contracts import InvoiceFiguresPreviewRequest
from ...ledger.invoice_evidence_confirm_operation import LedgerEvidenceConfirmRequest
from ...modelo.edit_apply_row_contracts import Modelo184MemberRowWireV1, ModeloDetailRowWireV1
from ...modelo.work_amend_contracts import ModeloWorkAmendOverride
from ...user_profile.profile_operation_contracts import ProfilePlantillaMediaSet
from ..public_scalar import PublicDecimal, require_stated_decimal, require_stated_decimals, stated_decimal

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE = "5aa00000-0000-4000-8000-0000000000aa"
_YEAR = filing_year_envelope().horizon
_DAY = f"{_YEAR}-04-15"
_ROW: TypeAdapter[ModeloDetailRowWireV1] = TypeAdapter(ModeloDetailRowWireV1)

type _Read = Callable[[str], object]


def _wire(text: str) -> dict[str, str]:
    return {"decimal": text}


def _json[ModelT: BaseModel](model: type[ModelT], document: Mapping[str, object]) -> ModelT:
    """Read a document as the operation host reads a client's request."""
    return model.model_validate_json(json.dumps(document))


def _invoice(**values: object) -> InvoiceAddRequest:
    return _json(
        InvoiceAddRequest,
        {
            "profile_id": _PROFILE,
            "kind": "received",
            "counterparty_name": "Synthetic supplier",
            "counterparty_country": "ES",
            "invoice_number": "S-1",
            "issued_at": _DAY,
            "currency": "EUR",
            **values,
        },
    )


def _line(**values: object) -> dict[str, object]:
    return {
        "description": "Service",
        "quantity": _wire("1"),
        "unit_price": _wire("1"),
        "subtotal": _wire("1"),
        "iva_rate": "RATE_21",
        "iva_amount": _wire("1"),
        **values,
    }


def _movement(**values: object) -> InventoryMovementAddRequest:
    return _json(
        InventoryMovementAddRequest,
        {
            "profile_id": _PROFILE,
            "actividad_id": "act-1",
            "year": _YEAR,
            "movement_id": "m-1",
            "movement_date": _DAY,
            "kind": "cogs",
            "quantity": _wire("1"),
            **values,
        },
    )


def _member_row(**values: object) -> Modelo184MemberRowWireV1:
    row = {"row_type": "miembro", "nif": "00000000T", "porcentaje": "50", "importe": "1", "clave": "A", **values}
    read = _ROW.validate_json(json.dumps(row))
    assert isinstance(read, Modelo184MemberRowWireV1)
    return read


def _confirmation(text: str) -> LedgerEvidenceConfirmRequest:
    return _json(
        LedgerEvidenceConfirmRequest,
        {
            "profile_id": _PROFILE,
            "evidence_id": "e" * 16,
            "expected_source_sha256": "a" * 64,
            "expected_draft_review_sha256": "b" * 64,
            "kind": "received",
            "taxable_base": text,
        },
    )


def _disposal(text: str) -> ActivityAssetDisposalCalculateRequest:
    return _json(
        ActivityAssetDisposalCalculateRequest,
        {
            "profile_id": _PROFILE,
            "asset_id": "a-1",
            "disposal": {
                "disposal_date": _DAY,
                "reason": "sale",
                "proceeds": _wire(text),
                "transmission_costs": _wire("0"),
            },
        },
    )


_FIELDS: tuple[tuple[str, _Read, tuple[str | int, ...]], ...] = (
    ("invoice base", lambda text: _invoice(taxable_base=_wire(text)), ("taxable_base",)),
    (
        "invoice rate of exchange",
        lambda text: _invoice(taxable_base=_wire("1"), declared_fx_rate=_wire(text)),
        ("declared_fx_rate",),
    ),
    ("invoice line quantity", lambda text: _invoice(lines=[_line(quantity=_wire(text))]), ("lines", 0, "quantity")),
    ("invoice line price", lambda text: _invoice(lines=[_line(unit_price=_wire(text))]), ("lines", 0, "unit_price")),
    ("invoice correction", lambda text: _json(InvoiceUpdateValues, {"total": _wire(text)}), ("total",)),
    (
        "invoice preview",
        lambda text: _json(InvoiceFiguresPreviewRequest, {"profile_id": _PROFILE, "base_total": _wire(text)}),
        ("base_total",),
    ),
    (
        "inventory opening",
        lambda text: _json(
            InventoryCreateRequest,
            {
                "profile_id": _PROFILE,
                "actividad_id": "act-1",
                "year": _YEAR,
                "valuation_method": "FIFO",
                "opening_stock": _wire(text),
            },
        ),
        ("opening_stock",),
    ),
    ("inventory quantity", lambda text: _movement(quantity=_wire(text)), ("quantity",)),
    ("inventory unit cost", lambda text: _movement(unit_cost=_wire(text)), ("unit_cost",)),
    ("modelo row amount", lambda text: _member_row(importe=text), ("miembro", "importe")),
    ("modelo row share", lambda text: _member_row(porcentaje=text), ("miembro", "porcentaje")),
    ("amended casilla", lambda text: ModeloWorkAmendOverride(casilla_id="01", value=text), ("value",)),
    ("confirmed document base", _confirmation, ("taxable_base",)),
    ("asset disposal proceeds", _disposal, ("disposal", "proceeds")),
    (
        "average workforce",
        lambda text: _json(ProfilePlantillaMediaSet, {"average_workforce": text, "state": "observed"}),
        ("average_workforce",),
    ),
)
_CASES = pytest.mark.parametrize(
    ("read", "location"), [case[1:] for case in _FIELDS], ids=[case[0] for case in _FIELDS]
)


@_CASES
@pytest.mark.parametrize("text", ["84.500", "84.505", "7.891", "-1.000"])
def test_a_point_that_may_separate_thousands_is_refused_at_its_field(
    read: _Read, location: tuple[str | int, ...], text: str
) -> None:
    with pytest.raises(ValidationError) as refused:
        read(text)

    (fault,) = request_faults(refused.value)
    assert fault.location == location
    assert "1.2340" in fault.message
    assert "1234.50" in fault.message
    assert text not in fault.message


@_CASES
@pytest.mark.parametrize("text", ["84.5", "84.50", "0.125", "1234", "1234.567", "1.2340"])
def test_a_number_that_reads_one_way_is_taken(read: _Read, location: tuple[str | int, ...], text: str) -> None:
    assert read(text) is not None


@_CASES
@pytest.mark.parametrize("text", ["84,50", "1.234,56", "1e3", "NaN", ""])
def test_other_text_is_refused_by_the_request_itself(read: _Read, location: tuple[str | int, ...], text: str) -> None:
    with pytest.raises(ValidationError):
        read(text)


def _purchase(consideration: str) -> InventoryAcquisitionCostRequest:
    kinds = ("purchase_invoice", "attributable_cost_review", "iva_recoverability_review")
    return _json(
        InventoryAcquisitionCostRequest,
        {
            "consideration_excluding_iva": _wire(consideration),
            "consideration_iva_amount": _wire("17.75"),
            "consideration_deductible_iva_ratio": _wire("1"),
            "attributable_cost_components": [],
            "evidence": [
                {"reference": {"reference": kind}, "evidence_kind": kind, "content_digest": digit * 64}
                for kind, digit in zip(kinds, "abc", strict=True)
            ],
            "completeness": {
                "consideration_evidence": {"reference": "purchase_invoice"},
                "attributable_cost_review_evidence": {"reference": "attributable_cost_review"},
                "iva_recoverability_review_evidence": {"reference": "iva_recoverability_review"},
            },
        },
    )


def test_two_spellings_of_one_amount_give_one_invoice_id() -> None:
    def identity(text: str) -> str:
        stated = _invoice(taxable_base=_wire("1"), total=_wire(text)).total
        assert stated is not None
        return derive_invoice_id(
            kind=InvoiceKind.RECEIVED,
            invoice_number="S-1",
            issued_at=date(_YEAR, 4, 15),
            counterparty_tax_id=None,
            currency="EUR",
            grand_total=Decimal(stated.decimal),
        )

    assert identity("84.50") == identity("84.5")
    assert identity("84.50") != identity("845")


def test_two_spellings_of_one_amount_give_one_detail_row_identity() -> None:
    def identity(text: str) -> str:
        return detail_row_amount_text(_member_row(importe=text).to_row().importe)

    assert identity("84.50") == identity("84.5")


def test_a_stated_decimal_keeps_its_text_and_an_echoed_one_is_not_judged() -> None:
    class Request(BaseModel):
        model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

        stated: PublicDecimal
        read_back: PublicDecimal

        _stated = field_validator("stated")(require_stated_decimal)

    request = _json(Request, {"stated": _wire("84.50"), "read_back": _wire("84.500")})

    assert (request.stated.decimal, request.read_back.decimal) == ("84.50", "84.500")


@pytest.mark.parametrize(
    ("value", "text"), [("1.234", "1.2340"), ("-84.500", "-84.5000"), ("84.50", "84.50"), ("1E+3", "1000")]
)
def test_a_known_number_is_written_so_that_a_request_takes_it_back(value: str, text: str) -> None:
    written = stated_decimal(Decimal(value))

    assert written.decimal == text
    assert Decimal(written.decimal) == Decimal(value)
    assert require_stated_decimal(written) == written


def test_a_recorded_number_a_read_serves_can_be_stated_again() -> None:
    recorded = ActivityAssetDisposal(
        disposal_date=date(_YEAR, 4, 15),
        reason=ActivityAssetDisposalReason.SALE,
        proceeds=Decimal("84.50"),
        transmission_costs=Decimal("0.00"),
    )
    served = ActivityAssetDisposalSnapshot.from_domain(recorded)

    assert served.proceeds.decimal == "84.50"
    assert require_stated_decimals(served).to_domain() == recorded


def test_a_nested_refusal_says_where_in_the_stated_value_the_number_is() -> None:
    election = ActivityAssetDisposalSnapshot(
        disposal_date=date(_YEAR, 4, 15),
        reason=ActivityAssetDisposalReason.SALE,
        proceeds=PublicDecimal(decimal="1"),
        transmission_costs=PublicDecimal(decimal="1.234"),
    )

    with pytest.raises(ThousandsReadingError) as refused:
        require_stated_decimals(election)

    assert refused.value.path == ("transmission_costs",)


def test_two_spellings_of_one_cost_give_one_purchase_fingerprint() -> None:
    def fingerprint(text: str) -> str:
        return inventory_acquisition_fingerprint(
            MovementRecord.from_purchase_acquisition(
                movement_id="m-1",
                movement_date=date(_YEAR, 4, 15),
                sku="widget",
                quantity=Decimal("2"),
                acquisition_cost=_purchase(text).to_domain(),
            )
        )

    assert fingerprint("84.50") == fingerprint("84.5")
    with pytest.raises(ValidationError):
        _purchase("84.500")
