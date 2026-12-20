"""Strict roundtrip across the encrypted InvoiceCatalogue boundary.

:class:`InvoiceCatalogueRepository` persists :class:`InvoiceCatalogue` (a
keyed mapping of typed :class:`Invoice` records) through
:class:`~adapters.persistence.storage.SecureObjectRepository` at
``SensitivityClass.FINANCIAL``.

The sibling adapter-level test
(``adapters/persistence/profile/tests/test_invoices_secure_storage_roundtrip.py``)
already exercises the plain domestic-invoice shape, including a populated
``notes`` and ``linked_transaction_ids``. This test fills the remaining
coverage gap: every optional :class:`Invoice` (and :class:`InvoiceLine`)
field that fixture still leaves at its default (``bucket_id``,
``iva_category``, ``operation_type``, ``travel_agency_mediation``,
``collected_on_behalf_of_tax_id``, ``collected_on_behalf_of_name``,
``is_subvencion_ayuda``, ``oss_ioss_regime``,
``oss_transaction_kind``, ``oss_rate_kind``, ``retention_rate``,
``retention_amount``, ``payment_id``) is populated with a non-default value
here, split across a domestic professional invoice (retention-bearing) and a
cross-border OSS consumer invoice (the union-scheme axis). A save-drops-field
regression on any of these optional fields is invisible unless a roundtrip
fixture actually populates them.

The record-lifecycle stamps (``created_at``, ``updated_at``) carry their own
fixture and proof pair rather than riding the two above, because what they must
be shown to survive is their distinctness from ``issued_at``: a fixture reusing
the document date for either would pass while the boundary confused when the
DOCUMENT was issued with when the RECORD was entered.
"""

from __future__ import annotations

import json as _json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository, invoice_object_key
from cadrumo.adapters.persistence.storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from cadrumo.core.aggregation import IntracomOperationType, TravelAgencyMediationType
from cadrumo.core.classification.policies import SensitivityClass
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_boundary import authority_context
from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource
from cadrumo.domain.calculations.registry.iva_category_catalogue import require_iva_category
from cadrumo.domain.calculations.registry.iva_rate_kind_catalogue import require_iva_rate_kind
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.calculations.registry.travel_agency_mediation import require_travel_agency_mediation
from cadrumo.domain.currency.service import ECB_RATE_SOURCE_ID
from cadrumo.domain.invoices.catalogue import InvoiceCatalogue
from cadrumo.domain.invoices.enums import (
    InvoiceClass,
    InvoiceOperationDateRole,
    PaymentStatus,
    advance_payment_received_role,
    invoice_class_rectificativa,
    invoice_class_simplificada,
    operation_performed_role,
    resolve_iva_rate_token,
)
from cadrumo.domain.invoices.errors import InvoiceValidationError
from cadrumo.domain.invoices.models import Invoice, InvoiceLine
from cadrumo.domain.iva.classification import TransactionKind, require_transaction_kind
from cadrumo.domain.iva.oss import OssIossRegime, require_oss_ioss_regime
from cadrumo.domain.iva.schema import InvoiceKind, IvaCategory, IvaRateKind

FILING_YEAR = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("governed_fact_scope")]

# Mirrors the persistence contract declared in
# ``adapters/persistence/profile/invoices.py`` (namespace and envelope schema
# version). Each invoice is stored as its own row under the key
# :func:`invoice_object_key` names.
_INVOICE_NAMESPACE = "cadrumo.domain.invoices"
_INVOICE_CATALOGUE_VERSION = 1

_HEX64_A = "a" * 64
_HEX64_B = "b" * 64
_HEX64_C = "c" * 64


def _domestic_retention_invoice(authority: GovernedFactSource) -> Invoice:
    """Domestic ISSUED invoice populating the retention + identification axis.

    Also populates the P06 identity/timing axes -- ``recargo_amount`` and
    ``suplido_amount`` (both ``Decimal | None`` fields under the same strict
    JSON-coercion needs as ``retention_amount``), the rectificativa
    ``series`` / ``rectifies_invoice_number`` pair, and ``operation_date`` /
    ``operation_date_role`` -- so a save-drops-field regression on any of them
    is not invisible the way it was for ``recargo_amount`` before this
    fixture populated it (a JSON round-trip is the only path that exercises
    the strict-mode Decimal coercion these fields need).
    """

    issued_at = date(FILING_YEAR, 4, 10)
    operation_date = date(FILING_YEAR, 4, 8)
    with bundled_indexed_authority().operation() as operation:
        return Invoice.model_validate(
            {
                "kind": InvoiceKind.ISSUED,
                "invoice_class": invoice_class_rectificativa(effective_date=issued_at, authority=operation),
                "series": "R",
                "rectifies_invoice_number": "F-2025-099",
                "invoice_number": "F-2025-100",
                "issued_at": issued_at,
                "operation_date": operation_date,
                "operation_date_role": operation_performed_role(effective_date=operation_date, authority=operation),
                "counterparty_name": "Consultora Ibérica SL",
                "counterparty_tax_id": "B00015016",
                "counterparty_country": "ES",
                "bucket_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "base_total": Decimal("1000.00"),
                "iva_total": Decimal("210.00"),
                "grand_total": Decimal("1287.00"),
                "currency": "EUR",
                "lines": (
                    InvoiceLine(
                        description="Servicios de consultoría",
                        quantity=Decimal("10"),
                        unit_price=Decimal("100.00"),
                        subtotal=Decimal("1000.00"),
                        iva_rate=resolve_iva_rate_token("RATE_21", operation_date, authority=operation),
                        iva_amount=Decimal("210.00"),
                        spending_category_id="consultoria",
                    ),
                ),
                "payment_status": PaymentStatus.PARTIALLY_PAID,
                "linked_transaction_ids": (_HEX64_A, _HEX64_B),
                "notes": "Factura con retención IRPF aplicable a profesional.",
                "iva_category": require_iva_category(
                    "domestic_general",
                    effective_date=operation_date,
                    authority=operation,
                ),
                "retention_rate": Decimal("0.15"),
                "retention_amount": Decimal("150.00"),
                "recargo_amount": Decimal("52.00"),
                "suplido_amount": Decimal("25.00"),
                "payment_id": _HEX64_A,
                "travel_agency_mediation": require_travel_agency_mediation(
                    "mediated_service",
                    effective_date=operation_date,
                    authority=operation,
                ),
                "collected_on_behalf_of_tax_id": "A87654321",
                "collected_on_behalf_of_name": "Colegiado Beneficiario SL",
                "is_subvencion_ayuda": True,
            },
        )


def _oss_union_scheme_invoice(authority: GovernedFactSource) -> Invoice:
    """Cross-border ISSUED invoice populating the OSS union-scheme axis."""

    issued_at = date(FILING_YEAR, 5, 12)
    with bundled_indexed_authority().operation() as operation:
        return Invoice.model_validate(
            {
                "kind": InvoiceKind.ISSUED,
                "invoice_number": "F-2025-200",
                "issued_at": issued_at,
                "counterparty_name": "Privatkunde DE",
                "counterparty_tax_id": "DE123456789",
                "counterparty_country": "DE",
                "base_total": Decimal("500.00"),
                "iva_total": Decimal("95.00"),
                "grand_total": Decimal("595.00"),
                "currency": "EUR",
                "lines": (
                    InvoiceLine(
                        description="Servicio digital B2C",
                        quantity=Decimal("1"),
                        unit_price=Decimal("500.00"),
                        subtotal=Decimal("500.00"),
                        iva_rate=resolve_iva_rate_token("RATE_21", issued_at, authority=operation),
                        iva_amount=Decimal("95.00"),
                        spending_category_id="servicio-digital",
                        oss_rate_kind=require_iva_rate_kind(
                            "general",
                            effective_date=issued_at,
                            authority=operation,
                        ),
                    ),
                ),
                "payment_status": PaymentStatus.PAID,
                "iva_category": require_iva_category(
                    "intra_community_supply",
                    effective_date=issued_at,
                    authority=operation,
                ),
                "operation_type": IntracomOperationType.S,
                "oss_ioss_regime": require_oss_ioss_regime(
                    "union_scheme",
                    effective_date=issued_at,
                    authority=operation,
                ),
                "oss_transaction_kind": require_transaction_kind(
                    "oss_union_services",
                    effective_date=issued_at,
                    operation=operation,
                ),
                "payment_id": _HEX64_C,
            },
            context=authority_context(operation),
        )


def _populated_catalogue(authority: GovernedFactSource) -> InvoiceCatalogue:
    domestic = _domestic_retention_invoice(authority=authority)
    oss = _oss_union_scheme_invoice(authority=authority)
    return InvoiceCatalogue(invoices={domestic.invoice_id: domestic, oss.invoice_id: oss})


def test_invoice_catalogue_with_retention_and_oss_axes_survives_encrypted_storage_roundtrip(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """Every optional Invoice field round-trips through encrypted SQL."""

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        original = _populated_catalogue(authority=operation)
        repo = InvoiceCatalogueRepository()
        repo.save(original, operation=operation)
        loaded = InvoiceCatalogueRepository().load(operation=operation)

    assert loaded == original
    assert len(loaded.invoices) == 2
    _assert_domestic_retention_fields(next(v for v in loaded.values() if v.invoice_number == "F-2025-100"))
    _assert_oss_union_scheme_fields(next(v for v in loaded.values() if v.invoice_number == "F-2025-200"))


def _assert_domestic_retention_fields(domestic: Invoice) -> None:
    assert domestic.bucket_id == "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    assert domestic.iva_category == IvaCategory("domestic_general")
    assert domestic.retention_rate == Decimal("0.15")
    assert domestic.retention_amount == Decimal("150.00")
    assert domestic.payment_id == _HEX64_A
    assert domestic.linked_transaction_ids == (_HEX64_A, _HEX64_B)
    assert domestic.notes == "Factura con retención IRPF aplicable a profesional."
    assert domestic.operation_type is None
    assert domestic.travel_agency_mediation == TravelAgencyMediationType.from_registry("mediated_service")
    assert domestic.collected_on_behalf_of_tax_id == "A87654321"
    assert domestic.collected_on_behalf_of_name == "Colegiado Beneficiario SL"
    assert domestic.is_subvencion_ayuda is True
    assert domestic.oss_ioss_regime is None
    assert domestic.oss_transaction_kind is None
    assert domestic.invoice_class == InvoiceClass.from_registry("RECTIFICATIVA")
    assert domestic.series == "R"
    assert domestic.rectifies_invoice_number == "F-2025-099"
    assert domestic.operation_date == date(FILING_YEAR, 4, 8)
    assert domestic.operation_date_role == InvoiceOperationDateRole.from_registry("OPERATION_PERFORMED")
    assert domestic.recargo_amount == Decimal("52.00")
    assert domestic.suplido_amount == Decimal("25.00")


def _assert_oss_union_scheme_fields(oss: Invoice) -> None:
    assert oss.iva_category == IvaCategory("intra_community_supply")
    assert oss.operation_type is IntracomOperationType.S
    assert oss.oss_ioss_regime == OssIossRegime("union_scheme")
    assert oss.oss_transaction_kind == TransactionKind("oss_union_services")
    assert oss.payment_id == _HEX64_C
    assert oss.counterparty_eu_member_state is not None
    assert len(oss.lines) == 1
    assert oss.lines[0].oss_rate_kind == IvaRateKind("general")


def _delete_stored_invoice_field(profile: TestRuntimeProfile, invoice_id: str, field: str) -> object:
    """Remove ``field`` from one invoice's stored row and return the removed value."""
    object_key = invoice_object_key(invoice_id)
    record = profile.repository.load(
        _INVOICE_NAMESPACE,
        object_key,
        expected_class=SensitivityClass.FINANCIAL,
        max_supported_version=_INVOICE_CATALOGUE_VERSION,
    )
    assert record is not None
    envelope = _json.loads(record.payload.decode("utf-8"))
    removed = envelope["payload"].pop(field, None)
    profile.repository.save(
        namespace=_INVOICE_NAMESPACE,
        object_key=object_key,
        classification=record.classification,
        schema_version=record.schema_version,
        written_at=record.written_at,
        payload=_json.dumps(envelope).encode("utf-8"),
    )
    return removed


def test_invoice_catalogue_dropped_oss_transaction_kind_surfaces_at_load(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """Anti-tautology proof: dropping ``oss_transaction_kind`` on disk must surface.

    :class:`Invoice` enforces that ``oss_ioss_regime`` and
    ``oss_transaction_kind`` are supplied together (the
    ``_validate_oss_ioss_axes`` model validator). Persists an OSS invoice
    carrying both axes, then surgically deletes ``oss_transaction_kind`` from
    the encrypted JSON envelope while leaving ``oss_ioss_regime`` in place.
    A naive load would silently re-default ``oss_transaction_kind`` to
    ``None`` and return a catalogue that compares unequal to the original;
    the model's own cross-field invariant must instead refuse the load
    outright.

    If this test ever passes silently with the field dropped, the OSS/IOSS
    axis invariant is not actually enforced post-persistence and the
    boundary is tautological.
    """

    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        oss = _oss_union_scheme_invoice(authority=operation)
        catalogue = InvoiceCatalogue(invoices={oss.invoice_id: oss})
        InvoiceCatalogueRepository().save(catalogue, operation=operation)

        removed = _delete_stored_invoice_field(profile, oss.invoice_id, "oss_transaction_kind")
        assert removed == "oss_union_services", (
            "fixture must persist oss_transaction_kind for this proof to be meaningful"
        )

        with pytest.raises(InvoiceValidationError, match="supplied together"):
            InvoiceCatalogueRepository().load(operation=operation)


def _simplificada_advance_payment_invoice(authority: GovernedFactSource) -> Invoice:
    """A ticket-style invoice with no counterparty tax id and a pago anticipado.

    Populates the two P06 axes the fixtures above do not: a ``None``
    ``counterparty_tax_id`` (legal under RD 1619/2012 art. 6.1.d outside its
    three mandatory cases) and ``operation_date_role ==
    ADVANCE_PAYMENT_RECEIVED`` (LIVA art. 75.Dos).
    """

    issued_at = date(FILING_YEAR, 6, 20)
    operation_date = date(FILING_YEAR, 6, 15)
    with bundled_indexed_authority().operation() as operation:
        return Invoice.model_validate(
            {
                "kind": InvoiceKind.ISSUED,
                "invoice_class": invoice_class_simplificada(effective_date=issued_at, authority=operation),
                "invoice_number": "T-2025-500",
                "issued_at": issued_at,
                "operation_date": operation_date,
                "operation_date_role": advance_payment_received_role(
                    effective_date=operation_date, authority=operation
                ),
                "counterparty_name": "Cliente de mostrador",
                "counterparty_tax_id": None,
                "counterparty_country": "ES",
                "base_total": Decimal("40.00"),
                "iva_total": Decimal("8.40"),
                "grand_total": Decimal("48.40"),
                "currency": "EUR",
                "lines": (
                    InvoiceLine(
                        description="Reparación urgente",
                        quantity=Decimal("1"),
                        unit_price=Decimal("40.00"),
                        subtotal=Decimal("40.00"),
                        iva_rate=resolve_iva_rate_token("RATE_21", operation_date, authority=operation),
                        iva_amount=Decimal("8.40"),
                    ),
                ),
                "payment_status": PaymentStatus.PAID,
                "iva_category": require_iva_category(
                    "domestic_general",
                    effective_date=operation_date,
                    authority=operation,
                ),
            },
        )


def test_simplificada_advance_payment_invoice_survives_encrypted_storage_roundtrip(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """A ``None`` counterparty tax id and the pago-anticipado role both round-trip."""

    with isolated_runtime_profile(tmp_path=tmp_path):
        original = _simplificada_advance_payment_invoice(authority=operation)
        InvoiceCatalogueRepository().save(
            InvoiceCatalogue(invoices={original.invoice_id: original}), operation=operation
        )
        loaded = InvoiceCatalogueRepository().load(operation=operation)

    restored = next(iter(loaded.values()))
    assert restored == original
    assert restored.invoice_class == InvoiceClass.from_registry("SIMPLIFICADA")
    assert restored.counterparty_tax_id is None
    assert restored.operation_date == date(FILING_YEAR, 6, 15)
    assert restored.operation_date_role == InvoiceOperationDateRole.from_registry("ADVANCE_PAYMENT_RECEIVED")


def _foreign_currency_invoice(authority: GovernedFactSource) -> Invoice:
    """GBP invoice carrying the euro-conversion stamp resolved at ingest."""

    issued_at = date(FILING_YEAR, 3, 14)
    with bundled_indexed_authority().operation() as operation:
        return Invoice.model_validate(
            {
                "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
                "kind": InvoiceKind.RECEIVED,
                "invoice_number": "GB-2025-300",
                "issued_at": issued_at,
                "counterparty_name": "Acme Ltd",
                "counterparty_tax_id": "GB123456789",
                "counterparty_country": "GB",
                "base_total": Decimal("1000.00"),
                "iva_total": Decimal("0.00"),
                "grand_total": Decimal("1000.00"),
                "currency": "GBP",
                "lines": (
                    InvoiceLine(
                        description="Cloud services",
                        quantity=Decimal("1"),
                        unit_price=Decimal("1000.00"),
                        subtotal=Decimal("1000.00"),
                        iva_rate=resolve_iva_rate_token("NOT_SUBJECT", issued_at, authority=operation),
                        iva_amount=Decimal("0.00"),
                    ),
                ),
                "payment_status": PaymentStatus.PAID,
                # ECB EXR.D.GBP.EUR.SP00.A 2025-03-14 = 0.84183 (1 EUR = 0.84183 GBP);
                # the stored rate is the inverted GBP->EUR multiplier.
                "fx_rate": Decimal("1") / Decimal("0.84183"),
                "fx_rate_date": issued_at,
                "fx_rate_source": ECB_RATE_SOURCE_ID,
            },
        )


def test_foreign_currency_conversion_stamp_survives_encrypted_storage_roundtrip(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """The fx rate and its date round-trip, and the euro views re-derive from them."""

    with isolated_runtime_profile(tmp_path=tmp_path):
        original = _foreign_currency_invoice(authority=operation)
        repo = InvoiceCatalogueRepository()
        repo.save(InvoiceCatalogue(invoices={original.invoice_id: original}), operation=operation)
        loaded = InvoiceCatalogueRepository().load(operation=operation)

    restored = next(iter(loaded.values()))
    assert restored == original
    assert restored.fx_rate == Decimal("1") / Decimal("0.84183")
    assert restored.fx_rate_date == date(FILING_YEAR, 3, 14)
    assert restored.fx_rate_source == ECB_RATE_SOURCE_ID
    # 1000.00 GBP * (1 / 0.84183) = 1187.888... -> 1187.89 EUR
    assert restored.grand_total_eur == Decimal("1187.89")
    assert restored.base_total_eur == Decimal("1187.89")
    # The native totals are untouched: conversion is a derived view, not a rewrite.
    assert restored.grand_total == Decimal("1000.00")


@pytest.mark.parametrize("dropped_field", ["fx_rate_date", "fx_rate_source"])
def test_dropping_either_fx_provenance_field_surfaces_at_load(
    tmp_path: Path, dropped_field: str, operation: PinnedAuthorityOperation
) -> None:
    """Anti-tautology proof: deleting a stamp field on disk must refuse the load.

    ``fx_rate``, ``fx_rate_date`` and ``fx_rate_source`` are an all-or-nothing
    triple so a stored rate is always auditable: the date locates the
    observation and the source says whose published series to locate it in.
    Both companions are dropped in turn, because a proof that only ever removes
    the date leaves the source's half of the invariant untested and passing
    vacuously. Persists a converted GBP invoice, then surgically
    deletes the date from the encrypted envelope while leaving the rate. A naive
    load would re-default the date to ``None`` and return an invoice whose rate
    has no provenance -- and which still converts, so nothing downstream would
    notice. The model's own invariant must refuse the load instead.

    If this ever passes with the field dropped, the conversion stamp's
    coherence is not enforced post-persistence and the boundary is tautological.
    """

    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        invoice = _foreign_currency_invoice(authority=operation)
        InvoiceCatalogueRepository().save(InvoiceCatalogue(invoices={invoice.invoice_id: invoice}), operation=operation)

        removed = _delete_stored_invoice_field(profile, invoice.invoice_id, dropped_field)
        assert removed is not None, f"fixture must persist {dropped_field} for this proof to be meaningful"

        with pytest.raises(InvoiceValidationError, match="set together"):
            InvoiceCatalogueRepository().load(operation=operation)


def _record_lifecycle_stamped_invoice(authority: GovernedFactSource) -> Invoice:
    """Domestic invoice carrying both record-lifecycle timestamps non-default."""

    issued_at = date(FILING_YEAR, 5, 2)
    with bundled_indexed_authority().operation() as operation:
        return Invoice.model_validate(
            {
                "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
                "kind": InvoiceKind.ISSUED,
                "invoice_number": "ES-2025-900",
                "issued_at": issued_at,
                "counterparty_name": "Cliente Historico SL",
                "counterparty_tax_id": "B00015016",
                "counterparty_country": "ES",
                "base_total": Decimal("500.00"),
                "iva_total": Decimal("105.00"),
                "grand_total": Decimal("605.00"),
                "currency": "EUR",
                "lines": (
                    InvoiceLine(
                        description="Servicio profesional",
                        quantity=Decimal("1"),
                        unit_price=Decimal("500.00"),
                        subtotal=Decimal("500.00"),
                        iva_rate=resolve_iva_rate_token("RATE_21", issued_at, authority=operation),
                        iva_amount=Decimal("105.00"),
                    ),
                ),
                "payment_status": PaymentStatus.PENDING,
                # Deliberately distinct from each other AND from issued_at: the
                # record was entered three days after the document was issued and
                # amended a month later. A fixture reusing issued_at for either
                # would pass while the boundary confused the document date with the
                # record date.
                "created_at": datetime(FILING_YEAR, 5, 5, 9, 30, 0, tzinfo=UTC),
                "updated_at": datetime(FILING_YEAR, 6, 11, 16, 45, 30, tzinfo=UTC),
            },
        )


def test_record_lifecycle_timestamps_survive_encrypted_storage_roundtrip(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """Both record-lifecycle stamps round-trip, distinct from the document date.

    These carry the fact the slim business-operation store recorded and the
    canonical aggregate previously could not hold at all: WHEN the record was
    entered and last amended, as opposed to when the document was issued. A
    fold that dropped them would lose an audit fact silently, which is the
    class of loss this roundtrip's conservation invariant exists to prevent.
    """

    with isolated_runtime_profile(tmp_path=tmp_path):
        original = _record_lifecycle_stamped_invoice(authority=operation)
        InvoiceCatalogueRepository().save(
            InvoiceCatalogue(invoices={original.invoice_id: original}), operation=operation
        )
        loaded = InvoiceCatalogueRepository().load(operation=operation)

    restored = next(iter(loaded.values()))
    assert restored == original
    assert restored.created_at == datetime(FILING_YEAR, 5, 5, 9, 30, 0, tzinfo=UTC)
    assert restored.updated_at == datetime(FILING_YEAR, 6, 11, 16, 45, 30, tzinfo=UTC)
    # The record dates are not the document date, and the boundary keeps them apart.
    assert restored.issued_at == date(FILING_YEAR, 5, 2)


def test_dropped_created_at_surfaces_as_inequality_at_load(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    """Anti-tautology proof for the record-lifecycle stamps.

    Unlike the fx-rate pair these fields carry no cross-field invariant, so a
    dropped value cannot raise -- it re-defaults to ``None``. The sanctioned
    proof for that shape is strict INEQUALITY: the reload must not silently
    compare equal to what was saved.

    If this ever passes with the field dropped, the timestamps are not actually
    crossing the encrypted boundary and the roundtrip above is tautological --
    it would be asserting a value the model re-derived rather than one the
    store returned.
    """

    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        invoice = _record_lifecycle_stamped_invoice(authority=operation)
        InvoiceCatalogueRepository().save(InvoiceCatalogue(invoices={invoice.invoice_id: invoice}), operation=operation)

        removed = _delete_stored_invoice_field(profile, invoice.invoice_id, "created_at")
        assert removed is not None, "fixture must persist created_at for this proof to be meaningful"

        restored = next(iter(InvoiceCatalogueRepository().load(operation=operation).values()))

    assert restored.created_at is None
    assert restored != invoice
