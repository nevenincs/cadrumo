"""Explicit ports required by a bucket-scoped ledger action.

The bundle is data, not a resolver: an entrypoint composition root builds it
for one bucket and passes its members to the public action it invokes.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...domain.attachments.protocols import AttachmentStoreProtocol
from ...domain.modelos.protocols import CalculationRevisionCatalogueRepositoryProtocol
from ...domain.modelos.work_unit_repository import WorkUnitCatalogueRepositoryProtocol
from ...domain.usage_ratios.model import UsageRatioProfile
from ..actividad_asset.ports import ActivityAssetHistoryRepository
from ..user_profile.access_errors import ProfileAccessRefusedError
from .business_money import MonthTotalsReader
from .evidence import PurchaseInvoiceEvidence
from .protocols import (
    InvoiceCatalogueCoCommitWriterProtocol,
)
from .read_ports import FullyValidatedTransactionCatalogueReader, LedgerReadPorts
from .readiness_outcomes import ReadinessOutcomeStore
from .rental_link_admission import RentalProfileFactsLoader
from .state_counts import TransactionStateTallyReader
from .usage_ratio_repository import UsageRatioProfileLoader

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation


@dataclass(frozen=True)
class LedgerActionPorts(LedgerReadPorts):
    """All persistence ports one ledger action may need for one bucket."""

    invoice_repository: InvoiceCatalogueCoCommitWriterProtocol
    attachment_store: AttachmentStoreProtocol
    usage_ratio_profile: UsageRatioProfile
    usage_ratio_profile_loader: UsageRatioProfileLoader
    work_unit_repository: WorkUnitCatalogueRepositoryProtocol
    calculation_repository: CalculationRevisionCatalogueRepositoryProtocol
    purchase_invoice_evidence_records: Iterable[PurchaseInvoiceEvidence]
    #: The explicit full re-validation read of the transaction catalogue. The
    #: production composition always supplies it; a read that requires it
    #: refuses rather than falling back to the ordinary read.
    fully_validated_transaction_reader: FullyValidatedTransactionCatalogueReader | None = None
    #: Counts the stored rows by plain state without decrypting them. Without it,
    #: or while its tally is incomplete, counts are taken from decoded rows.
    state_tally_reader: TransactionStateTallyReader | None = None
    #: Reads each month's money totals and row fingerprints without decrypting a
    #: row. Without it, or while they are incomplete, both come from decoded rows.
    month_totals_reader: MonthTotalsReader | None = None
    #: Keeps each checked period's readiness outcome, served while nothing it read
    #: has moved. Without it every readiness read runs the check.
    readiness_store: ReadinessOutcomeStore | None = None
    #: Reads the profile's facts to admit the lease or property a row names. A bundle
    #: without it admits no rental reference: every one is refused as unknown.
    rental_profile_facts: RentalProfileFactsLoader | None = None
    #: Reads the activity-asset register, so a split never cuts a payment an asset
    #: names as its acquisition. A split refuses to run without it.
    activity_asset_history: ActivityAssetHistoryRepository | None = None


class LedgerActionPortsFactory(Protocol):
    """Compose one profile's existing ledger services under the retained authority."""

    def __call__(self, *, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerActionPorts:
        """Return the service ports bound to ``bucket_id`` and ``operation``."""
        ...


def require_exact_ledger_action_ports(
    ports: LedgerActionPorts,
    *,
    bucket_id: str,
    operation: PinnedAuthorityOperation,
) -> None:
    """Refuse ports whose profile bucket or registry pin escaped the request."""
    if ports.operation is not operation or ports.transaction_repository.bucket_id != bucket_id:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    for repository in (ports.invoice_repository, ports.work_unit_repository, ports.calculation_repository):
        if getattr(repository, "bucket_id", None) != bucket_id:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)


__all__ = ["LedgerActionPorts", "LedgerActionPortsFactory", "require_exact_ledger_action_ports"]
