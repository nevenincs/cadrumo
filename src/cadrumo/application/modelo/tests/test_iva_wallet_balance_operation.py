"""Contract tests for exact-profile IVA wallet balance enrollment."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ValidationError

from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from cadrumo.domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from cadrumo.domain.iva_compensation.balance import IvaWalletBalanceReport
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import AccessAction, Availability

from ....core.operations import OperationFrontendProjection
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...operations.access_resolution import OperationAccessContext
from ...operations.capabilities import OperationRequestStoragePolicy
from ...operations.models import OperationIdentity, OperationRequest, OperationTerminalReceipt
from ...operations.owner import OperationExecutorContext
from ...tests.operation_host_fakes import IrreversibleSectionGrant, RecordingEvents
from ...user_profile.access_errors import ProfileAccessRefusedError
from ..iva_wallet_balance_operation import (
    MODELO_IVA_WALLET_BALANCE_OPERATION_DEFINITION_ID,
    ModeloIvaWalletBalanceExecutor,
    ModeloIvaWalletBalanceOperationReport,
    ModeloIvaWalletBalanceProjection,
    ModeloIvaWalletBalanceRequest,
    build_modelo_iva_wallet_balance_definition,
    build_modelo_iva_wallet_balance_registration,
    project_modelo_iva_wallet_balance_result,
    resolve_modelo_iva_wallet_balance_access,
)
from ..iva_wallet_seed_ports import ModeloIvaWalletSeedPortsFactory

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_NEXT_EXPIRY_YEAR = _YEAR + 4
_PROFILE = UUID("21212121-2121-4121-8121-212121212121")
_OTHER_PROFILE = UUID("33333333-3333-4333-8333-333333333333")
_AUTHORITY = object()


class _Operands:
    def __init__(self) -> None:
        self.values: list[BaseModel] = []

    async def put(self, value: BaseModel, *, written_at: datetime) -> str:
        assert written_at.tzinfo is not None
        self.values.append(value)
        return "balance-reference"


class _Factory:
    def __init__(self, repository: object, *, selected_bucket: str | None = None) -> None:
        self.repository = repository
        self.selected_bucket = selected_bucket
        self.requested: list[str] = []
        self.operations: list[object] = []

    def __call__(self, *, bucket_id: str, operation: object) -> object:
        self.requested.append(bucket_id)
        self.operations.append(operation)
        selected = self.selected_bucket if self.selected_bucket is not None else bucket_id
        return SimpleNamespace(
            work_unit_repository=SimpleNamespace(bucket_id=selected),
            calculation_repository=SimpleNamespace(bucket_id=selected),
            iva_compensation_history_repository=self.repository,
        )


def _request(*, profile_id: UUID = _PROFILE, year: int = _YEAR):
    return OperationRequest[ModeloIvaWalletBalanceRequest](
        definition_id=MODELO_IVA_WALLET_BALANCE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(profile_id)),
        payload=ModeloIvaWalletBalanceRequest(profile_id=profile_id, as_of_year=year),
    )


def _definition_and_registration():
    factory = cast(ModeloIvaWalletSeedPortsFactory, cast(object, lambda **_kwargs: None))
    definition = build_modelo_iva_wallet_balance_definition(factory)
    return definition, build_modelo_iva_wallet_balance_registration(definition)


def test_operation_has_credential_free_request_and_closed_result() -> None:
    definition, _registration = _definition_and_registration()

    assert definition.capabilities.request_storage is OperationRequestStoragePolicy.CREDENTIAL_FREE_JOURNAL
    assert definition.capabilities.permitted_effects == frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN})
    assert set(ModeloIvaWalletBalanceProjection.model_json_schema()["properties"]) == {
        "result_version",
        "profile_id",
        "as_of_year",
        "total_balance",
        "active_balance",
        "expired_balance",
        "lot_count",
        "next_expiry_year",
        "unallocated_applied_amount",
        "words_language",
        "total_balance_words",
        "active_balance_words",
        "expired_balance_words",
        "unallocated_applied_amount_words",
        "observed_carry",
    }
    with pytest.raises(ValidationError):
        ModeloIvaWalletBalanceProjection.worded(
            profile_id=_PROFILE,
            as_of_year=_YEAR,
            total_balance="-1",
            active_balance="0",
            expired_balance="0",
            lot_count=0,
            next_expiry_year=None,
            unallocated_applied_amount="0",
            language=OutputLanguage.EN,
        )


def test_access_is_bound_to_exact_profile_and_whole_history() -> None:
    _definition, registration = _definition_and_registration()
    request = _request(year=_NEXT_EXPIRY_YEAR)
    context = OperationAccessContext(
        profile_id=_PROFILE,
        destination_id=uuid4(),
        action=AccessAction.SUBMIT,
        frontend=OperationFrontendProjection.CLI,
        contract=registration.contract,
        published_authority=Availability.AVAILABLE,
    )

    resolved = resolve_modelo_iva_wallet_balance_access(cast(OperationRequest[BaseModel], request), context)

    assert resolved.request.periods == frozenset()
    assert resolved.request.period_independent
    assert resolved.policy.allow_period_independent
    with pytest.raises(ProfileAccessRefusedError) as refused:
        resolve_modelo_iva_wallet_balance_access(
            cast(OperationRequest[BaseModel], request),
            replace(context, profile_id=_OTHER_PROFILE),
        )
    assert refused.value.reason is AccessDenialCode.PROFILE_MISMATCH


def test_balance_read_is_admitted_on_the_external_client_frontend_without_a_commit_door() -> None:
    _definition, registration = _definition_and_registration()
    context = OperationAccessContext(
        profile_id=_PROFILE,
        destination_id=uuid4(),
        action=AccessAction.SUBMIT,
        frontend=OperationFrontendProjection.EXTERNAL_CLIENT,
        contract=registration.contract,
        published_authority=Availability.AVAILABLE,
    )

    resolved = resolve_modelo_iva_wallet_balance_access(cast(OperationRequest[BaseModel], _request()), context)
    assert resolved.request.frontend is OperationFrontendProjection.EXTERNAL_CLIENT
    assert resolved.request.profile_id == _PROFILE
    assert resolved.request.period_independent
    assert AccessAction.COMMIT not in resolved.policy.actions


def _executor_context(events: RecordingEvents, operands: _Operands) -> OperationExecutorContext:
    return cast(
        OperationExecutorContext,
        SimpleNamespace(
            identity=OperationIdentity(
                operation_id="a" * 64,
                definition_id=MODELO_IVA_WALLET_BALANCE_OPERATION_DEFINITION_ID,
                subject_ref=profile_operation_subject(str(_PROFILE)),
            ),
            authority_operation=_AUTHORITY,
            cancellation=IrreversibleSectionGrant(),
            events=events,
            operands=operands,
        ),
    )


def test_executor_reads_exact_profile_and_year_inside_pinned_fact_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = RecordingEvents()
    operands = _Operands()
    repository = object()
    factory = _Factory(repository)
    seen: list[tuple[int, object, object]] = []
    monkeypatch.setattr(
        "cadrumo.application.modelo.iva_wallet_balance_operation.require_active_bucket_id",
        lambda: str(_PROFILE),
    )
    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: str(_PROFILE))

    def query(*, as_of_year: int, repository: object, operation: object) -> IvaWalletBalanceReport:
        assert operation is _AUTHORITY
        assert governed_facts_in_scope() is _AUTHORITY
        seen.append((as_of_year, repository, operation))
        return IvaWalletBalanceReport(
            as_of_year=as_of_year,
            total_balance=Decimal("500.00"),
            active_balance=Decimal("500.00"),
            expired_balance=Decimal("0.00"),
            lot_count=1,
            next_expiry_year=_NEXT_EXPIRY_YEAR,
            unallocated_applied_amount=Decimal("0.00"),
        )

    monkeypatch.setattr("cadrumo.application.modelo.iva_wallet_balance_operation.query_iva_wallet_balance", query)
    executor = ModeloIvaWalletBalanceExecutor(cast(ModeloIvaWalletSeedPortsFactory, factory))

    result_ref = asyncio.run(executor.execute(_request(year=_YEAR), _executor_context(events, operands)))

    assert result_ref == "balance-reference"
    assert factory.requested == [str(_PROFILE)]
    assert factory.operations == [_AUTHORITY]
    assert seen == [(_YEAR, repository, _AUTHORITY)]
    assert events.phases == [f"{MODELO_IVA_WALLET_BALANCE_OPERATION_DEFINITION_ID}.read"]
    assert events.effects == [OperationEffect.NONE]
    report = cast(ModeloIvaWalletBalanceOperationReport, operands.values[0])
    projection = report.projection
    assert projection.profile_id == _PROFILE
    assert projection.as_of_year == _YEAR
    assert projection.total_balance == "500.00"
    assert projection.next_expiry_year == _NEXT_EXPIRY_YEAR

    receipt = OperationTerminalReceipt(
        identity=OperationIdentity(
            operation_id="a" * 64,
            definition_id=MODELO_IVA_WALLET_BALANCE_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(_PROFILE)),
        ),
        revision=3,
        condition=OperationTerminalCondition.SUCCEEDED,
        effect=OperationEffect.NONE,
        settled_at=datetime(1980, 9, 29, 10, 0, tzinfo=UTC),
        result_ref=result_ref,
    )
    assert project_modelo_iva_wallet_balance_result(report, receipt) == projection


def test_executor_refuses_a_factory_bundle_for_another_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    events = RecordingEvents()
    operands = _Operands()
    factory = _Factory(object(), selected_bucket=str(_OTHER_PROFILE))
    monkeypatch.setattr(
        "cadrumo.application.modelo.iva_wallet_balance_operation.require_active_bucket_id",
        lambda: str(_PROFILE),
    )
    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: str(_PROFILE))
    executor = ModeloIvaWalletBalanceExecutor(cast(ModeloIvaWalletSeedPortsFactory, factory))

    with pytest.raises(ProfileAccessRefusedError) as refused:
        asyncio.run(executor.execute(_request(), _executor_context(events, operands)))

    assert refused.value.reason is AccessDenialCode.PROFILE_MISMATCH
    assert factory.operations == [_AUTHORITY]
    assert events.effects == []
    assert operands.values == []


def test_the_balance_serves_each_amount_in_words_and_refuses_words_that_say_another_amount() -> None:
    projection = ModeloIvaWalletBalanceProjection.worded(
        profile_id=_PROFILE,
        as_of_year=_YEAR,
        total_balance="1234.5",
        active_balance="1234.5",
        expired_balance="0",
        lot_count=1,
        next_expiry_year=None,
        unallocated_applied_amount="0",
        language=OutputLanguage.ES,
    )
    euro = chr(0xA0) + "€"

    assert projection.words_language is OutputLanguage.ES
    assert projection.total_balance_words == f"1.234,50{euro}"
    assert projection.expired_balance_words == f"0,00{euro}"
    with pytest.raises(ValidationError, match="total_balance_words does not say total_balance"):
        ModeloIvaWalletBalanceProjection.model_validate(
            projection.model_dump() | {"total_balance_words": f"1.000,00{euro}"}
        )
