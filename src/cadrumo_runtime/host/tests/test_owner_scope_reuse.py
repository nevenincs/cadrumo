"""Reuse immutable owner ceilings without reusing delegated authorization.

These are scope-construction tests; native admission and custody integrity are
covered by the native session tests, not by this synthetic connection.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from cadrumo.adapters.persistence.storage.custody.automation_store import AutomationControlStore
from cadrumo.adapters.persistence.storage.custody.tests.automation_support import MemoryNativePort
from cadrumo.application.operations.registry import OperationPublicContractSetV1
from cadrumo.application.user_profile.access_contracts import ProfileAccessBinding
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.application.user_profile.api_key_administration import default_api_key_scope
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.entrypoints.operation_composition import build_production_operation_registry
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError
from cadrumo_client.contracts.contracts import Peer
from cadrumo_client.contracts.service_access import PeerClass
from cadrumo_client.contracts.transport import ConnectionContext

from ..profile_connection import DOOR_KEY_METHOD, ProfileConnection
from ..profile_host import RuntimeProfileHost
from ..profile_scope import key_profile_scope
from .test_login_scope_binding import Login

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def owner_scope_reuse_host(tmp_path: Path) -> tuple[RuntimeProfileHost, ProfileConnection]:
    binding = ProfileAccessBinding(
        profile_id=uuid4(),
        installation_id=uuid4(),
        os_owner_id="synthetic-owner",
        custody_generation=1,
        dek_epoch=uuid4(),
    )
    boot = uuid4()
    connection = ProfileConnection(
        ConnectionContext(uuid4(), boot, Peer(os_owner_id=binding.os_owner_id, process_id=1234)),
        Login(binding.os_owner_id),
        uuid4(),
        binding.profile_id,
        OperationFrontendProjection.TUI,
        peer_class=PeerClass.LOCAL_CLIENT,
    )
    host = RuntimeProfileHost(
        store=AutomationControlStore(root=tmp_path, binding=binding, secrets_store=MemoryNativePort()),
        runtime_boot_id=boot,
        registry=build_production_operation_registry(),
        connected=lambda _identity: connection,
        logins=lambda: (connection.login,),
        admitting=lambda: True,
    )
    return host, connection


def test_owner_ceiling_reuse_is_bound_to_contract_inventory_and_destination(tmp_path: Path) -> None:
    host, connection = owner_scope_reuse_host(tmp_path)
    initial = host.scope(connection)
    assert host.scope(connection) is initial

    previous_client = connection.client_id
    connection.client_id = uuid4()
    changed_destination = host.scope(connection)
    assert changed_destination is not initial
    assert all(item.destination_id == connection.client_id for item in changed_destination.disclosures)
    assert all(item.destination_id != previous_client for item in changed_destination.disclosures)

    host._contracts = OperationPublicContractSetV1.build(host._contracts.definitions[:1])
    changed_inventory = host.scope(connection)
    assert changed_inventory is not changed_destination
    assert changed_inventory.operations == frozenset({host._contracts.definitions[0].definition_id})
    assert host.scope(connection) is changed_inventory


def test_a_key_sessions_ceiling_is_resolved_once_for_its_contracts_and_stored_scope(tmp_path: Path) -> None:
    """Each authorization of a key session reads its ceiling; resolving it again each time decided nothing new."""
    host, connection = owner_scope_reuse_host(tmp_path)
    connection.method = DOOR_KEY_METHOD
    stored = default_api_key_scope(None)
    connection.requested_scope = stored

    initial = host.scope(connection)

    assert initial == key_profile_scope(host._contracts, stored)
    assert host.scope(connection) is initial
    # The key's scope as stored again, an equal value in another object, is resolved for itself.
    restored = stored.model_copy()
    connection.requested_scope = restored
    again = host.scope(connection)
    assert again == initial and again is not initial
    # A changed stored scope never answers with the ceiling of the scope before it.
    narrower = stored.model_copy(update={"disclosure_categories": frozenset()})
    connection.requested_scope = narrower
    narrowed = host.scope(connection)
    assert narrowed == key_profile_scope(host._contracts, narrower) != initial
    # Nor does a changed contract inventory.
    host._contracts = OperationPublicContractSetV1.build(host._contracts.definitions[:1])
    connection.requested_scope = stored
    changed_inventory = host.scope(connection)
    assert changed_inventory == key_profile_scope(host._contracts, stored) != initial
    assert host.scope(connection) is changed_inventory
    # A key session that holds no stored scope is refused, kept ceiling or not.
    connection.requested_scope = None
    with pytest.raises(ProfileAccessRefusedError) as refused:
        host.scope(connection)
    assert refused.value.reason is AccessDenialCode.OPERATION_DENIED


def test_delegated_scope_never_reuses_an_owner_ceiling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host, connection = owner_scope_reuse_host(tmp_path)
    host.scope(connection)
    connection.method = "api_key"
    calls = 0

    def unavailable() -> None:
        nonlocal calls
        calls += 1
        raise AutomationCustodyError(AutomationCustodyCode.UNAVAILABLE)

    monkeypatch.setattr(host.store, "snapshot", unavailable)
    for _ in range(2):
        with pytest.raises(AutomationCustodyError):
            host.scope(connection)
    assert calls == 2
