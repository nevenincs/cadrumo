"""Registered exact-profile ledger transaction view and decision provenance."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.external_constants import DEFAULT_OUTPUT_LANGUAGE, OutputLanguage
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...domain.buckets.event import BucketEventType
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.transactions.models import TransactionCatalogue
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES
from ..operations.models import CredentialFreeOperationRequest, OperationRequest
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_profile_operation_identity
from ..operations.read_capture import capture_read_result
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..review.filter import LedgerReviewStatus
from ..user_profile.access_errors import ProfileAccessRefusedError
from .action_ports import LedgerActionPorts, LedgerActionPortsFactory
from .history_query import LedgerHistoryQuery, read_whole_ledger_history
from .id_resolution import resolve_lineage_transaction
from .list_query import LLM_DECISION_EVENT_TYPES
from .manual_read import get_manual_transaction, ledger_transaction_result_payload
from .models import ManualLedgerTransactionResult
from .read_access import resolve_ledger_request_read_access
from .transaction_projection import LedgerTransactionProjection

LEDGER_VIEW_OPERATION_DEFINITION_ID = "ledger.view"


class LedgerViewRequest(CredentialFreeOperationRequest):
    """An exact profile and a current or superseded transaction handle.

    ``output_language`` is the language the transaction's link fields are named in.
    """

    profile_id: UUID
    transaction_prefix: str = Field(min_length=1, max_length=64, pattern=r"^[0-9a-f]+$")
    output_language: OutputLanguage = DEFAULT_OUTPUT_LANGUAGE


class LedgerViewRejectionProjection(BaseModel):
    """The existing notice's decision facts, without a frontend repository read."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    occurred_at: datetime
    operator_reason: str


class LedgerViewProjection(BaseModel):
    """Admitted transaction display facts and its latest standing rejection."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    transaction_prefix: str = Field(min_length=1, max_length=64, pattern=r"^[0-9a-f]+$")
    transaction: LedgerTransactionProjection
    review_status: LedgerReviewStatus
    latest_llm_rejection: LedgerViewRejectionProjection | None


def read_selected_manual_transaction(
    ports_factory: LedgerActionPortsFactory,
    *,
    bucket_id: str,
    prefix: str,
    operation: PinnedAuthorityOperation,
) -> tuple[LedgerActionPorts, str, TransactionCatalogue, ManualLedgerTransactionResult]:
    """Bind one profile's ledger ports and read the transaction a current or superseded handle selects."""
    ports = ports_factory(bucket_id=bucket_id, operation=operation)
    if ports.transaction_repository.bucket_id != bucket_id or ports.operation is not operation:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    selected, catalogue = resolve_lineage_transaction(prefix, ports.transaction_repository, operation=operation)
    result = get_manual_transaction(
        bucket_id=bucket_id, transaction_id=selected, ports=ports, catalogue=catalogue, operation=operation
    )
    return ports, selected, catalogue, result


class LedgerViewExecutor:
    """Read the canonical current transaction and edit-lineage decision facts."""

    def __init__(self, ports: LedgerActionPortsFactory) -> None:
        """Retain only the explicit profile-bound composition capability."""
        self._ports = ports

    async def execute(self, request: OperationRequest[LedgerViewRequest], context: OperationExecutorContext) -> str:
        """Publish an encrypted read result with no domain mutation effect."""
        payload = request.payload
        bucket_id = str(payload.profile_id)
        if request.definition_id != LEDGER_VIEW_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_profile_operation_identity(request, context, payload.profile_id)
        await context.events.phase(LEDGER_VIEW_OPERATION_DEFINITION_ID)

        def read() -> LedgerViewProjection:
            operation = context.authority_operation
            ports, selected, catalogue, result = read_selected_manual_transaction(
                self._ports, bucket_id=bucket_id, prefix=payload.transaction_prefix, operation=operation
            )
            canonical = ledger_transaction_result_payload(result, authority=operation)
            if canonical.bucket_id != bucket_id or canonical.transaction_id != selected:
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            history = read_whole_ledger_history(
                LedgerHistoryQuery(transaction_id=selected),
                bucket_id=bucket_id,
                transaction_repository=ports.transaction_repository,
                bucket_event_repository=ports.bucket_event_repository,
                transaction_catalogue=catalogue,
                operation=operation,
            )
            decisions = tuple(event for event in history.events if event.event_type in LLM_DECISION_EVENT_TYPES)
            rejection = None
            if decisions and decisions[-1].event_type is BucketEventType.LEDGER_TRANSACTION_LLM_SUGGESTION_REJECTED:
                latest = decisions[-1]
                rejection = LedgerViewRejectionProjection(
                    occurred_at=latest.occurred_at, operator_reason=latest.payload.get("operator_reason", "")
                )
            return LedgerViewProjection(
                profile_id=payload.profile_id,
                transaction_prefix=payload.transaction_prefix,
                transaction=LedgerTransactionProjection.from_payload(
                    canonical.transaction, language=payload.output_language
                ),
                review_status=canonical.review_status,
                latest_llm_rejection=rejection,
            )

        return await capture_read_result(context, read, task_name="ledger-view")


def build_ledger_view_definition(ports: LedgerActionPortsFactory) -> OperationDefinition:
    """Declare one local read without COMMIT or external-provider capability."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=LEDGER_VIEW_OPERATION_DEFINITION_ID,
        request_type=LedgerViewRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=LedgerViewProjection,
        executor_type=LedgerViewExecutor,
        build=lambda: LedgerViewExecutor(ports),
        capabilities=RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES,
    )


def build_ledger_view_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Bind strict result facts and the complete-profile read permission."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=LedgerViewProjection,
        access_resolver=resolve_ledger_view_access,
    )


def resolve_ledger_view_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Protect the complete transaction and its cross-period decision lineage."""
    return resolve_ledger_request_read_access(
        request, context, definition_id=LEDGER_VIEW_OPERATION_DEFINITION_ID, request_type=LedgerViewRequest
    )
