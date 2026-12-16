"""Contract tests for exact-profile IVA-wallet seed and override operations."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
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

from ....core.hashing import sha256_hex
from ....core.i18n.render import tr
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.schema_references import RegistryAuthorityGrade
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...operations.access_resolution import OperationAccessContext
from ...operations.capabilities import OperationRequestStoragePolicy, OperationSensitiveInputPolicy
from ...operations.error_detail import OperationErrorDetailV1
from ...operations.event_replay import OperationEventCursor
from ...operations.models import OperationId, OperationIdentity, OperationRequest, OperationTerminalReceipt
from ...operations.owner import OperationExecutorContext
from ...operations.persistence.journal import (
    OperationJournal,
    OperationLeaseRepository,
    OperationPersistedSnapshot,
    serialize_operation_operand,
)
from ...operations.persistence.leases import (
    OperationLeaseDisposition,
    OperationLeaseObservation,
    OperationLeaseResult,
    OperationOwnerLease,
)
from ...operations.persistence.replay import OperationReplayLimit, OperationReplayPage
from ...operations.public_period import PublicPeriod
from ...operations.registry import OperationPublicDefinitionRegistrationV1, OperationRegistry
from ...operations.supervisor import OperationSupervisor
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
def _pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    """Hold the authority the runtime holds, so code that reads a form fact has it."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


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
    """Record the snapshot coordinates; answer governed-fact reads from ``source`` when one is held."""

    def __init__(self, error: Exception | None = None, *, source: PinnedAuthorityOperation | None = None) -> None:
        self.error = error
        self.source = source
        self.coordinates: list[tuple[str, int, str]] = []

    def __getattr__(self, name: str) -> object:
        if self.source is None:
            raise AttributeError(name)
        return getattr(self.source, name)

    def reachable_authority_grade(self, modelo: str, *, filing_year: int, period: str) -> RegistryAuthorityGrade:
        return RegistryAuthorityGrade.CALCULATION

    def snapshot(self, modelo: str, *, filing_year: int, period: str, grade: RegistryAuthorityGrade) -> None:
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


def test_seed_executor_uses_pinned_authority_and_refuses_ungrounded_state(
    monkeypatch: pytest.MonkeyPatch, _pinned_authority: PinnedAuthorityOperation
) -> None:
    events = RecordingEvents()
    operands = _Operands()
    authority = _Authority(source=_pinned_authority)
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


class _SettlementPersistence:
    """Keep the one invocation's journal, lease and serialized operands in memory."""

    def __init__(self) -> None:
        self.snapshot: OperationPersistedSnapshot | None = None
        self.lease: OperationOwnerLease | None = None
        self.operands: dict[str, bytes] = {}

    async def put(self, operand: BaseModel, *, written_at: datetime) -> str:
        assert written_at.tzinfo is not None
        payload = serialize_operation_operand(operand)
        reference = sha256_hex(payload)
        self.operands[reference] = payload
        return reference

    async def resolve[OperandT: BaseModel](self, reference: str, operand_type: type[OperandT]) -> OperandT:
        return operand_type.model_validate_json(self.operands[reference], strict=True)

    async def acquire(self, candidate: OperationOwnerLease, *, observed_at: datetime) -> OperationLeaseResult:
        assert self.lease is None
        self.lease = candidate
        return OperationLeaseResult(
            scope_ref=candidate.scope_ref,
            operation_id=candidate.operation_id,
            disposition=OperationLeaseDisposition.ACQUIRED,
            observed_at=observed_at,
            current=candidate,
        )

    async def inspect(
        self, scope_ref: str, operation_id: OperationId, *, observed_at: datetime
    ) -> OperationLeaseObservation:
        assert self.lease is not None and self.lease.operation_id == operation_id
        return OperationLeaseObservation(
            scope_ref=scope_ref,
            operation_id=operation_id,
            disposition=self.lease.observation_at(observed_at),
            observed_at=observed_at,
            current=self.lease,
        )

    async def load(self, operation_id: OperationId) -> OperationPersistedSnapshot:
        assert self.snapshot is not None and self.snapshot.operation_id == operation_id
        return self.snapshot

    async def create(self, snapshot: OperationPersistedSnapshot, *, lease: OperationOwnerLease) -> OperationId:
        assert self.snapshot is None and self.lease == lease
        self.snapshot = snapshot
        return snapshot.operation_id

    async def commit(
        self, snapshot: OperationPersistedSnapshot, *, expected_revision: int, lease: OperationOwnerLease
    ) -> None:
        current = await self.load(snapshot.operation_id)
        assert current.revision == expected_revision and self.lease == lease
        self.snapshot = snapshot

    async def commit_settlement(
        self, snapshot: OperationPersistedSnapshot, *, expected_revision: int, lease: OperationOwnerLease
    ) -> None:
        await self.commit(snapshot, expected_revision=expected_revision, lease=lease)
        self.lease = None

    async def read_after(
        self, operation_id: OperationId, cursor: OperationEventCursor, *, limit: OperationReplayLimit
    ) -> OperationReplayPage:
        pytest.fail("the settlement test does not replay events")


@pytest.mark.asyncio
async def test_a_refused_override_keeps_the_sentence_that_says_why(
    monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    # A frontend shows a refusal's served words; without a stored detail it can
    # only say that the reason could not be read.
    definition = build_modelo_iva_wallet_override_definition(cast(ModeloIvaWalletSeedPortsFactory, _Factory()))
    registration = build_modelo_iva_wallet_override_registration(definition)
    redaction_key = "access_token"
    canary = "synthetic-settlement-value"
    refusal = ModeloIvaWalletOverrideSealedError(
        translated_message="application.modelo.iva_wallet.override_sealed_blocked",
        context={
            "filing_year": _PERIOD.filing_year,
            "period": _PERIOD.code,
            "blocking_work_unit_id": "a" * 24,
            "blocking_calculation_revision_id": "b" * 64,
            "blocking_filing_year": _PERIOD.filing_year,
            "blocking_period": _PERIOD.code,
            redaction_key: canary,
        },
        precondition_verdict=unit_status_verdict("iva_wallet_override_sealed", "a" * 24),
    )
    monkeypatch.setattr(
        "cadrumo.application.modelo.iva_wallet_override_operation.require_active_bucket_id", lambda: str(_PROFILE)
    )
    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: str(_PROFILE))

    def refuse_override(**_kwargs: object) -> object:
        raise refusal

    monkeypatch.setattr(
        "cadrumo.application.modelo.iva_wallet_override_operation.record_iva_compensation_override_for_bucket",
        refuse_override,
    )
    persistence = _SettlementPersistence()
    now = datetime(_PERIOD.filing_year, 7, 1, tzinfo=UTC)
    supervisor = OperationSupervisor(
        registry=OperationRegistry(definitions=(definition,), public_registrations=(registration,)),
        authority_operation=operation,
        journal=cast(OperationJournal, persistence),
        event_stream=persistence,
        leases=cast(OperationLeaseRepository, persistence),
        operands=persistence,
        owner_id="1" * 64,
        lease_token_factory=lambda: "2" * 64,
        clock=lambda: now,
        lease_duration=timedelta(minutes=1),
    )
    request = _override_request()
    operation_id = await supervisor.submit(request)
    await supervisor.start(operation_id)
    await supervisor.settled(operation_id)
    terminal = await supervisor.inspect(operation_id)

    assert definition.public_error_detail is True
    receipt = terminal.terminal_receipt
    assert receipt is not None
    assert receipt.condition is OperationTerminalCondition.REFUSED
    assert receipt.effect is OperationEffect.NONE
    assert receipt.refusal_ref == "REFUSED_MODELO_IVA_WALLET_OVERRIDE_SEALED"
    assert receipt.result_ref is None
    assert receipt.error_detail_ref is not None
    detail = await persistence.resolve(receipt.error_detail_ref, OperationErrorDetailV1)
    assert detail.error_code == receipt.refusal_ref
    assert detail.precondition_verdict() is not None
    assert detail.context_mapping()[redaction_key] == "<redacted>"
    stored_detail = persistence.operands[receipt.error_detail_ref].decode("utf-8")
    assert canary not in stored_detail
    assert request.payload.amount not in stored_detail
    assert request.payload.reason not in stored_detail
    assert request.payload.evidence_locator not in stored_detail
    assert detail.refusal_words is not None
    assert detail.refusal_words_language is not None
    assert detail.refusal_words == tr(
        "application.modelo.iva_wallet.override_sealed_blocked",
        locale=detail.refusal_words_language.value,
        blocking_period=_PERIOD.code,
        blocking_filing_year=str(_PERIOD.filing_year),
    )
