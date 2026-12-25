"""Registered read of the stored movements a movement not saved yet may already be; it writes nothing.

The rule is the one an import warns by: the same effective date and amount. Two equal payments
on one day are ordinary, so a match is a question for the person and never a reason to refuse.
"""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import BaseModel, Field, NonNegativeInt, field_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.decimal.request_text import RequestDecimalText, canonical_request_decimal
from ...core.errors.error_codes import get_registered_error_code
from ...core.errors.hierarchy import CadrumoError, InternalInvariantError
from ...core.identity.transaction_ids import TransactionId
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import OperationEffect, profile_operation_subject
from ...core.parsing.codes import ISO_4217_CURRENCY_PATTERN
from ...core.time.clock import now
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.transactions.enums import TransactionDirectionToken, TransactionLifecycleState
from ...domain.transactions.import_fingerprints import derive_movement_day_key, movement_day_key
from ...domain.transactions.models import Transaction
from ...domain.transactions.own_accounts import OwnAccountId
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_SECURE_INPUT_READ_CAPABILITIES
from ..operations.models import OperationRequest, OperationTerminalReceipt, require_succeeded_terminal_receipt
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_operation_profile
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .models import LedgerImportDuplicateRule
from .protocols import TransactionInsertWriterProtocol
from .read_access import resolve_ledger_request_read_access
from .transaction_repository import transaction_catalogue_repository

LEDGER_DUPLICATE_OPERATION_DEFINITION_ID: Final = "ledger.duplicate"
LEDGER_DUPLICATE_MATCHES_MAX: Final = 20

_STORE_NEEDS_UPGRADE_CODE: Final = "REFUSED_PROFILE_STORE_NEEDS_UPGRADE"

LedgerDuplicateNotCheckedReason = Literal["store_needs_upgrade"]


class LedgerDuplicateRequest(BaseModel):
    """The movement about to be saved, stated as ``ledger.add`` takes it."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    booked_date: date = Field(description="Date the bank booked the movement.")
    value_date: date | None = Field(
        default=None, description="Value date, when the bank states one. When given, it is the date compared."
    )
    amount: RequestDecimalText = Field(description="Amount without a sign, such as 12.50.")
    direction: TransactionDirectionToken = Field(
        description="Whether the money came in, went out or moved between the person's own accounts."
    )
    currency: Annotated[str, Field(pattern=ISO_4217_CURRENCY_PATTERN)] = Field(
        default="EUR", description="Three-letter currency code. EUR when left out."
    )
    own_account_id: OwnAccountId | None = Field(
        default=None,
        description="Own account the movement belongs to, so that each match can say whether it is on the same one.",
    )

    @field_validator("amount")
    @classmethod
    def _amount_is_a_magnitude(cls, value: str) -> str:
        return canonical_request_decimal(value, field_name="amount", signed=False)


class LedgerDuplicateMatch(BaseModel):
    """One stored movement of the same date and amount, and what else it shares with the one asked about.

    ``same_account`` is absent when either movement names no own account.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    transaction_id: TransactionId
    lifecycle_state: TransactionLifecycleState
    same_direction: bool
    same_currency: bool
    same_account: bool | None = None


class LedgerDuplicateResult(BaseModel):
    """The stored movements the one asked about may repeat. A question for the person, never a refusal.

    ``rule`` names what every match shares: ``same_date_and_amount`` is one value date, or booking
    date where there is none, and one amount. Two equal payments on one day are ordinary. ``checked``
    is false when the stored movements could not be looked up; no match then says nothing, and
    ``not_checked_reason`` says why. ``match_count`` counts every match, and ``matches`` holds the
    first of them, those sharing the most first.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    checked: bool
    not_checked_reason: LedgerDuplicateNotCheckedReason | None = None
    rule: LedgerImportDuplicateRule = LedgerImportDuplicateRule.SAME_DATE_AND_AMOUNT
    match_count: NonNegativeInt = 0
    matches: Annotated[tuple[LedgerDuplicateMatch, ...], Field(max_length=LEDGER_DUPLICATE_MATCHES_MAX)] = ()


class LedgerDuplicateExecutionResult(BaseModel):
    """Worker-side envelope of the answer."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result: LedgerDuplicateResult


def _match(stored: Transaction, asked: LedgerDuplicateRequest) -> LedgerDuplicateMatch:
    accounts = (stored.own_account_id, asked.own_account_id)
    return LedgerDuplicateMatch(
        transaction_id=stored.transaction_id,
        lifecycle_state=stored.lifecycle_state,
        same_direction=stored.direction.value == asked.direction,
        same_currency=stored.raw.currency == asked.currency,
        same_account=None if None in accounts else accounts[0] == accounts[1],
    )


def _least_shared_last(match: LedgerDuplicateMatch) -> tuple[bool, bool, bool, str]:
    return (not match.same_direction, not match.same_currency, match.same_account is False, match.transaction_id)


def _stored_matches(asked: LedgerDuplicateRequest, operation: PinnedAuthorityOperation) -> list[LedgerDuplicateMatch]:
    repository = transaction_catalogue_repository(bucket_id=str(asked.profile_id))
    if not isinstance(repository, TransactionInsertWriterProtocol):
        raise InternalInvariantError("a duplicate check requires keyed movement reads")
    day = asked.value_date or asked.booked_date
    key = movement_day_key(day, Decimal(asked.amount))
    if key not in repository.stored_import_keys((), (), (key,), operation=operation).day_keys:
        return []
    # The key names only one stored movement, which could be a refund hiding the payment
    # itself, so a hit reads that one day's movements and compares each.
    same_day = repository.load_for_date_range(day, day, operation=operation).values()
    return sorted(
        (_match(stored, asked) for stored in same_day if derive_movement_day_key(stored.raw) == key),
        key=_least_shared_last,
    )


def _answer(asked: LedgerDuplicateRequest, operation: PinnedAuthorityOperation) -> LedgerDuplicateResult:
    try:
        matches = _stored_matches(asked, operation)
    except CadrumoError as exc:
        if get_registered_error_code(exc).code != _STORE_NEEDS_UPGRADE_CODE:
            raise
        return LedgerDuplicateResult(
            profile_id=asked.profile_id, checked=False, not_checked_reason="store_needs_upgrade"
        )
    return LedgerDuplicateResult(
        profile_id=asked.profile_id,
        checked=True,
        match_count=len(matches),
        matches=tuple(matches[:LEDGER_DUPLICATE_MATCHES_MAX]),
    )


class LedgerDuplicateExecutor:
    """Compare a movement not saved yet with the exact profile's stored movements."""

    async def execute(
        self,
        request: OperationRequest[LedgerDuplicateRequest],
        context: OperationExecutorContext,
    ) -> str:
        """Check the exact profile, then answer from its stored movements of that date and amount."""
        payload = request.payload
        if request.definition_id != LEDGER_DUPLICATE_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(LEDGER_DUPLICATE_OPERATION_DEFINITION_ID)
        result = await asyncio.to_thread(_answer, payload, context.authority_operation)
        return await context.operands.put(LedgerDuplicateExecutionResult(result=result), written_at=now())


def _project_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    if type(result) is not LedgerDuplicateExecutionResult:
        raise ValueError("invalid ledger duplicate result")
    require_succeeded_terminal_receipt(
        receipt,
        definition_id=LEDGER_DUPLICATE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(result.result.profile_id)),
        effect=OperationEffect.NONE,
        message="ledger duplicate has an incompatible terminal receipt",
    )
    return result.result


def build_ledger_duplicate_definition() -> OperationDefinition:
    """Declare the exact-profile read of a movement's likely duplicates."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=LEDGER_DUPLICATE_OPERATION_DEFINITION_ID,
        request_type=LedgerDuplicateRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=LedgerDuplicateExecutionResult,
        executor_type=LedgerDuplicateExecutor,
        build=LedgerDuplicateExecutor,
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_READ_CAPABILITIES,
    )


def resolve_ledger_duplicate_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Bind the read to the exact profile, as every ledger read is."""
    return resolve_ledger_request_read_access(
        request,
        context,
        definition_id=LEDGER_DUPLICATE_OPERATION_DEFINITION_ID,
        request_type=LedgerDuplicateRequest,
    )


def build_ledger_duplicate_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Bind bounded schemas, exact-profile access and receipt projection."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=LedgerDuplicateResult,
        result_projector=_project_result,
        access_resolver=resolve_ledger_duplicate_access,
    )


__all__ = [
    "LEDGER_DUPLICATE_MATCHES_MAX",
    "LEDGER_DUPLICATE_OPERATION_DEFINITION_ID",
    "LedgerDuplicateExecutionResult",
    "LedgerDuplicateExecutor",
    "LedgerDuplicateMatch",
    "LedgerDuplicateRequest",
    "LedgerDuplicateResult",
    "build_ledger_duplicate_definition",
    "build_ledger_duplicate_registration",
    "resolve_ledger_duplicate_access",
]
