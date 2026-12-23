"""Admission and durable request persistence for the operation supervisor."""

from __future__ import annotations

from datetime import datetime
from typing import override

from pydantic import BaseModel

from cadrumo_client.contracts.access_vocabulary import AccessAction

from ...core.errors.hierarchy import InternalInvariantError
from ...core.hashing import content_hash_hex
from ...core.operations import OperationLifecycle
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from .capabilities import OperationReplayPolicy, OperationRequestStoragePolicy
from .errors import OperationIdempotencyKeySpentError
from .lifecycle_timing import log_operation_timing
from .models import OperationId, OperationIdentity, OperationRequest, new_operation_id
from .operation_definition import OperationDefinition
from .persistence.idempotency import OperationIdempotencyClaim
from .persistence.journal import OperationPersistedSnapshot, operation_operand_reference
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
        """Persist one validated operation request without starting execution.

        The subject is taken before anything confidential is written: a
        submission refused because its subject is busy stores no request and no
        provenance, and costs the profile no encrypted write.
        """
        definition, definition_contract, identity, now = await self._authorize_submission(
            request, operation_id=operation_id, provenance=provenance
        )
        # Route before the first operand write, so an ephemeral operation's
        # request and provenance never reach the encrypted durable store.
        self._register_durability(identity.operation_id, definition_contract.durability)
        try:
            request_storage, request_reference, credential_free_request_json = self._submission_request_reference(
                request, definition, operation_id=identity.operation_id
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
            replayed = await self._journal.load(created_operation_id)
            if replayed.definition_contract_digest != definition_contract.definition_contract_digest:
                raise OperationIdempotencyKeySpentError(created_operation_id)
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
    def _submission_request_reference[RequestPayloadT: BaseModel](
        self: SupervisorHost,
        request: OperationRequest[RequestPayloadT],
        definition: OperationDefinition,
        *,
        operation_id: OperationId,
    ) -> tuple[OperationRequestStoragePolicy, str, str | None]:
        """Name the request as its journal record will, writing nothing."""
        request_storage = definition.capabilities.request_storage
        if request.omit_failure_detail and request_storage is not OperationRequestStoragePolicy.SECURE_REFERENCE:
            raise ValueError("protected operation requests require secure-reference storage")
        if request_storage is OperationRequestStoragePolicy.SECURE_REFERENCE:
            if self._operands_for(operation_id) is None:
                raise ValueError("secure-reference request storage requires an operand store")
            request_reference = operation_operand_reference(request.payload)
            credential_free_request_json = None
        else:
            credential_free_request_json = request.payload.model_dump_json()
            request_reference = content_hash_hex(request.payload.model_dump(mode="json"))
        return request_storage, request_reference, credential_free_request_json

    @override
    async def _store_admitted_request[RequestPayloadT: BaseModel](
        self: SupervisorHost,
        request: OperationRequest[RequestPayloadT],
        now: datetime,
        *,
        operation_id: OperationId,
        request_storage: OperationRequestStoragePolicy,
        request_reference: str,
        provenance: OperationAdmissionProvenance | None,
    ) -> str | None:
        """Store the request and provenance of a submission that holds its subject; return the provenance reference."""
        operands = self._operands_for(operation_id)
        if request_storage is OperationRequestStoragePolicy.SECURE_REFERENCE:
            if operands is None:
                raise ValueError("secure-reference request storage requires an operand store")
            if await operands.put(request.payload, written_at=now) != request_reference:
                raise InternalInvariantError("an operand store filed a request under another reference")
        if provenance is None or operands is None:
            return None
        return await operands.put(provenance, written_at=now)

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
        lease = self._candidate(identity, now)
        replayed_operation_id = await self._acquire_submission_lease(lease, claim=claim)
        if replayed_operation_id is not None:
            return replayed_operation_id
        self._leases_by_operation[identity.operation_id] = lease
        try:
            provenance_reference = await self._store_admitted_request(
                request,
                now,
                operation_id=identity.operation_id,
                request_storage=request_storage,
                request_reference=request_reference,
                provenance=provenance,
            )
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
