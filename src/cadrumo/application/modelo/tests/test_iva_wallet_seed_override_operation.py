"""Contract tests for exact-profile IVA-wallet seed and override operations."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from pydantic import BaseModel, ValidationError

from cadrumo.core.iva_compensation_provenance import IvaCompensationStateProvenance
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from cadrumo.domain.iva_compensation.errors import IvaCompensationSeedConflictError
from cadrumo.domain.iva_compensation.reconciliation import IvaCompensationDecisionReason
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import AccessAction

from ....core.i18n.render import tr
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...operations.access_resolution import OperationAccessContext
from ...operations.capabilities import OperationRequestStoragePolicy, OperationSensitiveInputPolicy
from ...operations.error_detail import OperationErrorDetailV1
from ...operations.models import OperationIdentity, OperationRequest, OperationTerminalReceipt
from ...operations.owner import OperationExecutorContext
from ...operations.persistence.journal import OperationSecureReferenceStore
from ...operations.public_period import PublicPeriod
from ...operations.registry import OperationPublicDefinitionRegistrationV1, OperationRegistry
from ...operations.supervisor_execution import _stored_error_detail
from ...tests.operation_host_fakes import IrreversibleSectionGrant, RecordingEvents
from ...user_profile.access_errors import ProfileAccessRefusedError
from ..iva_wallet_override_operation import (
    MODELO_IVA_WALLET_OVERRIDE_OPERATION_DEFINITION_ID,
    ModeloIvaWalletOverrideExecutor,
    ModeloIvaWalletOverrideProjection,
    ModeloIvaWalletOverrideReport,
    ModeloIvaWalletOverrideRequest,
    build_modelo_iva_wallet_override_definition,
    build_modelo_iva_wallet_override_registration,
    project_modelo_iva_wallet_override_result,
    resolve_modelo_iva_wallet_override_access,
)
from ..iva_wallet_seed import ModeloIvaWalletOverrideSealedError
from ..iva_wallet_seed_operation import (
    MODELO_IVA_WALLET_SEED_OPERATION_DEFINITION_ID,
    ModeloIvaWalletSeedExecutor,
    ModeloIvaWalletSeedProjection,
    ModeloIvaWalletSeedReport,
    ModeloIvaWalletSeedRequest,
    build_modelo_iva_wallet_seed_definition,
    build_modelo_iva_wallet_seed_registration,
    project_modelo_iva_wallet_seed_result,
    resolve_modelo_iva_wallet_seed_access,
)
from ..iva_wallet_seed_ports import ModeloIvaWalletSeedPorts, ModeloIvaWalletSeedPortsFactory
from ..lifecycle_view_refusal_doors import unit_status_verdict
from .registration_access_context_support import registration_access_context

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.fixture(autouse=True)
def _pinned_authority() -> Iterator[None]:
    """Hold the authority the runtime holds, so code that reads a form fact has it."""
    with bundled_indexed_authority().operation():
        yield


_PROFILE = UUID("21212121-2121-4121-8121-212121212121")
_OTHER_PROFILE = UUID("33333333-3333-4333-8333-333333333333")
_PERIOD = PublicPeriod(filing_year=filing_year_envelope().horizon, code="4T")
_AUTHORITY = object()


class _Operands:
    def __init__(self) -> None:
        self.values: list[BaseModel] = []

    async def put(self, value: BaseModel, *, written_at: datetime) -> str:
        assert written_at.tzinfo is not None
        self.values.append(value)
        return "result-reference"


class _Authority:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.coordinates: list[tuple[str, int, str]] = []

    def snapshot(self, modelo: str, *, filing_year: int, period: str) -> None:
        self.coordinates.append((modelo, filing_year, period))
        if self.error is not None:
            raise self.error


class _Factory:
    def __init__(self, *, bucket_id: str | None = None) -> None:
        self.bucket_id = bucket_id
        self.requested: list[str] = []
        self.operations: list[object] = []

    def __call__(self, *, bucket_id: str, operation: object) -> ModeloIvaWalletSeedPorts:
        self.requested.append(bucket_id)
        self.operations.append(operation)
        selected = self.bucket_id if self.bucket_id is not None else bucket_id
        return cast(
            ModeloIvaWalletSeedPorts,
            cast(
                object,
                SimpleNamespace(
                    work_unit_repository=SimpleNamespace(bucket_id=selected),
                    calculation_repository=SimpleNamespace(bucket_id=selected),
                ),
            ),
        )


def _seed_request(*, profile_id: UUID = _PROFILE) -> OperationRequest[ModeloIvaWalletSeedRequest]:
    return OperationRequest[ModeloIvaWalletSeedRequest](
        definition_id=MODELO_IVA_WALLET_SEED_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(profile_id)),
        payload=ModeloIvaWalletSeedRequest(profile_id=profile_id, period=_PERIOD, amount="1200.50"),
    )


def _override_request(*, profile_id: UUID = _PROFILE) -> OperationRequest[ModeloIvaWalletOverrideRequest]:
    return OperationRequest[ModeloIvaWalletOverrideRequest](
        definition_id=MODELO_IVA_WALLET_OVERRIDE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(profile_id)),
        payload=ModeloIvaWalletOverrideRequest(
            profile_id=profile_id,
            period=_PERIOD,
            amount="1200.50",
            reason="operator asserts the prior balance",
            evidence_locator=f"local:m303-{_PERIOD.filing_year - 1}-filed-return",
        ),
    )


def _seed_registration():
    factory = cast(ModeloIvaWalletSeedPortsFactory, cast(object, lambda **_kwargs: None))
    definition = build_modelo_iva_wallet_seed_definition(factory)
    return definition, build_modelo_iva_wallet_seed_registration(definition)


def _override_registration():
    factory = cast(ModeloIvaWalletSeedPortsFactory, cast(object, lambda **_kwargs: None))
    definition = build_modelo_iva_wallet_override_definition(factory)
    return definition, build_modelo_iva_wallet_override_registration(definition)


def _executor_context(
    *,
    definition_id: str,
    events: RecordingEvents,
    operands: _Operands,
    authority: _Authority | object = _AUTHORITY,
) -> OperationExecutorContext:
    return cast(
        OperationExecutorContext,
        SimpleNamespace(
            identity=OperationIdentity(
                operation_id="a" * 64,
                definition_id=definition_id,
                subject_ref=profile_operation_subject(str(_PROFILE)),
            ),
            authority_operation=authority,
            cancellation=IrreversibleSectionGrant(),
            events=events,
            operands=operands,
        ),
    )


def _access_context(
    registration: OperationPublicDefinitionRegistrationV1, *, profile_id: UUID = _PROFILE
) -> OperationAccessContext:
    return registration_access_context(registration, profile_id=profile_id, action=AccessAction.SUBMIT)


def _seed_state(*, amount: Decimal = Decimal("1200.50")) -> object:
    period = _PERIOD.to_period()
    return SimpleNamespace(
        period=period,
        filing_year=period.filing_year,
        taxpayer_nif="12345678Z",
        provenance=IvaCompensationStateProvenance.OPERATOR_SEED,
        available_end_amount=amount,
        status=None,
        registry_snapshot_ref=SimpleNamespace(
            modelo="303",
            modelo_year=period.filing_year,
            period=period.registry_token,
        ),
    )


def _override_decision(
    *,
    amount: Decimal = Decimal("1200.50"),
    authority: str = "taxpayer_override",
) -> object:
    return SimpleNamespace(
        target_year=_PERIOD.filing_year,
        target_period=_PERIOD.to_period(),
        taxpayer_nif="12345678Z",
        selected_authority=authority,
        selected_amount=amount,
        override_amount=amount,
        divergence="override",
        blocked=False,
        reason_identity=IvaCompensationDecisionReason.TAXPAYER_OVERRIDE,
        operator_explanation="operator asserts the prior balance",
    )


def test_seed_and_override_definitions_keep_confidential_inputs_and_closed_results() -> None:
    seed_definition, _seed_registration_value = _seed_registration()
    override_definition, _override_registration_value = _override_registration()

    assert seed_definition.capabilities.request_storage is OperationRequestStoragePolicy.SECURE_REFERENCE
    assert seed_definition.capabilities.sensitive_input is OperationSensitiveInputPolicy.SECURE_REFERENCE
    assert override_definition.capabilities.request_storage is OperationRequestStoragePolicy.SECURE_REFERENCE
    assert override_definition.capabilities.sensitive_input is OperationSensitiveInputPolicy.SECURE_REFERENCE
    assert set(ModeloIvaWalletSeedProjection.model_json_schema()["properties"]) == {
        "result_version",
        "profile_id",
        "period",
        "taxpayer_nif",
        "amount",
        "provenance",
        "register_status",
        "words_language",
        "amount_words",
    }
    assert set(ModeloIvaWalletOverrideProjection.model_json_schema()["properties"]) == {
        "result_version",
        "profile_id",
        "period",
        "taxpayer_nif",
        "amount",
        "reason",
        "evidence_locator",
        "selected_authority",
        "divergence",
        "words_language",
        "amount_words",
    }
    with pytest.raises(ValidationError):
        ModeloIvaWalletSeedRequest(profile_id=_PROFILE, period=_PERIOD, amount="1e3")
    with pytest.raises(ValidationError):
        ModeloIvaWalletOverrideRequest(
            profile_id=_PROFILE,
            period=_PERIOD,
            amount="1200.50",
            reason="operator asserts the prior balance",
            evidence_locator="x" * 501,
        )
    with pytest.raises(ValidationError):
        ModeloIvaWalletOverrideProjection(
            profile_id=_PROFILE,
            period=_PERIOD,
            taxpayer_nif="12345678Z",
            amount="1200.50",
            reason="operator asserts the prior balance",
            evidence_locator=f"local:m303-{_PERIOD.filing_year - 1}-filed-return",
            selected_authority="aeat_wallet",
            divergence="match",
        )


@pytest.mark.parametrize(
    ("request_factory", "registration_factory", "resolver"),
    [
        (_seed_request, _seed_registration, resolve_modelo_iva_wallet_seed_access),
        (_override_request, _override_registration, resolve_modelo_iva_wallet_override_access),
    ],
)
def test_access_is_exact_profile_period_scoped_and_requires_commit(
    request_factory,
    registration_factory,
    resolver,
) -> None:
    _definition, registered = registration_factory()
    operation_request = request_factory()
    resolved = resolver(cast(OperationRequest[BaseModel], operation_request), _access_context(registered))

    assert resolved.request.periods == frozenset({_PERIOD.to_period()})
    assert not resolved.request.period_independent
    assert AccessAction.COMMIT in resolved.policy.actions
    with pytest.raises(ProfileAccessRefusedError) as refused:
        resolver(
            cast(OperationRequest[BaseModel], operation_request),
            _access_context(registered, profile_id=_OTHER_PROFILE),
        )
    assert refused.value.reason is AccessDenialCode.PROFILE_MISMATCH


def test_seed_executor_uses_pinned_authority_and_refuses_ungrounded_state(monkeypatch: pytest.MonkeyPatch) -> None:
    events = RecordingEvents()
    operands = _Operands()
    authority = _Authority()
    factory = _Factory()
    seen: list[dict[str, object]] = []
    monkeypatch.setattr(
        "cadrumo.application.modelo.iva_wallet_seed_operation.require_active_bucket_id", lambda: str(_PROFILE)
    )
    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: str(_PROFILE))

    def seed(**kwargs: object) -> object:
        seen.append(kwargs)
        return _seed_state()

    monkeypatch.setattr(
        "cadrumo.application.modelo.iva_wallet_seed_operation.seed_iva_compensation_period_for_bucket", seed
    )
    executor = ModeloIvaWalletSeedExecutor(cast(ModeloIvaWalletSeedPortsFactory, factory))
    context = _executor_context(
        definition_id=MODELO_IVA_WALLET_SEED_OPERATION_DEFINITION_ID,
        events=events,
        operands=operands,
        authority=authority,
    )

    result_ref = asyncio.run(executor.execute(_seed_request(), context))

    assert result_ref == "result-reference"
    assert authority.coordinates == [("303", _PERIOD.filing_year, "4T")]
    assert factory.requested == [str(_PROFILE)]
    assert factory.operations == [authority]
    assert seen[0]["bucket_id"] == str(_PROFILE)
    assert seen[0]["operation"] is authority
    assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
    assert events.phases == [
        f"{MODELO_IVA_WALLET_SEED_OPERATION_DEFINITION_ID}.commit",
        f"{MODELO_IVA_WALLET_SEED_OPERATION_DEFINITION_ID}.result",
    ]
    report = cast(ModeloIvaWalletSeedReport, operands.values[0])
    assert report.projection.amount == "1200.50"
    receipt = OperationTerminalReceipt(
        identity=OperationIdentity(
            operation_id="a" * 64,
            definition_id=MODELO_IVA_WALLET_SEED_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(_PROFILE)),
        ),
        revision=3,
        condition=OperationTerminalCondition.SUCCEEDED,
        effect=OperationEffect.UPDATED,
        settled_at=datetime(1980, 9, 29, 10, 0, tzinfo=UTC),
        result_ref=result_ref,
    )
    assert project_modelo_iva_wallet_seed_result(report, receipt) == report.projection

    events = RecordingEvents()
    operands = _Operands()

    def ungrounded_seed(**_kwargs: object) -> object:
        return _seed_state(amount=Decimal("1200.51"))

    monkeypatch.setattr(
        "cadrumo.application.modelo.iva_wallet_seed_operation.seed_iva_compensation_period_for_bucket",
        ungrounded_seed,
    )
    with pytest.raises(ProfileAccessRefusedError):
        asyncio.run(
            ModeloIvaWalletSeedExecutor(cast(ModeloIvaWalletSeedPortsFactory, factory)).execute(
                _seed_request(),
                _executor_context(
                    definition_id=MODELO_IVA_WALLET_SEED_OPERATION_DEFINITION_ID,
                    events=events,
                    operands=operands,
                    authority=_Authority(),
                ),
            )
        )
    assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
    assert operands.values == []


def test_seed_authority_refusal_precedes_commit_and_duplicate_is_effect_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = RecordingEvents()
    operands = _Operands()
    authority = _Authority(ValueError("unavailable published authority"))
    factory = _Factory()
    monkeypatch.setattr(
        "cadrumo.application.modelo.iva_wallet_seed_operation.require_active_bucket_id", lambda: str(_PROFILE)
    )
    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(
        "cadrumo.application.modelo.iva_wallet_seed_operation.seed_iva_compensation_period_for_bucket",
        lambda **_kwargs: pytest.fail("seed service must not run without pinned source authority"),
    )
    executor = ModeloIvaWalletSeedExecutor(cast(ModeloIvaWalletSeedPortsFactory, factory))
    with pytest.raises(ValueError, match="unavailable published authority"):
        asyncio.run(
            executor.execute(
                _seed_request(),
                _executor_context(
                    definition_id=MODELO_IVA_WALLET_SEED_OPERATION_DEFINITION_ID,
                    events=events,
                    operands=operands,
                    authority=authority,
                ),
            )
        )
    assert events.phases == []
    assert events.effects == []
    assert factory.requested == []

    events = RecordingEvents()
    monkeypatch.setattr(
        "cadrumo.application.modelo.iva_wallet_seed_operation.seed_iva_compensation_period_for_bucket",
        lambda **_kwargs: (_ for _ in ()).throw(
            IvaCompensationSeedConflictError(
                translated_message="application.calculations.iva_compensation.errors.seed_conflict"
            )
        ),
    )
    with pytest.raises(IvaCompensationSeedConflictError):
        asyncio.run(
            ModeloIvaWalletSeedExecutor(cast(ModeloIvaWalletSeedPortsFactory, factory)).execute(
                _seed_request(),
                _executor_context(
                    definition_id=MODELO_IVA_WALLET_SEED_OPERATION_DEFINITION_ID,
                    events=events,
                    operands=_Operands(),
                    authority=_Authority(),
                ),
            )
        )
    assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.NONE]


def test_override_executor_uses_pinned_authority_and_refuses_ungrounded_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = RecordingEvents()
    operands = _Operands()
    authority = _Authority()
    factory = _Factory()
    seen: list[dict[str, object]] = []
    monkeypatch.setattr(
        "cadrumo.application.modelo.iva_wallet_override_operation.require_active_bucket_id", lambda: str(_PROFILE)
    )
    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: str(_PROFILE))

    def record(**kwargs: object) -> object:
        seen.append(kwargs)
        return _override_decision()

    monkeypatch.setattr(
        "cadrumo.application.modelo.iva_wallet_override_operation.record_iva_compensation_override_for_bucket",
        record,
    )
    executor = ModeloIvaWalletOverrideExecutor(cast(ModeloIvaWalletSeedPortsFactory, factory))
    context = _executor_context(
        definition_id=MODELO_IVA_WALLET_OVERRIDE_OPERATION_DEFINITION_ID,
        events=events,
        operands=operands,
        authority=authority,
    )

    result_ref = asyncio.run(executor.execute(_override_request(), context))

    assert result_ref == "result-reference"
    assert authority.coordinates == [("303", _PERIOD.filing_year, "4T")]
    assert factory.requested == [str(_PROFILE)]
    assert factory.operations == [authority]
    assert seen[0]["bucket_id"] == str(_PROFILE)
    assert seen[0]["operation"] is authority
    assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
    assert events.phases == [
        f"{MODELO_IVA_WALLET_OVERRIDE_OPERATION_DEFINITION_ID}.commit",
        f"{MODELO_IVA_WALLET_OVERRIDE_OPERATION_DEFINITION_ID}.result",
    ]
    report = cast(ModeloIvaWalletOverrideReport, operands.values[0])
    assert report.projection.amount == "1200.50"
    receipt = OperationTerminalReceipt(
        identity=OperationIdentity(
            operation_id="a" * 64,
            definition_id=MODELO_IVA_WALLET_OVERRIDE_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(_PROFILE)),
        ),
        revision=3,
        condition=OperationTerminalCondition.SUCCEEDED,
        effect=OperationEffect.UPDATED,
        settled_at=datetime(1980, 9, 29, 10, 0, tzinfo=UTC),
        result_ref=result_ref,
    )
    assert project_modelo_iva_wallet_override_result(report, receipt) == report.projection

    events = RecordingEvents()
    operands = _Operands()
    monkeypatch.setattr(
        "cadrumo.application.modelo.iva_wallet_override_operation.record_iva_compensation_override_for_bucket",
        lambda **_kwargs: _override_decision(authority="aeat_wallet"),
    )
    with pytest.raises(ProfileAccessRefusedError):
        asyncio.run(
            ModeloIvaWalletOverrideExecutor(cast(ModeloIvaWalletSeedPortsFactory, factory)).execute(
                _override_request(),
                _executor_context(
                    definition_id=MODELO_IVA_WALLET_OVERRIDE_OPERATION_DEFINITION_ID,
                    events=events,
                    operands=operands,
                    authority=_Authority(),
                ),
            )
        )
    assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
    assert operands.values == []


class _OneDefinitionRegistry:
    def __init__(self, definition: object) -> None:
        self._definition = definition

    def lookup(self, definition_id: str) -> object:
        assert definition_id == MODELO_IVA_WALLET_OVERRIDE_OPERATION_DEFINITION_ID
        return self._definition


def test_a_refused_override_keeps_the_sentence_that_says_why() -> None:
    # A frontend shows a refusal's served words; without a stored detail it can
    # only say that the reason could not be read.
    definition, _registration = _override_registration()
    refusal = ModeloIvaWalletOverrideSealedError(
        translated_message="application.modelo.iva_wallet.override_sealed_blocked",
        context={
            "filing_year": _PERIOD.filing_year,
            "period": _PERIOD.code,
            "blocking_work_unit_id": "a" * 24,
            "blocking_calculation_revision_id": "b" * 64,
            "blocking_filing_year": _PERIOD.filing_year,
            "blocking_period": _PERIOD.code,
        },
        precondition_verdict=unit_status_verdict("iva_wallet_override_sealed", "a" * 24),
    )
    operands = _Operands()

    stored = asyncio.run(
        _stored_error_detail(
            cast(OperationRegistry, _OneDefinitionRegistry(definition)),
            MODELO_IVA_WALLET_OVERRIDE_OPERATION_DEFINITION_ID,
            cast(OperationSecureReferenceStore, operands),
            refusal,
            effect=OperationEffect.NONE,
            written_at=datetime(_PERIOD.filing_year, 7, 1, tzinfo=UTC),
        )
    )

    assert definition.public_error_detail is True
    assert stored is not None
    (detail,) = operands.values
    assert isinstance(detail, OperationErrorDetailV1)
    assert detail.error_code == "REFUSED_MODELO_IVA_WALLET_OVERRIDE_SEALED"
    assert detail.refusal_words is not None
    assert detail.refusal_words_language is not None
    assert detail.refusal_words == tr(
        "application.modelo.iva_wallet.override_sealed_blocked",
        locale=detail.refusal_words_language.value,
        blocking_period=_PERIOD.code,
        blocking_filing_year=str(_PERIOD.filing_year),
    )
