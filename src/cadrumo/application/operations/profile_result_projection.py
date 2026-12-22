"""Shared receipt, result and access checks of the exact-profile record operations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID

from pydantic import BaseModel

from ...core.operations import OperationEffect, OperationTerminalCondition, profile_id_of_operation_subject
from ..ledger.read_access import resolve_ledger_exact_request_access
from .access_resolution import OperationAccessContext, ResolvedOperationAccess
from .capabilities import (
    RECORDED_IDEMPOTENT_SECURE_INPUT_PARTIAL_UPDATE_CAPABILITIES,
    RECORDED_IDEMPOTENT_SECURE_INPUT_READ_CAPABILITIES,
    RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES,
    OperationCapabilities,
)
from .models import OperationRequest, OperationTerminalReceipt, refused_receipt_references_hold


def execution_result_of[T: BaseModel](result: BaseModel, result_type: type[T], *, message: str) -> T:
    """Return a strictly revalidated copy of a result of exactly ``result_type``."""
    if type(result) is not result_type:
        raise ValueError(message)
    return result_type.model_validate(result.model_dump(mode="python"), strict=True)


def receipt_profile_id(receipt: OperationTerminalReceipt, *, message: str) -> UUID:
    """Return the profile named by the receipt's canonical profile subject."""
    profile_id = profile_id_of_operation_subject(receipt.identity.subject_ref)
    if profile_id is None:
        raise ValueError(message)
    return profile_id


def refusal_receipt_matches(
    receipt: OperationTerminalReceipt,
    code: str,
    *,
    definition_id: str | None,
    codes: frozenset[str],
) -> bool:
    """Return whether ``receipt`` is the effect-free refusal named by ``code``.

    ``definition_id`` is ``None`` when the caller has already matched the receipt's definition.
    """
    return (
        receipt.condition is OperationTerminalCondition.REFUSED
        and receipt.effect is OperationEffect.NONE
        and receipt.refusal_ref == code
        and receipt.refusal_detail_ref is not None
        and refused_receipt_references_hold(receipt)
        and receipt.diagnostic_ref is None
        and (definition_id is None or receipt.identity.definition_id == definition_id)
        and code in codes
    )


@dataclass(frozen=True, slots=True)
class CertificateOperationShape:
    """What one certificate-record operation accepts, releases and may write."""

    request_type: type[BaseModel]
    projection_type: type[BaseModel]
    refusal_codes: frozenset[str]
    mutation: bool
    keeps_certificate_bytes: bool = False
    """Whether the operation can keep certificate bytes in custody before it refuses the record."""


def certificate_operation_capabilities(shape: CertificateOperationShape) -> OperationCapabilities:
    """Return the capabilities of one certificate-record operation."""
    if shape.keeps_certificate_bytes:
        return RECORDED_IDEMPOTENT_SECURE_INPUT_PARTIAL_UPDATE_CAPABILITIES
    if shape.mutation:
        return RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES
    return RECORDED_IDEMPOTENT_SECURE_INPUT_READ_CAPABILITIES


def resolve_certificate_operation_access(
    request: OperationRequest[BaseModel],
    context: OperationAccessContext,
    /,
    *,
    shapes: Mapping[str, CertificateOperationShape],
) -> ResolvedOperationAccess:
    """Bind a certificate-record operation to the exact profile and its all-period scope."""
    return resolve_ledger_exact_request_access(
        request,
        context,
        request_types={definition_id: shape.request_type for definition_id, shape in shapes.items()},
        commit_definition_ids=frozenset(definition_id for definition_id, shape in shapes.items() if shape.mutation),
    )
