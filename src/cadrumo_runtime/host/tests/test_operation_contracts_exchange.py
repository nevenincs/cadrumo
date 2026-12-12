"""One exchange describes the definitions a session names, without borrowing the profile worker.

The runtime, its profile fence, the native transport and the profile worker
are real. The description set is larger than one frame, so it crosses as an
announced, chunked transfer; each description is the one a single read of
its definition returns.
"""

from __future__ import annotations

import sys
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from cadrumo.adapters.persistence.storage.custody.tests.enrollment_support import PROFILE_INPUT, administration_subject
from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
from cadrumo.application.operations.registry import OperationPublicDefinitionDescriptionV1
from cadrumo.core.hashing import canonical_json_bytes
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.deadline_budget import exchange_deadline
from cadrumo_client.contracts.operation_access import (
    OperationContract,
    OperationContractHeld,
    OperationContractReply,
    OperationContracts,
    OperationContractsReply,
)
from cadrumo_client.contracts.profile_access import ProfileStatus
from cadrumo_client.transport.frame_io import MAXIMUM_FRAME_BYTES
from cadrumo_client.transport.installation import installation
from cadrumo_client.transport.windows import WindowsEndpoint

from ...adapters.profile_worker_operation_client import ProfileWorkerOperationClient
from ...adapters.tests.profile_worker_support import owner_id
from .served_runtime import connect_verified, serving_runtime
from .test_profile_connections import LoginObservation, login

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows workers"),
    pytest.mark.usefixtures("authority_operation"),
]

_READ = "user-profile.field-mutation"


def test_one_exchange_describes_the_whole_scope_as_single_reads_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker_reads: list[str] = []
    describe = ProfileWorkerOperationClient.describe

    def counted_describe(
        client: ProfileWorkerOperationClient, session_id: UUID, definition_id: str
    ) -> OperationPublicDefinitionDescriptionV1:
        worker_reads.append(definition_id)
        return describe(client, session_id, definition_id)

    monkeypatch.setattr(ProfileWorkerOperationClient, "describe", counted_describe)
    root = tmp_path / "cadrumo-storage"
    root.mkdir()
    endpoint = WindowsEndpoint(storage_root=root)
    installation_state = installation(
        storage_root=root, os_owner_id=owner_id(), storage_identity=endpoint.storage_identity
    )
    with administration_subject(
        tmp_path, os_owner_id=owner_id(), installation_id=installation_state.installation_id
    ) as subject:
        profile_id = subject.store.binding.profile_id
        close_active_bucket_session()
        with serving_runtime(
            endpoint,
            root,
            capture_login=lambda _channel: LoginObservation(owner_id()),
            secret_store=lambda: subject.native,
            workers=2,
            ready_seconds=30,
        ) as _served:
            client = connect_verified(endpoint)
            try:
                admitted = login(client, profile_id, "password", PROFILE_INPUT.encode())
                assert isinstance(admitted, ProfileStatus), admitted
                session_id = admitted.status.session_id
                assert session_id is not None
                scope = set(admitted.status.effective_scope.operations)

                outside = "operation.never-registered"
                answered = client.operation(
                    OperationContracts(
                        request_id=uuid4(),
                        profile_id=profile_id,
                        session_id=session_id,
                        definition_ids=(*sorted(scope), outside),
                    ),
                    deadline=exchange_deadline(),
                )
                assert isinstance(answered, OperationContractsReply), answered
                assert worker_reads == []
                described = {item.contract.definition_id: item for item in answered.descriptions}
                withheld = {item.definition_id: item.code for item in answered.withheld}
                assert described.keys().isdisjoint(withheld)
                assert described.keys() | withheld.keys() == scope | {outside}
                # A definition outside the session's scope is withheld as one read of it is refused.
                assert withheld[outside] is AccessDenialCode.OPERATION_DENIED
                assert len(canonical_json_bytes(answered.model_dump(mode="json"))) > MAXIMUM_FRAME_BYTES

                single = client.operation(
                    OperationContract(
                        request_id=uuid4(), profile_id=profile_id, session_id=session_id, definition_id=_READ
                    ),
                    deadline=exchange_deadline(),
                )
                assert isinstance(single, OperationContractReply), single
                assert worker_reads == [_READ]
                assert described[_READ].contract == single.contract
                assert described[_READ].request_json_schema == single.request_json_schema

                # Held at its digest a permitted description comes back unchanged; at another digest it is
                # described again, and holding one grants nothing outside the scope.
                digests = {key: item.contract.definition_contract_digest for key, item in described.items()}
                other = next(digest for key, digest in digests.items() if digest != digests[_READ])
                held = {**digests, _READ: other, outside: digests[_READ]}
                again = client.operation(
                    OperationContracts(
                        request_id=uuid4(),
                        profile_id=profile_id,
                        session_id=session_id,
                        definition_ids=(*sorted(scope), outside),
                        held=tuple(
                            OperationContractHeld(definition_id=key, definition_contract_digest=digest)
                            for key, digest in sorted(held.items())
                        ),
                    ),
                    deadline=exchange_deadline(),
                )
                assert isinstance(again, OperationContractsReply), again
                assert [item.contract for item in again.descriptions] == [described[_READ].contract]
                assert set(again.unchanged) == described.keys() - {_READ}
                assert {item.definition_id: item.code for item in again.withheld} == withheld
                assert worker_reads == [_READ]
            finally:
                client.close()
