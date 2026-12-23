"""Encrypted canonical ledger review through exact-profile worker custody."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.external_constants import DEFAULT_OUTPUT_LANGUAGE, OutputLanguage
from ...core.identity.transaction_ids import TransactionId
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_SECURE_INPUT_READ_CAPABILITIES
from ..operations.models import OperationRequest
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_profile_operation_identity
from ..operations.read_capture import capture_read_result
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..review.errors import FilterParseError
from ..review.filter import (
    LedgerReviewFilterSpec,
    LedgerReviewStatus,
    ledger_filter_grammar,
    ledger_filter_refusal,
)
from ..user_profile.access_errors import ProfileAccessRefusedError
from .action_ports import LedgerActionPortsFactory
from .id_resolution import resolve_lineage_transaction
from .manual_read import query_ledger_review_rows, read_period_selection
from .models import LedgerReviewRow
from .read_access import resolve_ledger_read_access
from .review_filter import ledger_review_query_for_spec
from .transaction_projection import LedgerTransactionProjection

LEDGER_REVIEW_OPERATION_DEFINITION_ID = "ledger.review"


class LedgerReviewRequest(BaseModel):
    """Private review filters and an optional stable transaction handle.

    ``output_language`` is the language a detail row's transaction link fields are named in.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    filters: tuple[str, ...] = Field(
        default=(),
        description=(
            f"{ledger_filter_grammar()} Period and year are required unless transaction_prefix names one movement."
        ),
    )
    transaction_prefix: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[0-9a-f]+$")
    output_language: OutputLanguage = DEFAULT_OUTPUT_LANGUAGE

    def filter_spec(self) -> LedgerReviewFilterSpec:
        """Resolve authority and execution through the same canonical grammar."""
        try:
            return LedgerReviewFilterSpec.from_strings(self.filters)
        except FilterParseError as error:
            raise ValueError(ledger_filter_refusal(self.filters, error)) from None

    @model_validator(mode="after")
    def valid_filters(self) -> LedgerReviewRequest:
        """Keep private filter values out of validation diagnostics."""
        self.filter_spec()
        return self


class LedgerReviewRowProjection(BaseModel):
    """The canonical review row, with transaction facts only for a detail query."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    id: TransactionId
    date: str
    amount: str
    description: str
    status: LedgerReviewStatus
    transaction: LedgerTransactionProjection | None = None


class LedgerReviewProjection(BaseModel):
    """Canonical ordered review rows and their exact displayed filter labels."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    transaction_prefix: str | None
    rows: tuple[LedgerReviewRowProjection, ...]
    filters: tuple[str, ...]

    @model_validator(mode="after")
    def consistent_detail(self) -> LedgerReviewProjection:
        """Refuse a mixed list/detail projection or inconsistent transaction identity."""
        detail = self.transaction_prefix is not None
        if detail and len(self.rows) > 1:
            raise ValueError("ledger review detail contains multiple rows")
        for row in self.rows:
            if detail != (row.transaction is not None):
                raise ValueError("ledger review detail facts disagree with selection")
            if row.transaction is not None and row.transaction.transaction_id != row.id:
                raise ValueError("ledger review row and transaction identities disagree")
        return self


def _row_projection(row: LedgerReviewRow, language: OutputLanguage) -> LedgerReviewRowProjection:
    """Copy one canonical row; a detail row's transaction names its link fields in ``language``."""
    return LedgerReviewRowProjection(
        id=row.id,
        date=row.date,
        amount=row.amount,
        description=row.description,
        status=LedgerReviewStatus(row.status),
        transaction=None
        if row.transaction is None
        else LedgerTransactionProjection.from_payload(row.transaction, language=language),
    )


class LedgerReviewExecutor:
    """Run the existing review query wholly inside retained profile custody."""

    def __init__(self, ports: LedgerActionPortsFactory) -> None:
        """Retain explicit exact-profile repository composition."""
        self._ports = ports

    async def execute(self, request: OperationRequest[LedgerReviewRequest], context: OperationExecutorContext) -> str:
        """Publish the canonical read result without domain mutation."""
        payload = request.payload
        bucket_id = str(payload.profile_id)
        if request.definition_id != LEDGER_REVIEW_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_profile_operation_identity(request, context, payload.profile_id)
        await context.events.phase(LEDGER_REVIEW_OPERATION_DEFINITION_ID)

        def read() -> LedgerReviewProjection:
            operation = context.authority_operation
            ports = self._ports(bucket_id=bucket_id, operation=operation)
            if ports.transaction_repository.bucket_id != bucket_id or ports.operation is not operation:
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            spec = payload.filter_spec()
            # A handle names one row, read on its own; any other review reads a period's rows.
            if payload.transaction_prefix is not None:
                selected, catalogue = resolve_lineage_transaction(
                    payload.transaction_prefix, ports.transaction_repository, operation=operation
                )
            else:
                selected = None
                catalogue = read_period_selection(ports.transaction_repository, spec.period, operation=operation)
            result = query_ledger_review_rows(
                ledger_review_query_for_spec(spec, bucket_id=bucket_id, transaction_id=selected),
                ports=ports,
                catalogue=catalogue,
                operation=operation,
            )
            if result.bucket_id != bucket_id:
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            return LedgerReviewProjection(
                profile_id=payload.profile_id,
                transaction_prefix=payload.transaction_prefix,
                rows=tuple(_row_projection(row, payload.output_language) for row in result.rows),
                filters=result.filters,
            )

        return await capture_read_result(context, read, task_name="ledger-review")


def build_ledger_review_definition(ports: LedgerActionPortsFactory) -> OperationDefinition:
    """Register private review input and output with no mutation permission."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=LEDGER_REVIEW_OPERATION_DEFINITION_ID,
        request_type=LedgerReviewRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=LedgerReviewProjection,
        executor_type=LedgerReviewExecutor,
        build=lambda: LedgerReviewExecutor(ports),
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_READ_CAPABILITIES,
        public_error_detail=True,
    )


def resolve_ledger_review_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Derive review disclosure from immutable canonical period clauses."""
    if request.definition_id != LEDGER_REVIEW_OPERATION_DEFINITION_ID or not isinstance(
        request.payload, LedgerReviewRequest
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
    period = request.payload.filter_spec().period
    return resolve_ledger_read_access(
        request,
        context,
        profile_id=request.payload.profile_id,
        periods=frozenset({period}) if period is not None else frozenset(),
    )


def build_ledger_review_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Bind encrypted review rows and period-scoped disclosure."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=LedgerReviewProjection,
        access_resolver=resolve_ledger_review_access,
    )
