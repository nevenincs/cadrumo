"""A stored document is read under the same access whichever frontend asks for the read.

The registered resolver is asked for a read of an attachment and of an evidence
record at every access a session can ask for. Where the read runs is the
reading role's lane, not anything in the request, so every frontend, the
agent's included, is granted the same read policy and none is asked to commit.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from pydantic import BaseModel

from cadrumo_client.contracts.access_vocabulary import AccessAction, Availability, OperationAccessPolicy

from ....core.operations import OperationFrontendProjection, profile_operation_subject
from ...operations.access_resolution import OperationAccessContext, resolve_operation_access
from ...operations.models import OperationRequest
from ...operations.registry import OperationPublicDefinitionRegistrationV1, OperationRegistry
from .. import invoice_evidence_extract_operation as extract_operation
from .. import invoice_evidence_operation as operation_ports

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")
_SESSION_CLIENT = UUID("5aa00000-0000-4000-8000-0000000000dd")
_SOURCE = "a" * 64
_EVIDENCE = "e" * 16
_DEFINITION_ID = extract_operation.LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID
_ACCESSES = [AccessAction.SUBMIT, AccessAction.START, AccessAction.COMMIT, AccessAction.OBSERVE, AccessAction.RESULT]


def _unopened_ports(**_kwargs: object) -> operation_ports.InvoiceEvidenceOperationPorts:
    raise AssertionError("access resolution opened the evidence ports")


def _registry() -> tuple[OperationRegistry, OperationPublicDefinitionRegistrationV1]:
    definition = extract_operation.build_ledger_evidence_extract_definition(_unopened_ports)
    registration = extract_operation.build_ledger_evidence_extract_registration(definition)
    return OperationRegistry(definitions=(definition,), public_registrations=(registration,)), registration


def _request(*, evidence: bool) -> OperationRequest[BaseModel]:
    return OperationRequest[BaseModel](
        definition_id=_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=extract_operation.LedgerEvidenceExtractRequest(
            profile_id=_PROFILE,
            evidence_id=_EVIDENCE if evidence else None,
            attachment_id=None if evidence else _SOURCE,
        ),
    )


def _granted(*, evidence: bool, frontend: OperationFrontendProjection, action: AccessAction) -> OperationAccessPolicy:
    registry, registration = _registry()
    resolved = resolve_operation_access(
        registry=registry,
        request=_request(evidence=evidence),
        context=OperationAccessContext(
            profile_id=_PROFILE,
            destination_id=_SESSION_CLIENT,
            action=action,
            frontend=frontend,
            contract=registration.contract,
            published_authority=Availability.AVAILABLE,
        ),
    )
    assert resolved.request.frontend is frontend
    return resolved.policy


@pytest.mark.parametrize("action", _ACCESSES)
@pytest.mark.parametrize("evidence", [False, True], ids=["attachment", "evidence-record"])
def test_a_read_is_granted_the_same_policy_on_every_frontend(evidence: bool, action: AccessAction) -> None:
    frontends = list(OperationFrontendProjection)
    policies = {frontend: _granted(evidence=evidence, frontend=frontend, action=action) for frontend in frontends}

    assert len(policies) == len(frontends) > 1
    assert len(set(policies.values())) == 1
    for policy in policies.values():
        assert AccessAction.COMMIT not in policy.actions, "a read writes nothing, so it never asks to commit"
