"""Registered exact-profile manual creation of one ledger transaction."""

from __future__ import annotations

import asyncio
from typing import Literal

from pydantic import BaseModel, ValidationError

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.async_cleanup import await_cancellation_complete
from ...core.operations import OperationEffect
from ...core.time.clock import now
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.transactions.errors import TransactionValidationError
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_SECURE_INPUT_ROW_GUARDED_UPDATE_CAPABILITIES
from ..operations.execution_actor import OperationExecutionCallerReader, execution_actor_label
from ..operations.models import OperationRequest
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_operation_profile
from ..operations.refusal_evidence import OperationRefusalEvidence
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..prorrata_register.ports import ProrrataRegisterRepositoryFactory
from ..user_profile.access_errors import ProfileAccessRefusedError
from .action_ports import LedgerActionPortsFactory, require_exact_ledger_action_ports
from .actions_common import require_registered_own_account
from .actions_manual import PreparedManualTransaction, commit_manual_transaction, prepare_manual_transaction
from .ledger_add_command import (
    SourceJurisdictionRequiredError,
    prepare_ledger_add_command,
    resolve_ledger_add_prorrata_advisory_facts,
)
from .ledger_add_contracts import (
    LEDGER_ADD_OPERATION_DEFINITION_ID,
    LEDGER_ADD_VALIDATION_REFUSAL_CODE,
    LedgerAddExecutionResult,
    LedgerAddOperationResult,
    LedgerAddRequest,
)
from .ledger_add_results import (
    build_ledger_add_operation_result,
    build_ledger_add_validation_messages,
    project_ledger_add_result,
)
from .own_account_ports import OwnAccountRepositoryFactory
from .persistence_ports import LedgerWriteRefusedBeforeWriteError
from .read_access import resolve_ledger_request_commit_access

LEDGER_ADD_PHASE = "ledger.add"


class LedgerAddExecutor:
    """Create one canonical transaction under exact-profile COMMIT custody."""

    def __init__(
        self,
        ports_factory: LedgerActionPortsFactory,
        prorrata_register_repository_factory: ProrrataRegisterRepositoryFactory,
        own_account_repository_factory: OwnAccountRepositoryFactory,
        *,
        execution_caller_reader: OperationExecutionCallerReader | None = None,
    ) -> None:
        """Retain exact-bucket ledger, prorrata and own-account repository factories."""
        self._ports_factory = ports_factory
        self._prorrata_register_repository_factory = prorrata_register_repository_factory
        self._own_account_repository_factory = own_account_repository_factory
        self._execution_caller_reader = execution_caller_reader

    async def execute(
        self,
        request: OperationRequest[LedgerAddRequest],
        context: OperationExecutorContext,
    ) -> str | OperationRefusalEvidence:
        """Validate, resolve advisory state, and perform one guarded canonical add."""
        payload = request.payload
        bucket_id = str(payload.profile_id)
        if request.definition_id != LEDGER_ADD_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(LEDGER_ADD_PHASE)
        actor = execution_actor_label(
            self._execution_caller_reader, context, supplied=payload.actor or bucket_id or "operator"
        )

        async def refuse(
            error: Exception,
            *,
            code: Literal[
                "source_jurisdiction_required_irnr",
                "source_jurisdiction_required_beckham",
                "invalid_command",
            ] = "invalid_command",
        ) -> OperationRefusalEvidence:
            detail = LedgerAddExecutionResult(
                outcome="validation_error",
                profile_id=payload.profile_id,
                validation_code=code,
                validation_messages=build_ledger_add_validation_messages(error, locale=payload.output_language.value),
            )
            detail_ref = await context.operands.put(detail, written_at=now())
            return OperationRefusalEvidence(
                refusal_code=LEDGER_ADD_VALIDATION_REFUSAL_CODE,
                detail_ref=detail_ref,
            )

        async def commit() -> str | OperationRefusalEvidence:
            async with context.cancellation.irreversible_section():
                operation: PinnedAuthorityOperation = context.authority_operation
                from ...application.exchange_rate_provider import exchange_rate_provider
                from ...domain.currency.service import CurrencyNormalizationService

                try:
                    ports = await asyncio.to_thread(self._ports_factory, bucket_id=bucket_id, operation=operation)
                    require_exact_ledger_action_ports(ports, bucket_id=bucket_id, operation=operation)
                    command = await asyncio.to_thread(
                        prepare_ledger_add_command, payload, operation=operation, actor=actor
                    )
                    if command.own_account_id is not None:
                        own_accounts = await asyncio.to_thread(
                            self._own_account_repository_factory(bucket_id=bucket_id).load
                        )
                        require_registered_own_account(own_accounts, command.own_account_id)
                    advisory_input_inert, advisory_sector_unmatched = await asyncio.to_thread(
                        resolve_ledger_add_prorrata_advisory_facts,
                        payload,
                        command,
                        self._prorrata_register_repository_factory,
                        operation,
                    )
                    # The domain row refuses its own invariants while it is built, so building it
                    # here keeps every input refusal a typed refusal that provably wrote nothing.
                    prepared = await asyncio.to_thread(
                        prepare_manual_transaction,
                        command,
                        ports=ports,
                        currency_normalizer=CurrencyNormalizationService(rate_provider=exchange_rate_provider()),
                        require_revision_guard=True,
                    )
                except SourceJurisdictionRequiredError as refusal:
                    return await refuse(refusal, code=refusal.jurisdiction_code)
                except (TransactionValidationError, RegistryValidationError, ValidationError, ValueError) as error:
                    return await refuse(error)

                if isinstance(prepared, PreparedManualTransaction):
                    # From this point the canonical service may have durably committed
                    # the transaction/event even if a later attachment back-reference
                    # or projection step fails. Preserve that uncertainty.
                    await context.events.effect(OperationEffect.UNKNOWN)
                    try:
                        result = await asyncio.to_thread(
                            commit_manual_transaction, prepared, ports=ports, operation=context.authority_operation
                        )
                    except (TransactionValidationError, LedgerWriteRefusedBeforeWriteError) as error:
                        # The row's governed rules refuse it at the repository's encoder,
                        # before the row and its event are written.
                        await context.events.effect(OperationEffect.NONE)
                        return await refuse(error)
                else:
                    result = prepared
                projected = build_ledger_add_operation_result(
                    payload.profile_id,
                    result,
                    advisory_input_inert=advisory_input_inert,
                    advisory_sector_unmatched=advisory_sector_unmatched,
                    advisory_input_classification=payload.input_classification,
                    advisory_sector_id=payload.prorrata_sector,
                    language=payload.output_language,
                    authority=operation,
                )
                await context.events.effect(
                    OperationEffect.UPDATED if result.bucket_event_ids else OperationEffect.NONE
                )
                execution = LedgerAddExecutionResult(
                    outcome="created",
                    profile_id=payload.profile_id,
                    result=projected,
                )
                return await context.operands.put(
                    execution,
                    written_at=now(),
                )

        return await await_cancellation_complete(commit(), task_name="ledger-add-commit")


def build_ledger_add_definition(
    ports_factory: LedgerActionPortsFactory,
    prorrata_register_repository_factory: ProrrataRegisterRepositoryFactory,
    own_account_repository_factory: OwnAccountRepositoryFactory,
    *,
    execution_caller_reader: OperationExecutionCallerReader | None = None,
) -> OperationDefinition:
    """Build the private worker definition for exact-profile manual creation."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=LEDGER_ADD_OPERATION_DEFINITION_ID,
        request_type=LedgerAddRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=LedgerAddExecutionResult,
        executor_type=LedgerAddExecutor,
        build=lambda: LedgerAddExecutor(
            ports_factory,
            prorrata_register_repository_factory,
            own_account_repository_factory,
            execution_caller_reader=execution_caller_reader,
        ),
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_ROW_GUARDED_UPDATE_CAPABILITIES,
        refusal_detail_codes=frozenset({LEDGER_ADD_VALIDATION_REFUSAL_CODE}),
    )


def resolve_ledger_add_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Admit only the submitted manual add bound to its exact profile."""
    return resolve_ledger_request_commit_access(
        request, context, definition_id=LEDGER_ADD_OPERATION_DEFINITION_ID, request_type=LedgerAddRequest
    )


def build_ledger_add_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Bind the bounded public request/result wire contracts to the worker."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=LedgerAddOperationResult,
        result_projector=project_ledger_add_result,
        access_resolver=resolve_ledger_add_access,
    )


__all__ = [
    "LEDGER_ADD_PHASE",
    "LedgerAddExecutor",
    "build_ledger_add_definition",
    "build_ledger_add_registration",
    "resolve_ledger_add_access",
]
