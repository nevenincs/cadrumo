"""Bounded one-revision profile view collection through registered read operations."""

from __future__ import annotations

from collections.abc import Mapping
from time import monotonic
from typing import TYPE_CHECKING
from uuid import uuid4

from pydantic import ValidationError

from cadrumo.application.operations.frontend_projection import OperationPublicProjectionV1
from cadrumo.application.operations.frontend_requests import (
    OperationObservationRequestV1,
    OperationObservationSuccessV1,
    OperationResultProjectionRefusalV1,
    OperationResultProjectionRequestV1,
    OperationResultProjectionSuccessV1,
)
from cadrumo.application.operations.models import OperationId
from cadrumo.application.operations.registry import OperationPublicDefinitionContractV1
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.hashing import canonical_json_bytes
from cadrumo.core.identity.digest import ContentDigest
from cadrumo.core.logging import get_logger
from cadrumo.core.operations import OperationLifecycle, OperationTerminalCondition, profile_operation_subject
from cadrumo.domain.user_profile.values import ProfileSetupState

from ..contracts.access_refusals import AccessDenialCode
from ..contracts.contracts import RefusalCode, RefusalError
from ..contracts.deadline_budget import deadline_after, exchange_deadline, remaining_budget
from ..contracts.operation_access import (
    OperationAcknowledged,
    OperationControl,
    OperationObserve,
    OperationObserved,
    OperationProjected,
    OperationResult,
    OperationSubmit,
    OperationSubmitted,
)
from .frontend_client_contracts import FrontendRefusedError, ProfileViewCollection
from .frontend_operation_client import OperationFrontend
from .operation_changes import OperationChanges

if TYPE_CHECKING:
    from cadrumo.application.user_profile.family_rows import ProfileViewFamilyDraftItem
    from cadrumo.application.user_profile.view_operation import (
        ProfileViewOperationProjection,
        ProfileViewOperationRequest,
        ProfileViewPageKind,
    )


_LOGGER = get_logger(__name__)


class ProfileViewFrontend(OperationFrontend):
    """Collect only complete page streams pinned to one canonical profile revision."""

    def submit(self, payload: ProfileViewOperationRequest, *, deadline: float) -> OperationId:
        """Submit only the registered exact-profile view request."""
        from cadrumo.application.user_profile.view_operation import PROFILE_VIEW_OPERATION_DEFINITION_ID

        if payload.profile_id != self.profile_id:
            raise FrontendRefusedError(AccessDenialCode.PROFILE_MISMATCH.value)
        reply = self._reply(
            self._connection.operation(
                OperationSubmit(
                    request_id=uuid4(),
                    profile_id=self.profile_id,
                    session_id=self._session(),
                    definition_id=PROFILE_VIEW_OPERATION_DEFINITION_ID,
                    subject_ref=profile_operation_subject(str(self.profile_id)),
                    payload_json=payload.model_dump_json(),
                ),
                deadline=deadline,
            ),
            OperationSubmitted,
        )
        if reply.receipt.secret_requirement is not None:
            raise RefusalError(RefusalCode.INVALID_FRAME)
        return reply.receipt.operation_id

    def start(self, operation_id: OperationId, *, deadline: float) -> None:
        """Admit one submitted operation; this acknowledgement is not settlement."""
        reply = self._reply(
            self._connection.operation(
                OperationControl(
                    action="operation_start",
                    request_id=uuid4(),
                    profile_id=self.profile_id,
                    session_id=self._session(),
                    operation_id=operation_id,
                ),
                deadline=deadline,
            ),
            OperationAcknowledged,
        )
        if reply.operation_id != operation_id:
            raise RefusalError(RefusalCode.INVALID_FRAME)

    def observe(self, operation_id: OperationId, *, deadline: float) -> OperationObservationSuccessV1:
        """Read current canonical state; a refusal never counts as completion."""
        from cadrumo.application.user_profile.view_operation import PROFILE_VIEW_OPERATION_DEFINITION_ID

        reply = self._reply(
            self._connection.operation(
                OperationObserve(
                    request_id=uuid4(),
                    profile_id=self.profile_id,
                    session_id=self._session(),
                    observation=OperationObservationRequestV1(operation_id=operation_id, after_cursor=0, page_limit=32),
                ),
                deadline=deadline,
            ),
            OperationObserved,
        )
        observation = reply.observation
        if not isinstance(observation, OperationObservationSuccessV1):
            raise FrontendRefusedError(observation.code.value)
        if (
            observation.projection.operation_id != operation_id
            or observation.projection.definition_id != PROFILE_VIEW_OPERATION_DEFINITION_ID
            or observation.projection.subject_ref != profile_operation_subject(str(self.profile_id))
        ):
            raise RefusalError(RefusalCode.INVALID_FRAME)
        return observation

    def result(
        self,
        operation_id: OperationId,
        *,
        terminal_revision: int,
        contract: OperationPublicDefinitionContractV1,
        deadline: float,
    ) -> ProfileViewOperationProjection:
        """Validate a registered result envelope and its typed view page."""
        from cadrumo.application.user_profile.view_operation import (
            PROFILE_VIEW_OPERATION_DEFINITION_ID,
            ProfileViewOperationProjection,
        )

        schema = contract.result_schema
        if contract.definition_id != PROFILE_VIEW_OPERATION_DEFINITION_ID or schema is None:
            raise RefusalError(RefusalCode.INVALID_FRAME)
        reply = self._reply(
            self._connection.operation(
                OperationResult(
                    request_id=uuid4(),
                    profile_id=self.profile_id,
                    session_id=self._session(),
                    result=OperationResultProjectionRequestV1(
                        operation_id=operation_id,
                        terminal_revision=terminal_revision,
                        definition_contract_digest=contract.definition_contract_digest,
                        result_schema=schema,
                    ),
                ),
                deadline=deadline,
            ),
            OperationProjected,
        )
        if reply.operation_id != operation_id or reply.projection_kind != "result":
            raise RefusalError(RefusalCode.INVALID_FRAME)
        if reply.document.get("outcome") == "refused":
            try:
                refused = OperationResultProjectionRefusalV1.model_validate(reply.document)
            except ValidationError:
                raise RefusalError(RefusalCode.INVALID_FRAME) from None
            raise FrontendRefusedError(refused.code.value)
        try:
            success = OperationResultProjectionSuccessV1[ProfileViewOperationProjection].model_validate_json(
                canonical_json_bytes(reply.document)
            )
        except ValidationError:
            raise RefusalError(RefusalCode.INVALID_FRAME) from None
        if success.result_schema != schema or success.definition_contract_digest != contract.definition_contract_digest:
            raise RefusalError(RefusalCode.INVALID_FRAME)
        return success.projection

    def read_profile_view(
        self,
        page_kinds: tuple[ProfileViewPageKind, ...],
        *,
        output_language: OutputLanguage = OutputLanguage.ES,
        expected_revision: int | None = None,
        expected_content_digest: ContentDigest | None = None,
        timeout: float = 60,
        max_pages: int = 512,
    ) -> ProfileViewCollection:
        """Collect requested streams from one revision or refuse without partial output.

        Each page is a separate durable read operation. A changed record,
        refusal, oversized indivisible item or total deadline discards the
        entire local collection. The caller may explicitly restart.
        """
        from cadrumo.application.user_profile.view_operation import (
            PROFILE_VIEW_MAX_ITEMS,
            PROFILE_VIEW_OPERATION_DEFINITION_ID,
            ProfileViewOperationRequest,
        )

        _require_profile_view_request(page_kinds, max_pages, expected_revision, expected_content_digest)
        deadline = deadline_after(timeout)
        contract = self.contract(PROFILE_VIEW_OPERATION_DEFINITION_ID, deadline=exchange_deadline(deadline))
        pages: list[ProfileViewOperationProjection] = []
        pin: _ProfileViewPin | None = None
        for kind in page_kinds:
            cursor = 0
            while True:
                remaining_budget(deadline)
                if len(pages) >= max_pages:
                    raise RefusalError(RefusalCode.TIMEOUT)
                request = ProfileViewOperationRequest(
                    profile_id=self.profile_id,
                    page_kind=kind,
                    cursor=cursor,
                    limit=PROFILE_VIEW_MAX_ITEMS,
                    expected_revision=expected_revision if pin is None else pin[0],
                    expected_content_digest=expected_content_digest if pin is None else pin[1],
                    output_language=output_language,
                )
                page = self._collect_profile_view_page(request, contract, deadline)
                pin = _profile_view_page_pin(page, pin, expected_revision, expected_content_digest)
                pages.append(page)
                if page.next_cursor is None:
                    break
                if page.next_cursor <= cursor:
                    raise RefusalError(RefusalCode.INVALID_FRAME)
                cursor = page.next_cursor
        if pin is None:
            raise RefusalError(RefusalCode.INVALID_FRAME)
        return ProfileViewCollection(
            profile_id=self.profile_id,
            record_revision=pin[0],
            content_digest=pin[1],
            setup_state=pin[2],
            schema_version=pin[3],
            valid=pin[4],
            page_kinds=page_kinds,
            pages=tuple(pages),
        )

    def read_household_draft(
        self,
        group: str,
        answers: Mapping[str, str],
        *,
        output_language: OutputLanguage = OutputLanguage.ES,
        timeout: float = 15,
    ) -> ProfileViewFamilyDraftItem:
        """Read which leaves one unsaved household row is asked, resolved by the backend.

        The answers ride one no-effect read and are never stored; the single
        served item states asks only, never a value.
        """
        from cadrumo.application.user_profile.family_rows import ProfileViewFamilyDraftItem
        from cadrumo.application.user_profile.view_operation import (
            PROFILE_VIEW_OPERATION_DEFINITION_ID,
            ProfileViewHouseholdDraft,
            ProfileViewHouseholdDraftFact,
            ProfileViewOperationRequest,
            ProfileViewPageKind,
        )

        deadline = deadline_after(timeout)
        contract = self.contract(PROFILE_VIEW_OPERATION_DEFINITION_ID, deadline=exchange_deadline(deadline))
        request = ProfileViewOperationRequest(
            profile_id=self.profile_id,
            page_kind=ProfileViewPageKind.FAMILY_ROWS,
            output_language=output_language,
            household_draft=ProfileViewHouseholdDraft(
                group=group,
                facts=tuple(
                    ProfileViewHouseholdDraftFact(leaf=leaf, value=value) for leaf, value in sorted(answers.items())
                ),
            ),
        )
        page = self._collect_profile_view_page(request, contract, deadline)
        if (
            page.next_cursor is not None
            or len(page.items) != 1
            or not isinstance(page.items[0], ProfileViewFamilyDraftItem)
        ):
            raise RefusalError(RefusalCode.INVALID_FRAME)
        return page.items[0]

    def _collect_profile_view_page(
        self, request: ProfileViewOperationRequest, contract: OperationPublicDefinitionContractV1, deadline: float
    ) -> ProfileViewOperationProjection:
        """Require one successful registered operation and its exact addressed page."""
        started = monotonic()
        operation_id = self.submit(request, deadline=exchange_deadline(deadline))
        submitted = monotonic()
        self.start(operation_id, deadline=exchange_deadline(deadline))
        projection = self._await_profile_view_terminal(operation_id, deadline)
        settled = monotonic()
        page = self.result(
            operation_id,
            terminal_revision=projection.revision,
            contract=contract,
            deadline=exchange_deadline(deadline),
        )
        if (
            page.profile_id != self.profile_id
            or page.page_kind is not request.page_kind
            or page.cursor != request.cursor
        ):
            raise RefusalError(RefusalCode.INVALID_FRAME)
        if page.outcome == "refused":
            if page.refusal_code is None:
                raise RefusalError(RefusalCode.INVALID_FRAME)
            raise FrontendRefusedError(page.refusal_code.value)
        _LOGGER.debug(
            "profile view timing operation=%s page_kind=%s cursor=%d items=%d "
            "submit_seconds=%.3f settle_seconds=%.3f result_seconds=%.3f total_seconds=%.3f",
            operation_id,
            request.page_kind.value,
            request.cursor,
            len(page.items),
            submitted - started,
            settled - submitted,
            monotonic() - settled,
            monotonic() - started,
        )
        return page

    def _await_profile_view_terminal(self, operation_id: OperationId, deadline: float) -> OperationPublicProjectionV1:
        """Poll one submitted read within the shared deadline and require success."""
        with OperationChanges(self) as changes:
            while True:
                remaining_budget(deadline)
                if changes.armed:
                    changes.arm()
                observed = self.observe(operation_id, deadline=exchange_deadline(deadline))
                projection = observed.projection
                if projection.lifecycle is OperationLifecycle.TERMINAL:
                    break
                if not changes.armed:
                    # Subscribed only now; observe once more so nothing between the two reads is missed.
                    changes.arm()
                    continue
                changes.wait(remaining_budget(deadline))
        if projection.terminal_condition is not OperationTerminalCondition.SUCCEEDED:
            if projection.terminal_condition is None:
                raise RefusalError(RefusalCode.INVALID_FRAME)
            raise FrontendRefusedError(
                projection.refusal_ref or projection.failure_error_code or projection.terminal_condition.value
            )
        return projection


type _ProfileViewPin = tuple[int, ContentDigest, ProfileSetupState, int, bool]


def _require_profile_view_request(
    page_kinds: tuple[ProfileViewPageKind, ...],
    max_pages: int,
    expected_revision: int | None,
    expected_content_digest: ContentDigest | None,
) -> None:
    """Require distinct bounded streams and a paired caller revision pin."""
    if not page_kinds or len(set(page_kinds)) != len(page_kinds) or not 1 <= max_pages <= 512:
        raise ValueError("request distinct profile view streams and at most 512 pages")
    if (expected_revision is None) != (expected_content_digest is None):
        raise ValueError("profile view revision and digest pin must be paired")


def _profile_view_page_pin(
    page: ProfileViewOperationProjection,
    pin: _ProfileViewPin | None,
    expected_revision: int | None,
    expected_content_digest: ContentDigest | None,
) -> _ProfileViewPin:
    """Pin the first page or refuse any subsequent revision or shape change."""
    from cadrumo.application.user_profile.view_operation import ProfileViewRefusalCode

    current = (
        page.record_revision,
        page.content_digest,
        page.setup_state,
        page.schema_version,
        page.valid,
    )
    if pin is None:
        if expected_revision is not None and current[:2] != (expected_revision, expected_content_digest):
            raise FrontendRefusedError(ProfileViewRefusalCode.STALE_REVISION.value)
        pin = current
    elif current != pin:
        raise FrontendRefusedError(ProfileViewRefusalCode.STALE_REVISION.value)
    return pin
