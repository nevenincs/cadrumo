"""The operation policy table over the real registry: one row per operation, and who may run each.

Each access is put to the real operation access policy with the real
production registry. The person's acts are refused to every session but the
person's own on a peer the person works in, whatever frontend is named, and a
scope of all eligible operations covers every open operation and none of the
person's acts.
"""

from __future__ import annotations

from datetime import UTC, datetime
from functools import cache
from uuid import uuid4

import pytest

from cadrumo.application.live.notification_open_operation import NOTIFICATION_OPEN_DEFINITION_ID
from cadrumo.application.operations.contract_manifest import (
    ManifestOperationRegistry,
    OperationGroupBuild,
    load_operation_contract_manifest,
)
from cadrumo.application.operations.operation_definition import OperationDefinition
from cadrumo.application.operations.person_act_declaration import OperationPersonAct
from cadrumo.application.operations.person_acts import (
    OperationPolicyRow,
    declared_persons_acts,
    operation_is_persons_act,
    operation_policy_row,
    operation_policy_table,
    registered_operation_policy_row,
)
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.tests.access_authority_support import (
    AccessAuthority,
    build_access_authority,
    new_access_binding,
)
from cadrumo.core.access_gate.errors import LiveSubmitForbiddenError
from cadrumo.core.access_gate.gate import AeatAccessGate
from cadrumo.core.config import Settings
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.entrypoints.operation_composition import (
    build_manifest_operation_registry,
    build_production_operation_registry,
)
from cadrumo_client.contracts.access_refusals import AccessDenialCode, AccessDenied
from cadrumo_client.contracts.access_vocabulary import (
    AccessAction,
    AccessScope,
    Availability,
    OperationAccessPolicy,
    OperationAccessRequest,
    OperationsMode,
)
from cadrumo_client.contracts.service_access import PeerClass
from cadrumo_client.contracts.view_stream import SEDE_VIEW_DEFINITION_ID

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_NOW = datetime.now(UTC)
_ALLOWED = "allowed"


@cache
def _registry() -> OperationRegistry:
    return build_production_operation_registry()


def _registered() -> list[str]:
    return sorted(definition.definition_id for definition in _registry().definitions)


def _persons_acts() -> list[str]:
    table = operation_policy_table(_registry())
    return [definition_id for definition_id, row in sorted(table.items()) if row is not OperationPolicyRow.OPEN]


def _acts_of(row: OperationPolicyRow) -> list[str]:
    table = operation_policy_table(_registry())
    return [definition_id for definition_id, item in sorted(table.items()) if item is row]


def _scope(operations: frozenset[str], mode: OperationsMode = OperationsMode.LISTED) -> AccessScope:
    return AccessScope(
        operations=operations,
        actions=frozenset({AccessAction.SUBMIT}),
        disclosures=frozenset(),
        periods=None,
        allow_period_independent=True,
        allow_delegation=False,
        operations_mode=mode,
    )


def _authority(*, human: bool, peer: PeerClass, scope: AccessScope) -> AccessAuthority:
    return build_access_authority(
        binding=new_access_binding(uuid4()),
        now=_NOW,
        grant_scope=scope,
        human=human,
        peer_class=peer,
    )


def _answer(authority: AccessAuthority, definition_id: str, frontend: OperationFrontendProjection) -> str:
    contract = _registry().lookup_public_contract(definition_id)
    decision = authority.evaluate(
        registry=_registry(),
        request=OperationAccessRequest(
            profile_id=authority.binding.profile_id,
            definition_id=definition_id,
            action=AccessAction.SUBMIT,
            frontend=frontend,
            periods=frozenset(),
            period_independent=True,
            destination_id=uuid4(),
        ),
        policy=OperationAccessPolicy(
            definition_id=definition_id,
            definition_contract_digest=contract.definition_contract_digest,
            actions=frozenset({AccessAction.SUBMIT}),
            disclosures=frozenset(),
            periods=None,
            allow_period_independent=True,
            backend=Availability.AVAILABLE,
            published_authority=Availability.AVAILABLE,
            provider=Availability.NOT_REQUIRED,
            transaction_authority_required=False,
        ),
    )
    return decision.code.value if isinstance(decision, AccessDenied) else _ALLOWED


def _undeclared(definitions: tuple[OperationDefinition, ...]) -> list[str]:
    """Name each definition that holds no declaration of whose act it is."""
    return sorted(
        definition.definition_id
        for definition in definitions
        if not isinstance(getattr(definition, "person_act", None), OperationPersonAct)
    )


def _persons_acts_declared_open(definitions: tuple[OperationDefinition, ...]) -> list[str]:
    """Name each act a public contract shows to be the person's that its definition declares open."""
    return sorted(
        definition.definition_id
        for definition in definitions
        if definition.person_act is OperationPersonAct.NONE
        and operation_is_persons_act(
            definition.definition_id, ephemeral_secret_required=definition.ephemeral_secret is not None
        )
    )


def _declared_acts_offered_to_agents(definitions: tuple[OperationDefinition, ...]) -> list[str]:
    """Name each act a definition declares the person's that the public filter, given only its id, would offer.

    The MCP submission and discovery and the agent service's scope ceiling leave
    out exactly what this filter names; discovery asks by id alone.
    """
    return sorted(
        definition.definition_id
        for definition in definitions
        if definition.person_act is not OperationPersonAct.NONE
        and not operation_is_persons_act(definition.definition_id, ephemeral_secret_required=False)
    )


def _without_declaration(definition: OperationDefinition) -> OperationDefinition:
    fields = {name: getattr(definition, name) for name in OperationDefinition.model_fields if name != "person_act"}
    return OperationDefinition.model_construct(**fields)


def test_every_registered_operation_declares_whose_act_it_is() -> None:
    """Each row is read from a declaration, so the table holds every registered operation and opens none by omission."""
    definitions = _registry().definitions
    assert _undeclared(definitions) == []
    assert sorted(operation_policy_table(_registry())) == _registered()


def test_the_declaration_check_finds_a_planted_undeclared_operation() -> None:
    """A definition that slipped through without a declaration is found, and gets no row rather than an open one."""
    planted = _without_declaration(_registry().lookup("ledger.check"))
    assert _undeclared((*_registry().definitions, planted)) == ["ledger.check"]
    with pytest.raises(AttributeError):
        operation_policy_row(planted)


def test_every_act_a_public_contract_shows_as_the_persons_is_declared_so() -> None:
    """A client holding only contracts and the runtime holding definitions must agree on the person's acts."""
    assert _persons_acts_declared_open(_registry().definitions) == []


def test_the_guard_finds_a_planted_persons_act_declared_open() -> None:
    approve = _registry().lookup("user-profile.automation-approve")
    planted = approve.model_copy(update={"person_act": OperationPersonAct.NONE})
    assert _persons_acts_declared_open((*_registry().definitions, planted)) == ["user-profile.automation-approve"]


def test_every_act_declared_the_persons_is_left_out_of_every_agent_surface() -> None:
    """Whatever its contract shows, an act the runtime refuses to an agent is never offered to one."""
    assert _declared_acts_offered_to_agents(_registry().definitions) == []


def test_the_reverse_guard_finds_a_planted_persons_act_the_filter_would_offer() -> None:
    """An act declared the person's that the shipped manifest still records as open is found."""
    check = _registry().lookup("ledger.check")
    planted = check.model_copy(update={"person_act": OperationPersonAct.DESKTOP_PERSONS})
    assert _declared_acts_offered_to_agents((*_registry().definitions, planted)) == ["ledger.check"]


def test_the_public_filter_names_exactly_the_declared_persons_acts() -> None:
    """The filter's id set is the declarations, read from the shipped manifest, and nothing else."""
    assert sorted(declared_persons_acts()) == _persons_acts()


def test_the_secret_and_sede_view_operations_are_the_persons_acts() -> None:
    table = operation_policy_table(_registry())
    secret = [
        definition_id
        for definition_id in _registered()
        if _registry().lookup_public_contract(definition_id).ephemeral_secret_required
    ]
    assert secret, "no registered operation takes an ephemeral secret; the check has nothing to find"
    for definition_id in (*secret, SEDE_VIEW_DEFINITION_ID):
        assert table[definition_id] is not OperationPolicyRow.OPEN, definition_id


@pytest.mark.parametrize("definition_id", (SEDE_VIEW_DEFINITION_ID, NOTIFICATION_OPEN_DEFINITION_ID))
def test_what_only_the_person_may_do_at_the_agency_is_a_desktop_act(definition_id: str) -> None:
    """The Sede view, and opening a message that notifies the person, are taken in the desktop window alone."""
    assert operation_policy_table(_registry())[definition_id] is OperationPolicyRow.DESKTOP_PERSONS_ACT


@pytest.mark.parametrize("peer", [PeerClass.DESKTOP_APPLICATION, PeerClass.LOCAL_CLIENT])
def test_the_persons_own_session_on_a_persons_peer_takes_every_persons_act(peer: PeerClass) -> None:
    persons = _acts_of(OperationPolicyRow.PERSONS_ACT)
    assert persons
    authority = _authority(human=True, peer=peer, scope=_scope(frozenset(_registered())))
    refused = {item: _answer(authority, item, OperationFrontendProjection.CLI) for item in persons}
    assert {item: answer for item, answer in refused.items() if answer != _ALLOWED} == {}


@pytest.mark.parametrize("frontend", [OperationFrontendProjection.CLI, OperationFrontendProjection.DESKTOP])
def test_only_the_desktop_application_takes_a_desktop_persons_act(frontend: OperationFrontendProjection) -> None:
    """A command-line person is refused a desktop act even when it names the desktop."""
    desktop = _acts_of(OperationPolicyRow.DESKTOP_PERSONS_ACT)
    assert SEDE_VIEW_DEFINITION_ID in desktop
    scope = _scope(frozenset(_registered()))
    on_desktop = _authority(human=True, peer=PeerClass.DESKTOP_APPLICATION, scope=scope)
    on_command_line = _authority(human=True, peer=PeerClass.LOCAL_CLIENT, scope=scope)
    for definition_id in desktop:
        assert _answer(on_desktop, definition_id, frontend) == _ALLOWED, definition_id
        answer = _answer(on_command_line, definition_id, frontend)
        assert answer == AccessDenialCode.PERSON_ACT_REQUIRED.value, definition_id


@pytest.mark.parametrize("peer", [PeerClass.DOOR, PeerClass.SERVICE, PeerClass.SERVICE_TREE])
def test_a_human_session_on_a_peer_that_is_not_the_persons_takes_no_persons_act(peer: PeerClass) -> None:
    authority = _authority(human=True, peer=peer, scope=_scope(frozenset(_registered())))
    for definition_id in _persons_acts():
        answer = _answer(authority, definition_id, OperationFrontendProjection.DESKTOP)
        assert answer == AccessDenialCode.PERSON_ACT_REQUIRED.value, definition_id


@pytest.mark.parametrize("frontend", list(OperationFrontendProjection))
def test_a_key_session_takes_no_persons_act_whatever_frontend_it_names(frontend: OperationFrontendProjection) -> None:
    authority = _authority(human=False, peer=PeerClass.LOCAL_CLIENT, scope=_scope(frozenset(_registered())))
    for definition_id in _persons_acts():
        assert _answer(authority, definition_id, frontend) == AccessDenialCode.PERSON_ACT_REQUIRED.value, definition_id


def test_all_eligible_covers_every_open_operation_and_no_persons_act() -> None:
    """Even the person's own session on the desktop runs no person's act under a scope of all eligible operations."""
    table = operation_policy_table(_registry())
    authority = _authority(
        human=True, peer=PeerClass.DESKTOP_APPLICATION, scope=_scope(frozenset(), OperationsMode.ALL_ELIGIBLE)
    )
    answers = {item: _answer(authority, item, OperationFrontendProjection.DESKTOP) for item in _registered()}
    opened = {item for item, row in table.items() if row is OperationPolicyRow.OPEN}
    assert opened and opened != set(_registered())
    assert {item: answer for item, answer in answers.items() if item in opened and answer != _ALLOWED} == {}
    excluded = {item: answers[item] for item in _registered() if item not in opened}
    assert set(excluded.values()) == {AccessDenialCode.OPERATION_DENIED.value}, excluded


def test_the_manifest_registry_reads_the_same_policy_table_without_composing() -> None:
    """The runtime's lazy registry answers every row from the shipped manifest, as the eager registry does."""
    assert dict(operation_policy_table(build_manifest_operation_registry())) == dict(
        operation_policy_table(_registry())
    )


def test_each_access_decision_reads_its_row_from_the_manifest_without_composing_the_operation() -> None:
    """An access check must not compose the operation family it decides about: that cost a first read seconds."""

    def refuse_composition(group: str) -> OperationGroupBuild:
        raise AssertionError(f"an access decision composed {group!r}")

    lazy = ManifestOperationRegistry.from_manifest(load_operation_contract_manifest(), refuse_composition)
    eager = _registry()
    for definition in eager.definitions:
        assert registered_operation_policy_row(lazy, definition.definition_id) is operation_policy_row(definition)
        assert registered_operation_policy_row(eager, definition.definition_id) is operation_policy_row(definition)
    with pytest.raises(KeyError):
        registered_operation_policy_row(lazy, "unregistered.operation")


def test_live_submission_is_refused_to_every_caller() -> None:
    """No registered operation submits a return; the gate refuses a live write whoever asks."""
    with pytest.raises(LiveSubmitForbiddenError):
        AeatAccessGate(Settings()).require_live_write()
