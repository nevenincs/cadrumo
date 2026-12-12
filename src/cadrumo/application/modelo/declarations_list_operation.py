"""Recorded, exact-profile read of the declarations list, every row said in the filer's language.

``modelo.declarations.list`` joins the profile's local declarations with the
legal calendar inside the profile worker and returns the rows every frontend
lists, each with its state, group, next step and the AEAT's facts kept apart
from its own. Beside the rows it says what the list could read: every area of
the local declarations and every calendar source with its availability and
when it was read, so a list read in part, or with the AEAT's evidence never
captured, is never taken for a profile holding nothing; and it carries the
addresses the new-declaration dialog offers. It writes nothing and settles
with no effect.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Final, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.diagnostic_log import DiagnosticValue, diagnostic_phase, diagnostic_scope
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.external_constants import OutputLanguage
from ...core.logging import get_logger
from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ..operations.access_resolution import (
    LIFECYCLE_WHOLE_PROFILE_REGISTERED_RESULT_TAX_VALUES_ACCESS,
    OperationAccessContext,
    ResolvedOperationAccess,
    bind_replayed_period_independent_access,
)
from ..operations.capabilities import RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES
from ..operations.models import CredentialFreeOperationRequest, OperationRequest
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_access_request_profile_payload, require_operation_profile
from ..operations.read_capture import capture_read_result
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..overview.calendar_models import OverviewCalendarRange
from ..user_profile.access_errors import ProfileAccessRefusedError
from .declaration_targets import registry_deadline
from .declarations_calendar import DeclarationsCalendarProjectionV1, DeclarationsCalendarSource
from .declarations_list import (
    DeclarationListInputs,
    ModeloDeclarationsListSourceV1,
    ModeloDeclarationsListZoneV1,
    calendar_sources,
    deadline_note_words,
    declaration_list_rows,
    due_count,
    due_count_words,
    overdue_count,
    overdue_count_words,
    pending_count,
    source_notices,
    undetermined_count,
    undetermined_count_words,
    zone_states,
)
from .declarations_list_projection import (
    ModeloDeclarationCreationTargetV1,
    ModeloDeclarationListRowV1,
    RegistryDeadline,
    worded_creation_targets,
    worded_list_row,
)
from .declarations_workspace_contracts import DeclarationsWorkspaceProjectionV1

MODELO_DECLARATIONS_LIST_OPERATION_DEFINITION_ID = "modelo.declarations.list"

_LOGGER = get_logger(__name__)
_LIST_PHASE_EVENT: Final = "declarations_list_phase"

type DeclarationListReaderFactory = Callable[[str, PinnedAuthorityOperation], Callable[[], DeclarationListInputs]]
"""Bind the list's capture to one profile and the pinned authority of the read."""


class ModeloDeclarationsListRequest(CredentialFreeOperationRequest):
    """The exact profile and the language its rows are said in."""

    profile_id: UUID
    output_language: OutputLanguage


class ModeloDeclarationsListProjectionV1(BaseModel):
    """Every row of one profile's declarations list, in the order every frontend lists them."""

    model_config = STRICT_FROZEN_CONFIG

    result_version: Literal[1]
    profile_id: UUID
    output_language: OutputLanguage
    rows: tuple[ModeloDeclarationListRowV1, ...]
    #: How many rows the filer positively has to deal with: every one neither recorded nor only advised.
    pending_count: int = Field(ge=0)
    #: How many modelos the profile cannot yet say are owed, counted apart from ``pending_count``.
    undetermined_count: int = Field(ge=0)
    #: ``undetermined_count`` in the filer's language; ``None`` when it is zero.
    undetermined_count_words: str | None = None
    #: How many rows have a deadline already passed and still to meet, each counted by its own ``days_overdue``.
    overdue_count: int = Field(ge=0)
    #: ``overdue_count`` in the filer's language; ``None`` when it is zero.
    overdue_count_words: str | None = None
    #: How many rows have a deadline still open to meet, each counted by its own ``days_remaining``.
    due_count: int = Field(ge=0)
    #: ``due_count`` in the filer's language; ``None`` when it is zero.
    due_count_words: str | None = None
    #: Every area of the local declarations, in canonical order, with whether it could be read and when.
    zones: tuple[ModeloDeclarationsListZoneV1, ...]
    #: Every source of the filing calendar, with whether it could be read and when.
    sources: tuple[ModeloDeclarationsListSourceV1, ...]
    #: What the list says beside its rows about what it could read, in the filer's language.
    notices: tuple[str, ...] = ()
    #: Which holidays the listed deadlines leave out, when an open one is not final.
    deadline_note_words: str | None = None
    #: The addresses the new-declaration dialog offers.
    creation_targets: tuple[ModeloDeclarationCreationTargetV1, ...] = ()

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _each_row_once(self) -> Self:
        if len({row.key for row in self.rows}) != len(self.rows):
            raise ValueError("the declarations list repeats a row")
        return self


def _list_phase(phase: str) -> AbstractContextManager[dict[str, DiagnosticValue]]:
    """Record how long one phase of the list read took, and what it counted."""
    return diagnostic_phase(
        _LOGGER,
        _LIST_PHASE_EVENT,
        phase,
        fields={"definition_id": MODELO_DECLARATIONS_LIST_OPERATION_DEFINITION_ID},
    )


class ModeloDeclarationsListExecutor:
    """Capture the list under the pinned authority inside profile custody."""

    def __init__(self, reader_factory: DeclarationListReaderFactory) -> None:
        """Retain the composition-owned exact-profile capture."""
        self._reader_factory = reader_factory

    async def execute(
        self, request: OperationRequest[ModeloDeclarationsListRequest], context: OperationExecutorContext
    ) -> str:
        """Store one encrypted list without writing domain state."""
        payload = request.payload
        if request.definition_id != MODELO_DECLARATIONS_LIST_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(MODELO_DECLARATIONS_LIST_OPERATION_DEFINITION_ID)
        operation = context.authority_operation

        def read() -> ModeloDeclarationsListProjectionV1:
            with validating_governed_facts(operation), _list_phase("read"):
                with _list_phase("reader_binding"):
                    capture = self._reader_factory(str(payload.profile_id), operation)
                with _list_phase("capture") as measured:
                    inputs = capture()
                    measured["item_count"] = None if inputs.workspace is None else len(inputs.workspace.declarations)
                if inputs.workspace is None:
                    raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
                return project_declarations_list(
                    payload,
                    inputs.workspace,
                    inputs.calendar,
                    dated_by_registry=lambda modelo, period: registry_deadline(modelo, period, operation=operation),
                    activity_start_unanswered=inputs.activity_start_unanswered,
                )

        # The seconds the whole call takes beyond "read" are the thread hop and the encrypted result write.
        with diagnostic_scope(), _list_phase("read_and_store"):
            return await capture_read_result(context, read, task_name="modelo-declarations-list")


def project_declarations_list(
    payload: ModeloDeclarationsListRequest,
    workspace: DeclarationsWorkspaceProjectionV1,
    calendar: DeclarationsCalendarProjectionV1,
    *,
    dated_by_registry: RegistryDeadline,
    activity_start_unanswered: bool = False,
) -> ModeloDeclarationsListProjectionV1:
    """Say one profile's list in the language asked for: its rows, what it could read, and what may be started.

    ``dated_by_registry`` dates a period the dialog offers that the calendar does not list, from the
    registry's own filing window for it.
    """
    language = payload.output_language
    with _list_phase("rows") as measured:
        rows = declaration_list_rows(workspace, calendar)
        measured["item_count"] = len(rows)
    with _list_phase("wording"):
        return ModeloDeclarationsListProjectionV1(
            result_version=1,
            profile_id=payload.profile_id,
            output_language=language,
            rows=tuple(worded_list_row(row, language, workspace.filings) for row in rows),
            pending_count=pending_count(rows),
            undetermined_count=undetermined_count(rows),
            undetermined_count_words=undetermined_count_words(rows, language),
            overdue_count=overdue_count(rows),
            overdue_count_words=overdue_count_words(rows, language),
            due_count=due_count(rows),
            due_count_words=due_count_words(rows, language),
            zones=zone_states(workspace, language),
            sources=calendar_sources(calendar, language),
            notices=source_notices(workspace, calendar, language, activity_start_unanswered=activity_start_unanswered),
            deadline_note_words=deadline_note_words(rows, language),
            creation_targets=worded_creation_targets(
                rows,
                workspace.creation_targets,
                language,
                as_of=calendar.as_of,
                dated_by_registry=dated_by_registry,
                listed_range=_listed_range(calendar),
            ),
        )


def _listed_range(calendar: DeclarationsCalendarProjectionV1) -> OverviewCalendarRange | None:
    """The dates the calendar lists deadlines between, ``None`` when its schedule could not be read."""
    schedule = next(
        (source for source in calendar.sources if source.source is DeclarationsCalendarSource.SCHEDULE), None
    )
    return calendar.query_range if schedule is not None and schedule.availability.is_observable else None


def build_modelo_declarations_list_definition(reader_factory: DeclarationListReaderFactory) -> OperationDefinition:
    """Declare one credential-free request with an encrypted result."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=MODELO_DECLARATIONS_LIST_OPERATION_DEFINITION_ID,
        request_type=ModeloDeclarationsListRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=ModeloDeclarationsListProjectionV1,
        executor_type=ModeloDeclarationsListExecutor,
        build=lambda: ModeloDeclarationsListExecutor(reader_factory),
        capabilities=RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES,
    )


def build_modelo_declarations_list_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Require unrestricted whole-profile consent: the list names every period's declarations."""

    def resolve(request: OperationRequest[BaseModel], context: OperationAccessContext, /) -> ResolvedOperationAccess:
        require_access_request_profile_payload(
            request,
            definition_id=definition.definition_id,
            payload_type=ModeloDeclarationsListRequest,
            access_profile_id=context.profile_id,
        )
        return bind_replayed_period_independent_access(
            context, LIFECYCLE_WHOLE_PROFILE_REGISTERED_RESULT_TAX_VALUES_ACCESS, definition_id=request.definition_id
        )

    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=ModeloDeclarationsListProjectionV1,
        access_resolver=resolve,
    )


__all__ = [
    "MODELO_DECLARATIONS_LIST_OPERATION_DEFINITION_ID",
    "DeclarationListReaderFactory",
    "ModeloDeclarationsListExecutor",
    "ModeloDeclarationsListProjectionV1",
    "ModeloDeclarationsListRequest",
    "build_modelo_declarations_list_definition",
    "build_modelo_declarations_list_registration",
    "project_declarations_list",
]
