"""Registered exact-profile operation for an IVA-wallet balance read."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import BaseModel, Field, NonNegativeInt, field_validator, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.async_cleanup import await_cancellation_complete
from ...core.bucket_pointer import require_active_bucket_id
from ...core.decimal.grammar import is_non_negative_canonical_decimal
from ...core.external_constants import OutputLanguage
from ...core.filing_year import FilingYear, FourDigitYear
from ...core.hashing import canonical_json_bytes
from ...core.i18n.render import output_language
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import OperationEffect, profile_operation_subject
from ...core.time.clock import now
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.iva_compensation.balance import FiledIvaCarryProvenance, IvaWalletBalanceReport, IvaWalletObservedCarry
from ..calculations.iva_wallet_balance import query_iva_wallet_balance
from ..ledger.read_access import resolve_ledger_request_read_access
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES
from ..operations.models import (
    CredentialFreeOperationRequest,
    OperationRequest,
    OperationTerminalReceipt,
    require_succeeded_terminal_receipt,
)
from ..operations.operation_definition import OperationDefinition, OperationExecutorFactory
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_operation_profile
from ..operations.public_period import PublicPeriod
from ..operations.registry import (
    OperationPublicDefinitionRegistrationV1,
    OperationReconciliationPolicy,
)
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .iva_wallet_mutation import bind_iva_wallet_profile_ports
from .iva_wallet_seed_ports import ModeloIvaWalletSeedPortsFactory
from .value_presentation import money_words
from .work_form_wording import period_words

MODELO_IVA_WALLET_BALANCE_OPERATION_DEFINITION_ID = "modelo.iva-wallet.balance"
_READ_PHASE = f"{MODELO_IVA_WALLET_BALANCE_OPERATION_DEFINITION_ID}.read"
_MAX_RESULT_BYTES = 16 * 1024
_BalanceAmount = Annotated[str, Field(min_length=1, max_length=128)]
_WORDED_AMOUNTS: Final[tuple[str, ...]] = (
    "total_balance",
    "active_balance",
    "expired_balance",
    "unallocated_applied_amount",
)
"""The balance amounts also served in words."""


class ModeloIvaWalletBalanceRequest(CredentialFreeOperationRequest):
    """Profile and reference year for one local wallet balance query."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    as_of_year: FilingYear


class IvaWalletObservedCarryProjection(BaseModel):
    """The full reported closing carry for the named filing, including any dated portion."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    amount: _BalanceAmount
    amount_words: _BalanceAmount
    period: PublicPeriod
    period_words: _BalanceAmount
    provenance: FiledIvaCarryProvenance

    @field_validator("amount")
    @classmethod
    def _canonical_positive_amount(cls, value: str) -> str:
        if not is_non_negative_canonical_decimal(value) or Decimal(value) <= 0:
            raise ValueError("observed carry must be positive canonical decimal text")
        return value


class ModeloIvaWalletBalanceProjection(BaseModel):
    """Closed, bounded balance facts released for one profile and year."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result_version: Literal[1] = 1
    profile_id: UUID
    as_of_year: FilingYear
    total_balance: _BalanceAmount
    active_balance: _BalanceAmount
    expired_balance: _BalanceAmount
    lot_count: NonNegativeInt
    next_expiry_year: FourDigitYear | None = None
    unallocated_applied_amount: _BalanceAmount
    #: The language the amounts are worded in.
    words_language: OutputLanguage
    #: Each amount written as a box writes money, in ``words_language``.
    total_balance_words: _BalanceAmount
    active_balance_words: _BalanceAmount
    expired_balance_words: _BalanceAmount
    unallocated_applied_amount_words: _BalanceAmount
    observed_carry: IvaWalletObservedCarryProjection | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @field_validator("total_balance", "active_balance", "expired_balance", "unallocated_applied_amount")
    @classmethod
    def _canonical_non_negative_amount(cls, value: str) -> str:
        if not is_non_negative_canonical_decimal(value):
            raise ValueError("wallet balance amounts must be non-negative canonical decimal text")
        return value

    @model_validator(mode="after")
    def _amount_words_say_the_amounts(self) -> ModeloIvaWalletBalanceProjection:
        for name in _WORDED_AMOUNTS:
            if getattr(self, f"{name}_words") != money_words(getattr(self, name), self.words_language):
                raise ValueError(f"wallet balance {name}_words does not say {name}")
        observed = self.observed_carry
        if observed is not None:
            if observed.amount_words != money_words(observed.amount, self.words_language):
                raise ValueError("observed carry amount_words does not say the closing amount")
            if observed.period_words != period_words(observed.period.to_period(), self.words_language):
                raise ValueError("observed carry period_words does not say the filing period")
            if observed.period.filing_year > self.as_of_year or Decimal(observed.amount) <= Decimal(self.total_balance):
                raise ValueError("observed carry must be within the reference year and exceed the dated lot balance")
        return self

    @classmethod
    def from_report(
        cls,
        profile_id: UUID,
        report: IvaWalletBalanceReport,
        *,
        expected_year: int,
    ) -> ModeloIvaWalletBalanceProjection:
        """Copy the established application report into the bounded public shape."""
        if report.as_of_year != expected_year:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        return cls.worded(
            profile_id=profile_id,
            as_of_year=report.as_of_year,
            total_balance=str(report.total_balance),
            active_balance=str(report.active_balance),
            expired_balance=str(report.expired_balance),
            lot_count=report.lot_count,
            next_expiry_year=report.next_expiry_year,
            unallocated_applied_amount=str(report.unallocated_applied_amount),
            language=OutputLanguage(output_language()),
            observed_carry=report.observed_carry,
        )

    @classmethod
    def worded(
        cls,
        *,
        profile_id: UUID,
        as_of_year: int,
        total_balance: str,
        active_balance: str,
        expired_balance: str,
        lot_count: int,
        next_expiry_year: int | None,
        unallocated_applied_amount: str,
        language: OutputLanguage,
        observed_carry: IvaWalletObservedCarry | None = None,
    ) -> ModeloIvaWalletBalanceProjection:
        """The balance facts with each amount worded in ``language``."""
        observed = None
        if observed_carry is not None:
            amount = str(observed_carry.amount)
            observed = IvaWalletObservedCarryProjection(
                amount=amount,
                amount_words=money_words(amount, language),
                period=PublicPeriod.from_period(observed_carry.period),
                period_words=period_words(observed_carry.period, language),
                provenance=observed_carry.provenance,
            )
        return cls(
            profile_id=profile_id,
            as_of_year=as_of_year,
            total_balance=total_balance,
            active_balance=active_balance,
            expired_balance=expired_balance,
            lot_count=lot_count,
            next_expiry_year=next_expiry_year,
            unallocated_applied_amount=unallocated_applied_amount,
            words_language=language,
            total_balance_words=money_words(total_balance, language),
            active_balance_words=money_words(active_balance, language),
            expired_balance_words=money_words(expired_balance, language),
            unallocated_applied_amount_words=money_words(unallocated_applied_amount, language),
            observed_carry=observed,
        )


class ModeloIvaWalletBalanceOperationReport(BaseModel):
    """Private executor result kept distinct from the published schema model."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    projection: ModeloIvaWalletBalanceProjection
    local_read_completed: Literal[True]


_RECEIPT_CONTRADICTION = "IVA wallet balance result contradicts its terminal receipt"


def _require_balance_projection_size(projection: ModeloIvaWalletBalanceProjection) -> None:
    if len(canonical_json_bytes(projection.model_dump(mode="json"))) > _MAX_RESULT_BYTES:
        raise ValueError("IVA wallet balance result exceeds its projection limit")


def project_modelo_iva_wallet_balance_result(
    result: BaseModel,
    receipt: OperationTerminalReceipt,
    /,
) -> BaseModel:
    """Release only a bounded balance tied to its matching successful read receipt."""
    if type(result) is not ModeloIvaWalletBalanceOperationReport:
        raise ValueError("invalid IVA wallet balance operation result")
    report = ModeloIvaWalletBalanceOperationReport.model_validate(result.model_dump(mode="python"), strict=True)
    projection = report.projection
    require_succeeded_terminal_receipt(
        receipt,
        definition_id=MODELO_IVA_WALLET_BALANCE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(projection.profile_id)),
        effect=OperationEffect.NONE,
        message=_RECEIPT_CONTRADICTION,
    )
    _require_balance_projection_size(projection)
    return projection


class ModeloIvaWalletBalanceExecutor:
    """Read the authenticated profile's local carry-forward balance."""

    def __init__(self, factory: ModeloIvaWalletSeedPortsFactory) -> None:
        """Retain the composition-supplied exact-profile wallet port factory."""
        self._factory = factory

    async def execute(
        self,
        request: OperationRequest[ModeloIvaWalletBalanceRequest],
        context: OperationExecutorContext,
    ) -> str:
        """Capture one bounded balance projection and report no domain effect."""
        payload = request.payload
        profile_id = str(payload.profile_id)
        if request.definition_id != MODELO_IVA_WALLET_BALANCE_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        repository = bind_iva_wallet_profile_ports(
            self._factory, profile_id=profile_id, operation=context.authority_operation
        ).iva_compensation_history_repository

        async def capture() -> str:
            await context.events.phase(_READ_PHASE)

            def read_report() -> IvaWalletBalanceReport:
                if require_active_bucket_id() != profile_id:
                    raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
                with validating_governed_facts(context.authority_operation):
                    return query_iva_wallet_balance(
                        as_of_year=payload.as_of_year,
                        repository=repository,
                        operation=context.authority_operation,
                    )

            report = await asyncio.to_thread(read_report)
            projection = ModeloIvaWalletBalanceProjection.from_report(
                payload.profile_id,
                report,
                expected_year=payload.as_of_year,
            )
            if len(canonical_json_bytes(projection.model_dump(mode="json"))) > _MAX_RESULT_BYTES:
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
            report_result = ModeloIvaWalletBalanceOperationReport(
                projection=projection,
                local_read_completed=True,
            )
            reference = await context.operands.put(report_result, written_at=now())
            await context.events.effect(OperationEffect.NONE)
            return reference

        return await await_cancellation_complete(capture(), task_name="modelo-iva-wallet-balance")


def build_modelo_iva_wallet_balance_definition(
    factory: ModeloIvaWalletSeedPortsFactory,
) -> OperationDefinition:
    """Declare a credential-free, recorded, nonmutating local balance read."""
    return OperationDefinition(
        person_act=OperationPersonAct.NONE,
        definition_id=MODELO_IVA_WALLET_BALANCE_OPERATION_DEFINITION_ID,
        request_type=ModeloIvaWalletBalanceRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=ModeloIvaWalletBalanceOperationReport,
        executor_factory=OperationExecutorFactory(
            request_type=ModeloIvaWalletBalanceRequest,
            executor_type=ModeloIvaWalletBalanceExecutor,
            build=lambda: ModeloIvaWalletBalanceExecutor(factory),
        ),
        phase_codes=(_READ_PHASE,),
        interaction_kinds=frozenset(),
        capabilities=RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES,
        reconciliation_policy=OperationReconciliationPolicy.INTERRUPT,
    )


def resolve_modelo_iva_wallet_balance_access(
    request: OperationRequest[BaseModel],
    context: OperationAccessContext,
    /,
) -> ResolvedOperationAccess:
    """Require exact-profile access to the complete history through one year."""
    return resolve_ledger_request_read_access(
        request,
        context,
        definition_id=MODELO_IVA_WALLET_BALANCE_OPERATION_DEFINITION_ID,
        request_type=ModeloIvaWalletBalanceRequest,
    )


def build_modelo_iva_wallet_balance_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Bind the closed request/result and exact-profile all-history access resolver."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=ModeloIvaWalletBalanceProjection,
        result_projector=project_modelo_iva_wallet_balance_result,
        access_resolver=resolve_modelo_iva_wallet_balance_access,
    )


__all__ = [
    "MODELO_IVA_WALLET_BALANCE_OPERATION_DEFINITION_ID",
    "ModeloIvaWalletBalanceExecutor",
    "ModeloIvaWalletBalanceOperationReport",
    "ModeloIvaWalletBalanceProjection",
    "ModeloIvaWalletBalanceRequest",
    "build_modelo_iva_wallet_balance_definition",
    "build_modelo_iva_wallet_balance_registration",
    "project_modelo_iva_wallet_balance_result",
    "resolve_modelo_iva_wallet_balance_access",
]
