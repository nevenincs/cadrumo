"""Outer composition for bucket-scoped ledger action persistence.

Core types:
:class:`~cadrumo.adapters.persistence.profile.transactions.TransactionCatalogueRepository`.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from functools import cached_property, partial
from typing import TYPE_CHECKING

from ..application.ledger.action_ports import LedgerActionPorts
from ..application.ledger.import_ports import LedgerImportPorts
from ..application.ledger.read_ports import LedgerReadPorts
from ..domain.calculations.registry.authority import PinnedAuthorityOperation
from ..domain.modelos.work_unit import WorkUnit
from ..domain.usage_ratios.model import UsageRatioProfile

if TYPE_CHECKING:
    from ..adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
    from ..application.ledger.evidence import PurchaseInvoiceEvidence
    from ..application.ledger.rental_link_admission import LedgerLinkReader
    from .calculation_revision_composition import CalculationRevisionPersistenceBinding


class _ActionEvidenceRecords:
    """Open evidence on first use and share that snapshot within one action."""

    def __init__(self, bucket_id: str) -> None:
        self._bucket_id = bucket_id

    @cached_property
    def _records(self) -> tuple[PurchaseInvoiceEvidence, ...]:
        from .adapter_composition_work_ports import build_ledger_evidence_ports

        repository = build_ledger_evidence_ports(bucket_id=self._bucket_id).evidence_repository
        return repository.load(bucket_id=self._bucket_id)

    def __iter__(self) -> Iterator[PurchaseInvoiceEvidence]:
        return iter(self._records)


def compose_ledger_read_ports(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerReadPorts:
    """Bind only the transaction, event and invoice repositories used by ledger reads."""
    from ..adapters.persistence.profile.buckets import BucketEventHistoryRepository
    from ..adapters.persistence.profile.invoices import InvoiceCatalogueRepository
    from ..adapters.persistence.profile.ledger_month_results import LedgerMonthResultStore
    from ..adapters.persistence.profile.transactions import TransactionCatalogueRepository
    from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket

    objects = secure_object_repository_for_bucket(bucket_id)
    return LedgerReadPorts(
        operation=operation,
        transaction_repository=TransactionCatalogueRepository(bucket_id=bucket_id),
        bucket_event_repository=BucketEventHistoryRepository(objects=objects),
        invoice_repository=InvoiceCatalogueRepository(bucket_id=bucket_id),
        month_result_store=LedgerMonthResultStore(objects, bucket_id),
    )


def compose_ledger_action_ports(
    *,
    bucket_id: str,
    operation: PinnedAuthorityOperation,
    objects: SecureObjectRepository | None = None,
    calculation_persistence: CalculationRevisionPersistenceBinding | None = None,
) -> LedgerActionPorts:
    """Build the complete explicit persistence bundle for ``bucket_id``.

    ``calculation_persistence`` is the binding the caller already resolved for
    this profile, store and operation; without it the profile record is read
    again for the taxpayer identity.

    Parameter types: ``objects``
    (:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`).
    """
    from ..adapters.persistence.profile.actividad_asset import ActividadAssetHistoryRepository
    from ..adapters.persistence.profile.buckets import BucketEventHistoryRepository
    from ..adapters.persistence.profile.invoices import InvoiceCatalogueRepository
    from ..adapters.persistence.profile.ledger_month_results import LedgerMonthResultStore
    from ..adapters.persistence.profile.ledger_readiness import LedgerReadinessStore
    from ..adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
    from ..adapters.persistence.profile.transactions import TransactionCatalogueRepository
    from ..adapters.persistence.profile.usage_ratios import load_usage_ratios
    from ..adapters.persistence.storage.attachment import AttachmentStore
    from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
    from ..core.config import load_settings
    from .calculation_revision_composition import bind_calculation_revision_persistence_from_profile

    settings = load_settings()
    objects = objects if objects is not None else secure_object_repository_for_bucket(bucket_id, settings)
    if calculation_persistence is None:
        calculation_persistence = bind_calculation_revision_persistence_from_profile(
            bucket_id=bucket_id,
            objects=objects,
            operation=operation,
        )
    elif (
        calculation_persistence.bucket_id != bucket_id
        or calculation_persistence.objects is not objects
        or calculation_persistence.operation is not operation
    ):
        raise ValueError("calculation persistence is bound to another profile, store or operation")

    def load_pinned_usage_ratios(
        *,
        bucket_id: str,
        operation: PinnedAuthorityOperation,
    ) -> UsageRatioProfile:
        return load_usage_ratios(bucket_id=bucket_id, operation=operation)

    transaction_repository = TransactionCatalogueRepository(bucket_id=bucket_id)
    invoice_repository = InvoiceCatalogueRepository(bucket_id=bucket_id)

    def load_profile_facts() -> Mapping[str, str] | None:
        from .adapter_composition_ports import build_pinned_profile_read_ports

        ports = build_pinned_profile_read_ports(bucket_id=bucket_id, operation=operation)
        return ports.path_values.load_path_values(bucket_id=bucket_id)

    return LedgerActionPorts(
        operation=operation,
        transaction_repository=transaction_repository,
        bucket_event_repository=BucketEventHistoryRepository(objects=objects),
        invoice_repository=invoice_repository,
        attachment_store=AttachmentStore(objects=objects, bucket_id=bucket_id),
        usage_ratio_profile=load_pinned_usage_ratios(bucket_id=bucket_id, operation=operation),
        usage_ratio_profile_loader=load_pinned_usage_ratios,
        work_unit_repository=WorkUnitCatalogueRepository(bucket_id=bucket_id),
        calculation_repository=calculation_persistence.calculation_repository(),
        purchase_invoice_evidence_records=_ActionEvidenceRecords(bucket_id),
        state_tally_reader=transaction_repository,
        month_totals_reader=transaction_repository,
        readiness_store=LedgerReadinessStore(
            objects,
            bucket_id,
            layouts_ready=(
                partial(transaction_repository.require_row_layout, operation=operation),
                invoice_repository.require_row_layout,
            ),
        ),
        month_result_store=LedgerMonthResultStore(objects, bucket_id),
        rental_profile_facts=load_profile_facts,
        activity_asset_history=ActividadAssetHistoryRepository(bucket_id=bucket_id, objects=objects),
    )


def open_ledger_link_reader(bucket_id: str, /) -> LedgerLinkReader:
    """Open the keyed read of the ledger rows of ``bucket_id`` naming a lease, a property or a savings position."""
    from ..adapters.persistence.profile.transactions import TransactionCatalogueRepository

    return TransactionCatalogueRepository(bucket_id=bucket_id)


def load_work_units_for_record_groups(bucket_id: str) -> Iterable[WorkUnit]:
    """Read every Modelo work unit of ``bucket_id``, which date the reduction a lease is served."""
    from ..adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository

    return WorkUnitCatalogueRepository(bucket_id=bucket_id).load().work_units.values()


def load_entry_option_profile_facts(bucket_id: str, operation: PinnedAuthorityOperation) -> Mapping[str, str] | None:
    """Read the facts of ``bucket_id``'s profile under ``operation``'s pin, for the rental rows an entry form offers."""
    from .adapter_composition_ports import build_pinned_profile_read_ports

    ports = build_pinned_profile_read_ports(bucket_id=bucket_id, operation=operation)
    return ports.path_values.load_path_values(bucket_id=bucket_id)


def compose_ledger_import_ports() -> LedgerImportPorts:
    """Bind the concrete financial source and catalogue-location adapters."""
    from ..adapters.inbound.financial.ledger_import import build_ledger_import_ports

    return build_ledger_import_ports()


__all__ = [
    "compose_ledger_action_ports",
    "compose_ledger_import_ports",
    "load_entry_option_profile_facts",
    "load_work_units_for_record_groups",
    "open_ledger_link_reader",
]
