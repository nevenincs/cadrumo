"""Shared real setup for purchase invoice evidence tests."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import override

import pytest

from cadrumo.adapters.inbound.einvoice.shape import probe_document_shape
from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.purchase_invoice_evidence import (
    LedgerEvidenceAttachmentIngestor,
    LedgerEvidenceRepositoryAdapter,
)
from cadrumo.adapters.persistence.storage.attachment import AttachmentStore
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import seed_test_profile_record
from cadrumo.adapters.persistence.storage.tests.secure_sql import TestRuntimeProfile
from cadrumo.adapters.persistence.tests.runtime_profile_fixture import bucket_scoped_runtime_profile_fixture
from cadrumo.application.ledger.counterparty_establishment import ConfirmedCounterpartyFacts
from cadrumo.application.ledger.counterparty_establishment_ports import CounterpartyEstablishmentRepositoryProtocol
from cadrumo.application.ledger.evidence import PurchaseInvoiceEvidence, PurchaseInvoiceEvidenceService
from cadrumo.application.ledger.evidence_ports import LedgerEvidencePorts
from cadrumo.application.ledger.filer_establishment import FILER_POSTCODE_FACT_PATH
from cadrumo.core.config import Settings
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.user_profile.tests.profile_creation_authority import (
    profile_creation_context_for_test,
)
from cadrumo.domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from cadrumo.tests.pdf_fixtures import text_pdf_bytes

BUCKET_ID = "29292929-2929-4929-8929-292929292929"

runtime_profile = bucket_scoped_runtime_profile_fixture(BUCKET_ID, autouse=False, name="runtime_profile")


class _InMemoryCounterpartyEstablishmentRepository(CounterpartyEstablishmentRepositoryProtocol):
    """Inward fake for structured-path tests that exercise policy resolution."""

    def __init__(self) -> None:
        self._records: dict[str, ConfirmedCounterpartyFacts] = {}

    @override
    def load(self, identifier: str, *, operation: PinnedAuthorityOperation) -> ConfirmedCounterpartyFacts | None:
        del operation
        return self._records.get(identifier)

    @override
    def save(self, payload: ConfirmedCounterpartyFacts) -> None:
        self._records[payload.counterparty_key] = payload

    @override
    def delete(self, identifier: str) -> bool:
        return self._records.pop(identifier, None) is not None


@pytest.fixture
def repository() -> CounterpartyEstablishmentRepositoryProtocol:
    """Provide an inward policy capability for structured-path assertions."""
    return _InMemoryCounterpartyEstablishmentRepository()


def make_svc(isolated_settings: Settings, objects: SecureObjectRepository) -> PurchaseInvoiceEvidenceService:
    del isolated_settings
    return PurchaseInvoiceEvidenceService(
        ports=LedgerEvidencePorts(
            evidence_repository=LedgerEvidenceRepositoryAdapter(objects=objects),
            attachment_ingestor=LedgerEvidenceAttachmentIngestor(store=AttachmentStore(objects=objects)),
            bucket_event_repository=BucketEventHistoryRepository(objects=objects),
            document_shape_probe=probe_document_shape,
        ),
    )


def event_repo(objects: SecureObjectRepository) -> BucketEventHistoryRepository:
    return BucketEventHistoryRepository(objects=objects)


def seed_filer_profile(*, tax_id: str | None = "12345678Z") -> None:
    """Seed the filer profile the evidence draft path reads its territory from.

    Resolving a purchase invoice needs the taxpayer's own IVA territory, which
    comes from the fiscal-address postcode and never from the invoice, so an
    evidence test without a profile refuses before reaching what it asserts.
    A caller that must leave the identity guards inert passes ``tax_id=None``;
    the current profile record then establishes the filer's territory without
    claiming a taxpayer identity.
    """
    clock = datetime(2026, 1, 1, tzinfo=UTC)
    facts = [UserProfileFact(path=FILER_POSTCODE_FACT_PATH, value="28001")]
    if tax_id is not None:
        facts.insert(0, UserProfileFact(path="identity.tax_id", value=tax_id))
    with bundled_indexed_authority().operation():
        seed_test_profile_record(
            create_user_profile_record(
                setup_state=ProfileSetupState.INCOMPLETE,
                profile_id=BUCKET_ID,
                facts=tuple(facts),
                created_at=clock,
                updated_at=clock,
                context=profile_creation_context_for_test(),
            ),
        )


@pytest.fixture(autouse=True)
def seeded_filer_profile(secure_objects: SecureObjectRepository) -> None:
    seed_filer_profile()


@pytest.fixture
def isolated_settings(runtime_profile: TestRuntimeProfile) -> Settings:
    return runtime_profile.settings


@pytest.fixture
def secure_objects(runtime_profile: TestRuntimeProfile) -> SecureObjectRepository:
    return runtime_profile.repository


@pytest.fixture
def pdf_file(tmp_path: Path) -> Path:
    path = tmp_path / "receipt.pdf"
    path.write_bytes(text_pdf_bytes(("synthetic purchase receipt",)))
    return path


def store_evidence(
    repository: LedgerEvidenceRepositoryAdapter, bucket_id: str, *records: PurchaseInvoiceEvidence
) -> None:
    """Store records as an add does, guarded on the catalogue as it stands, with no event."""
    repository.commit_if_revision(
        bucket_id=bucket_id,
        inserted=records,
        expected_revision_id=repository.mutation_revision(bucket_id=bucket_id),
        extra_writes=(),
    )
