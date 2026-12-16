"""Admission and durable request persistence for the operation supervisor."""

from __future__ import annotations

from datetime import datetime
from typing import override

from pydantic import BaseModel

from cadrumo_client.contracts.access_vocabulary import AccessAction

from ...core.hashing import content_hash_hex
from ...core.operations import OperationLifecycle
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from .capabilities import OperationReplayPolicy, OperationRequestStoragePolicy
from .lifecycle_timing import log_operation_timing
from .models import OperationId, OperationIdentity, OperationRequest, new_operation_id
from .operation_definition import OperationDefinition
from .persistence.idempotency import OperationIdempotencyClaim
from .persistence.journal import OperationPersistedSnapshot
from .provenance import OperationAdmissionProvenance
from .registry import OperationPublicDefinitionContractV1
from .secret_submission import OperationSecretRequirement
from .supervisor_host import SupervisorHost


class SupervisorSubmissionMixin(SupervisorHost):
    """Own identity authorization, request storage, and idempotent admission."""

    @override
    async def submit[RequestPayloadT: BaseModel](
        self: SupervisorHost,
        request: OperationRequest[RequestPayloadT],
        *,
        operation_id: OperationId | None = None,
        provenance: OperationAdmissionProvenance | None = None,
    ) -> OperationId:
        """Persist one validated operation request without starting execution."""
        definition, definition_contract, identity, now = await self._authorize_submission(
            request, operation_id=operation_id, provenance=provenance
        )
        # Route before the first operand write, so an ephemeral operation's
        # request and provenance never reach the encrypted durable store.
        self._register_durability(identity.operation_id, definition_contract.durability)
        try:
            request_storage, request_reference, credential_free_request_json = await self._store_submission_request(
                request, definition, now, operation_id=identity.operation_id
            )
            secret_requirement = self._submission_secret_requirement(definition, identity, now)
            created_operation_id = await self._persist_submission(
                request=request,
                definition_contract=definition_contract,
                identity=identity,
                now=now,
                request_storage=request_storage,
                request_reference=request_reference,
                credential_free_request_json=credential_free_request_json,
                secret_requirement=secret_requirement,
                provenance=provenance,
            )
        except BaseException:
            self._abandon_durability(identity.operation_id)
            raise
        if created_operation_id != identity.operation_id:
            self._abandon_durability(identity.operation_id)
        return created_operation_id

    @override
    async def _authorize_submission[RequestPayloadT: BaseModel](
        self: SupervisorHost,
        request: OperationRequest[RequestPayloadT],
        *,
        operation_id: OperationId | None,
        provenance: OperationAdmissionProvenance | None,
    ) -> tuple[OperationDefinition, OperationPublicDefinitionContractV1, OperationIdentity, datetime]:
        definition = self.registry.lookup(request.definition_id)
        definition_contract = self.registry.lookup_public_contract(request.definition_id)
        self._validate_request_payload(request.payload, definition.request_type)
        if (
            request.idempotency_key not in (None, "")
            and definition.ephemeral_secret is not None
            and definition.capabilities.replay is OperationReplayPolicy.NONE
        ):
            # The document arrives after admission as a one-use secret, so a key bound to the
            # request alone would return an earlier operation for a different document.
            raise ValueError("an operation whose input arrives as a one-use secret refuses an idempotency key")
        # Validators that read governed facts read this supervisor's pinned generation, whoever built the payload.
        with validating_governed_facts(self._authority_operation):
            definition.request_type.model_validate(request.payload.model_dump(mode="python"))
        now = self._clock()
        identity = OperationIdentity(
            operation_id=operation_id or new_operation_id(),
            definition_id=request.definition_id,
            subject_ref=request.subject_ref,
        )
        if self._execution_authority is not None:
            await self._execution_authority.require(identity=identity, request=request, action=AccessAction.SUBMIT)
        if provenance is not None:
            provenance.require_invocation(identity, request)
            if self._operands is None:
                raise ValueError("operation admission provenance requires its encrypted operand store")
        return definition, definition_contract, identity, now

    @override
    async def _store_submission_request[RequestPayloadT: BaseModel](
        self: SupervisorHost,
        request: OperationRequest[RequestPayloadT],
        definition: OperationDefinition,
        now: datetime,
        *,
        operation_id: OperationId,
    ) -> tuple[OperationRequestStoragePolicy, str, str | None]:
        request_storage = definition.capabilities.request_storage
        if request.omit_failure_detail and request_storage is not OperationRequestStoragePolicy.SECURE_REFERENCE:
            raise ValueError("protected operation requests require secure-reference storage")
        if request_storage is OperationRequestStoragePolicy.SECURE_REFERENCE:
            operands = self._operands_for(operation_id)
            if operands is None:
                raise ValueError("secure-reference request storage requires an operand store")
            request_reference = await operands.put(request.payload, written_at=now)
            credential_free_request_json = None
        else:
            credential_free_request_json = request.payload.model_dump_json()
            request_reference = content_hash_hex(request.payload.model_dump(mode="json"))
        return request_storage, request_reference, credential_free_request_json

    @override
    @staticmethod
    def _submission_secret_requirement(
        definition: OperationDefinition,
        identity: OperationIdentity,
        now: datetime,
    ) -> OperationSecretRequirement | None:
        declaration = definition.ephemeral_secret
        if declaration is None:
            return None
        return OperationSecretRequirement(
            identity=identity,
            interaction_id=content_hash_hex(
                {
                    "schema_version": 1,
                    "identity": identity.model_dump(mode="json"),
                    "revision": 0,
                    "secret_kind": declaration.secret_kind,
                }
            ),
            revision=0,
            secret_kind=declaration.secret_kind,
            expires_at=now + declaration.lifetime,
        )

    @override
    async def _persist_submission[RequestPayloadT: BaseModel](
        self: SupervisorHost,
        *,
        request: OperationRequest[RequestPayloadT],
        definition_contract: OperationPublicDefinitionContractV1,
        identity: OperationIdentity,
        now: datetime,
        request_storage: OperationRequestStoragePolicy,
        request_reference: str,
        credential_free_request_json: str | None,
        secret_requirement: OperationSecretRequirement | None,
        provenance: OperationAdmissionProvenance | None,
    ) -> OperationId:
        claim = (
            OperationIdempotencyClaim.bind(
                identity=identity, idempotency_key=request.idempotency_key, request_reference=request_reference
            )
            if (request.idempotency_key is not None and request.idempotency_key)
            else None
        )
        existing_operation_id = await self._resolve_idempotency(claim)
        if existing_operation_id is not None:
            return existing_operation_id
        operands = self._operands_for(identity.operation_id)
        provenance_reference = (
            await operands.put(provenance, written_at=now) if provenance is not None and operands is not None else None
        )
        lease = self._candidate(identity, now)
        replayed_operation_id = await self._acquire_submission_lease(lease, claim=claim)
        if replayed_operation_id is not None:
            return replayed_operation_id
        self._leases_by_operation[identity.operation_id] = lease
        snapshot = OperationPersistedSnapshot(
            identity=identity,
            definition_contract_digest=definition_contract.definition_contract_digest,
            request_storage=request_storage,
            request_reference=request_reference,
            omit_failure_detail=request.omit_failure_detail,
            admission_provenance_reference=provenance_reference,
            credential_free_request_json=credential_free_request_json,
            secret_requirement=secret_requirement,
            revision=0,
            lifecycle=OperationLifecycle.CREATED,
            started_at=now,
            updated_at=now,
            execution_deadline=None,
            cleanup_deadline=None,
            cancellation_requested_at=None,
            cancellation_acknowledged_at=None,
            cancellation_deferred=False,
            idempotency_claim=claim,
        )
        try:
            created_operation_id = await self._journal.create(snapshot, lease=lease)
        except BaseException:
            await self._release_exact_lease(lease, observed_at=self._clock())
            raise
        if created_operation_id != identity.operation_id:
            await self._release_exact_lease(lease, observed_at=self._clock())
        else:
            log_operation_timing(identity, "admitted")
        return created_operation_id


__all__ = ["SupervisorSubmissionMixin"]
