"""Conformance over every enrolled modelo lifecycle operation.

The denominator here is DERIVED from the definitions module, never listed. A
hand-maintained list of enrolments to check cannot report the enrolment nobody
added to it, so a seventh operation landing tomorrow is covered by every
assertion below without anyone remembering to extend this file.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from datetime import UTC, datetime
from typing import Annotated, Any

import pytest
from pydantic import BaseModel, Field, ValidationError

from cadrumo.application.modelo.work_calculation_contracts import (
    ModeloWorkCalculatePublicResultV3,
    ModeloWorkCalculateRequest,
)

from ....core.models import STRICT_FROZEN_CONFIG
from ....core.operations import OperationDurability, OperationEffect, OperationLifecycle
from ...operations.capabilities import OperationRequestStoragePolicy, OperationSensitiveInputPolicy
from ...operations.models import CredentialFreeOperationRequest, OperationIdentity, OperationRequest
from ...operations.operation_definition import OperationDefinition, OperationExecutorFactory
from ...operations.persistence.journal import OperationPersistedSnapshot
from ...operations.person_act_declaration import OperationPersonAct
from ...operations.registry import (
    OperationPublicDefinitionRegistrationV1,
    OperationRegistry,
    OperationSchemaBindingV1,
)
from ...operations.supervisor import OperationSupervisor
from .. import calculation_operation, edit_operation, export_operation, operation_shared
from .. import operation_definitions as definitions_module

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

#: Arguments every enrolment factory may ask for. A factory that needs
#: something absent here fails loudly rather than being skipped.
_FACTORY_ARGUMENTS: dict[str, Any] = {
    "actor": "operator",
    "profile_resolver": lambda operation: None,
    "command_builder": lambda revision, path: None,
    "operator_scope_ports": object(),
    "work_lifecycle_ports_factory": lambda: None,
    "verification_repository_bundle_factory": lambda bucket_id, *, operation: None,
    "certificate_secret_backend_factory": lambda: None,
    "filing_action_ports_factory": lambda **_: None,
    "export_ports_factory": lambda **_: None,
    "amendment_action_ports_factory": lambda **_: None,
    "calculation_action_ports_factory": lambda **_: None,
    "attachment_store_factory": lambda _bucket_id: None,
    "receipt_repository_factory": lambda **_: None,
    "prerequisite_observer": None,
    "signing_keypair_capability_factory": lambda **_: None,
    "calculation_summary_pdf_writer": lambda _request, /, **_: b"",
    "execution_caller_reader": None,
}

#: The application authority each enrolment is allowed to supervise, by factory.
#:
#: Named per enrolment rather than as one flat set so the table says WHICH
#: authority each supervisor reaches, not merely that it reaches some authority.
#: An enrolment whose request carries an artefact choice reaches one authority per
#: artefact: the export enrolment publishes the AEAT-compatible filing file
#: through one and the local calculation report through another, and both must be
#: named here for it to pass.
_ENROLMENT_AUTHORITIES: dict[str, frozenset[str]] = {
    "build_modelo_edit_apply_definition": frozenset({"apply_modelo_edit"}),
    "build_modelo_export_definition": frozenset({"export_modelo_revision", "export_modelo_calculation_report"}),
    "build_modelo_work_amend_definition": frozenset({"amend_modelo_revision"}),
    "build_modelo_work_calculate_definition": frozenset({"calculate_modelo_work_revision"}),
    "build_modelo_work_discard_definition": frozenset({"discard_work_unit"}),
    "build_modelo_work_file_definition": frozenset({"file_modelo_revision"}),
    "build_modelo_work_rename_definition": frozenset({"rename_work_unit"}),
    "build_modelo_work_verify_definition": frozenset({"verify_modelo_revision_with_preconditions"}),
}

_KNOWN_AUTHORITIES = frozenset().union(*_ENROLMENT_AUTHORITIES.values())

_M303_CLOCK = datetime(1980, 4, 1, 10, tzinfo=UTC)


class _LegacyCalculateRequestV1(CredentialFreeOperationRequest):
    """The prior journal-safe request shape used by a pending v1 invocation."""

    model_config = STRICT_FROZEN_CONFIG

    work_unit_id: str
    actor: str


class _LegacyCalculateExecutor:
    """Unreachable historical executor used only to reproduce its public contract."""

    async def execute(self, request: OperationRequest[_LegacyCalculateRequestV1], context: object) -> str | None:
        del request, context
        return None


class _SupersededOrdinaryM303EvidenceRequestV1(BaseModel):
    """The nested ordinary evidence shape a pending v2 invocation carries."""

    model_config = STRICT_FROZEN_CONFIG

    joint_return_elected: bool
    annual_volume_nonzero: bool
    m303_exonerado_390_attachment_id: str
    m303_exonerado_390_sha256: str


class _SupersededCalculateRequestV2(BaseModel):
    """The secure request shape used by a pending v2 invocation."""

    model_config = STRICT_FROZEN_CONFIG

    work_unit_id: str
    actor: str
    ordinary_m303_filing_evidence: _SupersededOrdinaryM303EvidenceRequestV1 | None = None


class _SupersededCalculateExecutorV2:
    """Unreachable historical executor used only to reproduce the v2 public contract."""

    async def execute(self, request: OperationRequest[_SupersededCalculateRequestV2], context: object) -> str | None:
        del request, context
        return None


class _HistoricalCalculatePublicResultV1(BaseModel):
    """The exact former three-field result schema, owned only by replay tests."""

    model_config = STRICT_FROZEN_CONFIG

    result_version: int = 1
    work_unit_id: Annotated[str, Field(min_length=1, max_length=128, pattern=r"\S")]
    calculation_revision_id: Annotated[str, Field(min_length=1, max_length=128)]


def _definition_factories() -> dict[str, Any]:
    """Return every enrolment factory this module exports."""
    factories = {
        name: value
        for module in (definitions_module, calculation_operation, edit_operation, export_operation)
        for name, value in vars(module).items()
        if name.startswith("build_")
        and name.endswith("_definition")
        and getattr(value, "__module__", None) == module.__name__
    }
    if not factories:
        pytest.fail("no enrolment factory is exported; the conformance denominator would be empty")
    return factories


def _build(factory: Any) -> OperationDefinition:
    """Invoke one factory with only the arguments it declares."""
    parameters = inspect.signature(factory).parameters
    missing = [name for name in parameters if name not in _FACTORY_ARGUMENTS]
    if missing:
        pytest.fail(f"{factory.__name__} needs arguments this conformance suite cannot supply: {missing}")
    built = factory(**{name: _FACTORY_ARGUMENTS[name] for name in parameters})
    assert isinstance(built, OperationDefinition)
    return built


def _definitions() -> dict[str, OperationDefinition]:
    return {name: _build(factory) for name, factory in _definition_factories().items()}


def test_the_denominator_covers_every_declared_definition_id() -> None:
    """Every declared operation id has an enrolment, and every enrolment an id."""
    declared = {
        getattr(operation_shared, name) for name in vars(operation_shared) if name.endswith("_OPERATION_DEFINITION_ID")
    }
    enrolled = {definition.definition_id for definition in _definitions().values()}

    assert declared, "no operation id is declared"
    assert declared == enrolled, f"declared and enrolled ids diverge: {declared ^ enrolled}"


def test_no_two_enrolments_redeclare_one_subject() -> None:
    """An id or a schema id claimed twice would make one enrolment unreachable."""
    definitions = list(_definitions().values())
    ids = [definition.definition_id for definition in definitions]

    assert len(set(ids)) == len(ids), f"duplicate definition ids: {ids}"

    registrations = [
        getattr(definitions_module, name)(definition)
        for name, definition in (
            (factory_name.replace("_definition", "_registration"), definition)
            for factory_name, definition in _definitions().items()
        )
        if hasattr(definitions_module, name)
    ]
    schema_ids = [binding.identity.schema_id for reg in registrations for binding in reg.schema_bindings]

    assert len(set(schema_ids)) == len(schema_ids), f"duplicate schema ids: {schema_ids}"


@pytest.mark.parametrize("factory_name", sorted(_definition_factories()))
def test_each_enrolment_is_recorded_and_stores_its_request_safely(factory_name: str) -> None:
    """Lifecycle work is durable; financial batches stay outside their amount-free requests."""
    definition = _build(_definition_factories()[factory_name])

    assert definition.capabilities.durability is OperationDurability.RECORDED
    if definition.definition_id in {
        operation_shared.MODELO_WORK_AMEND_OPERATION_DEFINITION_ID,
        operation_shared.MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
    }:
        assert definition.capabilities.request_storage is OperationRequestStoragePolicy.SECURE_REFERENCE
        assert definition.capabilities.sensitive_input is OperationSensitiveInputPolicy.SECURE_REFERENCE
        assert not issubclass(definition.request_type, CredentialFreeOperationRequest)
        return
    assert definition.capabilities.request_storage is OperationRequestStoragePolicy.CREDENTIAL_FREE_JOURNAL
    assert issubclass(definition.request_type, CredentialFreeOperationRequest)


def test_calculate_request_requires_the_joint_return_election_and_preserves_explicit_false() -> None:
    """A missing election cannot be mistaken for a genuine false one; the attestation pair is optional."""
    values = {
        "work_unit_id": "a" * 64,
        "actor": "operator",
        "ordinary_m303_filing_evidence": {"joint_return_elected": False},
    }

    request = ModeloWorkCalculateRequest.model_validate(values)

    evidence = request.ordinary_m303_filing_evidence
    assert evidence is not None
    assert evidence.joint_return_elected is False
    assert (evidence.m303_exonerado_390_attachment_id, evidence.m303_exonerado_390_sha256) == (None, None)
    invalid = request.model_dump(mode="python")
    del invalid["ordinary_m303_filing_evidence"]["joint_return_elected"]
    with pytest.raises(ValidationError):
        ModeloWorkCalculateRequest.model_validate(invalid)


def test_calculate_request_no_longer_accepts_an_annual_volume_answer() -> None:
    """The ordinary path never prints the art. 121 answer, so a request carrying one is refused, not ignored."""
    with pytest.raises(ValidationError, match="annual_volume_nonzero"):
        ModeloWorkCalculateRequest.model_validate(
            {
                "work_unit_id": "a" * 64,
                "actor": "operator",
                "ordinary_m303_filing_evidence": {"joint_return_elected": False, "annual_volume_nonzero": False},
            }
        )


def test_calculate_request_v4_and_result_v2_bind_the_full_writer_contract() -> None:
    """The full input and writer-returned projection cannot replay as earlier schemas."""
    definition = _build(calculation_operation.build_modelo_work_calculate_definition)
    registration = calculation_operation.build_modelo_work_calculate_registration(definition)

    request_schema = registration.contract.request_schema
    assert request_schema.schema_id == "modelo.work.calculate.request"
    assert request_schema.schema_version == 4
    result_schema = registration.contract.result_schema
    assert result_schema is not None
    assert result_schema.schema_id == "modelo.work.calculate.result"
    assert result_schema.schema_version == 3
    assert definition.result_type is ModeloWorkCalculatePublicResultV3


def _pending_superseded_invocation(
    *,
    request_type: type[BaseModel],
    executor_type: type[Any],
    schema_version: int,
    request_storage: OperationRequestStoragePolicy,
    credential_free_request_json: str | None,
) -> tuple[OperationSupervisor, OperationPersistedSnapshot]:
    """Pin one invocation to a superseded calculate contract under the current supervisor."""
    current = _build(calculation_operation.build_modelo_work_calculate_definition)
    current_registration = calculation_operation.build_modelo_work_calculate_registration(current)
    legacy_definition = OperationDefinition(
        person_act=OperationPersonAct.NONE,
        definition_id=current.definition_id,
        request_type=request_type,
        subject_reference=current.subject_reference,
        result_type=_HistoricalCalculatePublicResultV1,
        executor_factory=OperationExecutorFactory(
            request_type=request_type,
            executor_type=executor_type,
            build=executor_type,
        ),
        phase_codes=current.phase_codes,
        interaction_kinds=current.interaction_kinds,
        capabilities=current.capabilities.model_copy(
            update={
                "request_storage": request_storage,
                "sensitive_input": (
                    OperationSensitiveInputPolicy.NONE
                    if request_storage is OperationRequestStoragePolicy.CREDENTIAL_FREE_JOURNAL
                    else OperationSensitiveInputPolicy.SECURE_REFERENCE
                ),
            }
        ),
        reconciliation_policy=current.reconciliation_policy,
    )
    legacy_registration = OperationPublicDefinitionRegistrationV1.compose(
        definition=legacy_definition,
        request_schema=OperationSchemaBindingV1.bind(
            schema_id="modelo.work.calculate.request",
            schema_version=schema_version,
            model_type=request_type,
        ),
        result_schema=OperationSchemaBindingV1.bind(
            schema_id="modelo.work.calculate.result",
            schema_version=1,
            model_type=_HistoricalCalculatePublicResultV1,
        ),
        workspace_refresh_target_schema=next(
            binding
            for binding in current_registration.schema_bindings
            if binding.identity.schema_id.endswith(".workspace_refresh_target")
        ),
        workspace_refresh_adapter=operation_shared.resolve_modelo_work_unit_refresh_target,
    )
    supervisor = OperationSupervisor.__new__(OperationSupervisor)
    supervisor.registry = OperationRegistry(
        definitions=(current,),
        public_registrations=(current_registration,),
    )
    pending = OperationPersistedSnapshot(
        identity=OperationIdentity(
            operation_id="a" * 64,
            definition_id=current.definition_id,
            subject_ref="b" * 64,
        ),
        definition_contract_digest=legacy_registration.contract.definition_contract_digest,
        request_storage=request_storage,
        request_reference="c" * 64,
        credential_free_request_json=credential_free_request_json,
        revision=0,
        lifecycle=OperationLifecycle.CREATED,
        started_at=_M303_CLOCK,
        updated_at=_M303_CLOCK,
        execution_deadline=None,
        cleanup_deadline=None,
        cancellation_requested_at=None,
        cancellation_acknowledged_at=None,
        cancellation_deferred=False,
    )
    return supervisor, pending


def test_current_calculate_contract_refuses_a_pending_v1_invocation() -> None:
    """A recorded v1 request cannot resume under the current calculation contract."""
    supervisor, pending = _pending_superseded_invocation(
        request_type=_LegacyCalculateRequestV1,
        executor_type=_LegacyCalculateExecutor,
        schema_version=1,
        request_storage=OperationRequestStoragePolicy.CREDENTIAL_FREE_JOURNAL,
        credential_free_request_json=_LegacyCalculateRequestV1(
            work_unit_id="b" * 64, actor="operator"
        ).model_dump_json(),
    )

    with pytest.raises(ValueError, match="definition contract no longer reproduces"):
        supervisor._require_pinned_definition(pending)


def test_current_calculate_contract_refuses_a_pending_v2_invocation_carrying_the_annual_volume_answer() -> None:
    """A secure v2 request asked every period for the annual-volume answer and the attestation; it is refused."""
    supervisor, pending = _pending_superseded_invocation(
        request_type=_SupersededCalculateRequestV2,
        executor_type=_SupersededCalculateExecutorV2,
        schema_version=2,
        request_storage=OperationRequestStoragePolicy.SECURE_REFERENCE,
        credential_free_request_json=None,
    )

    with pytest.raises(ValueError, match="definition contract no longer reproduces"):
        supervisor._require_pinned_definition(pending)


@pytest.mark.parametrize("factory_name", sorted(_definition_factories()))
def test_each_enrolment_admits_an_uncertain_outcome(factory_name: str) -> None:
    """An interrupted lifecycle write must be reportable as unknown."""
    definition = _build(_definition_factories()[factory_name])

    assert OperationEffect.UNKNOWN in definition.capabilities.permitted_effects


@pytest.mark.parametrize("factory_name", sorted(_definition_factories()))
def test_each_executor_delegates_to_the_authorities_declared_for_it(factory_name: str) -> None:
    """Every enrolment supervises the authorities named for it and no others."""
    definition = _build(_definition_factories()[factory_name])
    source = inspect.getsource(definition.executor_factory.executor_type)
    tree = ast.parse(textwrap.dedent(source))
    # A writer is delegated to either by calling it or by handing it to a
    # deferred invoker such as ``functools.partial``.
    called = {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        for target in (node.func, *node.args)
        if isinstance(target, ast.Name)
    }
    # Calculation admission is shared with the wizard attempt; follow its
    # public service seam to the same canonical writer rather than treating
    # that extraction as an unobserved second write path.
    if "calculate_prepared_modelo_work" in called:
        helper = ast.parse(textwrap.dedent(inspect.getsource(calculation_operation.calculate_prepared_modelo_work)))
        called.update(
            node.func.id for node in ast.walk(helper) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        )
    expected = _ENROLMENT_AUTHORITIES.get(factory_name)

    assert expected is not None, f"{factory_name} declares no supervised authority in this table"
    assert called & _KNOWN_AUTHORITIES == expected, (
        f"{factory_name} delegates to {called & _KNOWN_AUTHORITIES or 'no known writer'}"
    )


@pytest.mark.parametrize("factory_name", sorted(_definition_factories()))
def test_no_executor_opens_its_own_repository(factory_name: str) -> None:
    """The writer owns the atomic set; an enrolment that reached past it would tear it."""
    definition = _build(_definition_factories()[factory_name])
    source = inspect.getsource(definition.executor_factory.executor_type)

    for forbidden in ("Repository(", "upsert_", "BucketEventHistory"):
        assert forbidden not in source, f"{factory_name} opens a write path around its writer: {forbidden}"


@pytest.mark.parametrize("factory_name", sorted(_definition_factories()))
def test_no_result_receipt_carries_operand_material(factory_name: str) -> None:
    """A result names and fingerprints; it never ships the material itself."""
    definition = _build(_definition_factories()[factory_name])
    result_type = definition.result_type

    assert result_type is not None, f"{factory_name} declares no result receipt"
    for field in result_type.model_fields:
        for carrier in ("bytes", "content", "payload", "document", "secret"):
            assert carrier not in field.lower(), f"{factory_name} result carries material: {field}"


@pytest.mark.parametrize("factory_name", sorted(_definition_factories()))
def test_no_executor_reaches_a_remote_surface(factory_name: str) -> None:
    """Live submission is prohibited, so no enrolment may transmit anywhere."""
    definition = _build(_definition_factories()[factory_name])
    source = inspect.getsource(definition.executor_factory.executor_type)
    tree = ast.parse(textwrap.dedent(source))
    reached = (
        {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        | {node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        | {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    )

    for forbidden in ("submit", "httpx", "requests", "presentar", "upload"):
        assert not any(forbidden in name.lower() for name in reached), (
            f"{factory_name} reaches a remote surface: {forbidden}"
        )
