"""Application-owned capabilities required by Modelo declaration export.

Modelo export coordinates several persisted authorities, but the use case must
not know which encrypted-storage adapters implement them.  The executable
composition root supplies one bundle for the target profile bucket.  Keeping
the bundle explicit also makes the M303 ledger projection use the same
prorrata, investment, and transaction authorities as the rest of the export.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from cadrumo.application.calculations.observations_repository import (
    CalculationObservationRepositoryProtocol,
    IvaWalletDecisionRepositoryProtocol,
)
from cadrumo.domain.calculations.registry.tax_id_format import SubjectTaxId

from ...domain.buckets.protocols import BucketEventHistoryRepositoryProtocol
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.filing.software_identity import AeatProductSoftwareIdentity
from ...domain.justificante.protocols import JustificanteRepositoryProtocol
from ...domain.modelos.protocols import (
    CalculationRevisionCatalogueRepositoryProtocol,
    ModeloRecordCatalogueRepositoryProtocol,
    VerificationReportCatalogueRepositoryProtocol,
)
from ...domain.modelos.work_unit_repository import WorkUnitCatalogueRepositoryProtocol
from ...domain.prorrata_register.protocols import ProrrataRegisterRepositoryProtocol
from ...domain.transactions.own_accounts import OwnAccountRegister
from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ..actividad_asset.ports import ActivityAssetHistoryRepository
from ..aggregation.retencion_observations_repository import RetencionObservationPorts
from ..bienes_inversion.ports import BienesInversionIvaRegisterRepositoryProtocol
from ..calculations.iva_compensation_history_ports import IvaCompensationHistoryRepositoryProtocol
from ..filing.draft_review_ports import DraftReviewPorts
from ..filing.producer_snapshot_m360 import Modelo360SolicitudRegister
from ..invoices.catalogue_reads_ports import InvoiceCatalogueReader
from .credit_resolution_repository import CreditResolutionReader


class Modelo360SolicitudRegisterReaderProtocol(Protocol):
    """Read the encrypted register of declared modelo 360 solicitudes."""

    def load(self, *, authority: GovernedFactSource) -> Modelo360SolicitudRegister:
        """Return the register, empty when no solicitud was ever declared."""
        ...


class OwnAccountRegisterReaderProtocol(Protocol):
    """Read the encrypted register of the taxpayer's own bank accounts."""

    def load(self) -> OwnAccountRegister:
        """Return the register, empty when no own account was ever entered."""
        ...


@dataclass(frozen=True, slots=True)
class M303ArrivalPorts:
    """The repositories the Modelo 303 ledger and register arrivals are read from.

    The export and the declaration's form resolve those arrivals through the
    same function, so both take them from this one shape.
    """

    prorrata_register: ProrrataRegisterRepositoryProtocol
    bienes_inversion: BienesInversionIvaRegisterRepositoryProtocol
    transaction: TransactionCatalogueRepositoryProtocol
    invoices: InvoiceCatalogueReader


@dataclass(frozen=True, slots=True)
class ModeloExportPorts:
    """Required persisted authorities for one Modelo export invocation.

    Every field is required.  The bundle is assembled by an outer composition
    root and passed unchanged through the application call chain; export never
    manufactures a repository, resolves an implicit global store, or chooses
    the product software identity itself.
    """

    calculation: CalculationRevisionCatalogueRepositoryProtocol
    work_unit: WorkUnitCatalogueRepositoryProtocol
    filing: ModeloRecordCatalogueRepositoryProtocol
    verification: VerificationReportCatalogueRepositoryProtocol
    bucket_event: BucketEventHistoryRepositoryProtocol
    observation: CalculationObservationRepositoryProtocol
    iva_compensation_history: IvaCompensationHistoryRepositoryProtocol
    iva_compensation_decision: IvaWalletDecisionRepositoryProtocol
    justificante: JustificanteRepositoryProtocol
    prorrata_register: ProrrataRegisterRepositoryProtocol
    bienes_inversion: BienesInversionIvaRegisterRepositoryProtocol
    m360_solicitud: Modelo360SolicitudRegisterReaderProtocol
    own_accounts: OwnAccountRegisterReaderProtocol
    """The own-account register every charge and refund account is resolved from."""
    transaction: TransactionCatalogueRepositoryProtocol
    invoices: InvoiceCatalogueReader
    """The same bucket's invoice catalogue, the IVA source of every invoiced operation."""
    activity_assets: ActivityAssetHistoryRepository
    """Read for the names the export's notes call the taxpayer's elements by."""
    draft_review_ports: DraftReviewPorts
    retencion_observation_ports: RetencionObservationPorts
    credit_resolution: CreditResolutionReader
    """Read for the operator's acceptances of disputed figures, which lift the hold on exactly those figures."""
    product_software_identity: AeatProductSoftwareIdentity
    """Program identifier and developer NIF for layouts whose envelope prefix reserves them.

    It is a property of the installed product, not of one command, so the
    composition root supplies it once for every entrypoint that exports.
    """

    def m303_arrivals(self) -> M303ArrivalPorts:
        """The bundle's authorities the Modelo 303 arrivals are read from."""
        return M303ArrivalPorts(
            prorrata_register=self.prorrata_register,
            bienes_inversion=self.bienes_inversion,
            transaction=self.transaction,
            invoices=self.invoices,
        )


class ModeloExportPortsFactory(Protocol):
    """Construct one export bundle for a target bucket and taxpayer identity."""

    def __call__(
        self,
        *,
        bucket_id: str,
        m303_rectificativa_taxpayer_tax_id: SubjectTaxId,
        operation: PinnedAuthorityOperation,
        mutation_writer: Callable[[Callable[[], None]], None] | None = None,
    ) -> ModeloExportPorts:
        """Return all authorities for one invocation and its held operation.

        ``mutation_writer``, when supplied, admits every actual persistence
        commit the bundle's repositories make, so the export can account for
        its effect from the writes that really began.
        """
        ...


__all__ = [
    "Modelo360SolicitudRegisterReaderProtocol",
    "ModeloExportPorts",
    "ModeloExportPortsFactory",
    "OwnAccountRegisterReaderProtocol",
]
