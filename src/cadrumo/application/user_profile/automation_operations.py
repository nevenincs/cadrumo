"""Registered automation administration through the existing operation owner.

Runtime composition supplies a connection-bound administration service. Missing
runtime dependencies refuse explicitly. Secret proposals and passwords use the
existing ephemeral broker; journals contain only safe routing/review identities.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from uuid import UUID

from pydantic import BaseModel, SecretBytes, ValidationError, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import (
    Availability,
    DisclosureCategory,
    DisclosurePage,
    DisclosurePageRequest,
    grant_use,
)
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError
from cadrumo_client.contracts.enrollment_proposal import EnrollmentKind, EnrollmentProposal

from ...core.async_cleanup import await_cancellation_complete, close_async_resources
from ...core.errors.hierarchy import CadrumoError
from ...core.identity.digest import ContentDigest
from ...core.operations import OperationEffect, profile_operation_subject
from ...core.time.clock import now
from ..operations.access_resolution import (
    COMMITTING_OPERATION_LIFECYCLE_ACTIONS,
    OBSERVATION_DISCLOSING_ACTIONS,
    OperationAccessContext,
    ResolvedOperationAccess,
    bind_operation_access,
    operation_disclosures,
)
from ..operations.capabilities import RECORDED_IDEMPOTENT_JOURNALED_UPDATE_CAPABILITIES
from ..operations.models import (
    CredentialFreeOperationRequest,
    OperationIdentity,
    OperationRequest,
    OperationTerminalReceipt,
)
from ..operations.operation_definition import OperationDefinition, OperationExecutorFactory
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.registry import (
    OperationPublicDefinitionRegistrationV1,
    OperationReconciliationPolicy,
    OperationSchemaBindingV1,
)
from ..operations.secret_submission import OperationEphemeralSecretDeclaration
from ..operations.subject_reference import OperationSubjectReferenceV1
from .access_errors import ProfileAccessRefusedError
from .access_projections import page_disclosures
from .automation_enrollment import (
    AutomationGrantProjection,
    AutomationInventory,
    AutomationInventoryProjection,
    AutomationKeyProjection,
    AutomationProposalProjection,
    AutomationReceiptProjection,
    AutomationReviewProjection,
    AutomationScopeProjection,
    EnrollmentReceipt,
    EnrollmentTransition,
)
from .automation_execution import AutomationAdministrationExecution, AutomationApprovalExecution

AUTOMATION_REQUEST_OPERATION_DEFINITION_ID = "user-profile.automation-request"
AUTOMATION_ROTATE_OPERATION_DEFINITION_ID = "user-profile.automation-rotate"
AUTOMATION_RENEW_OPERATION_DEFINITION_ID = "user-profile.automation-renew"
AUTOMATION_SCOPE_OPERATION_DEFINITION_ID = "user-profile.automation-scope"
AUTOMATION_APPROVE_OPERATION_DEFINITION_ID = "user-profile.automation-approve"
AUTOMATION_DECLINE_OPERATION_DEFINITION_ID = "user-profile.automation-decline"
AUTOMATION_INVENTORY_OPERATION_DEFINITION_ID = "user-profile.automation-inventory"

_HUMAN_DEFINITIONS = frozenset(
    {
        AUTOMATION_INVENTORY_OPERATION_DEFINITION_ID,
        AUTOMATION_APPROVE_OPERATION_DEFINITION_ID,
        AUTOMATION_DECLINE_OPERATION_DEFINITION_ID,
    }
)
_REVIEWED_HUMAN_DEFINITIONS = frozenset(
    {AUTOMATION_APPROVE_OPERATION_DEFINITION_ID, AUTOMATION_DECLINE_OPERATION_DEFINITION_ID}
)

_PROPOSALS = {
    AUTOMATION_REQUEST_OPERATION_DEFINITION_ID: EnrollmentKind.ENROLL,
    AUTOMATION_ROTATE_OPERATION_DEFINITION_ID: EnrollmentKind.ROTATE,
    AUTOMATION_RENEW_OPERATION_DEFINITION_ID: EnrollmentKind.RENEW,
    AUTOMATION_SCOPE_OPERATION_DEFINITION_ID: EnrollmentKind.CHANGE_SCOPE,
}


class AutomationOperationRequest(CredentialFreeOperationRequest):
    """Safe invocation coordinates; private consent is sealed in custody."""

    profile_id: UUID
    request_id: UUID
    review_digest: ContentDigest | None = None
    disclosures_of: UUID | None = None
    """An inventory read's grant or pending request whose disclosures it also pages."""
    disclosure_page: DisclosurePageRequest | None = None

    @model_validator(mode="after")
    def _page_names_its_list(self) -> AutomationOperationRequest:
        if self.disclosure_page is not None and self.disclosures_of is None:
            raise ValueError("a disclosure page names the grant or request it reads")
        return self


def _inventory_disclosure_page(
    inventory: AutomationInventory, target: UUID, request: DisclosurePageRequest
) -> DisclosurePage:
    """Page the disclosures of one grant or pending request the inventory holds."""
    grant = next((item for item in inventory.grants if item.grant_id == target), None)
    if grant is not None:
        return page_disclosures(grant.scope.disclosures, request)
    review = next((item for item in inventory.requests if item.receipt.request_id == target), None)
    if review is None:
        raise AutomationCustodyError(AutomationCustodyCode.MISSING)
    return page_disclosures(review.proposal.scope.disclosures, request)


#: Outer capabilities receive only the invocation identity, never the executor's
#: supervisor-owned capabilities.
type AutomationAdministrationFactory = Callable[[OperationIdentity, UUID], AutomationAdministrationExecution]
type AutomationInventoryReader = Callable[[OperationIdentity, UUID], Awaitable[AutomationInventory]]


def project_automation_inventory_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    """Release only the human-authorized inventory for the settled profile."""
    if not isinstance(result, AutomationInventory):
        raise TypeError("unexpected automation inventory result")
    subject = receipt.identity.subject_ref
    profile_ids = (
        *(item.profile_id for item in result.grants),
        *(item.profile_id for item in result.keys),
        *(item.receipt.profile_id for item in result.requests),
    )
    if any(profile_operation_subject(str(profile_id)) != subject for profile_id in profile_ids):
        raise ValueError("automation inventory does not match its settled subject")
    return AutomationInventoryProjection(
        grants=tuple(
            AutomationGrantProjection(
                grant_id=item.grant_id,
                profile_id=item.profile_id,
                client_id=item.client_id,
                state=item.state,
                scope=AutomationScopeProjection.from_scope(item.scope),
                valid_from=item.valid_from,
                expires_at=item.expires_at,
                unattended=item.unattended,
                allow_os_lock=item.allow_os_lock,
                label=item.label,
                use=grant_use(item.scope),
            )
            for item in result.grants
        ),
        keys=tuple(
            AutomationKeyProjection(
                key_id=item.key_id,
                grant_id=item.grant_id,
                profile_id=item.profile_id,
                state=item.state,
                valid_from=item.valid_from,
                expires_at=item.expires_at,
                last_used_at=item.last_used_at,
            )
            for item in result.keys
        ),
        requests=tuple(
            AutomationReviewProjection(
                receipt=AutomationReceiptProjection(
                    request_id=item.receipt.request_id,
                    profile_id=item.receipt.profile_id,
                    stage=item.receipt.stage,
                    review_digest=item.receipt.review_digest,
                    grant_id=item.receipt.grant_id,
                    key_id=item.receipt.key_id,
                    credential_reference=item.receipt.credential_reference,
                ),
                client_id=item.client_id,
                destination_id=item.destination_id,
                proposal=AutomationProposalProjection(
                    kind=item.proposal.kind,
                    scope=AutomationScopeProjection.from_scope(item.proposal.scope),
                    expires_at=item.proposal.expires_at,
                    key_expires_at=item.proposal.key_expires_at,
                    unattended=item.proposal.unattended,
                    allow_os_lock=item.proposal.allow_os_lock,
                    target_grant_id=item.proposal.target_grant_id,
                    target_key_id=item.proposal.target_key_id,
                    label=item.proposal.label,
                ),
                expires_at=item.expires_at,
            )
            for item in result.requests
        ),
        disclosure_page=result.disclosure_page,
    )


def project_automation_enrollment_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    """Release only one settled human enrollment decision's nonsecret receipt."""
    if not isinstance(result, EnrollmentReceipt):
        raise TypeError("unexpected automation enrollment result")
    if profile_operation_subject(str(result.profile_id)) != receipt.identity.subject_ref:
        raise ValueError("automation receipt does not match its settled subject")
    return AutomationReceiptProjection.model_validate(result.model_dump())


class AutomationAdministrationRefusedError(CadrumoError):
    """Safe operation refusal; private adapter diagnostics never enter the journal."""


class AutomationRequesterDisconnectedError(CadrumoError):
    """The client that asked for a key no longer waits for it, so only a new request can deliver one."""


class _EnrollmentPublication:
    """Keep each publication and its effect recording under one operation owner."""

    def __init__(self, context: OperationExecutorContext, payload: AutomationOperationRequest) -> None:
        self.context, self.payload = context, payload
        self.published = False

    async def apply(
        self,
        publish: Callable[[], Awaitable[EnrollmentTransition | None]],
        *,
        terminal: bool,
        task_name: str,
    ) -> str | None:
        async def owned_publication() -> str | None:
            async with self.context.cancellation.irreversible_section():
                await self.context.events.effect(OperationEffect.UNKNOWN)
                transition = await publish()
                if transition is not None:
                    receipt = transition.receipt
                    if receipt.profile_id != self.payload.profile_id or receipt.request_id != self.payload.request_id:
                        raise AutomationCustodyError(AutomationCustodyCode.INVALID)
                    self.published |= transition.published
                if terminal and transition is not None:
                    result_ref = await self.context.operands.put(transition.receipt, written_at=now())
                    await self.context.events.effect(
                        OperationEffect.UPDATED if self.published else OperationEffect.NONE
                    )
                    return result_ref
                if not self.published:
                    await self.context.events.effect(OperationEffect.NONE)
                # A staged candidate is not a completed approval. Keep its
                # effect UNKNOWN until activation and its receipt are durable.
                return None

        # Own the section, thread, effect and result write together. Cancelling
        # only the to_thread await can lose a successful publication's receipt.
        return await await_cancellation_complete(owned_publication(), task_name=task_name)


class AutomationAdministrationExecutor:
    """Dispatch real application services without accepting caller authority facts."""

    def __init__(
        self,
        factory: AutomationAdministrationFactory | None,
        inventory_reader: AutomationInventoryReader | None = None,
    ) -> None:
        """Retain only the trusted composition capability, never ambient authorization."""
        self.factory = factory
        self.inventory_reader = inventory_reader

    async def execute(
        self, request: OperationRequest[AutomationOperationRequest], context: OperationExecutorContext
    ) -> str:
        """Consume ephemeral input and record only safe effect/phase facts."""
        try:
            return await self._execute(request, context)
        except AutomationCustodyError as error:
            if error.reason is AutomationCustodyCode.REQUESTER_DISCONNECTED:
                raise AutomationRequesterDisconnectedError(error.reason.value) from None
            raise AutomationAdministrationRefusedError(error.reason.value) from None

    async def _execute(
        self, request: OperationRequest[AutomationOperationRequest], context: OperationExecutorContext
    ) -> str:
        payload, identity = request.payload, request.definition_id
        if request.subject_ref != profile_operation_subject(str(payload.profile_id)):
            raise AutomationCustodyError(AutomationCustodyCode.INVALID)
        await context.events.phase(identity + ".execute")
        if identity == AUTOMATION_INVENTORY_OPERATION_DEFINITION_ID:
            return await self._execute_inventory(payload, context)
        service = await self._service_for_profile(payload.profile_id, context)
        publication = _EnrollmentPublication(context, payload)
        if identity in _PROPOSALS:
            result_ref = await self._execute_request(payload, context, service, publication, identity)
        elif identity == AUTOMATION_APPROVE_OPERATION_DEFINITION_ID:
            result_ref = await self._execute_approval(payload, context, service, publication)
        elif identity == AUTOMATION_DECLINE_OPERATION_DEFINITION_ID:
            result_ref = await self._execute_decline(payload, service, publication)
        else:
            raise AutomationCustodyError(AutomationCustodyCode.INVALID)
        if result_ref is None:
            raise AutomationCustodyError(AutomationCustodyCode.INVALID)
        return result_ref

    async def _service_for_profile(
        self, profile_id: UUID, context: OperationExecutorContext
    ) -> AutomationAdministrationExecution:
        if self.factory is None:
            raise AutomationCustodyError(AutomationCustodyCode.UNAVAILABLE)
        service = self.factory(context.identity, profile_id)
        await await_cancellation_complete(service.require_profile(profile_id), task_name="automation-profile-binding")
        return service

    async def _execute_inventory(self, payload: AutomationOperationRequest, context: OperationExecutorContext) -> str:
        profile_id = payload.profile_id
        if self.inventory_reader is not None:
            inventory = await await_cancellation_complete(
                self.inventory_reader(context.identity, profile_id), task_name="automation-inventory-reader"
            )
        else:
            service = await self._service_for_profile(profile_id, context)
            inventory = await await_cancellation_complete(service.inventory(), task_name="automation-inventory-service")
        # Inventory is human-only private metadata in the existing encrypted
        # result store; observing an operation never grants new authority.
        if type(inventory) is not AutomationInventory:
            raise AutomationCustodyError(AutomationCustodyCode.INVALID)
        if payload.disclosures_of is not None:
            page = _inventory_disclosure_page(
                inventory, payload.disclosures_of, payload.disclosure_page or DisclosurePageRequest()
            )
            inventory = inventory.model_copy(update={"disclosure_page": page})
        result_ref = await await_cancellation_complete(
            context.operands.put(inventory, written_at=now()), task_name="automation-inventory-result"
        )
        await context.events.effect(OperationEffect.NONE)
        return result_ref

    async def _execute_request(
        self,
        payload: AutomationOperationRequest,
        context: OperationExecutorContext,
        service: AutomationAdministrationExecution,
        publication: _EnrollmentPublication,
        identity: str,
    ) -> str | None:
        async with context.ephemeral_secret.consume() as raw:
            try:
                proposal = EnrollmentProposal.model_validate_json(bytes(raw))
            except ValidationError:
                raise AutomationCustodyError(AutomationCustodyCode.INVALID) from None
            if proposal.kind is not _PROPOSALS[identity]:
                raise AutomationCustodyError(AutomationCustodyCode.INVALID)
            return await publication.apply(
                lambda: service.request(payload.request_id, proposal),
                terminal=True,
                task_name="automation-request-publication",
            )

    async def _execute_approval(
        self,
        payload: AutomationOperationRequest,
        context: OperationExecutorContext,
        service: AutomationAdministrationExecution,
        publication: _EnrollmentPublication,
    ) -> str | None:
        if payload.review_digest is None:
            raise AutomationCustodyError(AutomationCustodyCode.INVALID)
        approval = service.approval(payload.request_id, review_digest=payload.review_digest)
        try:
            async with context.ephemeral_secret.consume() as raw:
                await await_cancellation_complete(
                    approval.prepare(SecretBytes(bytes(raw))), task_name="automation-approval-proof"
                )
            result_ref = await publication.apply(
                approval.commit_review, terminal=True, task_name="automation-approval-review"
            )
            if result_ref is not None:
                return result_ref
            await self._complete_approval_candidate(approval, publication)
            return await publication.apply(approval.activate, terminal=True, task_name="automation-activation")
        finally:
            await close_async_resources(approval, task_name="automation-approval-close")

    async def _complete_approval_candidate(
        self, approval: AutomationApprovalExecution, publication: _EnrollmentPublication
    ) -> None:
        needs_candidate = await await_cancellation_complete(
            approval.inspect_recipient(), task_name="automation-recipient-inspection"
        )
        if needs_candidate:
            await publication.apply(
                approval.publish_candidate, terminal=False, task_name="automation-candidate-publication"
            )
        await await_cancellation_complete(approval.deliver_and_verify(), task_name="automation-protected-delivery")

    async def _execute_decline(
        self,
        payload: AutomationOperationRequest,
        service: AutomationAdministrationExecution,
        publication: _EnrollmentPublication,
    ) -> str | None:
        review_digest = payload.review_digest
        if review_digest is None:
            raise AutomationCustodyError(AutomationCustodyCode.INVALID)
        return await publication.apply(
            lambda: service.decline(payload.request_id, review_digest=review_digest),
            terminal=True,
            task_name="automation-decline-publication",
        )


def build_automation_operation_definitions(
    factory: AutomationAdministrationFactory | None = None,
    *,
    inventory_reader: AutomationInventoryReader | None = None,
) -> tuple[OperationDefinition, ...]:
    """Enroll implemented executors; native/runtime capability is separately required."""
    result: list[OperationDefinition] = []
    for identity in (
        *_PROPOSALS,
        AUTOMATION_APPROVE_OPERATION_DEFINITION_ID,
        AUTOMATION_DECLINE_OPERATION_DEFINITION_ID,
        AUTOMATION_INVENTORY_OPERATION_DEFINITION_ID,
    ):
        secret_kind = (
            "automation.proposal"
            if identity in _PROPOSALS
            else "automation.password"
            if identity == AUTOMATION_APPROVE_OPERATION_DEFINITION_ID
            else None
        )
        result.append(
            OperationDefinition(
                person_act=OperationPersonAct.PERSONS,
                definition_id=identity,
                request_type=AutomationOperationRequest,
                subject_reference=OperationSubjectReferenceV1.profile(),
                result_type=AutomationInventory
                if identity == AUTOMATION_INVENTORY_OPERATION_DEFINITION_ID
                else EnrollmentReceipt,
                executor_factory=OperationExecutorFactory(
                    request_type=AutomationOperationRequest,
                    executor_type=AutomationAdministrationExecutor,
                    build=lambda: AutomationAdministrationExecutor(factory, inventory_reader),
                ),
                phase_codes=(identity + ".execute",),
                interaction_kinds=frozenset(),
                capabilities=RECORDED_IDEMPOTENT_JOURNALED_UPDATE_CAPABILITIES,
                reconciliation_policy=OperationReconciliationPolicy.INTERRUPT,
                ephemeral_secret=None
                if secret_kind is None
                else OperationEphemeralSecretDeclaration(secret_kind=secret_kind, lifetime=timedelta(minutes=5)),
            )
        )
    return tuple(result)


def build_automation_operation_registrations(
    definitions: tuple[OperationDefinition, ...],
) -> tuple[OperationPublicDefinitionRegistrationV1, ...]:
    """Expose human inventory, approval and decline with safe typed results, and proposals with none."""
    return tuple(
        OperationPublicDefinitionRegistrationV1.compose(
            definition=item,
            request_schema=OperationSchemaBindingV1.bind(
                schema_id=item.definition_id + ".request", schema_version=1, model_type=item.request_type
            ),
            result_schema=OperationSchemaBindingV1.bind(
                schema_id=item.definition_id + ".result",
                schema_version=1,
                model_type=AutomationInventoryProjection
                if item.definition_id == AUTOMATION_INVENTORY_OPERATION_DEFINITION_ID
                else AutomationReceiptProjection,
            )
            if item.definition_id in _HUMAN_DEFINITIONS
            else None,
            result_projector=project_automation_inventory_result
            if item.definition_id == AUTOMATION_INVENTORY_OPERATION_DEFINITION_ID
            else project_automation_enrollment_result
            if item.definition_id in _REVIEWED_HUMAN_DEFINITIONS
            else None,
            access_resolver=resolve_automation_human_access
            if item.definition_id in _HUMAN_DEFINITIONS
            else resolve_automation_proposal_access,
        )
        for item in definitions
    )


def resolve_automation_proposal_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Admit a proposal for the exact profile from the session that asks for the authority.

    A proposal is filed by the client that wants a grant or a change to its
    own, so it does not take a person's session; the person's part is the
    reviewed decision. A proposal registers no result, so reading one is
    refused as unavailable.
    """
    payload = request.payload
    if not isinstance(payload, AutomationOperationRequest):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
    if (
        request.definition_id not in _PROPOSALS
        or payload.profile_id != context.profile_id
        or request.subject_ref != profile_operation_subject(str(payload.profile_id))
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    disclosures = operation_disclosures(
        context,
        observed_by=OBSERVATION_DISCLOSING_ACTIONS,
        result_categories=frozenset({DisclosureCategory.PROFILE_VALUES}),
        result_schema_id=None,
    )
    return bind_operation_access(
        context,
        profile_id=payload.profile_id,
        definition_id=request.definition_id,
        actions=COMMITTING_OPERATION_LIFECYCLE_ACTIONS,
        disclosures=disclosures,
        periods=frozenset(),
        period_independent=True,
        requires_all_periods=False,
        requires_human=False,
        provider=Availability.NOT_REQUIRED,
    )


def resolve_automation_human_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require exact human profile authority for inventory and reviewed decisions."""
    payload = request.payload
    if not isinstance(payload, AutomationOperationRequest):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
    if (
        request.definition_id not in _HUMAN_DEFINITIONS
        or payload.profile_id != context.profile_id
        or request.subject_ref != profile_operation_subject(str(payload.profile_id))
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    if request.definition_id in _REVIEWED_HUMAN_DEFINITIONS and payload.review_digest is None:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
    disclosures = operation_disclosures(
        context,
        observed_by=OBSERVATION_DISCLOSING_ACTIONS,
        result_categories=frozenset({DisclosureCategory.PROFILE_VALUES}),
        result_schema_id=None,
    )
    return bind_operation_access(
        context,
        profile_id=payload.profile_id,
        definition_id=request.definition_id,
        actions=COMMITTING_OPERATION_LIFECYCLE_ACTIONS,
        disclosures=disclosures,
        periods=frozenset(),
        period_independent=True,
        requires_all_periods=False,
        requires_human=True,
        provider=Availability.NOT_REQUIRED,
    )
