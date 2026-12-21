"""Evidence attachment on a movement a finalized revision cites.

The documented remedy for an export evidence refusal is ``aeat app ledger
evidence add`` followed by ``aeat app ledger attach``. ``verify`` has already
moved the revision to ``VERIFICADO_COMPLETO`` by the time ``export`` raises, and
the attach is a ledger write, which asks no declaration anything: it proceeds,
and the revision stays as it was. Real adapters only: real evidence service,
real encrypted repository, real revision fixtures.
"""

from __future__ import annotations

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.tests.remove_draft_revision_support import seed_revision_citing_transaction
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation

from ....adapters.inbound.einvoice.shape import probe_document_shape
from ....adapters.persistence.profile.buckets import BucketEventHistoryRepository
from ....adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from ....adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from ....adapters.persistence.profile.purchase_invoice_evidence import (
    LedgerEvidenceAttachmentIngestor,
    LedgerEvidenceRepositoryAdapter,
)
from ....adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from ....adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ....adapters.persistence.storage.attachment import AttachmentStore
from ....adapters.persistence.storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from ....application.aggregation.ledger_filing_snapshot import row_fingerprint
from ....application.ledger.action_ports import LedgerActionPorts
from ....application.ledger.evidence import PurchaseInvoiceEvidenceService
from ....application.ledger.evidence_ports import LedgerEvidencePorts
from ....application.ledger.manual_update import attach_manual_transaction_evidence
from ....application.ledger.models import (
    ManualLedgerTransactionCommand,
)
from ....application.ledger.tests.manual_transaction_support import create_manual_transaction
from ....domain.modelos.calculation_revision import CalculationRevisionState
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.ledger_walk import every_transaction
from ....domain.transactions.models import derive_transaction_id
from ....tests.pdf_fixtures import text_pdf_bytes

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_BUCKET = "32323232-3232-4232-8232-323232323232"


@pytest.fixture
def profile(tmp_path: Path) -> Iterator[TestRuntimeProfile]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as runtime:
        yield runtime


@pytest.fixture
def pdf_file(tmp_path: Path) -> Path:
    path = tmp_path / "supplier-invoice.pdf"
    path.write_bytes(text_pdf_bytes(("synthetic supplier invoice",)))
    return path


def _transactions(profile: TestRuntimeProfile) -> TransactionCatalogueRepository:
    return TransactionCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository)


def _events(profile: TestRuntimeProfile) -> BucketEventHistoryRepository:
    return BucketEventHistoryRepository(objects=profile.repository)


def _work_units(profile: TestRuntimeProfile) -> WorkUnitCatalogueRepository:
    return WorkUnitCatalogueRepository(objects=profile.repository)


def _revisions(profile: TestRuntimeProfile) -> CalculationRevisionCatalogueRepository:
    return CalculationRevisionCatalogueRepository(objects=profile.repository)


@contextmanager
def _ledger_ports(profile: TestRuntimeProfile) -> Generator[LedgerActionPorts]:
    with ledger_ports_for_test(
        bucket_id=profile.bucket_id,
        objects=profile.repository,
        transaction_repository=_transactions(profile),
        bucket_event_repository=_events(profile),
    ) as ports:
        yield ports


def _mint_evidence_id(profile: TestRuntimeProfile, pdf_file: Path) -> str:
    """Register a PDF through the real evidence service and return its evidence id."""
    service = PurchaseInvoiceEvidenceService(
        ports=LedgerEvidencePorts(
            evidence_repository=LedgerEvidenceRepositoryAdapter(objects=profile.repository),
            attachment_ingestor=LedgerEvidenceAttachmentIngestor(store=AttachmentStore(objects=profile.repository)),
            bucket_event_repository=BucketEventHistoryRepository(objects=profile.repository),
            document_shape_probe=probe_document_shape,
        )
    )
    return service.add(bucket_id=profile.bucket_id, source_path=pdf_file).record.evidence_id


def _deductible_expense_row(
    profile: TestRuntimeProfile, *, idempotency_key: str, operation: PinnedAuthorityOperation
) -> str:
    """Create the shape the export evidence gate refuses: deductible input IVA, no proof."""
    with _ledger_ports(profile) as ports:
        created = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=_BUCKET,
                booked_date=date(2026, 2, 11),
                amount=Decimal("605.00"),
                direction=TransactionDirection.OUTGOING,
                description="material oficina",
                business_classification=BusinessClassification.BUSINESS,
                category_id="material_oficina",
                taxable_base=Decimal("500.00"),
                iva_rate=Decimal("0.21"),
                iva_amount=Decimal("105.00"),
                idempotency_key=idempotency_key,
            ),
            ports=ports,
            occurred_at=datetime(2026, 2, 11, 8, 0, tzinfo=UTC),
            operation=operation,
        )
    return created.ref.transaction_id


def _finalize_revision_citing(
    profile: TestRuntimeProfile, transaction_id: str, *, operation: PinnedAuthorityOperation
) -> str:
    return seed_revision_citing_transaction(
        profile.repository,
        transaction_id=transaction_id,
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        period_code="1T",
        bucket_id=_BUCKET,
        operation=operation,
    )


def test_attach_evidence_proceeds_under_finalized_revision(
    profile: TestRuntimeProfile,
    pdf_file: Path,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    # The dead end itself: verify has finalized the revision, export refused for
    # missing evidence, and the documented remedy must now be reachable.
    transaction_id = _deductible_expense_row(profile, idempotency_key="attach-under-finalized", operation=operation)
    _finalize_revision_citing(profile, transaction_id, operation=operation)
    evidence_id = _mint_evidence_id(profile, pdf_file)

    with _ledger_ports(profile) as ports:
        attached = attach_manual_transaction_evidence(
            bucket_id=_BUCKET,
            transaction_id=transaction_id,
            purchase_invoice_evidence_id=evidence_id,
            actor="operator-A",
            ports=ports,
            occurred_at=datetime(2026, 5, 2, 10, 0, tzinfo=UTC),
            operation=operation,
        )

    assert attached.transaction.purchase_invoice_evidence_id == evidence_id
    # The citation still resolves: an evidence-only edit re-derives the same id.
    assert attached.transaction.transaction_id == transaction_id
    persisted = every_transaction(_transactions(profile), operation=operation).get(transaction_id)
    assert persisted is not None
    assert persisted.purchase_invoice_evidence_id == evidence_id


def test_attach_leaves_the_finalized_revision_untouched(
    profile: TestRuntimeProfile,
    pdf_file: Path,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    # The guard's subject — the finalized revision — must survive the attach
    # byte-for-byte: casilla values, cited ids, and state are frozen snapshots.
    transaction_id = _deductible_expense_row(profile, idempotency_key="attach-revision-frozen", operation=operation)
    revision_id = _finalize_revision_citing(profile, transaction_id, operation=operation)
    before = _revisions(profile).load(operation=operation).revisions[revision_id]
    evidence_id = _mint_evidence_id(profile, pdf_file)

    with _ledger_ports(profile) as ports:
        attach_manual_transaction_evidence(
            bucket_id=_BUCKET,
            transaction_id=transaction_id,
            purchase_invoice_evidence_id=evidence_id,
            actor="operator-A",
            ports=ports,
            occurred_at=datetime(2026, 5, 2, 10, 0, tzinfo=UTC),
            operation=operation,
        )

    assert _revisions(profile).load(operation=operation).revisions[revision_id] == before


def test_evidence_is_not_transaction_identity_and_only_the_current_field_set_hashes_it(
    profile: TestRuntimeProfile,
    pdf_file: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    # The attach is admitted because evidence is no part of the row's identity,
    # and no part of the tax facts the field sets before version 4 hash. The
    # current field set does watch the deduction evidence, so a draft recalculates
    # after an attach and an older anchor stays as quiet as it was.
    transaction_id = _deductible_expense_row(profile, idempotency_key="evidence-not-identity", operation=operation)
    before = every_transaction(_transactions(profile), operation=operation).get(transaction_id)
    assert before is not None
    evidence_id = _mint_evidence_id(profile, pdf_file)

    with _ledger_ports(profile) as ports:
        attach_manual_transaction_evidence(
            bucket_id=_BUCKET,
            transaction_id=transaction_id,
            purchase_invoice_evidence_id=evidence_id,
            actor="operator-A",
            ports=ports,
            occurred_at=datetime(2026, 5, 2, 10, 0, tzinfo=UTC),
            operation=operation,
        )
    after = every_transaction(_transactions(profile), operation=operation).get(transaction_id)
    assert after is not None
    assert after.purchase_invoice_evidence_id is not None

    assert derive_transaction_id(after.raw) == derive_transaction_id(before.raw)
    assert row_fingerprint(after, field_set_version=3) == row_fingerprint(before, field_set_version=3)
    assert row_fingerprint(after) != row_fingerprint(before)

    # Anti-tautology: a genuine tax fact DOES move the fingerprint, so the
    # equality above is a real property of evidence rather than of the helper.
    reclassified = after.model_copy(update={"taxable_base": Decimal("400.00")})
    assert row_fingerprint(reclassified) != row_fingerprint(after)
