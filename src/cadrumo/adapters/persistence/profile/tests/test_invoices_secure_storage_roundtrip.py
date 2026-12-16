"""Strict roundtrip across the encrypted InvoiceCatalogue boundary.

:class:`InvoiceCatalogueRepository` persists :class:`InvoiceCatalogue`
(a keyed mapping of typed :class:`Invoice` records) through
:class:`SecureObjectRepository` at ``SensitivityClass.FINANCIAL``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from .....core.storage_taxonomy import StorageCategory
from .....core.storage_taxonomy_locations import storage_path
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from .....domain.invoices.business_premises import BusinessPremisesLease, SituacionInmueble
from .....domain.invoices.catalogue import InvoiceCatalogue
from .....domain.invoices.enums import IvaRate, PaymentStatus
from .....domain.invoices.errors import InvoiceValidationError
from .....domain.invoices.models import Invoice, InvoiceLine, load_invoice
from .....domain.iva.schema import InvoiceKind
from .....domain.transactions.raw_transaction import RawProvenance, SourceFormat
from ...storage.secure_object_namespaces import INVOICE_CATALOGUE_NAMESPACE
from ...storage.tests.secure_sql import (
    isolated_runtime_profile,
    mutate_encrypted_secure_object_json,
)
from ..invoices import InvoiceCatalogueRepository

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]


def _populated_invoice(
    invoice_number: str = "F-2025-001",
    *,
    authority: GovernedFactSource,
    business_premises_lease: BusinessPremisesLease | None = None,
) -> Invoice:
    """Build a typed Invoice with every field set to a non-default value."""

    return load_invoice(
        {
            "kind": InvoiceKind.ISSUED,
            "invoice_number": invoice_number,
            "issued_at": date(2025, 3, 15),
            "counterparty_name": "Test Counterparty GmbH",
            # German IVA id; bypasses the AEAT CIF checksum since the
            # invoice domain accepts any non-Spanish counterparty.
            "counterparty_tax_id": "DE123456789",
            "counterparty_country": "DE",
            "base_total": Decimal("1000.00"),
            "iva_total": Decimal("210.00"),
            "grand_total": Decimal("1210.00"),
            "currency": "EUR",
            "lines": (
                InvoiceLine(
                    description="Consultoría tecnológica",
                    quantity=Decimal("10"),
                    unit_price=Decimal("100.00"),
                    subtotal=Decimal("1000.00"),
                    iva_rate=IvaRate.from_registry("RATE_21"),
                    iva_amount=Decimal("210.00"),
                    spending_category_id="consultoria",
                ),
            ),
            "payment_status": PaymentStatus.PENDING,
            "linked_transaction_ids": ("a" * 64,),
            "notes": "Test invoice for roundtrip coverage.",
            "business_premises_lease": business_premises_lease,
        },
        authority=authority,
    )


def test_invoice_catalogue_reopens_bulk_source_provenance_from_encrypted_storage(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """Encrypted catalogue reopening preserves canonical source identity."""
    with isolated_runtime_profile(tmp_path=tmp_path):
        invoice = _populated_invoice(invoice_number="F-2025-PROVENANCE", authority=operation).model_copy(
            update={
                "provenance": RawProvenance(
                    source_path=Path("invoices.csv"),
                    source_sha256="a" * 64,
                    source_row_index=7,
                    source_format=SourceFormat.CSV,
                    ingested_at=datetime(2026, 9, 21, 12, 0, tzinfo=UTC),
                    provider_name="bulk-invoice-import",
                ),
            },
        )
        original = InvoiceCatalogue(invoices={invoice.invoice_id: invoice})
        repo = InvoiceCatalogueRepository()
        repo.save(original, operation=operation)

        loaded = repo.load(operation=operation).invoices[invoice.invoice_id]

        assert loaded.provenance == invoice.provenance
        assert loaded.provenance is not None
        assert loaded.provenance.source_path == Path("invoices.csv")
        assert str(tmp_path) not in loaded.provenance.model_dump_json()
        assert "raw_fields" not in loaded.provenance.model_dump_json()


def test_invoice_catalogue_survives_encrypted_storage_roundtrip(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """A populated InvoiceCatalogue saved through the repository loads back equal."""

    with isolated_runtime_profile(tmp_path=tmp_path):
        lease = BusinessPremisesLease(
            situacion_inmueble=SituacionInmueble.BASQUE_COUNTRY_OR_NAVARRE,
            referencia_catastral="12345678901234567890",
        )
        invoice_a = _populated_invoice(
            invoice_number="F-2025-001",
            authority=operation,
            business_premises_lease=lease,
        )
        invoice_b = _populated_invoice(invoice_number="F-2025-002", authority=operation)
        original = InvoiceCatalogue(
            invoices={
                invoice_a.invoice_id: invoice_a,
                invoice_b.invoice_id: invoice_b,
            },
        )

        repo = InvoiceCatalogueRepository()
        repo.save(original, operation=operation)
        loaded = repo.load(operation=operation)

        assert loaded == original
        assert set(loaded.invoices) == {invoice_a.invoice_id, invoice_b.invoice_id}
        loaded_a = loaded.invoices[invoice_a.invoice_id]
        assert loaded_a.kind is InvoiceKind.ISSUED
        assert loaded_a.payment_status is PaymentStatus.PENDING
        assert loaded_a.business_premises_lease == lease
        assert loaded_a.base_total == Decimal("1000.00")
        assert loaded_a.iva_total == Decimal("210.00")
        assert loaded_a.grand_total == Decimal("1210.00")
        assert loaded_a.linked_transaction_ids == ("a" * 64,)
        assert len(loaded_a.lines) == 1
        loaded_line = loaded_a.lines[0]
        assert loaded_line.iva_rate == IvaRate.from_registry("RATE_21")
        assert loaded_line.quantity == Decimal("10")
        assert loaded_line.iva_amount == Decimal("210.00")
        assert loaded_line.spending_category_id == "consultoria"


def test_previous_encrypted_invoice_shape_loads_without_a_lease_family(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """An old encrypted invoice defaults only the newly optional nested family."""
    from sqlalchemy import select

    from ...storage.sql.tables import secure_objects_table

    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        invoice = _populated_invoice(
            invoice_number="F-2025-OLD-SHAPE",
            authority=operation,
            business_premises_lease=BusinessPremisesLease(
                situacion_inmueble=SituacionInmueble.SPAIN_OTHER_THAN_BASQUE_NAVARRE,
            ),
        )
        repo = InvoiceCatalogueRepository()
        repo.save(InvoiceCatalogue(invoices={invoice.invoice_id: invoice}), operation=operation)
        statement = select(secure_objects_table).where(
            secure_objects_table.c.namespace == INVOICE_CATALOGUE_NAMESPACE.namespace,
        )

        def remove_new_optional_field(envelope):
            stored = envelope["payload"]
            stored.pop("business_premises_lease", None)

        mutate_encrypted_secure_object_json(
            profile.repository._engine,
            row_statement=statement,
            mutate=remove_new_optional_field,
        )

        loaded = repo.load(operation=operation).invoices[invoice.invoice_id]

        assert loaded.invoice_id == invoice.invoice_id
        assert loaded.business_premises_lease is None


def test_encrypted_malformed_non_null_lease_family_refuses_catalogue_read(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    from sqlalchemy import select

    from ...storage.sql.tables import secure_objects_table

    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        invoice = _populated_invoice(
            invoice_number="F-2025-MALFORMED-LEASE",
            authority=operation,
            business_premises_lease=BusinessPremisesLease(
                situacion_inmueble=SituacionInmueble.SPAIN_OTHER_THAN_BASQUE_NAVARRE,
            ),
        )
        repo = InvoiceCatalogueRepository()
        repo.save(InvoiceCatalogue(invoices={invoice.invoice_id: invoice}), operation=operation)
        statement = select(secure_objects_table).where(
            secure_objects_table.c.namespace == INVOICE_CATALOGUE_NAMESPACE.namespace,
        )

        def set_invalid_situation(envelope) -> None:
            stored = envelope["payload"]
            stored["business_premises_lease"]["situacion_inmueble"] = "5"

        mutate_encrypted_secure_object_json(
            profile.repository._engine,
            row_statement=statement,
            mutate=set_invalid_situation,
        )

        with pytest.raises(InvoiceValidationError):
            repo.load(operation=operation)


@pytest.mark.parametrize("selected", [False, True])
def test_historical_encrypted_flat_lease_facts_survive_load_and_canonical_save(
    tmp_path: Path,
    selected: bool,
    operation: PinnedAuthorityOperation,
) -> None:
    """Read the actual old ciphertext shape without losing the recorded lease."""
    from sqlalchemy import select

    from ...storage.sql.tables import secure_objects_table

    lease = (
        BusinessPremisesLease(
            situacion_inmueble=SituacionInmueble.SPAIN_OTHER_THAN_BASQUE_NAVARRE,
            referencia_catastral="9872023VH5797S0001WX",
        )
        if selected
        else None
    )
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        invoice = _populated_invoice(
            invoice_number="F-2025-HISTORICAL-LEASE",
            authority=operation,
            business_premises_lease=lease,
        )
        repo = InvoiceCatalogueRepository()
        repo.save(InvoiceCatalogue(invoices={invoice.invoice_id: invoice}), operation=operation)
        statement = select(secure_objects_table).where(
            secure_objects_table.c.namespace == INVOICE_CATALOGUE_NAMESPACE.namespace,
        )

        def restore_historical_flat_shape(envelope) -> None:
            stored = envelope["payload"]
            stored.pop("business_premises_lease")
            stored.update(
                arrendamiento_local_negocio=selected,
                situacion_inmueble="1" if selected else None,
                referencia_catastral="9872023VH5797S0001WX" if selected else None,
            )

        mutate_encrypted_secure_object_json(
            profile.repository._engine,
            row_statement=statement,
            mutate=restore_historical_flat_shape,
        )
        loaded = repo.load(operation=operation)
        assert loaded.invoices[invoice.invoice_id].business_premises_lease == lease
        assert loaded.invoices[invoice.invoice_id].invoice_id == invoice.invoice_id
        repo.save(loaded, operation=operation)
        assert repo.load(operation=operation) == loaded
        assert not {"arrendamiento_local_negocio", "situacion_inmueble", "referencia_catastral"} & (
            loaded.invoices[invoice.invoice_id].model_dump().keys()
        )


def test_invoice_catalogue_persists_only_to_the_secure_database_object(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """A saved catalogue never reaches the plaintext ``financial/invoices`` directory.

    :data:`StorageCategory.INVOICES` now declares
    no consumer at all. Its only one was the master-key rotation sweep,
    deleted with the shared-master model it belonged to, and even then that
    module only walked the directory looking for ``.envelope.json`` files to
    re-encrypt -- it was a sweep, never a writer. :class:`InvoiceCatalogueRepository`'s own module
    docstring states "no plaintext invoice row, JSON catalogue, or
    envelope file lands on disk"; this proves it, mirroring
    ``test_put_file_reads_source_but_persists_only_secure_database_object``
    for the attachments store. The assertion routes through
    :func:`storage_path` rather than a literal so a future taxonomy subpath
    move is tracked automatically instead of silently passing vacuously
    against a stale path.
    """

    with isolated_runtime_profile(tmp_path=tmp_path):
        invoice = _populated_invoice(invoice_number="F-2025-DORMANCY", authority=operation)
        original = InvoiceCatalogue(invoices={invoice.invoice_id: invoice})
        repo = InvoiceCatalogueRepository()
        repo.save(original, operation=operation)

        assert repo.load(operation=operation) == original
        assert not storage_path(StorageCategory.INVOICES).exists()


def test_invoice_catalogue_tampered_identity_field_surfaces_at_load(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """Anti-tautology proof: mutating an identity-bearing invoice field must surface.

    :class:`Invoice` derives ``invoice_id`` from the identity tuple
    (kind, invoice_number, issued_at, counterparty_tax_id, currency,
    grand_total) via :func:`derive_invoice_id`. The model's
    construction-time validator re-derives the id and refuses any
    record whose stored ``invoice_id`` doesn't match.

    Persists a catalogue, reaches into the ``secure_objects`` row via
    ``session_scope``, surgically mutates the persisted
    ``invoice_number`` from ``"F-2025-001"`` to ``"F-2025-999"``
    without recomputing ``invoice_id``, and asserts the load path
    catches the drift via the content-addressed id check.

    If this test passes silently with a tampered invoice_number,
    the invoice catalogue boundary is tautological and the
    content-addressed identity is not actually enforced
    post-persistence.
    """

    from sqlalchemy import select

    from ...storage.sql.tables import secure_objects_table

    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        invoice = _populated_invoice(invoice_number="F-2025-001", authority=operation)
        catalogue = InvoiceCatalogue(invoices={invoice.invoice_id: invoice})
        repo = InvoiceCatalogueRepository()
        repo.save(catalogue, operation=operation)

        stmt = select(secure_objects_table).where(
            secure_objects_table.c.namespace == INVOICE_CATALOGUE_NAMESPACE.namespace,
        )

        def mutate(envelope):
            invoice_dict = envelope["payload"]
            assert invoice_dict["invoice_number"] == "F-2025-001", (
                "fixture must serialise the invoice_number for this proof test to be meaningful"
            )
            invoice_dict["invoice_number"] = "F-2025-999"

        mutate_encrypted_secure_object_json(profile.repository._engine, row_statement=stmt, mutate=mutate)

        with pytest.raises(InvoiceValidationError):
            repo.load(operation=operation)
