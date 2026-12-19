"""Synthetic atomic repositories for canonical export/link operation tests."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import cast, override

from ....core.classification.policies import SensitivityClass
from ....core.operations import profile_operation_subject
from ....core.secure_object_write import SecureObjectWrite
from ....core.time.clock import now
from ....domain.buckets.event import BucketEventHistoryCatalogue
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.currency.models import EurRateLookup
from ....domain.currency.tests.fx_lookup import eur_rate_lookup
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import InvoiceKind
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.own_accounts import OwnAccountRegister
from ...invoices.catalogue_creation import build_catalogue_invoice
from ...operations.owner import OperationExecutorContext
from ..persistence_ports import LedgerPersistenceConflictError
from .action_port_fakes import EmptyInvoiceRepository, InMemoryEventRepository
from .bulk_classify_operation_support import PROFILE_ID, CommitFence, EffectEvents, PrivateOperands
from .in_memory_transaction_repository import InMemoryTransactionRepository
from .test_classification_rule_plan import (
    BUCKET,
    ClassificationScenario,
    transaction,
)


class OwnAccounts:
    """A profile's own-account register held in memory, read by the export and never written."""

    def __init__(self, register: OwnAccountRegister | None = None) -> None:
        self._register = register or OwnAccountRegister()

    def load(self) -> OwnAccountRegister:
        return self._register

    def mutate(self, change: Callable[[OwnAccountRegister], OwnAccountRegister]) -> OwnAccountRegister:
        raise AssertionError("a ledger export never writes the own-account register")


def own_accounts_without_any(*, bucket_id: str) -> OwnAccounts:
    """The own-account register of a profile that has registered no account."""
    del bucket_id
    return OwnAccounts()


class Rates:
    """No network rates are needed to construct the synthetic EUR invoice."""

    rate_source_id = "synthetic"

    def lookup_eur_rate(self, currency: str, rate_date: date) -> EurRateLookup:
        return eur_rate_lookup(self._rate(currency, rate_date), rate_date=rate_date, source=self.rate_source_id)

    def _rate(self, currency: str, rate_date: date) -> Decimal | None:
        raise AssertionError("EUR fixture must not dispatch a rate lookup")


class Invoices(EmptyInvoiceRepository):
    """Prepare guarded invoice row writes without changing the stored catalogue."""


class Events(InMemoryEventRepository):
    """Preparation records no audit event before the actual atomic writer."""

    @override
    def to_secure_object_write(
        self, catalogue: BucketEventHistoryCatalogue, *, expected_revision_id: str | None = None
    ) -> SecureObjectWrite:
        assert expected_revision_id == self._revision_id
        return SecureObjectWrite(
            namespace="test-link-events",
            object_key="events",
            classification=SensitivityClass.FINANCIAL,
            schema_version=1,
            written_at=now(),
            payload=catalogue.model_dump_json().encode("utf-8"),
        )


class Repository(InMemoryTransactionRepository):
    """Reject legacy writes and simulate one guarded all-object commit boundary."""

    def __init__(self, catalogue: TransactionCatalogue, fence: CommitFence, invoices: Invoices, events: Events) -> None:
        super().__init__(bucket_id=BUCKET, catalogue=catalogue, permit_secure_object_writes=True)
        self.fence, self.invoices, self.events = fence, invoices, events
        self.revision = "a" * 64
        self.mode = "normal"
        self.commits = 0
        self.attempts = 0
        #: Revisions the next reads state in turn, as a ledger another writer moves; then the current one.
        self.revisions_read: list[str] = []

    @override
    def save_with_secure_object_writes(
        self,
        catalogue: TransactionCatalogue,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        raise AssertionError("export/link must never enter an unguarded writer")

    def _commit_guarded(self, catalogue: TransactionCatalogue, extra_writes: tuple[SecureObjectWrite, ...]) -> None:
        assert self.fence.active and extra_writes
        self.attempts += 1
        if self.mode == "conflict":
            raise LedgerPersistenceConflictError("synthetic guarded no-write conflict")
        invoices = self.invoices._catalogue
        events = self.events._catalogue
        for write in extra_writes:
            if write.namespace == "application-test-invoices":
                invoice = Invoice.model_validate_json(write.payload)
                invoices = InvoiceCatalogue.model_validate(
                    {"invoices": {**invoices.invoices, invoice.invoice_id: invoice}}
                )
            elif write.namespace == "test-link-events":
                events = BucketEventHistoryCatalogue.model_validate_json(write.payload)
            else:
                raise AssertionError("unexpected canonical prepared object")
        self._catalogue, self.invoices._catalogue, self.events._catalogue = catalogue, invoices, events
        self.revision = "b" * 64
        self.commits += 1
        if self.mode == "uncertain":
            raise OSError("synthetic committed writer lost its acknowledgement")

    def load_revision(self) -> str:
        return self.revisions_read.pop(0) if self.revisions_read else self.revision

    @override
    def replace_rows_if_current_with_secure_object_writes(
        self,
        opened: Sequence[Transaction],
        written: Sequence[Transaction],
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        # Every keyed unit commits through one guarded boundary, so the fence, the conflict and the
        # lost acknowledgement apply to it alike. An export opens and writes no row: only its event
        # is committed.
        opened_ids = {row.transaction_id for row in opened}
        for row in opened:
            if self._catalogue.get(row.transaction_id) != row:
                raise LedgerPersistenceConflictError("transaction changed since it was opened")
        rows = {key: row for key, row in self._catalogue.transactions.items() if key not in opened_ids}
        rows.update((row.transaction_id, row) for row in written)
        self._commit_guarded(TransactionCatalogue.from_transactions(rows.values(), authority=operation), extra_writes)


class Subject:
    """Exact-profile authority and inward ports; no native storage acceptance claim."""

    def __init__(self, operation: PinnedAuthorityOperation, *, extra_rows: int = 0) -> None:
        """Hold one export/link row, and ``extra_rows`` more active ones for an export of a large ledger."""
        self.operation = operation
        self.fence, self.effects, self.operands = CommitFence(), EffectEvents(), PrivateOperands()
        self.transaction = transaction(provider_id="export-link", description="Synthetic export/link row")
        catalogue = TransactionCatalogue.from_transactions(
            (
                self.transaction,
                *(
                    transaction(provider_id=f"export-link-{index}", description=f"Synthetic bulk row {index}")
                    for index in range(extra_rows)
                ),
            ),
            authority=operation,
        )
        self.invoice: Invoice = build_catalogue_invoice(
            bucket_id=str(PROFILE_ID),
            kind=InvoiceKind.RECEIVED,
            counterparty_name="Synthetic supplier",
            counterparty_tax_id="B00015016",
            counterparty_country="ES",
            invoice_number="synthetic-link",
            issued_at=date(2024, 4, 10),
            currency="EUR",
            taxable_base=Decimal("10"),
            iva_rate=Decimal("21"),
            rate_provider=Rates(),
            operation=operation,
        )
        self.invoices, self.events = Invoices(bucket_id=BUCKET), Events()
        self.invoices._catalogue = InvoiceCatalogue(invoices={self.invoice.invoice_id: self.invoice})
        self.repository = Repository(catalogue, self.fence, self.invoices, self.events)
        self.ports = replace(
            ClassificationScenario(catalogue, operation=operation).ports,
            transaction_repository=self.repository,
            invoice_repository=self.invoices,
            bucket_event_repository=self.events,
        )

    def context(self, definition_id: str) -> OperationExecutorContext:
        return cast(
            OperationExecutorContext,
            cast(
                object,
                SimpleNamespace(
                    identity=SimpleNamespace(
                        definition_id=definition_id, subject_ref=profile_operation_subject(str(PROFILE_ID))
                    ),
                    authority_operation=self.operation,
                    cancellation=self.fence,
                    events=self.effects,
                    operands=self.operands,
                ),
            ),
        )
