"""Exact-profile invoice evidence readers and canonical confirmation writers."""

from __future__ import annotations

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ..adapters.persistence.profile.catalogue_creation import build_catalogue_creation_ports
from ..adapters.persistence.profile.counterparty_establishment import build_counterparty_establishment_repository
from ..adapters.persistence.profile.invoice_confirmation import build_invoice_confirmation_ports
from ..application.ledger.invoice_evidence_operation import InvoiceEvidenceOperationPorts
from ..application.user_profile.access_errors import ProfileAccessRefusedError
from ..core.bucket_pointer import require_active_bucket_id
from ..core.config import load_settings
from ..core.identity.bucket import canonical_bucket_id
from ..domain.calculations.registry.authority import PinnedAuthorityOperation
from .adapter_composition_work_ports import build_ledger_evidence_ports
from .ledger_evidence_extraction_composition import invoice_draft_extraction_ports


def build_invoice_evidence_operation_ports(
    *,
    bucket_id: str,
    operation: PinnedAuthorityOperation,
) -> InvoiceEvidenceOperationPorts:
    """Bind encrypted source and write capabilities to the immutable worker profile."""
    normalized_bucket_id = canonical_bucket_id(bucket_id)
    if require_active_bucket_id() != normalized_bucket_id:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    settings = load_settings()
    evidence_ports = build_ledger_evidence_ports(bucket_id=normalized_bucket_id)
    return InvoiceEvidenceOperationPorts(
        bucket_id=normalized_bucket_id,
        settings=settings,
        evidence_ports=evidence_ports,
        extraction_ports=invoice_draft_extraction_ports(evidence_ports=evidence_ports, operation=operation),
        catalogue_creation_ports=build_catalogue_creation_ports(bucket_id=normalized_bucket_id, operation=operation),
        invoice_confirmation_ports=build_invoice_confirmation_ports(bucket_id=normalized_bucket_id),
        counterparty_establishment_repository=build_counterparty_establishment_repository(
            bucket_id=normalized_bucket_id
        ),
    )


__all__ = ["build_invoice_evidence_operation_ports"]
