"""Shared exact-profile custody and result rules for invoice evidence operations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Protocol
from uuid import UUID

from pydantic import BaseModel, Field

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.projection_pages import PROJECTION_RESULT_MAX_BYTES

from ...core.bucket_pointer import require_active_bucket_id
from ...core.config import Settings
from ...core.config_support import LLMProvider
from ...core.operations import (
    EFFECTS_WITHOUT_PARTIAL_COMMIT,
    OperationCancellation,
    OperationClosePolicy,
    OperationDeadline,
    OperationDurability,
    OperationEffect,
    OperationTerminalCondition,
    profile_operation_subject,
)
from ...domain.iva.regime_legend import RegimeLegend, resolve_regime_legends
from ..invoices.catalogue_creation_ports import CatalogueCreationPorts
from ..operations.capabilities import (
    OperationBaselinePolicy,
    OperationCapabilities,
    OperationConflictScope,
    OperationReplayPolicy,
    OperationRequestStoragePolicy,
    OperationSensitiveInputPolicy,
)
from ..operations.models import OperationTerminalReceipt, require_succeeded_receipt_references
from ..operations.owner import OperationExecutorContext
from ..operations.result_size import refuse_oversized_result
from ..user_profile.access_errors import ProfileAccessRefusedError
from .counterparty_establishment_ports import CounterpartyEstablishmentRepositoryProtocol
from .evidence_ports import LedgerEvidencePorts
from .invoice_confirmation_ports import InvoiceConfirmationPorts
from .invoice_draft_extraction_ports import EvidenceConsentProof, InvoiceDraftExtractionPorts
from .invoice_extraction_authority import default_invoice_extraction_period

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation

InvoiceEvidenceReference = Annotated[str, Field(min_length=1, max_length=64)]


INVOICE_EVIDENCE_LABEL_MAX = 2_048
"""The longest label, name or value a one-document confirmation takes."""
INVOICE_EVIDENCE_NOTE_MAX = 16_384
"""The longest note, and the longest reason a finding's answer gives, a one-document confirmation takes."""

InvoiceEvidenceLabel = Annotated[str, Field(max_length=INVOICE_EVIDENCE_LABEL_MAX)]


InvoiceEvidenceNote = Annotated[str, Field(max_length=INVOICE_EVIDENCE_NOTE_MAX)]


InvoiceEvidenceDecimalText = Annotated[str, Field(min_length=1, max_length=128)]


@dataclass(frozen=True, slots=True)
class InvoiceEvidenceOperationPorts:
    """One exact-profile capability bundle supplied by executable composition."""

    bucket_id: str
    settings: Settings
    evidence_ports: LedgerEvidencePorts
    extraction_ports: InvoiceDraftExtractionPorts
    catalogue_creation_ports: CatalogueCreationPorts
    invoice_confirmation_ports: InvoiceConfirmationPorts
    counterparty_establishment_repository: CounterpartyEstablishmentRepositoryProtocol
    mint_consent: Callable[[LLMProvider, bool, str, str], EvidenceConsentProof]


class InvoiceEvidenceOperationPortsFactory(Protocol):
    """Bind one profile's evidence and optional consent-ledger write hooks."""

    def __call__(
        self,
        *,
        bucket_id: str,
        operation: PinnedAuthorityOperation,
        before_consent_save: Callable[[], None] | None = None,
        after_consent_save: Callable[[bool], None] | None = None,
    ) -> InvoiceEvidenceOperationPorts:
        """Return exact-profile authorities and paired optional save hooks."""
        ...


def require_bound_invoice_evidence_ports(ports: InvoiceEvidenceOperationPorts, *, bucket_id: str) -> None:
    """Require the supplied operation bundle to match active-profile custody."""
    if ports.bucket_id != bucket_id or require_active_bucket_id() != bucket_id:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)


def check_invoice_evidence_result_size(result: BaseModel) -> None:
    """Refuse a private result document that exceeds the registered projection bound."""
    refuse_oversized_result(result, PROJECTION_RESULT_MAX_BYTES)


def invoice_evidence_operation_capabilities(*, mutates: bool, off_host_optional: bool = False) -> OperationCapabilities:
    """Build the shared durable capability policy from operation effect ownership."""
    effects = (
        EFFECTS_WITHOUT_PARTIAL_COMMIT
        if mutates or off_host_optional
        else frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN})
    )
    return OperationCapabilities(
        durability=OperationDurability.RECORDED,
        cancellation=OperationCancellation.UNSUPPORTED,
        deadline=OperationDeadline.ABSENT,
        replay=OperationReplayPolicy.IDEMPOTENT_SUBMIT,
        baseline=OperationBaselinePolicy.NONE,
        request_storage=OperationRequestStoragePolicy.SECURE_REFERENCE,
        sensitive_input=OperationSensitiveInputPolicy.SECURE_REFERENCE,
        conflict_scope=OperationConflictScope.DEFINITION_SUBJECT,
        owned_resources=frozenset(),
        permitted_effects=effects,
        close_policy=OperationClosePolicy.DETACH_ALLOWED,
    )


def resolve_invoice_evidence_authority_legends(context: OperationExecutorContext) -> tuple[RegimeLegend, ...]:
    """Resolve invoice confirmation legends under the retained authority operation."""
    period = default_invoice_extraction_period()
    return resolve_regime_legends(operation=context.authority_operation, effective_date=period.end_date)


def require_invoice_evidence_terminal_success(
    result: BaseModel,
    receipt: OperationTerminalReceipt,
    *,
    definition_id: str,
    profile_id: UUID,
    effects: frozenset[OperationEffect],
) -> None:
    """Require exact result identity, successful terminal state, and an allowed effect."""
    _require_invoice_evidence_terminal_binding(
        result,
        receipt,
        definition_id=definition_id,
        profile_id=profile_id,
    )
    _require_invoice_evidence_terminal_outcome(receipt, effects=effects)


def _require_invoice_evidence_terminal_binding(
    result: BaseModel,
    receipt: OperationTerminalReceipt,
    *,
    definition_id: str,
    profile_id: UUID,
) -> None:
    if (
        receipt.identity.definition_id != definition_id
        or receipt.identity.subject_ref != profile_operation_subject(str(profile_id))
        or getattr(result, "profile_id", None) != profile_id
    ):
        raise ValueError("invoice evidence result has an incompatible terminal receipt")


def _require_invoice_evidence_terminal_outcome(
    receipt: OperationTerminalReceipt,
    *,
    effects: frozenset[OperationEffect],
) -> None:
    message = "invoice evidence result has an incompatible terminal receipt"
    if (
        receipt.condition is not OperationTerminalCondition.SUCCEEDED
        or receipt.diagnostic_ref is not None
        or receipt.effect not in effects
    ):
        raise ValueError(message)
    require_succeeded_receipt_references(receipt, message=message)


__all__ = [
    "INVOICE_EVIDENCE_LABEL_MAX",
    "INVOICE_EVIDENCE_NOTE_MAX",
    "InvoiceEvidenceDecimalText",
    "InvoiceEvidenceLabel",
    "InvoiceEvidenceNote",
    "InvoiceEvidenceOperationPorts",
    "InvoiceEvidenceOperationPortsFactory",
    "InvoiceEvidenceReference",
    "check_invoice_evidence_result_size",
    "invoice_evidence_operation_capabilities",
    "require_bound_invoice_evidence_ports",
    "require_invoice_evidence_terminal_success",
    "resolve_invoice_evidence_authority_legends",
]
