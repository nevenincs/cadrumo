"""Application-owned capabilities required by Modelo calculation actions.

The calculation action coordinates several persisted authorities, but it must
not know which encrypted-storage adapters implement them.  Executable
composition roots construct one bundle per profile bucket and pass it through
the calculation call chain.  Keeping the less-common capabilities here also
keeps the action boundary honest: calculation cannot silently construct a
repository or resolve an implicit global store when a caller forgets a port.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from cadrumo.application.calculations.observations_repository import (
    CalculationObservationRepositoryProtocol,
    IvaWalletDecisionRepositoryProtocol,
)

from ...domain.bienes_inversion.register import BienesInversionIvaRegister
from ...domain.buckets.protocols import BucketEventHistoryRepositoryProtocol
from ...domain.invoices.protocols import InvoiceCatalogueRepositoryProtocol
from ...domain.modelos.protocols import (
    CalculationRevisionCatalogueRepositoryProtocol,
    ModeloRecordCatalogueRepositoryProtocol,
    VerificationReportCatalogueRepositoryProtocol,
)
from ...domain.modelos.work_unit_repository import WorkUnitCatalogueRepositoryProtocol
from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ..actividad_asset.ports import ActivityAssetHistoryRepository
from ..aggregation.inventory import InventoryLedgerRepositoryProtocol
from ..aggregation.percepciones_observations_repository import PercepcionObservationPorts
from ..aggregation.prevision_social_contribution_repository import PrevisionSocialContributionRecordReader
from ..aggregation.retencion_observations_repository import RetencionObservationPorts
from ..aggregation.retencion_soportada_repository import RetencionSoportadaPorts
from ..bienes_inversion.ports import BienesInversionIvaRegisterRepositoryProtocol
from ..calculations.iva_compensation_history_ports import IvaCompensationHistoryRepositoryProtocol
from ..foreign_assets.ports import ForeignAssetRegisterRepositoryProtocol
from ..invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts
from ..invoices.source_resolver_ports import InvoiceSourceResolverPorts
from ..ledger.preflight_memo import HeldLedgerPreflight
from ..ledger.usage_ratio_repository import UsageRatioProfileLoader
from ..live.borrador_100 import Borrador100SnapshotRepository
from ..prorrata_register.ports import ProrrataRegisterServiceRepositoryProtocol
from ..user_profile.profile_read_ports import ProfileReadPorts
from .credit_resolution_repository import CreditResolutionReader
from .work_lifecycle_ports import WorkLifecyclePorts

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from .calculation_shared_reads import CalculationSharedReads


class CalculationTransactionRepositoryProtocol(TransactionCatalogueRepositoryProtocol, Protocol):
    """Transaction authority with the IVA investment migration capability."""

    def migrate_iva_deduction_authority(
        self,
        *,
        asset_profile_id: str,
        operation: PinnedAuthorityOperation,
    ) -> BienesInversionIvaRegister:
        """Migrate and return the reciprocal capital-goods IVA authority."""
        ...


class CalculationIvaWalletDecisionRepositoryProtocol(IvaWalletDecisionRepositoryProtocol, Protocol):
    """IVA-wallet read capability plus the calculation decision write."""


class CalculationRevisionOverrideMigrationProtocol(Protocol):
    """Boundary capability for legacy relation-override migration."""

    def migrate(
        self,
        repository: CalculationRevisionCatalogueRepositoryProtocol,
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Bring persisted calculation relation overrides to current keying."""
        ...


@dataclass(frozen=True, slots=True)
class CalculationActionPorts:
    """Required persisted authorities for one Modelo calculation invocation.

    ``ledger_preflight`` keeps, for this one invocation, the period's ledger
    readiness report under the store epoch it was read at, so the refusal check
    before anything is written and the calculation's own check share it while the
    store has not moved; ``None`` computes the report at every check.
    ``shared_reads`` keeps, for the same invocation and under the same rule,
    the period's movements and the invoices those checks and the calculation
    read; ``None`` has every phase read for itself.
    """

    operation: PinnedAuthorityOperation
    work_unit_repository: WorkUnitCatalogueRepositoryProtocol
    work_lifecycle_ports: WorkLifecyclePorts
    calculation_repository: CalculationRevisionCatalogueRepositoryProtocol
    verification_repository: VerificationReportCatalogueRepositoryProtocol
    bucket_event_repository: BucketEventHistoryRepositoryProtocol
    transaction_repository: CalculationTransactionRepositoryProtocol
    activity_asset_history_repository: ActivityAssetHistoryRepository
    usage_ratio_profile_loader: UsageRatioProfileLoader
    profile_read_ports: ProfileReadPorts
    invoice_repository: InvoiceCatalogueRepositoryProtocol
    invoice_catalogue_read_ports: InvoiceCatalogueReadPorts
    filing_repository: ModeloRecordCatalogueRepositoryProtocol
    prorrata_register_repository: ProrrataRegisterServiceRepositoryProtocol
    bienes_inversion_repository: BienesInversionIvaRegisterRepositoryProtocol
    foreign_asset_register_repository: ForeignAssetRegisterRepositoryProtocol
    inventory_repository: InventoryLedgerRepositoryProtocol
    observation_repository: CalculationObservationRepositoryProtocol
    invoice_source_ports: InvoiceSourceResolverPorts
    percepciones_observation_ports: PercepcionObservationPorts
    iva_compensation_history_repository: IvaCompensationHistoryRepositoryProtocol
    iva_compensation_decision_repository: CalculationIvaWalletDecisionRepositoryProtocol
    borrador_snapshot_repository: Borrador100SnapshotRepository
    retencion_observation_ports: RetencionObservationPorts
    retencion_soportada_ports: RetencionSoportadaPorts
    prevision_social_contribution_repository: PrevisionSocialContributionRecordReader
    credit_resolution_reader: CreditResolutionReader
    relation_override_migration: CalculationRevisionOverrideMigrationProtocol
    ledger_preflight: HeldLedgerPreflight | None = None
    shared_reads: CalculationSharedReads | None = None


class CalculationActionPortsFactory(Protocol):
    """Construct the calculation authorities for one profile bucket."""

    def __call__(
        self,
        *,
        bucket_id: str,
        operation: PinnedAuthorityOperation,
        profile_record: object | None = None,
        mutation_writer: Callable[[Callable[[], None]], None] | None = None,
    ) -> CalculationActionPorts:
        """Return the complete calculation bundle for ``bucket_id``.

        ``mutation_writer``, when supplied, admits every actual persistence
        commit the bundle's repositories make, so an operation can account
        for its effect from the writes that really began.
        """
        ...


__all__ = [
    "CalculationActionPorts",
    "CalculationActionPortsFactory",
    "CalculationIvaWalletDecisionRepositoryProtocol",
    "CalculationRevisionOverrideMigrationProtocol",
    "CalculationTransactionRepositoryProtocol",
]
