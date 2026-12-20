"""Current-session operation exchanges and complete verified public result documents."""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from typing import NoReturn, cast
from uuid import UUID, uuid4

from pydantic import JsonValue, ValidationError

from cadrumo.application.operations.frontend_requests import OperationResultProjectionRequestV1
from cadrumo.application.operations.registry import (
    OperationPublicDefinitionContractV1,
    OperationPublicDefinitionDescriptionV1,
)
from cadrumo.core.hashing import canonical_json_bytes, sha256_hex
from cadrumo.core.identity.digest import ContentDigest
from cadrumo.core.operations import OperationFrontendProjection

from ..contracts.access_refusals import AccessDenialCode
from ..contracts.contracts import RefusalCode, RefusalError
from ..contracts.deadline_budget import deadline_after, remaining_budget
from ..contracts.operation_access import (
    OperationContract,
    OperationContractHeld,
    OperationContractReply,
    OperationContracts,
    OperationContractsReply,
    OperationDocument,
    OperationPage,
    OperationReply,
    OperationRequest,
    OperationResultDocument,
    OperationResultPage,
)
from ..contracts.profile_access import AccessRefusal
from ..contracts.projection_pages import PROJECTION_DOCUMENT_MAX_BYTES, ProjectionPage, ProjectionPageRequest
from .framing import VerifiedConnection
from .frontend_client_contracts import FrontendRefusedError, frontend_refusal


class OperationFrontend:
    """Canonical runtime session binding and registered operation transport capability."""

    _connection: VerifiedConnection
    _profile_id: UUID
    _frontend: OperationFrontendProjection
    _session_id: UUID | None

    @property
    def profile_id(self) -> UUID:
        """Return the immutable target selected before native admission."""
        return self._profile_id

    @property
    def storage_identity(self) -> ContentDigest:
        """Return the physical owner/root identity pinned by the verified handshake."""
        return self._connection.hello.storage_identity

    @property
    def frontend(self) -> OperationFrontendProjection:
        """Return the frontend bound before native admission."""
        return self._frontend

    @property
    def session_id(self) -> UUID:
        """Return this connection's admitted identity; it is not transferable proof."""
        return self._session()

    def subscribe_operation_changes(self, receive: Callable[[], None]) -> Callable[[], None]:
        """Cue ``receive`` when an operation this session observes may have advanced; the client owns delivery."""
        raise NotImplementedError

    def operation(self, request: OperationRequest, *, deadline: float) -> OperationReply:
        """Exchange a canonical operation message under this exact connection lease.

        Callers may compose the registered frontend protocol, but cannot select
        another profile or borrow a different connection's session. The runtime
        remains responsible for definition, scope, disclosure and response proof.
        """
        if request.profile_id != self.profile_id or request.session_id != self._session():
            raise FrontendRefusedError(AccessDenialCode.PROFILE_MISMATCH.value)
        reply = self._connection.operation(request, deadline=deadline)
        if isinstance(reply, AccessRefusal):
            self._raise_wire_refusal(reply)
        return reply

    def operation_document(
        self, request: OperationResultDocument, *, deadline: float
    ) -> tuple[OperationDocument, bytes]:
        """Read one whole settled result under this exact connection lease: its announcement and verified bytes."""
        if request.profile_id != self.profile_id or request.session_id != self._session():
            raise FrontendRefusedError(AccessDenialCode.PROFILE_MISMATCH.value)
        reply = self._connection.operation_document(request, deadline=deadline)
        if isinstance(reply, AccessRefusal):
            self._raise_wire_refusal(reply)
        return reply

    def _session(self) -> UUID:
        if self._session_id is None:
            raise FrontendRefusedError(AccessDenialCode.AUTHENTICATION_REQUIRED.value)
        return self._session_id

    @staticmethod
    def _raise_wire_refusal(reply: AccessRefusal) -> NoReturn:
        """Keep runtime failure provenance distinct from an authoritative access denial."""
        if isinstance(reply.code, RefusalCode):
            raise RefusalError(reply.code)
        raise frontend_refusal(
            reply.code.value,
            sign_in=reply.sign_in,
            request_faults=reply.request_faults,
            holder_operation_id=reply.holder_operation_id,
            holder_started_at=reply.holder_started_at,
            holder_releases_by=reply.holder_releases_by,
            recovery_remaining_seconds=reply.recovery_remaining_seconds,
            effect=reply.effect,
            operation_id=None if reply.operation_id is None else str(reply.operation_id),
        )

    @staticmethod
    def _reply[ReplyT](reply: object, expected: type[ReplyT]) -> ReplyT:
        if isinstance(reply, AccessRefusal):
            OperationFrontend._raise_wire_refusal(reply)
        if not isinstance(reply, expected):
            raise RefusalError(RefusalCode.INVALID_FRAME)
        return reply

    def contract(self, definition_id: str, *, deadline: float) -> OperationPublicDefinitionContractV1:
        """Discover the runtime's current canonical definition under live scope."""
        return self.describe(definition_id, deadline=deadline).contract

    def describe(self, definition_id: str, *, deadline: float) -> OperationPublicDefinitionDescriptionV1:
        """Return the registered input schema after live admission and fingerprint validation."""
        reply = self._reply(
            self._connection.operation(
                OperationContract(
                    request_id=uuid4(),
                    profile_id=self.profile_id,
                    session_id=self._session(),
                    definition_id=definition_id,
                ),
                deadline=deadline,
            ),
            OperationContractReply,
        )
        if reply.contract.definition_id != definition_id:
            raise RefusalError(RefusalCode.INVALID_FRAME)
        try:
            return OperationPublicDefinitionDescriptionV1(
                contract=reply.contract, request_json_schema=reply.request_json_schema
            )
        except ValidationError:
            raise RefusalError(RefusalCode.INVALID_FRAME) from None

    def describe_each(
        self,
        definition_ids: tuple[str, ...],
        *,
        deadline: float,
        held: tuple[OperationContractHeld, ...] = (),
    ) -> OperationContractsReply:
        """Describe each named definition in one exchange, or learn why the runtime withholds it.

        A definition among ``held`` that this session may see at that same
        contract digest is answered as unchanged instead of described again.
        """
        reply = self._reply(
            self._connection.operation(
                OperationContracts(
                    request_id=uuid4(),
                    profile_id=self.profile_id,
                    session_id=self._session(),
                    definition_ids=definition_ids,
                    held=held,
                ),
                deadline=deadline,
            ),
            OperationContractsReply,
        )
        answered = [item.contract.definition_id for item in reply.descriptions]
        answered += [item.definition_id for item in reply.withheld]
        answered += list(reply.unchanged)
        if sorted(answered) != sorted(set(definition_ids)):
            raise RefusalError(RefusalCode.INVALID_FRAME)
        if not set(reply.unchanged) <= {item.definition_id for item in held}:
            raise RefusalError(RefusalCode.INVALID_FRAME)
        return reply

    def read_result_page(
        self,
        result: OperationResultProjectionRequestV1,
        page: ProjectionPageRequest,
        *,
        deadline: float,
    ) -> ProjectionPage:
        """Read one bounded public result page under this connection's current authority."""
        if not math.isfinite(deadline):
            raise ValueError("result deadline must be finite")
        remaining_budget(deadline)
        reply = self._reply(
            self.operation(
                OperationResultPage(
                    request_id=uuid4(),
                    profile_id=self.profile_id,
                    session_id=self._session(),
                    result=result,
                    page=page,
                ),
                deadline=deadline,
            ),
            OperationPage,
        )
        released = reply.page
        if (
            reply.operation_id != result.operation_id
            or released.offset != page.offset
            or released.total_bytes > PROJECTION_DOCUMENT_MAX_BYTES
            or (page.expected_digest is not None and released.document_digest != page.expected_digest)
        ):
            raise RefusalError(RefusalCode.INVALID_FRAME)
        try:
            released.decode()
        except ValueError:
            raise RefusalError(RefusalCode.INVALID_FRAME) from None
        remaining_budget(deadline)
        return released

    def read_result_document(
        self,
        result: OperationResultProjectionRequestV1,
        *,
        timeout: float = 60,
        deadline: float | None = None,
        page_timeout: float | None = None,
    ) -> dict[str, JsonValue]:
        """Read one canonical settled result whole, in a single exchange.

        The runtime applies the registered projector and current disclosure
        guard to the request and holds that guard until the last byte is
        written. No cache, reference or digest grants access. A refusal, a
        document that does not reproduce its announced digest, or the deadline
        discards the output. When supplied, ``page_timeout`` also bounds the
        exchange.
        """
        deadline = _result_deadline(timeout, deadline, page_timeout)
        remaining_budget(deadline)
        header, encoded = self.operation_document(
            OperationResultDocument(
                request_id=uuid4(), profile_id=self.profile_id, session_id=self._session(), result=result
            ),
            deadline=_result_page_deadline(deadline, page_timeout),
        )
        if header.operation_id != result.operation_id:
            raise RefusalError(RefusalCode.INVALID_FRAME)
        try:
            return _validated_result_document(encoded, header.total_bytes, header.document_digest, deadline)
        except (ValueError, TypeError, RecursionError):
            raise RefusalError(RefusalCode.INVALID_FRAME) from None


def _result_page_deadline(deadline: float, page_timeout: float | None) -> float:
    """Bound the next exchange by its own timeout and the whole document's budget."""
    return deadline if page_timeout is None else min(deadline, deadline_after(page_timeout))


def _result_deadline(timeout: float, deadline: float | None, page_timeout: float | None) -> float:
    timeout_deadline = deadline_after(timeout)
    if deadline is not None and not math.isfinite(deadline):
        raise ValueError("result deadline must be finite")
    effective = timeout_deadline if deadline is None else min(timeout_deadline, deadline)
    if page_timeout is not None:
        # Validate before any page is requested, including for an empty budget.
        deadline_after(page_timeout)
    return effective


def _validated_result_document(
    encoded: bytes, total: int | None, digest: ContentDigest | None, deadline: float
) -> dict[str, JsonValue]:
    """Require complete digest-verified canonical JSON within the remaining budget.

    The bytes must be exactly the canonical encoding of the object they parse
    to. That one comparison refuses a repeated member, a non-finite constant
    and any other spelling, so the parse itself needs no member-by-member
    checks: whatever it accepted more leniently cannot encode back to the
    same bytes.
    """
    if len(encoded) != total or sha256_hex(encoded) != digest:
        raise RefusalError(RefusalCode.INVALID_FRAME)
    parsed: object = json.loads(encoded)
    if type(parsed) is not dict:
        raise RefusalError(RefusalCode.INVALID_FRAME)
    document = cast(dict[str, JsonValue], parsed)
    if canonical_json_bytes(document) != encoded:
        raise RefusalError(RefusalCode.INVALID_FRAME)
    remaining_budget(deadline)
    return document
