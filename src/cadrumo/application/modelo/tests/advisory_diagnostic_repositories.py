"""Typed empty repositories shared by calculate-path advisory tests.

The diagnostics coordinator requires complete repository protocols even in
tests whose modelo/period guards keep those repositories untouched. These
deterministic in-memory fakes reuse the behaviors already exercised by the
repository-specific application tests.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import override

from ....core.period import Period
from ....core.secure_object_write import SecureObjectWrite
from ....domain.bienes_inversion.register import BienesInversionIvaRegister, BienInversionIvaRecord
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.prorrata_register.register import (
    ProrrataOperatorGrossDeclaration,
    ProrrataRegister,
    ProrrataRegisterEntry,
    SectorDefinition,
)
from ....domain.transactions.date_partition import LedgerDatePartition
from ....domain.transactions.models import TransactionCatalogue
from ....domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ....domain.transactions.tests.in_memory_ledger_reads import InMemoryLedgerReads
from ...bienes_inversion.ports import BienesInversionIvaRegisterRepositoryProtocol
from ...calculations.observations_repository import (
    CalculationObservationRepositoryProtocol,
    CalculationObservationStorageProtocol,
    ObservationEnvelopePayload,
)
from ...calculations.tests.observation_repository_stubs import ObservationRepositoryStubs
from ...invoices.catalogue_reads_ports import InvoiceCatalogueReader
from ...prorrata_register.ports import ProrrataPriorSettlementSourceSnapshot, ProrrataRegisterServiceRepositoryProtocol

__all__ = ["AdvisoryDiagnosticRepositories", "advisory_diagnostic_repositories"]


@dataclass(frozen=True, slots=True)
class AdvisoryDiagnosticRepositories:
    """Required repository ports for the coordinator's advisory pass."""

    observation: CalculationObservationRepositoryProtocol
    prorrata_register: ProrrataRegisterServiceRepositoryProtocol
    bienes_inversion: BienesInversionIvaRegisterRepositoryProtocol
    transactions: TransactionCatalogueRepositoryProtocol
    invoices: InvoiceCatalogueReader


def advisory_diagnostic_repositories(*, bucket_id: str) -> AdvisoryDiagnosticRepositories:
    """Return empty typed repositories for advisory cases without stored state."""
    return AdvisoryDiagnosticRepositories(
        observation=EmptyObservationRepository(),
        prorrata_register=InMemoryProrrataRegisterRepository(bucket_id=bucket_id),
        bienes_inversion=InMemoryBienesInversionRepository(BienesInversionIvaRegister()),
        transactions=EmptyTransactionCatalogueRepository(bucket_id=bucket_id),
        invoices=EmptyInvoiceCatalogueReader(bucket_id=bucket_id),
    )


class EmptyObservationRepository(ObservationRepositoryStubs):
    """Observation port with no prior filings; writes are outside these tests."""

    def load_observation(self, modelo: str, period: Period) -> ObservationEnvelopePayload | None:
        del modelo, period
        return None

    def iter_modelo(self, modelo: str) -> Iterator[ObservationEnvelopePayload]:
        del modelo
        return iter(())

    def iter_records(self) -> Iterator[ObservationEnvelopePayload]:
        return iter(())

    @staticmethod
    def save(payload: ObservationEnvelopePayload) -> None:
        del payload

    @staticmethod
    def to_secure_object_write(payload: ObservationEnvelopePayload) -> SecureObjectWrite:
        del payload
        raise AssertionError("advisory diagnostics do not write observation envelopes")

    @property
    def secure_object_repository(self) -> CalculationObservationStorageProtocol:
        return EmptyObservationStorage()


class EmptyObservationStorage:
    """Storage port that refuses writes if an advisory test reaches them."""

    @staticmethod
    def apply_batch(writes: tuple[SecureObjectWrite, ...]) -> None:
        del writes
        raise AssertionError("advisory diagnostics do not write secure objects")

    @property
    def engine(self) -> object:
        return self


class InMemoryProrrataRegisterRepository:
    """In-memory service repository copied from the prorrata policy test fake."""

    def __init__(self, *, bucket_id: str) -> None:
        self._bucket_id = bucket_id
        self._register = ProrrataRegister()

    @property
    def bucket_id(self) -> str:
        return self._bucket_id

    def load(self, *, operation: PinnedAuthorityOperation) -> ProrrataRegister:
        del operation
        return self._register

    def load_revisioned(self, *, operation: PinnedAuthorityOperation) -> tuple[ProrrataRegister, str]:
        del operation
        return self._register, "test-revision"

    def to_secure_object_write(
        self,
        register: ProrrataRegister,
        *,
        expected_revision_id: str | None = None,
        operation: PinnedAuthorityOperation,
    ) -> SecureObjectWrite:
        del register, expected_revision_id
        raise AssertionError("advisory diagnostics do not write prorrata registers")

    def upsert_entry(self, entry: ProrrataRegisterEntry, *, operation: PinnedAuthorityOperation) -> ProrrataRegister:
        del operation
        retained = tuple(
            existing
            for existing in self._register.entries
            if (existing.ejercicio, existing.sector_id) != (entry.ejercicio, entry.sector_id)
        )
        self._register = ProrrataRegister(
            entries=(*retained, entry),
            sector_definitions=self._register.sector_definitions,
            activity_rows=self._register.activity_rows,
        )
        return self._register

    def upsert_sector_definition(
        self, definition: SectorDefinition, *, operation: PinnedAuthorityOperation
    ) -> ProrrataRegister:
        del operation
        retained = tuple(
            existing for existing in self._register.sector_definitions if existing.sector_id != definition.sector_id
        )
        self._register = ProrrataRegister(
            entries=self._register.entries,
            sector_definitions=(*retained, definition),
            activity_rows=self._register.activity_rows,
        )
        return self._register

    def seed_sector_carried(
        self,
        ejercicio: int,
        sector_id: str,
        *,
        validate_entry: Callable[[ProrrataRegisterEntry], None],
        operation: PinnedAuthorityOperation,
    ) -> tuple[ProrrataRegister, ProrrataRegisterEntry]:
        raise AssertionError("advisory diagnostics do not seed sector registers")

    def settle_sector(
        self,
        ejercicio: int,
        sector_id: str,
        *,
        con_derecho_volume: Decimal,
        sin_derecho_volume: Decimal,
        producing_snapshot_ref: RegistrySnapshotRef,
        validate_entry: Callable[[ProrrataRegisterEntry], None],
        operation: PinnedAuthorityOperation,
    ) -> tuple[ProrrataRegister, ProrrataRegisterEntry]:
        raise AssertionError("advisory diagnostics do not settle sector registers")

    def rewrite_gross_declarations(
        self,
        rewrite: Callable[[ProrrataRegister], tuple[ProrrataOperatorGrossDeclaration, ...]],
        *,
        operation: PinnedAuthorityOperation,
    ) -> ProrrataRegister:
        raise AssertionError("advisory diagnostics do not declare operator gross bases")

    def commit_whole_carried_seed(
        self,
        register: ProrrataRegister,
        *,
        ejercicio: int,
        expected_revision_id: str,
        source_snapshot: ProrrataPriorSettlementSourceSnapshot,
        operation: PinnedAuthorityOperation,
    ) -> None:
        raise AssertionError("advisory diagnostics do not commit source-fenced carry")


class InMemoryBienesInversionRepository:
    """In-memory register fake copied from the bienes advisory tests."""

    def __init__(self, register: BienesInversionIvaRegister) -> None:
        self._register = register

    def load(self) -> BienesInversionIvaRegister:
        return self._register

    def add(self, record: BienInversionIvaRecord) -> BienesInversionIvaRegister:
        self._register = BienesInversionIvaRegister(records=(*self._register.records, record))
        return self._register


class EmptyInvoiceCatalogueReader:
    """Invoice port for a bucket whose Libro de facturas holds nothing."""

    def __init__(self, *, bucket_id: str) -> None:
        self._bucket_id = bucket_id

    @property
    def bucket_id(self) -> str:
        return self._bucket_id

    @staticmethod
    def load(*, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        return InvoiceCatalogue()


class EmptyTransactionCatalogueRepository(InMemoryLedgerReads):
    """Empty transaction port copied from the Modelo 130 advisory tests."""

    def __init__(self, *, bucket_id: str) -> None:
        self._bucket_id = bucket_id

    @property
    def bucket_id(self) -> str:
        return self._bucket_id

    @staticmethod
    def exists(*, operation: PinnedAuthorityOperation) -> bool:
        return False

    @staticmethod
    @override
    def load(*, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        return TransactionCatalogue()

    @staticmethod
    @override
    def load_for_date_range(start: date, end: date, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        del start, end
        return TransactionCatalogue()

    @staticmethod
    def load_by_ids(transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        del transaction_ids
        return TransactionCatalogue()

    @staticmethod
    def partition_by_date_range(start: date, end: date, *, operation: PinnedAuthorityOperation) -> LedgerDatePartition:
        del start, end
        return LedgerDatePartition(in_window=TransactionCatalogue(), index_complete=True)

    @staticmethod
    def save(catalogue: TransactionCatalogue, *, operation: PinnedAuthorityOperation) -> None:
        del catalogue
