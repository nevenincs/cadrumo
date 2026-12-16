"""The review queue, its views and the confirm, through the registered operations.

Runs the production registry and supervisor over bundled structured invoices
that a real encrypted profile holds as stored extraction drafts. What a person's
review of a draft carries (the direction they imported it under, the country its
NIF-IVA prefixes name), what stops every confirm before it starts (the profile's own
fiscal-address postcode), and when a draft leaves the queue (once its confirm
succeeded) are read the way a frontend in another process reads them.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

import pytest

from ...adapters.persistence.storage.tests.profile_capsule_runtime import upsert_test_profile_facts
from ...application.invoices.document_attach_operation import (
    INVOICE_DOCUMENT_ATTACH_OPERATION_DEFINITION_ID,
    InvoiceDocumentAttachProjection,
    InvoiceDocumentAttachRequest,
)
from ...application.ledger.evidence import PurchaseInvoiceEvidenceService
from ...application.ledger.evidence_followup_contracts import (
    LEDGER_EVIDENCE_REVIEW_LIST_OPERATION_DEFINITION_ID,
    LEDGER_EVIDENCE_REVIEW_VIEW_OPERATION_DEFINITION_ID,
    LedgerEvidenceReviewListProjection,
    LedgerEvidenceReviewListRequest,
    LedgerEvidenceReviewViewProjection,
    LedgerEvidenceReviewViewRequest,
)
from ...application.ledger.extraction_draft_repository import bind_extraction_draft_repository_factory
from ...application.ledger.extraction_draft_store import write_extraction_draft
from ...application.ledger.filer_establishment import (
    FILER_POSTCODE_FACT_PATH,
    FILER_POSTCODE_MISSING_LOCALE_KEY,
)
from ...application.ledger.invoice_confirmation import invoice_draft_review_sha256
from ...application.ledger.invoice_draft_extraction import extract_invoice_draft_from_evidence
from ...application.ledger.invoice_draft_records import InvoiceDraft
from ...application.ledger.invoice_evidence_confirm_operation import (
    LEDGER_EVIDENCE_CONFIRM_OPERATION_DEFINITION_ID,
    LedgerEvidenceConfirmProjection,
    LedgerEvidenceConfirmRequest,
)
from ...application.ledger.invoice_evidence_operation_dtos import InvoiceDraftProjectionV1
from ...application.ledger.invoice_extraction_authority import default_invoice_extraction_period
from ...application.ledger.manual_update import attach_manual_transaction_evidence
from ...application.ledger.models import ManualLedgerTransactionCommand
from ...application.ledger.preconditions import LedgerPreconditionCondition
from ...application.ledger.tests.manual_transaction_support import create_manual_transaction
from ...application.operations.error_detail import OperationErrorDetailKind, OperationErrorDetailV1
from ...application.operations.next_step import OperationOpenProfileFieldStepV1
from ...application.user_profile.tests.persona_profile_facts import persona_facts_beneath
from ...core.operations import OperationTerminalCondition
from ...domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...domain.iva.regime_legend import resolve_regime_legends
from ...domain.iva.schema import InvoiceKind
from ...domain.transactions.enums import TransactionDirection
from ...domain.user_profile.values import UserProfileFact
from ..evidence_followup_operation_composition import build_ledger_evidence_followup_operation_ports
from ..invoice_evidence_operation_composition import build_invoice_evidence_operation_ports
from ..ledger_action_composition import compose_ledger_action_ports
from . import registered_executor_case_support as conformance
from .dependency_operation_gating_support import OperationRuntime, operation_runtime

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_CORPUS = Path(__file__).resolve().parents[2] / "application/ledger/tests/_evidence_corpus"
_FACTURAE = _CORPUS / "facturae_32_series_and_parties_invoice.xml"
_UBL_TWO_RATES = _CORPUS / "en16931_ubl_two_rate_invoice.xml"
_UBL_SWEDISH_SUPPLIER = _CORPUS / "en16931_ubl_intracom_german_sek_invoice.xml"


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as pinned:
        yield pinned


def _enrolled(tmp_path: Path, *, postcode: str | None) -> Iterator[OperationRuntime]:
    """Enrol a profile that states a fiscal-address postcode, or one that does not."""
    with (
        conformance.family_environment_for_operation(LEDGER_EVIDENCE_CONFIRM_OPERATION_DEFINITION_ID),
        operation_runtime(tmp_path, None) as enrolled,
    ):
        stated = () if postcode is None else (UserProfileFact(path=FILER_POSTCODE_FACT_PATH, value=postcode),)
        upsert_test_profile_facts(
            enrolled.profile_id,
            persona_facts_beneath(
                stated, without=("identity.", FILER_POSTCODE_FACT_PATH) if postcode is None else ("identity.",)
            ),
        )
        yield enrolled


@pytest.fixture
def runtime(tmp_path: Path) -> Iterator[OperationRuntime]:
    yield from _enrolled(tmp_path, postcode="28013")


@pytest.fixture
def runtime_without_postcode(tmp_path: Path) -> Iterator[OperationRuntime]:
    yield from _enrolled(tmp_path, postcode=None)


class _Stored(NamedTuple):
    evidence_id: str
    source_sha256: str
    draft: InvoiceDraft


def _store_draft(
    runtime: OperationRuntime,
    operation: PinnedAuthorityOperation,
    source: Path,
    *,
    declared_kind: InvoiceKind | None = None,
    suggested_kind: InvoiceKind | None = None,
) -> _Stored:
    """Add a document as evidence, read it, and keep its draft where the review queue looks."""
    bucket_id = str(runtime.profile_id)
    ports = build_invoice_evidence_operation_ports(bucket_id=bucket_id, operation=operation)
    record = (
        PurchaseInvoiceEvidenceService(ports=ports.evidence_ports).add(bucket_id=bucket_id, source_path=source).record
    )
    with validating_governed_facts(operation):
        draft = extract_invoice_draft_from_evidence(
            bucket_id=bucket_id,
            evidence_id=record.evidence_id,
            settings=ports.settings,
            ports=ports.extraction_ports,
            operation=operation,
            legends=resolve_regime_legends(
                operation=operation, effective_date=default_invoice_extraction_period().end_date
            ),
        )
    if suggested_kind is not None:
        draft = draft.model_copy(update={"suggested_kind": suggested_kind})
    followup = build_ledger_evidence_followup_operation_ports(settings=ports.settings)
    with bind_extraction_draft_repository_factory(followup.extraction_draft_repository_factory):
        write_extraction_draft(
            bucket_id=bucket_id,
            evidence_reference=record.evidence_id,
            draft=draft,
            extractor="structured-invoice-fixture",
            settings=ports.settings,
            declared_kind=declared_kind,
        )
    return _Stored(evidence_id=record.evidence_id, source_sha256=record.source_sha256, draft=draft)


def _queue(runtime: OperationRuntime) -> LedgerEvidenceReviewListProjection:
    settled = runtime.settle(
        LEDGER_EVIDENCE_REVIEW_LIST_OPERATION_DEFINITION_ID,
        LedgerEvidenceReviewListRequest(profile_id=runtime.profile_id),
        LedgerEvidenceReviewListProjection,
    )
    assert settled.condition is OperationTerminalCondition.SUCCEEDED
    assert isinstance(settled.published, LedgerEvidenceReviewListProjection)
    return settled.published


def _review(runtime: OperationRuntime, stored: _Stored) -> LedgerEvidenceReviewViewProjection:
    settled = runtime.settle(
        LEDGER_EVIDENCE_REVIEW_VIEW_OPERATION_DEFINITION_ID,
        LedgerEvidenceReviewViewRequest(profile_id=runtime.profile_id, evidence_reference=stored.evidence_id),
        LedgerEvidenceReviewViewProjection,
    )
    assert settled.condition is OperationTerminalCondition.SUCCEEDED
    assert isinstance(settled.published, LedgerEvidenceReviewViewProjection)
    return settled.published


def _confirm(runtime: OperationRuntime, stored: _Stored, *, iva_category: str | None = None):
    return runtime.settle(
        LEDGER_EVIDENCE_CONFIRM_OPERATION_DEFINITION_ID,
        LedgerEvidenceConfirmRequest(
            profile_id=runtime.profile_id,
            evidence_id=stored.evidence_id,
            expected_source_sha256=stored.source_sha256,
            expected_draft_review_sha256=invoice_draft_review_sha256(stored.draft),
            kind=InvoiceKind.RECEIVED,
            iva_category=iva_category,
        ),
        LedgerEvidenceConfirmProjection,
    )


# -- the filer's postcode -----------------------------------------------------


def test_a_profile_without_a_postcode_refuses_the_confirm_naming_the_field_that_puts_it_right(
    runtime_without_postcode: OperationRuntime, operation: PinnedAuthorityOperation
) -> None:
    stored = _store_draft(runtime_without_postcode, operation, _FACTURAE)

    settled = _confirm(runtime_without_postcode, stored)

    assert settled.condition is OperationTerminalCondition.REFUSED
    detail = settled.published
    assert isinstance(detail, OperationErrorDetailV1)
    assert detail.kind is OperationErrorDetailKind.REGISTERED_ERROR
    assert detail.message_key == FILER_POSTCODE_MISSING_LOCALE_KEY
    assert isinstance(detail.next_step, OperationOpenProfileFieldStepV1)
    assert detail.next_step.kind == "open_profile_field"
    assert detail.next_step.path == FILER_POSTCODE_FACT_PATH == "contact.postcode"
    assert detail.next_step.words
    verdict = detail.precondition_verdict()
    assert verdict is not None
    assert verdict.failed_condition_id == LedgerPreconditionCondition.FILER_POSTCODE_VALID.value


def test_a_confirm_that_states_its_category_needs_no_postcode_as_a_hand_entered_invoice_needs_none(
    runtime: OperationRuntime, runtime_without_postcode: OperationRuntime, operation: PinnedAuthorityOperation
) -> None:
    # The category the derivation gives this document where the profile places the filer.
    derived = _confirm(runtime, _store_draft(runtime, operation, _FACTURAE))
    assert derived.condition is OperationTerminalCondition.SUCCEEDED
    assert isinstance(derived.published, LedgerEvidenceConfirmProjection)
    category = derived.published.confirmation.invoice.iva_category
    assert category is not None

    settled = _confirm(
        runtime_without_postcode, _store_draft(runtime_without_postcode, operation, _FACTURAE), iva_category=category
    )

    assert settled.condition is OperationTerminalCondition.SUCCEEDED
    assert isinstance(settled.published, LedgerEvidenceConfirmProjection)
    assert settled.published.confirmation.invoice.iva_category == category


def test_the_queue_says_before_any_review_that_a_profile_without_a_postcode_cannot_confirm(
    runtime_without_postcode: OperationRuntime, operation: PinnedAuthorityOperation
) -> None:
    _store_draft(runtime_without_postcode, operation, _FACTURAE)

    precondition = _queue(runtime_without_postcode).confirm_precondition

    assert precondition is not None
    assert precondition.condition is LedgerPreconditionCondition.FILER_POSTCODE_VALID
    assert precondition.words
    assert isinstance(precondition.next_step, OperationOpenProfileFieldStepV1)
    assert precondition.next_step.path == "contact.postcode"


def test_a_queue_with_nothing_to_review_has_no_precondition_to_state(
    runtime_without_postcode: OperationRuntime,
) -> None:
    queue = _queue(runtime_without_postcode)

    assert queue.items == ()
    assert queue.confirm_precondition is None


def test_a_profile_with_a_postcode_confirms_and_its_queue_states_no_precondition(
    runtime: OperationRuntime, operation: PinnedAuthorityOperation
) -> None:
    stored = _store_draft(runtime, operation, _FACTURAE, declared_kind=InvoiceKind.RECEIVED)
    queue = _queue(runtime)
    assert queue.confirm_precondition is None
    assert [row.unread_fields for row in queue.items] == [()]
    assert _review(runtime, stored).unread_fields.received == queue.items[0].unread_fields

    settled = _confirm(runtime, stored)

    assert settled.condition is OperationTerminalCondition.SUCCEEDED


# -- the queue holds drafts awaiting a decision -------------------------------


def test_a_confirmed_draft_leaves_the_queue_and_one_still_awaiting_review_stays(
    runtime: OperationRuntime, operation: PinnedAuthorityOperation
) -> None:
    confirmed = _store_draft(runtime, operation, _FACTURAE)
    waiting = _store_draft(runtime, operation, _UBL_TWO_RATES)
    assert {row.evidence_reference for row in _queue(runtime).items} == {confirmed.evidence_id, waiting.evidence_id}

    assert _confirm(runtime, confirmed).condition is OperationTerminalCondition.SUCCEEDED

    assert [row.evidence_reference for row in _queue(runtime).items] == [waiting.evidence_id]


def test_a_document_attached_to_a_ledger_movement_leaves_the_queue_and_one_still_awaiting_review_stays(
    runtime: OperationRuntime, operation: PinnedAuthorityOperation
) -> None:
    attached = _store_draft(runtime, operation, _FACTURAE)
    waiting = _store_draft(runtime, operation, _UBL_TWO_RATES)
    bucket_id = str(runtime.profile_id)
    ports = compose_ledger_action_ports(bucket_id=bucket_id, operation=operation)
    movement = create_manual_transaction(
        ManualLedgerTransactionCommand(
            bucket_id=bucket_id,
            booked_date=default_invoice_extraction_period().end_date,
            amount=Decimal("121.00"),
            direction=TransactionDirection.OUTGOING,
            description="Movement the invoice already in the ledger was paid by",
            actor="operator",
            idempotency_key=f"attached-evidence-{bucket_id}",
        ),
        ports=ports,
        operation=operation,
    )

    attach_manual_transaction_evidence(
        bucket_id=bucket_id,
        transaction_id=movement.ref.transaction_id,
        purchase_invoice_evidence_id=attached.evidence_id,
        actor="operator",
        ports=ports,
        operation=operation,
    )

    assert [row.evidence_reference for row in _queue(runtime).items] == [waiting.evidence_id]


def test_a_document_attached_to_a_catalogue_invoice_leaves_the_queue_with_no_movement_to_attach_it_to(
    runtime: OperationRuntime, operation: PinnedAuthorityOperation
) -> None:
    confirmed = _store_draft(runtime, operation, _FACTURAE)
    attached = _store_draft(runtime, operation, _UBL_TWO_RATES)
    waiting = _store_draft(runtime, operation, _UBL_SWEDISH_SUPPLIER)
    settled = _confirm(runtime, confirmed)
    assert isinstance(settled.published, LedgerEvidenceConfirmProjection)
    invoice = settled.published.confirmation.invoice
    assert invoice.linked_transaction_ids == ()

    attach = runtime.settle(
        INVOICE_DOCUMENT_ATTACH_OPERATION_DEFINITION_ID,
        InvoiceDocumentAttachRequest(
            profile_id=runtime.profile_id, invoice_id=invoice.invoice_id, evidence_id=attached.evidence_id
        ),
        InvoiceDocumentAttachProjection,
    )

    assert attach.condition is OperationTerminalCondition.SUCCEEDED
    assert [row.evidence_reference for row in _queue(runtime).items] == [waiting.evidence_id]


def test_a_refused_confirm_leaves_the_draft_in_the_queue(
    runtime_without_postcode: OperationRuntime, operation: PinnedAuthorityOperation
) -> None:
    stored = _store_draft(runtime_without_postcode, operation, _FACTURAE)

    assert _confirm(runtime_without_postcode, stored).condition is OperationTerminalCondition.REFUSED

    assert [row.evidence_reference for row in _queue(runtime_without_postcode).items] == [stored.evidence_id]


# -- the direction a review opens on ------------------------------------------


def test_an_import_direction_the_reading_does_not_contradict_is_what_the_review_opens_on(
    runtime: OperationRuntime, operation: PinnedAuthorityOperation
) -> None:
    stored = _store_draft(runtime, operation, _FACTURAE, declared_kind=InvoiceKind.ISSUED)

    direction = _review(runtime, stored).direction

    assert direction is not None
    assert direction.declared_kind is InvoiceKind.ISSUED
    assert direction.suggested_kind is None
    assert direction.preselected_kind is InvoiceKind.ISSUED
    assert direction.disagree is False


def test_a_reading_that_agrees_with_the_import_direction_preselects_it(
    runtime: OperationRuntime, operation: PinnedAuthorityOperation
) -> None:
    stored = _store_draft(
        runtime, operation, _FACTURAE, declared_kind=InvoiceKind.RECEIVED, suggested_kind=InvoiceKind.RECEIVED
    )

    direction = _review(runtime, stored).direction

    assert direction is not None
    assert direction.preselected_kind is InvoiceKind.RECEIVED
    assert direction.disagree is False


def test_a_reading_that_contradicts_the_import_direction_shows_both_and_preselects_neither(
    runtime: OperationRuntime, operation: PinnedAuthorityOperation
) -> None:
    stored = _store_draft(
        runtime, operation, _FACTURAE, declared_kind=InvoiceKind.ISSUED, suggested_kind=InvoiceKind.RECEIVED
    )

    review = _review(runtime, stored)

    assert review.direction is not None
    assert review.direction.declared_kind is InvoiceKind.ISSUED
    assert review.direction.suggested_kind is InvoiceKind.RECEIVED
    assert review.direction.preselected_kind is None
    assert review.direction.disagree is True
    # The reading's own suggestion on the draft is what it proposed, never overwritten by the import choice.
    assert review.draft.suggested_kind is InvoiceKind.RECEIVED


def test_a_draft_nobody_gave_a_direction_serves_none(
    runtime: OperationRuntime, operation: PinnedAuthorityOperation
) -> None:
    stored = _store_draft(runtime, operation, _FACTURAE)

    assert _review(runtime, stored).direction is None


# -- the country a NIF-IVA's prefix names ----------------------------------


def test_the_review_serves_the_country_each_nif_iva_prefix_names_apart_from_the_draft(
    runtime: OperationRuntime, operation: PinnedAuthorityOperation
) -> None:
    stored = _store_draft(runtime, operation, _UBL_SWEDISH_SUPPLIER)

    review = _review(runtime, stored)

    assert review.counterparty_nif_iva_prefix_country is not None
    assert review.counterparty_nif_iva_prefix_country.supplier == "SE"
    assert review.counterparty_nif_iva_prefix_country.customer == "ES"
    # The document states no address country, and the prefix is not taken as one on the draft.
    assert review.draft.supplier_tax_id == "SE556677889901"
    assert review.draft.supplier_country_code is None
    assert review.draft.supplier_stated_country_code is None


def test_a_domestic_number_without_a_prefix_serves_no_suggestion(
    runtime: OperationRuntime, operation: PinnedAuthorityOperation
) -> None:
    stored = _store_draft(runtime, operation, _FACTURAE)

    assert _review(runtime, stored).counterparty_nif_iva_prefix_country is None


# -- a stored review and a fresh read of the same bytes agree -----------------


@pytest.mark.parametrize("source", [_FACTURAE, _UBL_TWO_RATES, _UBL_SWEDISH_SUPPLIER], ids=lambda path: path.stem)
def test_the_served_review_of_a_stored_draft_is_the_draft_a_fresh_read_of_its_bytes_yields(
    runtime: OperationRuntime, operation: PinnedAuthorityOperation, source: Path
) -> None:
    """A frontend compares the review it showed with a re-read taken before it confirms.

    Any fact the stored draft loses on its way through storage would make the
    re-read differ from the review for every document that carries it.
    """
    stored = _store_draft(runtime, operation, source)

    served = _review(runtime, stored).draft

    assert served == InvoiceDraftProjectionV1.from_draft(stored.draft)


def _distance_sale_document(path: Path, *, charged_spanish_iva: bool) -> Path:
    """Use a structured synthetic sale with a French customer and an ordinary invoice."""
    xml = (_CORPUS / "en16931_ubl_reverse_charge_invoice.xml").read_text(encoding="utf-8")
    on = date(filing_year_envelope().horizon, 5, 12)
    customer = (
        "<cac:PartyName><cbc:Name>Client synthétique</cbc:Name></cac:PartyName>"
        "<cac:PostalAddress><cac:Country><cbc:IdentificationCode>FR</cbc:IdentificationCode>"
        "</cac:Country></cac:PostalAddress><cac:PartyTaxScheme>"
        '<cbc:CompanyID schemeID="VA">FR00123456789</cbc:CompanyID>'
    )
    xml, dated = re.subn(r"(?<=<cbc:IssueDate>)[^<]+(?=</cbc:IssueDate>)", on.isoformat(), xml, count=1)
    assert dated == 1
    xml = (
        xml.replace('<cac:PartyTaxScheme>\n        <cbc:CompanyID schemeID="VA">ESX0001500M</cbc:CompanyID>', customer)
        .replace("<cbc:Note>Inversion del sujeto pasivo - art. 84.Uno.2 LIVA</cbc:Note>", "")
        .replace("<cbc:TaxExemptionReasonCode>VATEX-EU-AE</cbc:TaxExemptionReasonCode>", "")
        .replace("Ejecucion de obra de rehabilitacion", "Lámpara de mesa")
        .replace("<cbc:ID>AE</cbc:ID>", "<cbc:ID>S</cbc:ID>" if charged_spanish_iva else "<cbc:ID>O</cbc:ID>")
    )
    if charged_spanish_iva:
        xml = (
            xml.replace("<cbc:Percent>0.00", "<cbc:Percent>21.00")
            .replace('<cbc:TaxAmount currencyID="EUR">0.00', '<cbc:TaxAmount currencyID="EUR">420.00')
            .replace(
                '<cbc:TaxInclusiveAmount currencyID="EUR">2000.00', '<cbc:TaxInclusiveAmount currencyID="EUR">2420.00'
            )
            .replace('<cbc:PayableAmount currencyID="EUR">2000.00', '<cbc:PayableAmount currencyID="EUR">2420.00')
        )
    path.write_text(xml, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("dispatch", "expected_category"),
    [("ES", "domestic_general"), ("DE", "operacion_no_sujeta"), (None, None)],
)
def test_stated_consumer_distance_sale_classifies_or_refuses_through_registered_confirm(
    runtime: OperationRuntime,
    operation: PinnedAuthorityOperation,
    dispatch: str | None,
    expected_category: str | None,
) -> None:
    upsert_test_profile_facts(
        runtime.profile_id,
        (
            UserProfileFact(path="identity.tax_id", value="B00015016"),
            UserProfileFact(path="iva.distance_sales_art_73_threshold_exceeded", value=False),
            UserProfileFact(path="iva.distance_sales_art_73_destination_option", value=False),
        ),
    )
    source = _distance_sale_document(runtime.tmp_path / "distance-sale.xml", charged_spanish_iva=dispatch != "DE")
    stored = _store_draft(runtime, operation, source, declared_kind=InvoiceKind.ISSUED)
    settled = runtime.settle(
        LEDGER_EVIDENCE_CONFIRM_OPERATION_DEFINITION_ID,
        LedgerEvidenceConfirmRequest(
            profile_id=runtime.profile_id,
            evidence_id=stored.evidence_id,
            expected_source_sha256=stored.source_sha256,
            expected_draft_review_sha256=invoice_draft_review_sha256(stored.draft),
            kind=InvoiceKind.ISSUED,
            counterparty_country="FR",
            dispatch_member_state=dispatch,
            distance_sale_to_consumer=True,
        ),
        LedgerEvidenceConfirmProjection,
    )

    if expected_category is None:
        assert settled.condition is OperationTerminalCondition.REFUSED
        assert isinstance(settled.published, OperationErrorDetailV1)
        assert settled.published.message_key == "ledger.classification.distance_sale_place.reason"
        verdict = settled.published.precondition_verdict()
        assert verdict is not None
        assert any(row.values.get("required_field") == "distance_sale_place" for row in verdict.evidence)
        return

    assert settled.condition is OperationTerminalCondition.SUCCEEDED, settled.published
    assert isinstance(settled.published, LedgerEvidenceConfirmProjection)
    confirmation = settled.published.confirmation
    assert confirmation.invoice.iva_category == expected_category
    assert dispatch is not None
    assert confirmation.invoice.dispatch_member_state == dispatch.lower()
    assert confirmation.establishment is not None
    assert confirmation.establishment.category is not None
    assert confirmation.establishment.category.classified == expected_category
    assert any(each.field == "distance_sale_to_consumer" for each in confirmation.confirmed_provenance)
