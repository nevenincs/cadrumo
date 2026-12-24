"""Bounded automation modelo reads keep exact values and closed readiness causes."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel

from cadrumo.application.ledger.preflight import LedgerPreflightIssue, LedgerPreflightIssueReason
from cadrumo.application.modelo import typed_query_operation as subject
from cadrumo.application.modelo.query_read_contracts import ModeloQueryReadPorts, ModeloReadinessOperationRequest
from cadrumo.application.modelo.typed_binding_validation import validate_typed_binding_value
from cadrumo.application.modelo.typed_query_contracts import (
    ModeloBindingsResolveTypedProjection,
    ModeloBindingValueContractUnsupportedError,
    ModeloBindingValueInvalidError,
    ModeloReadinessSummaryProjection,
)
from cadrumo.application.modelo.typed_query_operation import (
    build_modelo_bindings_resolve_typed_definition,
    build_modelo_bindings_resolve_typed_registration,
    build_modelo_readiness_summary_definition,
    build_modelo_readiness_summary_registration,
)
from cadrumo.application.operations.access_resolution import OperationAccessContext, resolve_operation_access
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.public_period import PublicPeriod
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.state_projection_models import ModeloProfileRefusalCause, ProjectionModeloReadiness
from cadrumo.core.aggregation import BindingTypedEnumKind
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.operations import OperationFrontendProjection, profile_operation_subject
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.binding_value_contract import (
    BindingDataType,
    BindingValueChannel,
    BindingValueContract,
)
from cadrumo.domain.calculations.registry.schema_base import CasillaDataType
from cadrumo.domain.calculations.registry.schema_surfaces import CasillaConstraints
from cadrumo_client.contracts.access_vocabulary import AccessAction, Availability

from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope, revision_serving_period

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]
_YEAR = filing_year_envelope().horizon

_PROFILE = UUID("11111111-1111-4111-8111-111111111111")


def _unused_ports(*, bucket_id: str, operation: PinnedAuthorityOperation) -> ModeloQueryReadPorts:
    raise AssertionError(f"unexpected ports construction for {bucket_id}")


def test_typed_query_schemas_bind_and_human_projections_stay_separate() -> None:
    typed = build_modelo_bindings_resolve_typed_definition(_unused_ports)
    readiness = build_modelo_readiness_summary_definition(_unused_ports)
    assert build_modelo_bindings_resolve_typed_registration(typed).contract.definition_id == typed.definition_id
    assert build_modelo_readiness_summary_registration(readiness).contract.definition_id == readiness.definition_id
    assert typed.result_type is ModeloBindingsResolveTypedProjection
    assert readiness.result_type is ModeloReadinessSummaryProjection
    assert typed.capabilities.sensitive_input.value == "secure_reference"


def test_typed_binding_value_preserves_accepted_exact_input_and_rejects_invalid_without_echo() -> None:
    with bundled_indexed_authority().operation() as operation:
        snapshot = operation.snapshot("303", filing_year=_YEAR, period="1T")
        binding = next(row for row in snapshot.revision.bindings if row.value.channel is BindingValueChannel.DECIMAL)
        value = validate_typed_binding_value(
            binding, "0.75", snapshot, operation=operation, effective_date=date(_YEAR, 3, 31)
        )
        assert value.binding_id == binding.id
        assert value.value == "0.75"
        assert value.channel is BindingValueChannel.DECIMAL
        rejected = "not-a-decimal-secret-value"
        with pytest.raises(ModeloBindingValueInvalidError) as raised:
            validate_typed_binding_value(
                binding, rejected, snapshot, operation=operation, effective_date=date(_YEAR, 3, 31)
            )
        assert rejected not in str(raised.value)
        with pytest.raises(ModeloBindingValueInvalidError):
            validate_typed_binding_value(
                binding, "84.500", snapshot, operation=operation, effective_date=date(_YEAR, 3, 31)
            )


def test_missing_official_text_grammar_refuses_without_treating_arbitrary_text_as_typed() -> None:
    with bundled_indexed_authority().operation() as operation:
        snapshot = operation.snapshot("303", filing_year=_YEAR, period="1T")
        binding = snapshot.revision.bindings[0].model_copy(
            update={
                "id": "synthetic-unbound-text",
                "value": BindingValueContract(data_type=BindingDataType.TEXT, channel=BindingValueChannel.TEXT),
            }
        )
        rejected = "free-form-private-value"
        with pytest.raises(ModeloBindingValueContractUnsupportedError) as raised:
            validate_typed_binding_value(
                binding, rejected, snapshot, operation=operation, effective_date=date(_YEAR, 3, 31)
            )
        assert rejected not in str(raised.value)


def test_declared_enum_rejects_outside_member_even_when_target_text_pattern_accepts_it() -> None:
    with bundled_indexed_authority().operation() as operation:
        snapshot = operation.snapshot("303", filing_year=_YEAR, period="1T")
        binding_id = "synthetic-censo-event"
        binding = snapshot.revision.bindings[0].model_copy(
            update={
                "id": binding_id,
                "value": BindingValueContract(
                    data_type=BindingDataType.ENUM,
                    channel=BindingValueChannel.ENUM,
                    typed_enum=BindingTypedEnumKind.CENSO_EVENT_KIND,
                ),
            }
        )
        target = snapshot.revision.casillas[0].model_copy(
            update={
                "binding": binding_id,
                "data_type": CasillaDataType.TEXT,
                "constraints": CasillaConstraints.model_construct(pattern="^[a-z]+$", legal_refs=(), source_refs=()),
            }
        )
        revision = snapshot.revision.model_copy(update={"casillas": (target,)})
        selected = snapshot.model_copy(update={"revision": revision})
        accepted = validate_typed_binding_value(
            binding, "alta", selected, operation=operation, effective_date=date(_YEAR, 3, 31)
        )
        assert accepted.value == "alta"
        rejected = "rogue"
        assert target.constraints is not None
        assert target.constraints.violates_text(rejected) is None
        with pytest.raises(ModeloBindingValueInvalidError):
            validate_typed_binding_value(
                binding, rejected, selected, operation=operation, effective_date=date(_YEAR, 3, 31)
            )


def test_readiness_summary_preserves_axes_and_typed_cause_without_diagnostic_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    period = Period.from_year_and_code(_YEAR, "1T")
    raw = ProjectionModeloReadiness(
        profile_id=str(_PROFILE),
        modelo="303",
        revision_id=str(revision_serving_period("303", _YEAR, "1T").id),
        filing_year=_YEAR,
        period=period,
        profile_ready=False,
        per_operation_requirements_assessed=True,
        profile_refusal="private applicability prose",
        profile_refusal_cause=ModeloProfileRefusalCause.NOT_APPLICABLE,
        registry_ready=True,
        binding_ready=True,
        ledger_preflight_required=True,
        ledger_ready=False,
        ledger_period=period,
        ledger_checked_transaction_count=1,
        ledger_issues=(
            LedgerPreflightIssue(
                transaction_id="a" * 64,
                reason=LedgerPreflightIssueReason.UNSUPPORTED_PERIOD,
                detail="private arbitrary diagnostic",
            ),
        ),
        ready=False,
    )
    monkeypatch.setattr(subject, "read_modelo_readiness", lambda *args, **kwargs: raw)
    request = ModeloReadinessOperationRequest(
        profile_id=_PROFILE,
        modelo="303",
        filing_year=_YEAR,
        period=PublicPeriod.from_period(period),
        language=OutputLanguage.ES,
    )
    with bundled_indexed_authority().operation() as operation:
        summary = subject.readiness_summary(request, _unused_ports, operation)
    assert summary.profile_refusal_cause is ModeloProfileRefusalCause.NOT_APPLICABLE
    assert summary.ledger_checked_transaction_count == 1
    assert summary.ledger_issues[0].reason is LedgerPreflightIssueReason.UNSUPPORTED_PERIOD
    public = summary.model_dump_json()
    assert "private applicability prose" not in public
    assert "private arbitrary diagnostic" not in public
    assert "detail" not in public


@pytest.mark.parametrize("action", [AccessAction.SUBMIT, AccessAction.OBSERVE, AccessAction.RESULT])
def test_every_frontend_resolves_the_typed_readiness_summary_to_the_same_access(action: AccessAction) -> None:
    definition = build_modelo_readiness_summary_definition(_unused_ports)
    registration = build_modelo_readiness_summary_registration(definition)
    registry = OperationRegistry(definitions=(definition,), public_registrations=(registration,))
    period = Period.from_year_and_code(_YEAR, "1T")
    request = OperationRequest[BaseModel](
        definition_id=definition.definition_id,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=ModeloReadinessOperationRequest(
            profile_id=_PROFILE,
            modelo="303",
            filing_year=_YEAR,
            period=PublicPeriod.from_period(period),
            language=OutputLanguage.ES,
        ),
    )
    with bundled_indexed_authority().operation() as operation:
        context = OperationAccessContext(
            profile_id=_PROFILE,
            destination_id=uuid4(),
            action=action,
            frontend=OperationFrontendProjection.CLI,
            contract=registration.contract,
            published_authority=Availability.AVAILABLE,
            authority_operation=operation,
        )
        on_cli = resolve_operation_access(registry=registry, request=request, context=context)

        assert on_cli.request.periods == frozenset({period})
        assert AccessAction.COMMIT not in on_cli.policy.actions
        for frontend in OperationFrontendProjection:
            on_frontend = resolve_operation_access(
                registry=registry, request=request, context=replace(context, frontend=frontend)
            )
            assert on_frontend.policy == on_cli.policy, frontend
            assert on_frontend.request == on_cli.request.model_copy(update={"frontend": frontend}), frontend
