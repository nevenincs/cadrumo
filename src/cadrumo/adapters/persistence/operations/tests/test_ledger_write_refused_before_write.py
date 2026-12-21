"""A row the write boundary refuses settles as a registered refusal that wrote nothing.

Each case runs the real executor, supervisor and encrypted profile store. The
repository hands its own encoder one row that breaks a governed rule, as an
inherited ``model_copy`` would; everything after that point is production code.
The receipt must be a registered refusal with no effect, never ``UNKNOWN``, and
the stored catalogue revision must be unchanged.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Generator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import BaseModel
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.purchase_invoice_evidence import LedgerEvidenceRepositoryAdapter
from cadrumo.adapters.persistence.profile.tests.classification_origin_support import BUCKET_ID, synthetic_invoice
from cadrumo.adapters.persistence.profile.tests.evidence_test_support import store_evidence
from cadrumo.adapters.persistence.profile.tests.governed_rule_breaking_support import (
    RuleBreakingTransactionRepository,
    gross_breaking,
)
from cadrumo.adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.attachment import AttachmentStore
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.ledger.action_ports import LedgerActionPorts
from cadrumo.application.ledger.actions_split_merge import split_transaction
from cadrumo.application.ledger.evidence import MediaKind, PurchaseInvoiceEvidence
from cadrumo.application.ledger.lifecycle_contracts import (
    LEDGER_ARCHIVE_OPERATION_DEFINITION_ID,
    LEDGER_LIFECYCLE_VALIDATION_REFUSAL_CODE,
    LedgerLifecycleMutationRequest,
)
from cadrumo.application.ledger.lifecycle_mutation_operation import (
    build_ledger_archive_definition,
    build_ledger_archive_registration,
)
from cadrumo.application.ledger.link_operation import (
    LEDGER_LINK_OPERATION_DEFINITION_ID,
    LedgerLinkRequest,
    build_ledger_link_definition,
    build_ledger_link_registration,
)
from cadrumo.application.ledger.manual_update import attach_manual_transaction_evidence
from cadrumo.application.ledger.merge_operation import (
    LEDGER_MERGE_OPERATION_DEFINITION_ID,
    LedgerMergeRequest,
    build_ledger_merge_definition,
    build_ledger_merge_registration,
)
from cadrumo.application.ledger.models import SplitChildCommand
from cadrumo.application.ledger.persistence_ports import LedgerWriteRefusedBeforeWriteError
from cadrumo.application.ledger.purchase_evidence_release_operation import (
    LEDGER_PURCHASE_EVIDENCE_RELEASE_OPERATION_DEFINITION_ID,
    LedgerPurchaseEvidenceReleaseRequest,
    build_ledger_purchase_evidence_release_definition,
    build_ledger_purchase_evidence_release_registration,
)
from cadrumo.application.ledger.split_operation import (
    LEDGER_SPLIT_OPERATION_DEFINITION_ID,
    LedgerSplitChildRequest,
    LedgerSplitRequest,
    build_ledger_split_definition,
    build_ledger_split_registration,
)
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.operation_definition import OperationDefinition
from cadrumo.application.operations.registry import OperationPublicDefinitionRegistrationV1, OperationRegistry
from cadrumo.core.errors.error_codes import get_registered_error_code
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from cadrumo.domain.attachments.enums import AttachmentKind, AttachmentSource
from cadrumo.domain.attachments.service import AttachmentBytesContent, AttachmentIngestionRequest, add_attachment
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.errors import TransactionValidationError
from cadrumo.domain.transactions.ledger_walk import every_transaction
from cadrumo.domain.transactions.models import Transaction
from cadrumo.domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat

from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .supervision_support import run_to_settlement
from .supervisor_test_support import operation_repositories, operation_supervisor

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_PROFILE = UUID(BUCKET_ID)
_SHARED_REFUSAL = get_registered_error_code(LedgerWriteRefusedBeforeWriteError).code
_EDITED_AT = datetime(_HORIZON - 2, 5, 2, 8, 0, tzinfo=UTC)


def _business_row(key: str) -> Transaction:
    raw = RawTransaction(
        provider_transaction_id=key,
        booked_date=date(_HORIZON - 2, 4, 10),
        value_date=date(_HORIZON - 2, 4, 10),
        amount=Decimal("100.00"),
        currency="EUR",
        counterparty="Supplier SL",
        description=f"Movement {key}",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="c" * 64,
            source_row_index=3,
            source_format=SourceFormat.CSV,
            ingested_at=datetime(_HORIZON - 2, 4, 14, 9, 30, tzinfo=UTC),
            provider_name="CSV provider",
        ),
        raw_fields={"Concepto": f"Movement {key}"},
    )
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.OUTGOING,
            "business_classification": BusinessClassification.BUSINESS,
            "source_jurisdiction": "ES",
            "group_label": None,
        }
    )


class _Profile:
    def __init__(self, objects: SecureObjectRepository, tmp_path: Path) -> None:
        self.objects = objects
        self.tmp_path = tmp_path

    def repository(self) -> TransactionCatalogueRepository:
        return TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=self.objects)

    def revision(self, *, operation: PinnedAuthorityOperation) -> str:
        del operation
        return self.repository().load_revision()

    def store(self, row: Transaction, *, operation: PinnedAuthorityOperation) -> str:
        self.repository().insert_with_secure_object_writes((row,), (), operation=operation)
        return row.transaction_id

    def settle(
        self,
        *,
        breaks: str,
        build: Callable[[Callable[..., LedgerActionPorts]], OperationDefinition],
        register: Callable[[OperationDefinition], OperationPublicDefinitionRegistrationV1],
        definition_id: str,
        payload: BaseModel,
    ) -> tuple[OperationTerminalCondition, OperationEffect, str | None]:
        with ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=self.objects,
            transaction_repository=RuleBreakingTransactionRepository(
                bucket_id=BUCKET_ID, objects=self.objects, breaks=breaks
            ),
            invoice_repository=InvoiceCatalogueRepository(bucket_id=BUCKET_ID, objects=self.objects),
        ) as ports:

            def bound_ports(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerActionPorts:
                assert bucket_id == BUCKET_ID and operation is ports.operation
                return ports

            definition = build(bound_ports)
            registry = OperationRegistry(definitions=(definition,), public_registrations=(register(definition),))
            journal, leases, operands = operation_repositories(
                storage_root=self.tmp_path / "durable-state", profile_objects=self.objects
            )
            supervisor = operation_supervisor(
                registry=registry,
                journal=journal,
                leases=leases,
                operands=operands,
                owner_id="1" * 64,
                token="2" * 64,
                execution_timeout=timedelta(minutes=1),
                authority_operation=ports.operation,
            )

            async def run() -> tuple[OperationTerminalCondition, OperationEffect, str | None]:
                operation_id = await supervisor.submit(
                    OperationRequest[BaseModel](
                        definition_id=definition_id,
                        subject_ref=profile_operation_subject(BUCKET_ID),
                        payload=payload,
                    ),
                    operation_id="4" * 64,
                )
                await run_to_settlement(supervisor, operation_id)
                terminal = await supervisor.inspect(operation_id)
                receipt = terminal.terminal_receipt
                assert receipt is not None
                return receipt.condition, receipt.effect, receipt.refusal_ref

            return asyncio.run(run())


@pytest.fixture(autouse=True)
def _pinned_authority() -> Generator[None]:
    """Hold one published generation for the seeding reads and writes, as a command boundary does."""
    with bundled_indexed_authority().operation():
        yield


@pytest.fixture
def profile(tmp_path: Path) -> Generator[_Profile]:
    with isolated_runtime_profile(tmp_path=tmp_path / "profile", bucket_id=BUCKET_ID) as runtime:
        yield _Profile(runtime.repository, tmp_path)


def test_the_handed_row_breaks_a_governed_rule(profile: _Profile) -> None:
    """The fixture breaks a row-level governed rule only, so each refusal below is that rule's."""
    with (
        ledger_ports_for_test(bucket_id=BUCKET_ID, objects=profile.objects) as ports,
        pytest.raises(TransactionValidationError),
    ):
        gross_breaking(_business_row("probe")).validate_governed_facts(ports.operation)


def _assert_refused_unwritten(
    settled: tuple[OperationTerminalCondition, OperationEffect, str | None], *, code: str, before: str, after: str
) -> None:
    condition, effect, refusal_ref = settled
    assert condition is OperationTerminalCondition.REFUSED
    assert effect is OperationEffect.NONE
    assert refusal_ref == code
    assert after == before


def test_split_refuses_with_the_shared_code_and_stores_nothing(profile: _Profile) -> None:
    parent = profile.store(_business_row("split-parent"), operation=pinned_operation_for_tests())
    before = profile.revision(operation=pinned_operation_for_tests())

    settled = profile.settle(
        breaks=parent,
        build=build_ledger_split_definition,
        register=build_ledger_split_registration,
        definition_id=LEDGER_SPLIT_OPERATION_DEFINITION_ID,
        payload=LedgerSplitRequest(
            profile_id=_PROFILE,
            transaction_id=parent[:12],
            children=(
                LedgerSplitChildRequest(amount="60", description="business portion"),
                LedgerSplitChildRequest(amount="40", description="other portion"),
            ),
            reason="separate use",
            actor="operator",
        ),
    )

    _assert_refused_unwritten(
        settled, code=_SHARED_REFUSAL, before=before, after=profile.revision(operation=pinned_operation_for_tests())
    )


def test_merge_refuses_with_the_shared_code_and_stores_nothing(profile: _Profile) -> None:
    parent = profile.store(_business_row("merge-parent"), operation=pinned_operation_for_tests())
    with ledger_ports_for_test(bucket_id=BUCKET_ID, objects=profile.objects) as ports:
        split = split_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=parent,
            children=(
                SplitChildCommand(amount=Decimal("60"), description="one"),
                SplitChildCommand(amount=Decimal("40"), description="two"),
            ),
            actor="operator",
            source_command="aeat app ledger split",
            reason="separate use",
            ports=ports,
        )
    before = profile.revision(operation=pinned_operation_for_tests())

    settled = profile.settle(
        breaks=parent,
        build=build_ledger_merge_definition,
        register=build_ledger_merge_registration,
        definition_id=LEDGER_MERGE_OPERATION_DEFINITION_ID,
        payload=LedgerMergeRequest(
            profile_id=_PROFILE,
            child_ids=tuple(child[:12] for child in split.child_transaction_ids),
            reason="rejoin",
            actor="operator",
        ),
    )

    _assert_refused_unwritten(
        settled, code=_SHARED_REFUSAL, before=before, after=profile.revision(operation=pinned_operation_for_tests())
    )


def test_link_refuses_with_the_shared_code_and_stores_nothing(profile: _Profile) -> None:
    movement = profile.store(_business_row("link-movement"), operation=pinned_operation_for_tests())
    invoices = InvoiceCatalogueRepository(bucket_id=BUCKET_ID, objects=profile.objects)
    with ledger_ports_for_test(bucket_id=BUCKET_ID, objects=profile.objects) as ports:
        invoice = synthetic_invoice("SYNTHETIC-LINK-1", operation=ports.operation)
    invoices.save(build_invoice_catalogue([invoice]), operation=pinned_operation_for_tests())
    before = profile.revision(operation=pinned_operation_for_tests())
    invoices_before = invoices.load(operation=pinned_operation_for_tests())

    settled = profile.settle(
        breaks=movement,
        build=build_ledger_link_definition,
        register=build_ledger_link_registration,
        definition_id=LEDGER_LINK_OPERATION_DEFINITION_ID,
        payload=LedgerLinkRequest(
            profile_id=_PROFILE, transaction_id=movement, invoice_id=invoice.invoice_id, actor="operator"
        ),
    )

    _assert_refused_unwritten(
        settled, code=_SHARED_REFUSAL, before=before, after=profile.revision(operation=pinned_operation_for_tests())
    )
    assert invoices.load(operation=pinned_operation_for_tests()) == invoices_before


def test_lifecycle_keeps_its_validation_refusal_and_stores_nothing(profile: _Profile) -> None:
    row = profile.store(_business_row("archive-row"), operation=pinned_operation_for_tests())
    before = profile.revision(operation=pinned_operation_for_tests())

    settled = profile.settle(
        breaks=row,
        build=build_ledger_archive_definition,
        register=build_ledger_archive_registration,
        definition_id=LEDGER_ARCHIVE_OPERATION_DEFINITION_ID,
        payload=LedgerLifecycleMutationRequest(profile_id=_PROFILE, transaction_id=row[:12], actor="operator"),
    )

    _assert_refused_unwritten(
        settled,
        code=LEDGER_LIFECYCLE_VALIDATION_REFUSAL_CODE,
        before=before,
        after=profile.revision(operation=pinned_operation_for_tests()),
    )


def _row_with_purchase_evidence(profile: _Profile, evidence_id: str, *, operation: PinnedAuthorityOperation) -> str:
    """Store a business movement carrying stored purchase evidence, as an earlier attach leaves it."""
    attachment = add_attachment(
        AttachmentStore(objects=profile.objects),
        content=AttachmentBytesContent(data=b"%PDF-1.7\nsynthetic-release-evidence\n%%EOF\n"),
        request=AttachmentIngestionRequest(
            kind=AttachmentKind.INVOICE_PDF,
            source=AttachmentSource.LOCAL_FILE,
            source_reference="synthetic-evidence",
            mime_type="application/pdf",
            captured_at=_EDITED_AT,
            bucket_id=BUCKET_ID,
        ),
    )
    store_evidence(
        LedgerEvidenceRepositoryAdapter(objects=profile.objects),
        BUCKET_ID,
        PurchaseInvoiceEvidence(
            evidence_id=evidence_id,
            bucket_id=BUCKET_ID,
            source_path="synthetic/invoice.pdf",
            source_sha256=attachment.attachment_id,
            attachment_id=attachment.attachment_id,
            media_kind=MediaKind.PDF,
            created_at=_EDITED_AT,
            updated_at=_EDITED_AT,
        ),
    )
    movement = profile.store(_business_row("release-movement"), operation=operation)
    with ledger_ports_for_test(bucket_id=BUCKET_ID, objects=profile.objects) as ports:
        attach_manual_transaction_evidence(
            bucket_id=BUCKET_ID,
            transaction_id=movement,
            purchase_invoice_evidence_id=evidence_id,
            actor="operator",
            ports=ports,
            operation=operation,
        )
    return movement


def test_purchase_evidence_release_refuses_with_the_shared_code_and_stores_nothing(profile: _Profile) -> None:
    movement = _row_with_purchase_evidence(profile, "5e5e5e5e5e5e5e5e", operation=pinned_operation_for_tests())
    stored = every_transaction(profile.repository(), operation=pinned_operation_for_tests()).get(movement)
    assert stored is not None
    before = profile.revision(operation=pinned_operation_for_tests())

    settled = profile.settle(
        breaks=movement,
        build=build_ledger_purchase_evidence_release_definition,
        register=build_ledger_purchase_evidence_release_registration,
        definition_id=LEDGER_PURCHASE_EVIDENCE_RELEASE_OPERATION_DEFINITION_ID,
        payload=LedgerPurchaseEvidenceReleaseRequest(
            profile_id=_PROFILE,
            transaction_id=movement[:12],
            expected_purchase_invoice_evidence_id="5e5e5e5e5e5e5e5e",
            expected_modified_at=stored.modified_at.isoformat(),
            disposition="detach",
        ),
    )

    _assert_refused_unwritten(
        settled, code=_SHARED_REFUSAL, before=before, after=profile.revision(operation=pinned_operation_for_tests())
    )
