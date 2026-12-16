"""A purchase invoice attached to a ledger payment is the acquisition invoice of the asset it buys.

Runs the production paths end to end on a real encrypted profile: evidence add, attach,
the acquisition-candidates read and the asset create operation.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Protocol, cast
from uuid import UUID

import pytest
from pydantic import BaseModel

from ...adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from ...adapters.persistence.storage.tests.profile_capsule_runtime import upsert_test_profile_facts
from ...adapters.persistence.storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from ...application.actividad_asset.acquisition_dtos import AcquisitionLineageSnapshot
from ...application.actividad_asset.activity_asset_contracts import (
    ACTIVITY_ASSET_ACQUISITION_CANDIDATES_OPERATION_DEFINITION_ID,
    ACTIVITY_ASSET_CREATE_OPERATION_DEFINITION_ID,
    ActivityAssetAcquisitionCandidatesRequest,
    ActivityAssetCreateRequest,
)
from ...application.actividad_asset.activity_asset_executors import (
    ActivityAssetAcquisitionCandidatesExecutor,
    ActivityAssetCreateExecutor,
)
from ...application.actividad_asset.activity_asset_read_models import ActivityAssetAcquisitionCandidate
from ...application.actividad_asset.activity_asset_results import (
    ActivityAssetAcquisitionCandidatesResult,
    ActivityAssetCreateResult,
)
from ...application.actividad_asset.operation_dtos import ActivityAssetRevisionSnapshot
from ...application.ledger.evidence import PurchaseInvoiceEvidence, PurchaseInvoiceEvidenceService
from ...application.ledger.manual_update import attach_manual_transaction_evidence
from ...application.ledger.models import ManualLedgerTransactionCommand
from ...application.ledger.purchase_evidence_release import release_manual_transaction_purchase_evidence
from ...application.ledger.tests.manual_transaction_support import create_manual_transaction
from ...application.operations.models import OperationIdentity, OperationRequest
from ...application.operations.owner import OperationExecutorContext
from ...core.operations import profile_operation_subject
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.irpf_regimes import irpf_estimation_regime_directa_normal_token
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from ...domain.invoices.models import Invoice, InvoiceLine
from ...domain.iva.schema import InvoiceKind
from ...domain.renta.actividad_asset.lifecycle import (
    ActivityAssetBasis,
    ActivityAssetRevision,
    AssetBasisStage,
)
from ...domain.renta.actividad_asset.register_records import ActivityAssetDescriptorFacts
from ...domain.transactions.enums import BusinessClassification, TransactionDirection
from ...domain.transactions.ledger_walk import every_transaction
from ...domain.user_profile.values import UserProfileFact
from ...tests.pdf_fixtures import multi_page_text_pdf_bytes
from ..actividad_asset_composition import build_activity_asset_operation_ports
from ..adapter_composition_work_ports import build_ledger_evidence_ports
from ..ledger_action_composition import compose_ledger_action_ports
from .activity_asset_operation_test_support import SeededAcquisition, activity_asset_revision
from .executor_context_stand_ins import RecordedEvents, RecordedOperands, UninterruptedCancellation

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_PROFILE = UUID("25525525-2552-4552-8552-255255255255")
_BUCKET = str(_PROFILE)
_ACTOR = "fs-255-test"
_INVOICE_PDF = multi_page_text_pdf_bytes(("Factura sintética F-255", "Torno de banco, 1.200,00 EUR + IVA 21 %"))
#: Above the 300 EUR a low-value element may be expensed at once, so this purchase is an asset.
_PRICE = Decimal("1200.00")
_IVA = Decimal("252.00")


@pytest.fixture
def profile(tmp_path: Path, authority_operation: PinnedAuthorityOperation) -> Iterator[TestRuntimeProfile]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as runtime_profile:
        upsert_test_profile_facts(
            _PROFILE,
            (
                UserProfileFact(
                    path="irpf.estimation_regime",
                    value=str(irpf_estimation_regime_directa_normal_token(authority=authority_operation)),
                ),
            ),
            root=runtime_profile.storage_root,
        )
        yield runtime_profile


def _first_revision() -> ActivityAssetRevision:
    """The register's first revision of a machine; its year, class and coefficient come from the shared builder."""
    unseen = SeededAcquisition(transaction_id="0" * 64, evidence_id="unseen", evidence_fingerprint="0" * 64)
    return activity_asset_revision("torno-255", acquisition=unseen)


def _payment(operation: PinnedAuthorityOperation, description: str) -> str:
    """Record a business payment of the machine, as ``aeat app ledger add`` does."""
    created = create_manual_transaction(
        ManualLedgerTransactionCommand(
            bucket_id=_BUCKET,
            booked_date=_first_revision().in_service_date,
            amount=_PRICE + _IVA,
            direction=TransactionDirection.OUTGOING,
            description=description,
            business_classification=BusinessClassification.BUSINESS,
            taxable_base=_PRICE,
            iva_rate=Decimal("0.21"),
            iva_amount=_IVA,
            actor=_ACTOR,
        ),
        ports=compose_ledger_action_ports(bucket_id=_BUCKET, operation=operation),
        operation=operation,
    )
    return created.ref.transaction_id


def _attach(operation: PinnedAuthorityOperation, transaction_id: str, evidence_id: str) -> None:
    """Attach a purchase invoice to the payment, as ``aeat app ledger attach --purchase-invoice-evidence-id`` does."""
    attach_manual_transaction_evidence(
        bucket_id=_BUCKET,
        transaction_id=transaction_id,
        actor=_ACTOR,
        purchase_invoice_evidence_id=evidence_id,
        ports=compose_ledger_action_ports(bucket_id=_BUCKET, operation=operation),
        operation=operation,
    )


def _detach(operation: PinnedAuthorityOperation, transaction_id: str, evidence_id: str) -> None:
    """Release the payment's purchase invoice, as the ledger's evidence release does before another is attached."""
    ports = compose_ledger_action_ports(bucket_id=_BUCKET, operation=operation)
    current = every_transaction(ports.transaction_repository, operation=operation).get(transaction_id)
    assert current is not None
    release_manual_transaction_purchase_evidence(
        bucket_id=_BUCKET,
        transaction_id=transaction_id,
        expected_purchase_invoice_evidence_id=evidence_id,
        expected_modified_at=current.modified_at,
        disposition="detach",
        actor=_ACTOR,
        source_command="aeat app ledger evidence release",
        ports=ports,
    )


def _added_evidence(tmp_path: Path) -> PurchaseInvoiceEvidence:
    """Register the invoice PDF, as ``aeat app ledger evidence add <pdf> --supplier ... --iva-rate 21`` does."""
    source = tmp_path / "factura-f-255.pdf"
    source.write_bytes(_INVOICE_PDF)
    return (
        PurchaseInvoiceEvidenceService(ports=build_ledger_evidence_ports(bucket_id=_BUCKET))
        .add(
            bucket_id=_BUCKET,
            source_path=source,
            supplier="Suministros Sintéticos SL",
            taxable_base=_PRICE,
            iva_rate=Decimal("21"),
            iva_amount=_IVA,
            actor=_ACTOR,
        )
        .record
    )


def _received_invoice() -> Invoice:
    return Invoice.model_validate(
        {
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "kind": InvoiceKind.RECEIVED,
            "bucket_id": _BUCKET,
            "invoice_number": "F-255-B",
            "issued_at": _first_revision().in_service_date,
            "counterparty_name": "Maquinaria Sintética SA",
            "counterparty_tax_id": "B00015016",
            "counterparty_country": "ES",
            "base_total": _PRICE,
            "iva_total": _IVA,
            "grand_total": _PRICE + _IVA,
            "currency": "EUR",
            "payment_status": PaymentStatus.PAID,
            "lines": (
                InvoiceLine(
                    description="synthetic machine",
                    quantity=Decimal("1"),
                    unit_price=_PRICE,
                    subtotal=_PRICE,
                    iva_rate=IvaRate.from_registry("RATE_21"),
                    iva_amount=_IVA,
                ),
            ),
        }
    )


class _Executor(Protocol):
    async def execute(self, request: Any, context: OperationExecutorContext) -> object: ...


def _run(executor: _Executor, definition_id: str, payload: BaseModel, operation: PinnedAuthorityOperation) -> BaseModel:
    """Run one production executor over the composed profile ports and return the result it stored."""
    request = OperationRequest[BaseModel](
        definition_id=definition_id,
        subject_ref=profile_operation_subject(_BUCKET),
        payload=payload,
    )
    operands = RecordedOperands()
    context = SimpleNamespace(
        identity=OperationIdentity(operation_id="a" * 64, definition_id=definition_id, subject_ref=request.subject_ref),
        events=RecordedEvents(),
        operands=operands,
        cancellation=UninterruptedCancellation(),
        authority_operation=operation,
    )
    asyncio.run(executor.execute(request, cast(OperationExecutorContext, context)))
    (result,) = operands.results
    return result


def _candidates(operation: PinnedAuthorityOperation) -> dict[str, ActivityAssetAcquisitionCandidate]:
    result = _run(
        ActivityAssetAcquisitionCandidatesExecutor(build_activity_asset_operation_ports),
        ACTIVITY_ASSET_ACQUISITION_CANDIDATES_OPERATION_DEFINITION_ID,
        ActivityAssetAcquisitionCandidatesRequest(profile_id=_PROFILE),
        operation,
    )
    assert isinstance(result, ActivityAssetAcquisitionCandidatesResult)
    assert result.outcome == "succeeded" and result.candidates is not None
    return {candidate.transaction_id: candidate for candidate in result.candidates}


def _create(
    operation: PinnedAuthorityOperation, candidate: ActivityAssetAcquisitionCandidate
) -> ActivityAssetCreateResult:
    """Create the element from the candidate, as the window's form builds its request from the offered row."""
    priced = _first_revision().model_copy(
        update={
            "basis": ActivityAssetBasis(
                stage=AssetBasisStage.BUSINESS_ALLOCATED,
                basis_amount=_PRICE,
                non_deductible_iva=Decimal("0"),
                prior_allocation_provenance="synthetic reviewed allocation",
            ),
        }
    )
    revision = ActivityAssetRevisionSnapshot.from_domain(priced).model_copy(
        update={
            "acquisition": AcquisitionLineageSnapshot(
                observed_transaction_id=candidate.transaction_id,
                invoice_evidence_id=candidate.invoice_evidence_id or "",
                evidence_fingerprint=candidate.evidence_fingerprint,
            )
        }
    )
    result = _run(
        ActivityAssetCreateExecutor(build_activity_asset_operation_ports),
        ACTIVITY_ASSET_CREATE_OPERATION_DEFINITION_ID,
        ActivityAssetCreateRequest(
            profile_id=_PROFILE,
            revision=revision,
            descriptor=ActivityAssetDescriptorFacts(name="Torno de banco"),
        ),
        operation,
    )
    assert isinstance(result, ActivityAssetCreateResult)
    return result


def test_the_attached_purchase_invoice_is_the_acquisition_invoice_and_the_asset_is_created(
    profile: TestRuntimeProfile, authority_operation: PinnedAuthorityOperation, tmp_path: Path
) -> None:
    del profile
    evidence = _added_evidence(tmp_path)
    payment = _payment(authority_operation, "Compra del torno")
    _attach(authority_operation, payment, evidence.evidence_id)

    candidate = _candidates(authority_operation)[payment]

    assert len(evidence.evidence_id) == 16
    assert candidate.invoice_evidence_id == evidence.evidence_id
    assert candidate.evidence_fingerprint == hashlib.sha256(_INVOICE_PDF).hexdigest()
    created = _create(authority_operation, candidate)
    assert created.outcome == "succeeded", created.refusal
    assert created.history is not None
    (revision,) = created.history.revisions
    assert revision.acquisition.observed_transaction_id == payment
    assert revision.acquisition.evidence_fingerprint == hashlib.sha256(_INVOICE_PDF).hexdigest()
    assert revision.basis.basis_amount == _PRICE
    assert payment not in _candidates(authority_operation)


def test_a_received_catalogue_invoice_attached_to_the_payment_is_fingerprinted_by_its_id(
    profile: TestRuntimeProfile, authority_operation: PinnedAuthorityOperation
) -> None:
    del profile
    invoice = _received_invoice()
    InvoiceCatalogueRepository(bucket_id=_BUCKET).save(
        InvoiceCatalogue(invoices={invoice.invoice_id: invoice}), operation=authority_operation
    )
    payment = _payment(authority_operation, "Compra con factura recibida")
    _attach(authority_operation, payment, invoice.invoice_id)

    candidate = _candidates(authority_operation)[payment]

    assert candidate.invoice_evidence_id == invoice.invoice_id
    assert candidate.evidence_fingerprint == invoice.invoice_id


def test_a_payment_without_a_purchase_invoice_offers_no_fingerprint_and_cannot_be_created(
    profile: TestRuntimeProfile, authority_operation: PinnedAuthorityOperation
) -> None:
    del profile
    payment = _payment(authority_operation, "Compra sin factura")

    candidate = _candidates(authority_operation)[payment]

    assert candidate.invoice_evidence_id is None
    assert candidate.evidence_fingerprint is None
    refused = _create(authority_operation, candidate)
    assert refused.outcome == "refused"
    assert refused.refusal is not None
    assert payment in _candidates(authority_operation)


def test_a_wrong_fingerprint_is_refused_with_its_reason(
    profile: TestRuntimeProfile, authority_operation: PinnedAuthorityOperation, tmp_path: Path
) -> None:
    del profile
    evidence = _added_evidence(tmp_path)
    payment = _payment(authority_operation, "Compra del torno")
    _attach(authority_operation, payment, evidence.evidence_id)
    candidate = _candidates(authority_operation)[payment]

    refused = _create(authority_operation, candidate.model_copy(update={"evidence_fingerprint": "f" * 64}))

    assert refused.outcome == "refused" and refused.refusal is not None
    assert refused.refusal.reason_key == "ledger.actividad_asset.errors.acquisition_evidence_not_current"
    assert refused.refusal.refusal_words is not None
    assert refused.refusal.refusal_words.strip()
    assert payment in _candidates(authority_operation)


def test_a_candidate_read_before_its_invoice_was_replaced_is_refused_as_stale(
    profile: TestRuntimeProfile, authority_operation: PinnedAuthorityOperation, tmp_path: Path
) -> None:
    del profile
    first = _added_evidence(tmp_path)
    payment = _payment(authority_operation, "Compra del torno")
    _attach(authority_operation, payment, first.evidence_id)
    stale = _candidates(authority_operation)[payment]
    replacement = tmp_path / "factura-f-255-rectificada.pdf"
    replacement.write_bytes(multi_page_text_pdf_bytes(("Factura rectificada F-255-R",)))
    second = (
        PurchaseInvoiceEvidenceService(ports=build_ledger_evidence_ports(bucket_id=_BUCKET))
        .add(bucket_id=_BUCKET, source_path=replacement, actor=_ACTOR)
        .record
    )
    _detach(authority_operation, payment, first.evidence_id)
    _attach(authority_operation, payment, second.evidence_id)

    refused = _create(authority_operation, stale)
    current = _candidates(authority_operation)[payment]

    assert refused.outcome == "refused" and refused.refusal is not None
    assert refused.refusal.reason_key == "ledger.actividad_asset.errors.acquisition_evidence_not_current"
    assert current.evidence_fingerprint == second.source_sha256
    assert _create(authority_operation, current).outcome == "succeeded"
