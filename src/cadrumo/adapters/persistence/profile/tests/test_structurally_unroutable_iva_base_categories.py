"""Profile-persistence integration coverage for structural IVA routing advisories."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import override

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.application.aggregation.tests.unroutable_iva_base_support import domestic_general_sale, domestic_zero_sale
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from .....application.aggregation.modelo_bindings_iva import LedgerIvaAggregationSourceResolver
from .....application.aggregation.source_mesh import CalculationSourceContext
from .....application.invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts
from .....core.period import Period
from .....domain.bienes_inversion.register import BienesInversionIvaRegister
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.schema import ModeloRevision
from .....domain.invoices.catalogue import InvoiceCatalogue
from .....domain.transactions.date_partition import LedgerDatePartition
from .....domain.transactions.models import TransactionCatalogue
from .....domain.transactions.tests.in_memory_ledger_reads import InMemoryLedgerReads
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..prorrata_register import ProrrataRegisterRepository
from ..transactions import TransactionCatalogueRepository
from .published_authority_support import published_authority_operation

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]

_Q1_2025 = Period.from_year_and_code(2025, "1T")
_BUCKET_ID = "38383838-3838-4838-8838-383838383838"


class _EmptyInvoiceCatalogueReader:
    def __init__(self, catalogue: InvoiceCatalogue) -> None:
        self._catalogue = catalogue

    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        return self._catalogue


class _EmptyTransactionCatalogueReader(InMemoryLedgerReads):
    def __init__(self, catalogue: TransactionCatalogue) -> None:
        self._catalogue = catalogue

    @override
    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        return self._catalogue

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        named = set(transaction_ids)
        return TransactionCatalogue.from_transactions(
            (
                transaction
                for transaction in self.load(operation=operation).values()
                if transaction.transaction_id in named
            ),
            authority=operation,
        )

    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        return LedgerDatePartition(in_window=self._catalogue, index_complete=True)


def _catalogue_read_ports(
    *,
    invoices: InvoiceCatalogue,
    transactions: TransactionCatalogue,
) -> InvoiceCatalogueReadPorts:
    return InvoiceCatalogueReadPorts(
        invoice_reader=_EmptyInvoiceCatalogueReader(invoices),
        transaction_reader=_EmptyTransactionCatalogueReader(transactions),
    )


def _m303_revision() -> ModeloRevision:
    return published_authority_operation().snapshot("303", filing_year=_Q1_2025.filing_year, period="1T").revision


def _resolve_q1_2025(repository: TransactionCatalogueRepository):
    """Resolve the first-quarter 2025 IVA ledger sources over ``repository`` with no invoices or investment assets."""
    with bundled_indexed_authority().operation() as operation:
        return LedgerIvaAggregationSourceResolver(
            transaction_repository=repository,
            invoice_catalogue_read_ports=_catalogue_read_ports(
                invoices=InvoiceCatalogue(),
                transactions=TransactionCatalogue(),
            ),
            prorrata_register_repository=ProrrataRegisterRepository(bucket_id=_BUCKET_ID),
            investment_asset_register=BienesInversionIvaRegister(),
            investment_asset_profile_id=_BUCKET_ID,
        ).resolve(
            CalculationSourceContext(
                bucket_id=_BUCKET_ID,
                modelo="303",
                filing_year=2025,
                period=_Q1_2025,
                revision=_m303_revision(),
                operation=operation,
            ),
        )


def test_the_advisory_fires_live_for_a_present_unroutable_category(tmp_path: Path) -> None:
    """Positive control end to end: live wiring, scoped to this ledger's own categories."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repository = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=profile.repository)
        repository.save(
            TransactionCatalogue.from_transactions((domestic_zero_sale(),), authority=pinned_operation_for_tests()),
            operation=pinned_operation_for_tests(),
        )
        resolution = _resolve_q1_2025(repository)

    advisories = [
        diagnostic
        for diagnostic in resolution.diagnostics
        if diagnostic.reason == "structurally_unroutable_base_category"
    ]
    assert len(advisories) == 1, "the live domestic_zero residue must surface exactly one advisory"
    message = advisories[0].message
    assert "domestic_zero" in message
    assert "no tax is lost" in message


def test_the_advisory_stays_silent_when_the_category_never_appears(tmp_path: Path) -> None:
    """Negative control: an unroutable category not present in this ledger must not fire."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repository = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=profile.repository)
        repository.save(
            TransactionCatalogue.from_transactions((domestic_general_sale(),), authority=pinned_operation_for_tests()),
            operation=pinned_operation_for_tests(),
        )
        resolution = _resolve_q1_2025(repository)

    assert not [
        diagnostic
        for diagnostic in resolution.diagnostics
        if diagnostic.reason == "structurally_unroutable_base_category"
    ]
