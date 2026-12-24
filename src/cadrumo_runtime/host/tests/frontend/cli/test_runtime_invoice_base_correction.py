"""Correcting the base of an issued invoice through the real CLI and its exact-profile worker.

An issued invoice entered as 1000.00 at 21 % (210.00 of cuota, 1210.00 in all)
whose base was really 1200.00 is corrected in place: the cuota is recomputed at
the line's own 21 %, 252.00, and the total is 1452.00. The invoice id is
content-addressed over the total, so the corrected record is kept under a new
id and the update event names the id it replaced. An invoice a filed Modelo 303
read is corrected the same way: the ledger is always editable, and the filed
return keeps the figures and the invoice fingerprint it was worked out from.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.tests.reconciliation_persist_support import (
    persist_filed_revision,
    persist_work_unit,
)
from cadrumo.adapters.persistence.storage.custody.tests.enrollment_support import PROFILE_INPUT
from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
from cadrumo.application.aggregation.invoice_filing_fingerprint import (
    CURRENT_INVOICE_FIELD_SET_VERSION,
    invoice_row_fingerprint,
)
from cadrumo.application.invoices.catalogue_update_operation import INVOICE_UPDATE_OPERATION_DEFINITION_ID
from cadrumo.application.user_profile.login_session import authenticate_profile_for_invocation
from cadrumo.core.period import Period
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.governed_fact_boundary import authority_context
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.invoices.catalogue import InvoiceCatalogue
from cadrumo.domain.invoices.enums import IvaRate, PaymentStatus
from cadrumo.domain.invoices.models import Invoice, InvoiceLine
from cadrumo.domain.iva.schema import InvoiceKind
from cadrumo.domain.modelos.calculation_repository import upsert_calculation_revision
from cadrumo.domain.modelos.calculation_revision import CalculationRevision
from cadrumo.domain.modelos.invoice_fingerprint import (
    InvoiceFingerprintSnapshot,
    InvoiceRowFingerprint,
    invoice_snapshot_fingerprint,
)
from cadrumo.tests.cli_envelope import unwrap_cli_result
from cadrumo_client.contracts.access_vocabulary import (
    AccessAction,
    AccessScope,
    DisclosureCategory,
    DisclosurePermission,
)
from cadrumo_runtime.host.tests.frontend.cli.native_api_cli_support import native_api_cli_session

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers"),
]

_YEAR = filing_year_envelope().horizon
_PERIOD = Period.from_year_and_code(_YEAR, "1T")
_ISSUED_ON = _PERIOD.start_date + timedelta(days=14)
_FILED_AT = datetime.combine(_PERIOD.end_date + timedelta(days=10), datetime.min.time(), tzinfo=UTC)
_OPERATIONS = frozenset({INVOICE_UPDATE_OPERATION_DEFINITION_ID})


@dataclass(frozen=True, slots=True)
class _Seeded:
    catalogue: InvoiceCatalogue
    open_invoice_id: str
    filed_invoice_id: str
    filed_revision: CalculationRevision


def _issued(profile_id: UUID, number: str, authority: PinnedAuthorityOperation) -> Invoice:
    return Invoice.model_validate(
        {
            "kind": InvoiceKind.ISSUED,
            "bucket_id": str(profile_id),
            "invoice_number": number,
            "issued_at": _ISSUED_ON.isoformat(),
            "counterparty_name": "Cliente corregido SL",
            "counterparty_tax_id": "B00015016",
            "counterparty_country": "ES",
            "base_total": Decimal("1000.00"),
            "iva_total": Decimal("210.00"),
            "grand_total": Decimal("1210.00"),
            "currency": "EUR",
            "payment_status": PaymentStatus.PENDING,
            "lines": (
                InvoiceLine(
                    description=number,
                    quantity=Decimal("1"),
                    unit_price=Decimal("1000.00"),
                    subtotal=Decimal("1000.00"),
                    iva_rate=IvaRate.from_registry("RATE_21"),
                    iva_amount=Decimal("210.00"),
                ),
            ),
        },
        context=authority_context(authority),
    )


def _seed(authority: PinnedAuthorityOperation):
    """Store two issued invoices and a filed Modelo 303 whose invoice fingerprint read the second."""

    def prepare(profile_id: UUID, _root: Path) -> _Seeded:
        open_invoice = _issued(profile_id, "FS307-OPEN", authority)
        filed_invoice = _issued(profile_id, "FS307-FILED", authority)
        catalogue = InvoiceCatalogue(
            invoices={invoice.invoice_id: invoice for invoice in (open_invoice, filed_invoice)}
        )
        InvoiceCatalogueRepository(bucket_id=str(profile_id)).save(catalogue, operation=authority)

        revision_id = authority.reading_snapshot("303", filing_year=_YEAR, period=_PERIOD.registry_token).revision.id
        work_unit_id = persist_work_unit(
            bucket_id=str(profile_id),
            modelo="303",
            filing_year=_YEAR,
            period="1T",
            revision_id=str(revision_id),
            timestamp=_FILED_AT,
        )
        work_unit = WorkUnitCatalogueRepository().load().get(work_unit_id)
        assert work_unit is not None
        persist_filed_revision(work_unit, casilla_values={}, clock=_FILED_AT, operation=authority)
        row = InvoiceRowFingerprint(
            invoice_id=filed_invoice.invoice_id,
            fingerprint=invoice_row_fingerprint(
                filed_invoice, field_set_version=CURRENT_INVOICE_FIELD_SET_VERSION, authority=authority
            ),
        )
        repository = CalculationRevisionCatalogueRepository()
        stored = repository.load(operation=authority)
        (filed,) = (revision for revision in stored.values() if revision.work_unit_id == work_unit_id)
        fingerprinted = filed.model_copy(
            update={
                "invoice_fingerprint": InvoiceFingerprintSnapshot(
                    rows=(row,),
                    snapshot_fingerprint=invoice_snapshot_fingerprint((row,)),
                    captured_at=_FILED_AT,
                    field_set_version=CURRENT_INVOICE_FIELD_SET_VERSION,
                )
            }
        )
        repository.save(upsert_calculation_revision(stored, fingerprinted, authority=authority), operation=authority)
        return _Seeded(
            catalogue=catalogue,
            open_invoice_id=open_invoice.invoice_id,
            filed_invoice_id=filed_invoice.invoice_id,
            filed_revision=fingerprinted,
        )

    return prepare


def _scope(client_id: UUID) -> AccessScope:
    return AccessScope(
        operations=_OPERATIONS,
        actions=frozenset(
            {
                AccessAction.SUBMIT,
                AccessAction.START,
                AccessAction.RESUME,
                AccessAction.OBSERVE,
                AccessAction.RESULT,
                AccessAction.COMMIT,
                AccessAction.CANCEL,
                AccessAction.DETACH,
            }
        ),
        disclosures=frozenset(
            {
                DisclosurePermission(
                    destination_id=client_id,
                    projection_id="operation.observation",
                    category=DisclosureCategory.OPERATION_METADATA,
                ),
                DisclosurePermission(
                    destination_id=client_id,
                    projection_id=f"{INVOICE_UPDATE_OPERATION_DEFINITION_ID}.result",
                    category=DisclosureCategory.TAX_VALUES,
                ),
            }
        ),
        periods=None,
        allow_period_independent=True,
        allow_delegation=False,
    )


def _stored(profile_id: UUID, authority: PinnedAuthorityOperation):
    close_active_bucket_session()
    login = authenticate_profile_for_invocation(
        name=str(profile_id),
        passphrase_callback=lambda: PROFILE_INPUT,
        profile_decode_context=authority.profile_decode_context(),
    )
    assert login.bucket_id == str(profile_id)
    try:
        return (
            InvoiceCatalogueRepository(bucket_id=str(profile_id)).load(operation=authority),
            BucketEventHistoryRepository().load(),
            CalculationRevisionCatalogueRepository().load(operation=authority),
        )
    finally:
        close_active_bucket_session()


def test_a_corrected_base_recomputes_the_cuota_and_keeps_the_invoice_under_its_new_id(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation, run_cadrumo_cli
) -> None:
    with native_api_cli_session(
        tmp_path, scope_for_destination=_scope, prepare_profile=_seed(authority_operation), invoke_cli=run_cadrumo_cli
    ) as session:
        seeded = cast(_Seeded, session.prepared)
        original = seeded.catalogue.invoices[seeded.open_invoice_id]

        updated = session.invoke_credential_reference(
            "app", "ledger", "invoice", "update", seeded.open_invoice_id, "--taxable-base", "1200.00"
        )

        assert updated.exit_code == 0, updated.output
        receipt = unwrap_cli_result(updated)
        corrected_id = cast(str, receipt["invoice_id"])
        assert corrected_id != seeded.open_invoice_id and len(corrected_id) == 64
        assert Decimal(str(receipt["base_total"])) == Decimal("1200.00")
        assert Decimal(str(receipt["iva_total"])) == Decimal("252.00")
        assert Decimal(str(receipt["grand_total"])) == Decimal("1452.00")
        (event_id,) = cast(list[str], receipt["bucket_event_ids"])

        catalogue, events, _revisions = _stored(session.profile_id, authority_operation)
        assert seeded.open_invoice_id not in catalogue.invoices
        corrected = catalogue.invoices[corrected_id]
        assert (corrected.invoice_number, corrected.issued_at, corrected.counterparty_tax_id) == (
            original.invoice_number,
            original.issued_at,
            original.counterparty_tax_id,
        )
        (line,) = corrected.lines
        assert (line.subtotal, line.iva_amount, line.iva_rate) == (
            Decimal("1200.00"),
            Decimal("252.00"),
            original.lines[0].iva_rate,
        )
        assert catalogue.invoices[seeded.filed_invoice_id] == seeded.catalogue.invoices[seeded.filed_invoice_id]
        event = events.events[event_id]
        assert event.event_type is BucketEventType.COLLECTIBLE_INVOICE_UPDATED
        assert event.object_id == seeded.open_invoice_id
        assert event.payload["corrected_invoice_id"] == corrected_id


def test_a_base_correction_of_an_invoice_a_filed_return_read_leaves_the_filed_return_as_it_was(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation, run_cadrumo_cli
) -> None:
    with native_api_cli_session(
        tmp_path, scope_for_destination=_scope, prepare_profile=_seed(authority_operation), invoke_cli=run_cadrumo_cli
    ) as session:
        seeded = cast(_Seeded, session.prepared)

        updated = session.invoke_credential_reference(
            "app", "ledger", "invoice", "update", seeded.filed_invoice_id, "--taxable-base", "1200.00"
        )

        assert updated.exit_code == 0, updated.output
        receipt = unwrap_cli_result(updated)
        corrected_id = cast(str, receipt["invoice_id"])
        assert Decimal(str(receipt["grand_total"])) == Decimal("1452.00")
        (event_id,) = cast(list[str], receipt["bucket_event_ids"])

        catalogue, events, revisions = _stored(session.profile_id, authority_operation)
        assert seeded.filed_invoice_id not in catalogue.invoices
        assert catalogue.invoices[corrected_id].base_total == Decimal("1200.00")
        assert events.events[event_id].object_id == seeded.filed_invoice_id
        filed = seeded.filed_revision
        assert revisions.get(filed.calculation_revision_id) == filed
