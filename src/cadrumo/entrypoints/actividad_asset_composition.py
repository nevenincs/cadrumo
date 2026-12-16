"""Compose worker-bound activity-asset history and retained authority reads.

The worker profile supplies the :class:`TransactionCatalogueRepository` used by register operations.
The repository loads each :class:`TransactionCatalogue` the registers read.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date

from ..adapters.persistence.profile.actividad_asset import ActividadAssetHistoryRepository
from ..adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from ..adapters.persistence.profile.purchase_invoice_evidence import LedgerEvidenceRepositoryAdapter
from ..adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from ..application.actividad_asset.acquisition_evidence import stored_evidence_fingerprints
from ..application.actividad_asset.activity_asset_contracts import ActivityAssetOperationPorts
from ..application.ledger.recent_movements import RECENT_MOVEMENT_WINDOW
from ..application.modelo.activity_asset_claim_consumers import calculation_revisions_consuming_claim
from ..core.errors.hierarchy import InternalInvariantError
from ..domain.calculations.registry.authority import PinnedAuthorityOperation
from ..domain.transactions.enums import TransactionDirection
from ..domain.transactions.facets import TransactionFacet
from ..domain.transactions.models import TransactionCatalogue
from .adapter_composition_ports import build_modelo_history_ports, build_pinned_profile_read_ports
from .ledger_action_composition import compose_ledger_action_ports


class _AcquisitionLedger:
    """The profile ledger, with the stored digest of the purchase evidence its rows hold."""

    def __init__(self, *, bucket_id: str, operation: PinnedAuthorityOperation) -> None:
        self._bucket_id = bucket_id
        self._operation = operation
        self._transactions = TransactionCatalogueRepository(bucket_id=bucket_id)

    def load_newest_outgoing(self) -> TransactionCatalogue:
        # Candidates are payments, read from the direction index so the cost stays one window however long the
        # ledger has grown; an older purchase is named by its id instead.
        page = self._transactions.load_facet_page(
            date.min,
            date.max,
            facets=((TransactionFacet.DIRECTION, TransactionDirection.OUTGOING.value),),
            descending=True,
            after=None,
            limit=RECENT_MOVEMENT_WINDOW,
            operation=self._operation,
        )
        if page is None:
            raise InternalInvariantError("the ledger's direction index names a row the store holds elsewhere")
        return TransactionCatalogue.from_transactions(page[0], authority=self._operation)

    def load_by_ids(self, transaction_ids: Iterable[str]) -> TransactionCatalogue:
        return self._transactions.load_by_ids(transaction_ids, operation=self._operation)

    def purchase_evidence_fingerprints(self, evidence_ids: Iterable[str]) -> Mapping[str, str]:
        """Resolve each id through the profile's evidence records and invoice catalogue."""
        wanted = tuple(evidence_ids)
        if not wanted:
            return dict[str, str]()
        return stored_evidence_fingerprints(
            wanted,
            bucket_id=self._bucket_id,
            evidence_records=LedgerEvidenceRepositoryAdapter(
                objects=secure_object_repository_for_bucket(self._bucket_id)
            ).load(bucket_id=self._bucket_id),
            invoices=InvoiceCatalogueRepository(bucket_id=self._bucket_id).load(operation=self._operation),
        )


def build_activity_asset_operation_ports(
    *, bucket_id: str, operation: PinnedAuthorityOperation
) -> ActivityAssetOperationPorts:
    """Bind both canonical history and profile reads to the worker profile."""
    history_ports = build_modelo_history_ports(bucket_id=bucket_id, operation=operation)

    def claim_consumers(claim_ids: Iterable[str]) -> Mapping[str, tuple[str, ...]]:
        revisions = history_ports.calculation_repository.load(operation=operation).revisions.values()
        work_units = history_ports.work_unit_repository.load()
        return {
            claim_id: tuple(
                revision.calculation_revision_id
                for revision in calculation_revisions_consuming_claim(
                    claim_id,
                    bucket_id=bucket_id,
                    revisions=revisions,
                    work_units=work_units,
                )
            )
            for claim_id in claim_ids
        }

    return ActivityAssetOperationPorts(
        history_repository=ActividadAssetHistoryRepository(bucket_id=bucket_id),
        ledger=_AcquisitionLedger(bucket_id=bucket_id, operation=operation),
        profile_path_values=build_pinned_profile_read_ports(bucket_id=bucket_id, operation=operation).path_values,
        claim_consumers=claim_consumers,
        ledger_actions=lambda: compose_ledger_action_ports(bucket_id=bucket_id, operation=operation),
    )
