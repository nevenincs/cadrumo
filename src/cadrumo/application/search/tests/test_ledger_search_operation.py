"""The palette finds a profile's movements, invoices and documents by the words they carry."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple, cast
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ValidationError

from cadrumo_client.contracts.access_vocabulary import AccessAction, Availability

from ....core.external_constants import OutputLanguage
from ....core.operations import OperationEffect, OperationFrontendProjection, profile_operation_subject
from ....core.time.clock import today_madrid
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import InvoiceKind
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.models import Transaction
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ...exchange_rate_provider import exchange_rate_provider
from ...invoices.catalogue_creation import build_catalogue_invoice
from ...ledger.evidence import MediaKind, PurchaseInvoiceEvidence
from ...ledger.evidence_ports import LedgerEvidencePorts
from ...ledger.read_ports import LedgerReadPorts
from ...operations.access_resolution import OperationAccessContext, resolve_operation_access
from ...operations.capabilities import OperationRequestStoragePolicy
from ...operations.models import OperationRequest
from ...operations.registry import OperationRegistry
from ...user_profile.access_errors import ProfileAccessRefusedError
from ..ledger_search_operation import (
    LEDGER_SEARCH_OPERATION_DEFINITION_ID,
    LedgerSearchHitKind,
    LedgerSearchRequest,
    build_ledger_search_definition,
    build_ledger_search_registration,
    project_ledger_search,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_PROFILE = UUID("20202020-2020-4202-8202-202020202020")
_OTHER = UUID("30303030-3030-4303-8303-303030303030")
# Days the records carry, read from today so no year is written here.
_RECENT = today_madrid().replace(day=10)
_EARLIER = _RECENT - timedelta(days=200)


def _movement(*, provider_id: str, booked: date, counterparty: str, description: str, amount: str) -> Transaction:
    raw = RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=booked,
        value_date=None,
        amount=Decimal(amount),
        currency="EUR",
        counterparty=counterparty,
        description=description,
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="c" * 64,
            source_row_index=1,
            source_format=SourceFormat.MANUAL,
            ingested_at=datetime.combine(booked, datetime.min.time(), tzinfo=UTC),
            provider_name="test",
        ),
        raw_fields={},
    )
    stamped = datetime.combine(booked, datetime.min.time(), tzinfo=UTC)
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.OUTGOING,
            "business_classification": BusinessClassification.PERSONAL,
            "source_jurisdiction": "ES",
            "group_label": None,
            "created_at": stamped,
            "modified_at": stamped,
        }
    )


def _invoice(*, number: str, counterparty: str, issued: date) -> Invoice:
    with bundled_indexed_authority().operation() as operation:
        return build_catalogue_invoice(
            bucket_id=str(_PROFILE),
            kind=InvoiceKind.RECEIVED,
            counterparty_name=counterparty,
            counterparty_tax_id="B00010157",
            counterparty_country="ES",
            invoice_number=number,
            issued_at=issued,
            taxable_base=Decimal("137.25"),
            iva_rate=Decimal("21"),
            currency="EUR",
            rate_provider=exchange_rate_provider(),
            operation=operation,
        )


def _document(
    *, evidence_id: str, supplier: str | None, number: str | None, printed: str | None
) -> PurchaseInvoiceEvidence:
    stamped = datetime.combine(_RECENT, datetime.min.time(), tzinfo=UTC)
    return PurchaseInvoiceEvidence(
        evidence_id=evidence_id,
        bucket_id=str(_PROFILE),
        source_path=str(Path("scans") / "ticket-luz.pdf"),
        source_sha256="a" * 64,
        attachment_id="b" * 64,
        media_kind=MediaKind.PDF,
        supplier=supplier,
        invoice_number=number,
        invoice_date=printed,
        taxable_base=None,
        iva_rate=None,
        iva_amount=None,
        notes="",
        created_at=stamped,
        updated_at=stamped,
    )


def _request(query: str, *, limit: int = 20) -> LedgerSearchRequest:
    return LedgerSearchRequest(profile_id=_PROFILE, output_language=OutputLanguage.ES, query=query, limit=limit)


def _quarter_code(day: date) -> str:
    return f"{(day.month - 1) // 3 + 1}T"


class _Records(NamedTuple):
    papeleria: Transaction
    luz: Transaction
    invoice: Invoice
    scan: PurchaseInvoiceEvidence


@pytest.fixture
def records() -> _Records:
    """Built inside the test, where the pinned authority the invoice's IVA vocabulary reads is in scope."""
    return _Records(
        papeleria=_movement(
            provider_id="m-1",
            booked=_RECENT,
            counterparty="Papeleria Trazo SL",
            description="Folios oficina",
            amount="42.10",
        ),
        luz=_movement(
            provider_id="m-2", booked=_EARLIER, counterparty="", description="Recibo luz oficina", amount="61.00"
        ),
        invoice=_invoice(number="FAC-0142", counterparty="Suministros Delta SA", issued=_EARLIER),
        scan=_document(
            evidence_id="evidence-luz", supplier="Electrica Norte", number="L-77", printed=_RECENT.isoformat()
        ),
    )


def _search(records: _Records, query: str, *, limit: int = 20, authority: GovernedFactSource):
    return project_ledger_search(
        _request(query, limit=limit),
        transactions=(records.papeleria, records.luz),
        invoices=(records.invoice,),
        documents=(records.scan,),
        authority=authority,
    )


def test_a_counterparty_name_finds_its_movement_with_the_record_it_opens_and_its_quarter(
    records: _Records, operation: PinnedAuthorityOperation
) -> None:
    result = _search(records, "papeleria trazo", authority=operation)

    assert result.total_matches == 1
    (hit,) = result.hits
    assert hit.kind is LedgerSearchHitKind.MOVEMENT
    assert hit.record_id == records.papeleria.transaction_id
    assert (hit.title, hit.detail) == ("Papeleria Trazo SL", "Folios oficina")
    assert hit.day == _RECENT and hit.currency == "EUR"
    assert hit.amount is not None and Decimal(hit.amount) == Decimal("42.10")
    assert hit.period is not None
    assert (hit.period.filing_year, hit.period.code) == (_RECENT.year, _quarter_code(_RECENT))


def test_a_word_in_two_descriptions_finds_both_movements_newest_first(
    records: _Records, operation: PinnedAuthorityOperation
) -> None:
    result = _search(records, "oficina", authority=operation)

    assert [hit.record_id for hit in result.hits] == [records.papeleria.transaction_id, records.luz.transaction_id]
    # A movement that names no counterparty is shown under its description, with nothing repeated beside it.
    assert (result.hits[1].title, result.hits[1].detail) == ("Recibo luz oficina", None)


def test_an_invoice_is_found_by_its_number_and_by_its_counterparty(
    records: _Records, operation: PinnedAuthorityOperation
) -> None:
    for query in ("FAC-0142", "suministros delta"):
        (hit,) = _search(records, query, authority=operation).hits
        assert hit.kind is LedgerSearchHitKind.INVOICE
        assert hit.record_id == records.invoice.invoice_id
        assert (hit.title, hit.detail) == ("Suministros Delta SA", "FAC-0142")
        assert hit.day == _EARLIER and hit.currency == "EUR"
        assert hit.amount is not None and Decimal(hit.amount) == records.invoice.grand_total


def test_a_stored_document_is_found_by_its_supplier_and_its_file_name_but_holds_no_path(
    records: _Records, operation: PinnedAuthorityOperation
) -> None:
    (by_supplier,) = _search(records, "electrica", authority=operation).hits
    (by_file,) = _search(records, "ticket luz", authority=operation).hits

    assert by_supplier.record_id == by_file.record_id == "evidence-luz"
    assert by_supplier.kind is LedgerSearchHitKind.DOCUMENT
    assert (by_supplier.title, by_supplier.detail) == ("Electrica Norte", "L-77")
    assert by_supplier.day == _RECENT and by_supplier.amount is None
    assert "scans" not in by_supplier.model_dump_json()


def test_a_printed_date_that_is_not_a_day_is_searchable_but_names_no_day_or_period(
    operation: PinnedAuthorityOperation,
) -> None:
    scan = _document(evidence_id="evidence-odd", supplier=None, number=None, printed="marzo")

    (hit,) = project_ledger_search(
        _request("marzo"), transactions=(), invoices=(), documents=(scan,), authority=operation
    ).hits

    assert hit.title == "ticket-luz.pdf" and hit.detail is None
    assert hit.day is None and hit.period is None


def test_a_word_no_record_carries_finds_nothing_and_the_limit_bounds_the_hits(
    records: _Records, operation: PinnedAuthorityOperation
) -> None:
    assert _search(records, "zzzz", authority=operation).hits == ()
    limited = _search(records, "oficina", limit=1, authority=operation)
    assert len(limited.hits) == 1 and limited.total_matches == 2


@pytest.mark.parametrize("query", ["", "   ", "...", "\x00luz"])
def test_a_query_without_words_is_refused_at_the_request(query: str) -> None:
    with pytest.raises(ValidationError):
        _request(query)


def test_what_the_person_typed_stays_out_of_the_plain_journal_and_the_request_text() -> None:
    definition = build_ledger_search_definition(_unread_ledger, _unread_evidence)
    request = _request("Suministros Delta")

    assert definition.capabilities.request_storage is OperationRequestStoragePolicy.SECURE_REFERENCE
    assert definition.capabilities.permitted_effects == frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN})
    assert "Suministros" not in repr(request) and "Suministros" not in str(request)


def _unread_ledger(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerReadPorts:
    raise AssertionError("resolving access reads no movement")


def _unread_evidence(*, bucket_id: str) -> LedgerEvidencePorts:
    raise AssertionError("resolving access reads no document")


def _registration():
    definition = build_ledger_search_definition(_unread_ledger, _unread_evidence)
    registration = build_ledger_search_registration(definition)
    return OperationRegistry(definitions=(definition,), public_registrations=(registration,)), registration


def _operation_request(*, profile_id: UUID = _PROFILE, subject: UUID = _PROFILE) -> OperationRequest[BaseModel]:
    request = OperationRequest[LedgerSearchRequest](
        definition_id=LEDGER_SEARCH_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(subject)),
        payload=LedgerSearchRequest(profile_id=profile_id, output_language=OutputLanguage.ES, query="luz"),
    )
    return cast(OperationRequest[BaseModel], cast(object, request))


def _context(registration) -> OperationAccessContext:
    return OperationAccessContext(
        profile_id=_PROFILE,
        destination_id=uuid4(),
        action=AccessAction.SUBMIT,
        frontend=OperationFrontendProjection.CLI,
        contract=registration.contract,
        published_authority=Availability.AVAILABLE,
    )


def test_the_search_needs_whole_profile_consent_and_holds_no_commit_door() -> None:
    registry, registration = _registration()

    resolved = resolve_operation_access(registry=registry, request=_operation_request(), context=_context(registration))

    assert resolved.request.period_independent and not resolved.request.periods
    assert AccessAction.COMMIT not in resolved.policy.actions


@pytest.mark.parametrize(("profile_id", "subject"), [(_OTHER, _OTHER), (_OTHER, _PROFILE), (_PROFILE, _OTHER)])
def test_a_search_for_another_profile_is_refused(profile_id: UUID, subject: UUID) -> None:
    registry, registration = _registration()

    with pytest.raises(ProfileAccessRefusedError):
        resolve_operation_access(
            registry=registry,
            request=_operation_request(profile_id=profile_id, subject=subject),
            context=_context(registration),
        )
