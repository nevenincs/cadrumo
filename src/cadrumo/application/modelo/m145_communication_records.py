"""Modelo 145 local communication record creation and read-back.

This module owns the bucket-local record lifecycle for the Modelo 145 payer
communication workflow. It validates operator-provided casilla values against
the active registry revision, persists the local record, renders the official
export layout, and records delivery/completion transitions without creating an
AEAT filing path.

See Also:
    :mod:`~cadrumo.application.modelo.m145_communication`
        Focused ownership contract consumed by this record service.
    :func:`~cadrumo.application.modelo.m145_communication.build_m145_communication_service_contract`
        Registry-backed ownership contract that refuses filing-like surfaces.
    :class:`~cadrumo.application.modelo.m145_communication_records.M145CommunicationCreateCommand`
        Strict create-command DTO consumed by
        :func:`~cadrumo.application.modelo.m145_communication_records.create_m145_communication_record`.
    :class:`~cadrumo.application.modelo.m145_communication_records.M145CommunicationRecord`
        Persisted bucket-local communication record handled by this module.
    :class:`~cadrumo.application.modelo.m145_communication_records.M145CommunicationValidationResult`
        Validation result returned before export and on explicit validation.
    :class:`~domain.calculations.registry.schema.ModeloRevision`
        Registry revision whose casillas, legal refs, source refs, and export
        layouts ground every record and rendered payload.
    :class:`~domain.calculations.registry.schema.RegistrySnapshot`
        Snapshot wrapper resolved before create, validate, and export work.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated

from pydantic import BaseModel, Field, NonNegativeInt, TypeAdapter, field_validator, model_validator

from ...core.casilla_id import CasillaId, validated_casilla_id_map
from ...core.decimal.grammar import DECIMAL_TEXT_MAX_LENGTH
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.export_layout_format import ExportLayoutFormat
from ...core.filing_year import FilingYear
from ...core.hashing import content_hash_hex, sha256_hex
from ...core.hex import Hex64Str
from ...core.i18n.render import tr
from ...core.identity.bucket import BucketId
from ...core.identity.digest import ContentDigest
from ...core.logging import get_logger
from ...core.modelo import Modelo
from ...core.models import STRICT_FROZEN_CONFIG, STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.time.clock import now
from ...domain.buckets.event import BucketEvent, BucketEventObjectType, BucketEventType
from ...domain.buckets.event_repository import bucket_event_history_write
from ...domain.calculations.registry.casilla_membership import (
    casillas_by_id,
    undeclared_casilla_ids,
)
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.calculations.registry.export import resolve_export_layout
from ...domain.calculations.registry.ids import RevisionId
from ...domain.calculations.registry.schema import ModeloRevision, RegistrySnapshot
from ...domain.calculations.registry.schema_exports import ExportRecordDefinition
from ...domain.calculations.registry.schema_references import RegistrySnapshotRef
from ...domain.calculations.registry.schema_surfaces import CasillaDefinition
from ...domain.calculations.registry.situacion_familiar_m145_catalogue import (
    require_situacion_familiar_m145,
)
from ...domain.filing.errors import FilingExportError
from ...domain.modelos.errors import ModeloError, ModeloExportError
from ..calculations.revision_carry_gate import revision_carry_outcome
from ..filing.shared_owner_refusal import refuse_written_shared_owners
from ..operations.error_detail import served_words_language
from .m145_communication import (
    M145_COMMUNICATION_SERVICE_OWNER,
    build_m145_communication_service_contract,
)
from .m145_communication_period import M145CommunicationPeriod
from .m145_communication_records_ports import M145CommunicationRecordsPorts
from .m145_communication_refusal_doors import m145_record_decision_verdict, m145_registry_defect_verdict
from .m145_communication_value_validation import (
    m145_amount_may_be_entered,
    m145_constraint_issue,
    m145_two_way_amount,
    m145_value_shape_issue,
)
from .modelo_bucket_events import build_modelo_bucket_event, emit_modelo_bucket_event
from .ports import FicheroBoeRecordRenderer
from .work_form_localization import localized_casilla_label, unnamed_casilla_label

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation

_LINE_ENDINGS: Mapping[str, bytes] = {"none": b"", "lf": b"\n", "crlf": b"\r\n"}
_M145_COMMUNICATION_EVENT_ACTOR = M145_COMMUNICATION_SERVICE_OWNER
_M145_FAMILY_SITUATION_ROLE = "modelo_145_perceptor_situacion_familiar"
_LOGGER = get_logger(__name__)

M145CommunicationRecordId = Hex64Str
M145CommunicationFieldValue = Annotated[str, Field(max_length=512)]


class M145CommunicationServiceError(ModeloError):
    """Base error for Modelo 145 local communication service failures."""


class M145CommunicationRecordNotFoundError(M145CommunicationServiceError):
    """Raised when a Modelo 145 communication record lookup targets no record."""


class M145CommunicationRecordAmbiguousError(M145CommunicationServiceError):
    """Raised when a Modelo 145 communication record prefix matches multiple records."""


class M145CommunicationRecordValidationError(M145CommunicationServiceError):
    """Raised when a Modelo 145 communication operation is blocked by validation.

    Each raise site carries the door of its cause: the operator's decision for
    stated values or stored coordinates, or a terminal verdict for registry
    declarations no operator action repairs.
    """


class M145CommunicationRecordExportError(M145CommunicationServiceError):
    """Raised when a Modelo 145 communication export cannot be rendered.

    A record the encoder cannot render is the operator's decision; an export
    design the registry declares unusably is terminal.
    """


class M145CommunicationRecordTransitionError(M145CommunicationServiceError):
    """Raised when a Modelo 145 communication state transition is not allowed."""


class M145CommunicationRecordState(StrEnum):
    """Creation-state vocabulary for local Modelo 145 communication records."""

    CREATED = "created"
    DELIVERED_TO_PAYER = "delivered_to_payer"
    LOCALLY_COMPLETED = "locally_completed"


class M145CommunicationValidationIssueKind(StrEnum):
    """Closed issue vocabulary for Modelo 145 local communication validation."""

    REVISION_MISMATCH = "revision_mismatch"
    SOURCE_AUTHORITY_MISMATCH = "source_authority_mismatch"
    UNDECLARED_CASILLA = "undeclared_casilla"
    MISSING_REQUIRED = "missing_required"
    INVALID_VALUE = "invalid_value"
    MISSING_SOURCE_AUTHORITY = "missing_source_authority"
    UNSUPPORTED_DATA_TYPE = "unsupported_data_type"


class M145CommunicationValidationIssue(BaseModel):
    """One registry-backed validation issue for a local communication record."""

    model_config = STRICT_FROZEN_CONFIG

    kind: M145CommunicationValidationIssueKind
    casilla_id: CasillaId | None = None
    data_type: str | None = None
    message: str = Field(min_length=1, max_length=512)
    legal_refs: tuple[str, ...] = ()
    source_refs: tuple[str, ...] = ()


class M145CommunicationAdvisoryKind(StrEnum):
    """What a stored communication record holds that a person should look at; none of it stops the record."""

    AMBIGUOUS_AMOUNT = "ambiguous_amount"


class M145CommunicationAdvisory(BaseModel):
    """One stored value that is used as it stands and that a person should check.

    ``ambiguous_amount`` is an amount whose point could also separate thousands,
    such as ``84.500``. ``read_as`` is the amount in euros it is read as, and
    ``message`` says so in the worker's language.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: M145CommunicationAdvisoryKind
    casilla_id: CasillaId
    read_as: str = Field(min_length=1, max_length=DECIMAL_TEXT_MAX_LENGTH)
    message: str = Field(min_length=1, max_length=1024)


class M145CommunicationValidationResult(BaseModel):
    """Registry-backed validation result for one local communication record."""

    model_config = STRICT_FROZEN_CONFIG

    schema_version: str = "1"
    communication_record_id: M145CommunicationRecordId
    bucket_id: BucketId
    service_owner: str = Field(
        default=M145_COMMUNICATION_SERVICE_OWNER,
        pattern=r"^cadrumo\.application\.modelo$",
    )
    modelo: str = Field(default=Modelo("145").value, pattern=r"^145$")
    communication_year: FilingYear
    period_token: M145CommunicationPeriod
    revision_id: RevisionId = Field(min_length=1)
    valid: bool
    issue_count: NonNegativeInt
    issues: tuple[M145CommunicationValidationIssue, ...]
    advisories: tuple[M145CommunicationAdvisory, ...] = ()
    legal_refs: tuple[str, ...]
    source_refs: tuple[str, ...]


class M145CommunicationExportResult(BaseModel):
    """Registry-layout export payload for one local communication record.

    ``byte_length`` and ``payload_sha256`` are a RECEIPT for ``payload``: the
    communication event records them, and later history is anchored on them
    rather than on the bytes. A receipt that does not describe its own payload
    is worse than no receipt, because it reads as verified provenance.
    """

    model_config = STRICT_FROZEN_CONFIG

    schema_version: str = "1"
    communication_record_id: M145CommunicationRecordId
    bucket_id: BucketId
    service_owner: str = Field(
        default=M145_COMMUNICATION_SERVICE_OWNER,
        pattern=r"^cadrumo\.application\.modelo$",
    )
    modelo: str = Field(default=Modelo("145").value, pattern=r"^145$")
    communication_year: FilingYear
    period_token: M145CommunicationPeriod
    revision_id: RevisionId = Field(min_length=1)
    export_layout_id: str = Field(min_length=1)
    encoding: str = Field(min_length=1)
    record_count: int = Field(ge=1)
    byte_length: int = Field(ge=1)
    payload_sha256: ContentDigest
    payload: bytes
    advisories: tuple[M145CommunicationAdvisory, ...] = ()
    legal_refs: tuple[str, ...]
    source_refs: tuple[str, ...]

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _receipt_describes_its_payload(self) -> M145CommunicationExportResult:
        """Confirm ``byte_length`` and ``payload_sha256`` measure ``payload``.

        The producer computes coherent values, so the happy path never exercises
        this. A public caller could construct the receipt directly with a false
        length or an all-zero digest and anchor downstream communication history
        on metadata that describes no payload at all -- and because the receipt
        is what history keeps, nothing later could detect the substitution.

        Recomputing from ``payload`` is the only check that cannot itself be
        fooled: comparing the two declared fields against each other would pass
        for any self-consistent pair of lies.
        """
        actual_length = len(self.payload)
        if self.byte_length != actual_length:
            raise ValueError(
                f"byte_length {self.byte_length} does not measure the payload ({actual_length} bytes)",
            )
        actual_digest = sha256_hex(self.payload)
        if self.payload_sha256 != actual_digest:
            raise ValueError("payload_sha256 does not digest the payload it accompanies")
        return self


class M145CommunicationCreateCommand(BaseModel):
    """Operator request to create a local Modelo 145 payer communication record."""

    model_config = STRICT_FROZEN_CONFIG

    communication_year: FilingYear
    period_token: M145CommunicationPeriod = M145CommunicationPeriod.COMMUNICATION
    field_values: dict[CasillaId, M145CommunicationFieldValue] = Field(min_length=1)
    note: str | None = Field(default=None, max_length=512)

    @field_validator("field_values", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _validate_field_value_keys(cls, value: object) -> object:
        if isinstance(value, Mapping):
            return validated_casilla_id_map(
                TypeAdapter(dict[object, object]).validate_python(value),
                surface="m145 communication field_values",
            )
        return value


def _validate_m145_transition_timestamps(
    created_at: datetime,
    delivered_at: datetime | None,
    completed_at: datetime | None,
) -> None:
    if delivered_at is not None and delivered_at < created_at:
        raise ValueError("delivered_to_payer_at must not precede created_at")
    if completed_at is not None and completed_at < created_at:
        raise ValueError("locally_completed_at must not precede created_at")
    if delivered_at is not None and completed_at is not None and completed_at < delivered_at:
        raise ValueError("locally_completed_at must not precede delivered_to_payer_at")


def _validate_m145_created_state_timestamps(
    delivered_at: datetime | None,
    completed_at: datetime | None,
) -> None:
    if delivered_at is not None or completed_at is not None:
        raise ValueError("created Modelo 145 communication records cannot carry transition timestamps")


def _validate_m145_delivered_state_timestamps(
    delivered_at: datetime | None,
    completed_at: datetime | None,
) -> None:
    if delivered_at is None:
        raise ValueError("delivered Modelo 145 communication records require delivered_to_payer_at")
    if completed_at is not None:
        raise ValueError("delivered Modelo 145 communication records cannot carry locally_completed_at")


def _validate_m145_completed_state_timestamps(
    delivered_at: datetime | None,
    completed_at: datetime | None,
) -> None:
    if delivered_at is None or completed_at is None:
        raise ValueError(
            "locally completed Modelo 145 communication records require delivery and completion timestamps",
        )


_M145_STATE_TIMESTAMP_VALIDATORS: Mapping[
    M145CommunicationRecordState,
    Callable[[datetime | None, datetime | None], None],
] = {
    M145CommunicationRecordState.CREATED: _validate_m145_created_state_timestamps,
    M145CommunicationRecordState.DELIVERED_TO_PAYER: _validate_m145_delivered_state_timestamps,
    M145CommunicationRecordState.LOCALLY_COMPLETED: _validate_m145_completed_state_timestamps,
}


def _validate_m145_state_timestamps(
    state: M145CommunicationRecordState,
    delivered_at: datetime | None,
    completed_at: datetime | None,
) -> None:
    validator = _M145_STATE_TIMESTAMP_VALIDATORS.get(state)
    if validator is not None:
        validator(delivered_at, completed_at)


class M145CommunicationRecord(BaseModel):
    """Persisted bucket-local Modelo 145 communication record."""

    model_config = STRICT_FROZEN_CONFIG

    communication_record_id: M145CommunicationRecordId
    bucket_id: BucketId
    service_owner: str = Field(
        default=M145_COMMUNICATION_SERVICE_OWNER,
        pattern=r"^cadrumo\.application\.modelo$",
    )
    modelo: str = Field(default=Modelo("145").value, pattern=r"^145$")
    communication_year: FilingYear
    period_token: M145CommunicationPeriod
    revision_id: RevisionId = Field(min_length=1)
    state: M145CommunicationRecordState = M145CommunicationRecordState.CREATED
    field_values: dict[CasillaId, M145CommunicationFieldValue] = Field(min_length=1)
    legal_refs: tuple[str, ...]
    source_refs: tuple[str, ...]
    created_at: datetime
    delivered_to_payer_at: datetime | None = None
    locally_completed_at: datetime | None = None
    note: str | None = Field(default=None, max_length=512)

    @property
    def registry_snapshot_ref(self) -> RegistrySnapshotRef:
        """Return the canonical coordinate represented by this record's distributed identity fields."""
        return RegistrySnapshotRef(
            modelo=self.modelo,
            revision_id=self.revision_id,
            modelo_year=self.communication_year,
            period=self.period_token.value,
        )

    @property
    def snapshot_id(self) -> str:
        """Return the communication record id under the generic name the snapshot repository expects."""
        return self.communication_record_id

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_local_transition_state(self) -> M145CommunicationRecord:
        _validate_m145_transition_timestamps(
            self.created_at,
            self.delivered_to_payer_at,
            self.locally_completed_at,
        )
        _validate_m145_state_timestamps(self.state, self.delivered_to_payer_at, self.locally_completed_at)
        return self


def _period_value(period_token: M145CommunicationPeriod | str) -> str:
    if isinstance(period_token, M145CommunicationPeriod):
        return period_token.value
    return M145CommunicationPeriod(period_token).value


def derive_m145_communication_record_id(
    *,
    bucket_id: BucketId,
    communication_year: int,
    period_token: M145CommunicationPeriod | str,
    revision_id: RevisionId,
    field_values: Mapping[str, str],
) -> M145CommunicationRecordId:
    """Return the content-addressed id for a Modelo 145 communication record."""
    canonical_values = dict(sorted(field_values.items()))
    return content_hash_hex(
        {
            "bucket_id": bucket_id.strip(),
            "modelo": Modelo("145").value,
            "communication_year": communication_year,
            "period_token": _period_value(period_token),
            "revision_id": revision_id,
            "field_values": canonical_values,
        },
    )


def m145_communication_record_object_key(bucket_id: str, communication_record_id: str) -> str:
    """Return the secure-object storage key for one Modelo 145 communication record."""
    return f"m145-communication:{bucket_id}:{communication_record_id}"


def _snapshot_for_command(
    command: M145CommunicationCreateCommand,
    *,
    operation: PinnedAuthorityOperation,
):
    return snapshot_for_scope(
        communication_year=command.communication_year,
        period_token=command.period_token,
        operation=operation,
    )


def snapshot_for_scope(
    *,
    communication_year: int,
    period_token: M145CommunicationPeriod,
    operation: PinnedAuthorityOperation,
) -> RegistrySnapshot:
    """Return the registry snapshot for a modelo 145 communication year and period."""
    contract = build_m145_communication_service_contract(
        filing_year=communication_year,
        period_token=period_token,
        operation=operation,
    )

    snapshot = operation.snapshot(
        Modelo("145").value,
        filing_year=communication_year,
        period=period_token.value,
    )
    contract_surfaces = frozenset(contract.surfaces)
    declared_surfaces = frozenset(str(link.surface) for link in snapshot.revision.application_links)
    if declared_surfaces != contract_surfaces:
        got = tuple(sorted(declared_surfaces))
        expected = tuple(sorted(contract_surfaces))
        _LOGGER.error(
            "m145 communication record contract mismatch expected_surfaces=%s declared_surfaces=%s",
            expected,
            got,
        )
        raise M145CommunicationRecordValidationError(
            f"Modelo 145 communication record expected surfaces {expected!r}; got {got!r}",
            context={"expected_surfaces": expected, "declared_surfaces": got},
            translated_message="application.modelo.errors.m145_application_surfaces_mismatch",
            precondition_verdict=m145_registry_defect_verdict(
                "application_surfaces",
                {"expected_surfaces": ", ".join(expected), "declared_surfaces": ", ".join(got)},
            ),
        )
    return snapshot


def _require_m145_record_coordinates_current(
    record: M145CommunicationRecord,
    *,
    operation: PinnedAuthorityOperation,
) -> M145CommunicationRecord:
    """Return a persisted M145 record only after shared-gate re-confirmation."""
    outcome = revision_carry_outcome(record.registry_snapshot_ref, operation=operation)
    if outcome.refused:
        raise M145CommunicationRecordValidationError(
            "Modelo 145 record registry coordinate cannot be re-confirmed: "
            f"{record.registry_snapshot_ref.revision_id}: {outcome.detail}",
            translated_message="application.modelo.errors.m145_record_registry_coordinate_not_current",
            precondition_verdict=m145_record_decision_verdict(
                "record_registry_coordinate", {"revision_id": str(record.registry_snapshot_ref.revision_id)}
            ),
        )
    return record


def read_m145_communication_record(
    communication_record_id: str,
    *,
    bucket_id: BucketId,
    ports: M145CommunicationRecordsPorts,
    operation: PinnedAuthorityOperation,
) -> M145CommunicationRecord:
    """Return one Modelo 145 communication record by id or unambiguous prefix."""
    try:
        record = ports.record_repository.resolve(communication_record_id)
    except M145CommunicationRecordNotFoundError:
        _LOGGER.warning(
            "m145 communication record lookup missing communication_record_id=%s",
            communication_record_id,
        )
        raise
    except M145CommunicationRecordAmbiguousError:
        _LOGGER.warning(
            "m145 communication record lookup ambiguous communication_record_id=%s",
            communication_record_id,
        )
        raise
    return _require_m145_record_coordinates_current(record, operation=operation)


def _m145_communication_event_payload(
    record: M145CommunicationRecord,
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    payload = {
        "communication_record_id": record.communication_record_id,
        "modelo": record.modelo,
        "communication_year": str(record.communication_year),
        "period": record.period_token.value,
        "revision_id": record.revision_id,
        "state": record.state.value,
    }
    if extra is not None:
        payload.update(extra)
    return payload


def _emit_m145_communication_event(
    record: M145CommunicationRecord,
    *,
    event_type: BucketEventType,
    occurred_at: datetime,
    actor: str,
    ports: M145CommunicationRecordsPorts,
    payload: Mapping[str, str] | None = None,
) -> BucketEvent:
    """Emit an event that records no persisted record state of its own.

    Used only by the export path, whose receipt is derived rather than stored:
    there is no record write for the event to be inconsistent with, so a
    standalone emit is correct there. Every transition that DOES change record
    state co-commits instead, through :func:`_build_m145_communication_event`.
    """
    return emit_modelo_bucket_event(
        repository=ports.bucket_event_repository,
        bucket_id=record.bucket_id,
        event_type=event_type,
        occurred_at=occurred_at,
        actor=actor,
        object_type=BucketEventObjectType.COMMUNICATION_RECORD,
        object_id=record.communication_record_id,
        payload=_m145_communication_event_payload(record, payload),
    )


def _build_m145_communication_event(
    record: M145CommunicationRecord,
    *,
    event_type: BucketEventType,
    occurred_at: datetime,
    actor: str,
    payload: Mapping[str, str] | None = None,
) -> BucketEvent:
    """Derive a communication event without persisting it.

    The derive half for transitions that must commit the event in the same unit
    of work as the record state it records.
    """
    return build_modelo_bucket_event(
        bucket_id=record.bucket_id,
        event_type=event_type,
        occurred_at=occurred_at,
        actor=actor,
        object_type=BucketEventObjectType.COMMUNICATION_RECORD,
        object_id=record.communication_record_id,
        payload=_m145_communication_event_payload(record, payload),
    )


def _save_m145_record_with_event(
    ports: M145CommunicationRecordsPorts,
    record: M145CommunicationRecord,
    event: BucketEvent,
) -> None:
    """Commit a transitioned record and its history event in one transaction.

    Saved first and emitted afterwards, an event-storage failure left the
    communication record in its new state with the history showing no
    transition -- an M145 lifecycle change the audit trail cannot account for.
    """
    ports.record_repository.save_with_secure_object_writes(
        record,
        (bucket_event_history_write(ports.bucket_event_repository, (event,)),),
    )


def _issue(
    kind: M145CommunicationValidationIssueKind,
    message: str,
    *,
    casilla: CasillaDefinition | None = None,
    casilla_id: CasillaId | None = None,
    legal_refs: tuple[str, ...] = (),
    source_refs: tuple[str, ...] = (),
) -> M145CommunicationValidationIssue:
    return M145CommunicationValidationIssue(
        kind=kind,
        casilla_id=casilla.id if casilla is not None else casilla_id,
        data_type=casilla.data_type if casilla is not None else None,
        message=message,
        legal_refs=tuple(casilla.legal_refs if casilla is not None else legal_refs),
        source_refs=tuple(casilla.source_refs if casilla is not None else source_refs),
    )


def validate_m145_communication_record(
    communication_record_id: str,
    *,
    bucket_id: BucketId,
    ports: M145CommunicationRecordsPorts,
    operation: PinnedAuthorityOperation,
) -> M145CommunicationValidationResult:
    """Validate one persisted Modelo 145 communication record against registry authority."""
    record = read_m145_communication_record(
        communication_record_id,
        bucket_id=bucket_id,
        ports=ports,
        operation=operation,
    )
    snapshot = snapshot_for_scope(
        communication_year=record.communication_year,
        period_token=record.period_token,
        operation=operation,
    )
    revision = snapshot.revision
    revision_legal_refs = tuple(sorted(revision.legal_refs))
    revision_source_refs = tuple(sorted(revision.source_refs))
    casillas = casillas_by_id(revision)
    issues = _m145_authority_issues(record, revision, revision_legal_refs, revision_source_refs)
    issues.extend(_m145_unknown_casilla_issues(record, revision, revision_legal_refs, revision_source_refs))
    issues.extend(_m145_declared_casilla_issues(record, casillas, operation=operation))

    result_issues = tuple(issues)
    return M145CommunicationValidationResult(
        communication_record_id=record.communication_record_id,
        bucket_id=record.bucket_id,
        communication_year=record.communication_year,
        period_token=record.period_token,
        revision_id=revision.id,
        valid=not result_issues,
        issue_count=len(result_issues),
        issues=result_issues,
        advisories=m145_communication_record_advisories(record, operation=operation),
        legal_refs=revision_legal_refs,
        source_refs=revision_source_refs,
    )


def m145_communication_record_advisories(
    record: M145CommunicationRecord,
    *,
    operation: PinnedAuthorityOperation,
) -> tuple[M145CommunicationAdvisory, ...]:
    """Name every stored amount that could be read two ways, with the amount it is read as."""
    casillas = casillas_by_id(
        snapshot_for_scope(
            communication_year=record.communication_year,
            period_token=record.period_token,
            operation=operation,
        ).revision
    )
    advisories: list[M145CommunicationAdvisory] = []
    for casilla_id, value in sorted(record.field_values.items()):
        casilla = casillas.get(casilla_id)
        read_as = None if casilla is None else m145_two_way_amount(casilla, value)
        if casilla is None or read_as is None:
            continue
        advisories.append(
            M145CommunicationAdvisory(
                kind=M145CommunicationAdvisoryKind.AMBIGUOUS_AMOUNT,
                casilla_id=casilla_id,
                read_as=read_as,
                message=tr(
                    "application.modelo.m145_advisory.ambiguous_amount",
                    box=_m145_box_words(casilla, communication_year=record.communication_year),
                    amount=read_as,
                    locale=served_words_language().value,
                ),
            )
        )
    return tuple(advisories)


def _m145_box_words(casilla: CasillaDefinition, *, communication_year: int) -> str:
    language = served_words_language()
    label = localized_casilla_label(casilla, language, ejercicio=communication_year)
    return (label or unnamed_casilla_label(language)).text


def _require_m145_entered_amounts(
    field_values: Mapping[CasillaId, str],
    revision: ModeloRevision,
    *,
    communication_year: int,
) -> None:
    """Refuse a stated amount that is not written the one way every amount is entered."""
    casillas = casillas_by_id(revision)
    refused = tuple(
        casillas[casilla_id]
        for casilla_id, value in field_values.items()
        if not m145_amount_may_be_entered(casillas[casilla_id], value)
    )
    if not refused:
        return
    _LOGGER.warning("m145 communication record create refused amount_count=%d", len(refused))
    casilla_ids = ", ".join(casilla.id for casilla in refused)
    boxes = ", ".join(_m145_box_words(casilla, communication_year=communication_year) for casilla in refused)
    raise M145CommunicationRecordValidationError(
        tr("application.modelo.errors.m145_amount_not_canonical", locale=served_words_language().value, boxes=boxes),
        translated_message="application.modelo.errors.m145_amount_not_canonical",
        context={"boxes": boxes, "casilla_ids": casilla_ids},
        precondition_verdict=m145_record_decision_verdict("record_amounts", {"casilla_ids": casilla_ids}),
    )


def _m145_authority_issues(
    record: M145CommunicationRecord,
    revision: ModeloRevision,
    legal_refs: tuple[str, ...],
    source_refs: tuple[str, ...],
) -> list[M145CommunicationValidationIssue]:
    issues: list[M145CommunicationValidationIssue] = []
    if record.revision_id != revision.id:
        issues.append(
            _issue(
                M145CommunicationValidationIssueKind.REVISION_MISMATCH,
                f"record revision {record.revision_id!r} does not match active registry revision {revision.id!r}",
                legal_refs=legal_refs,
                source_refs=source_refs,
            ),
        )
    if tuple(sorted(record.legal_refs)) != legal_refs or tuple(sorted(record.source_refs)) != source_refs:
        issues.append(
            _issue(
                M145CommunicationValidationIssueKind.SOURCE_AUTHORITY_MISMATCH,
                "record authority refs do not match the active registry revision authority refs",
                legal_refs=legal_refs,
                source_refs=source_refs,
            ),
        )
    return issues


def _m145_unknown_casilla_issues(
    record: M145CommunicationRecord,
    revision: ModeloRevision,
    legal_refs: tuple[str, ...],
    source_refs: tuple[str, ...],
) -> list[M145CommunicationValidationIssue]:
    return [
        _issue(
            M145CommunicationValidationIssueKind.UNDECLARED_CASILLA,
            f"casilla {casilla_id!r} is not declared by registry revision {revision.id!r}",
            casilla_id=casilla_id,
            legal_refs=legal_refs,
            source_refs=source_refs,
        )
        for casilla_id in sorted(undeclared_casilla_ids(revision, record.field_values))
    ]


def _m145_declared_casilla_issues(
    record: M145CommunicationRecord,
    casillas: Mapping[CasillaId, CasillaDefinition],
    *,
    operation: PinnedAuthorityOperation,
) -> list[M145CommunicationValidationIssue]:
    issues: list[M145CommunicationValidationIssue] = []
    for casilla in sorted(casillas.values(), key=lambda item: item.id):
        issues.extend(_m145_casilla_issues(record, casilla, operation=operation))
    return issues


def _m145_casilla_issues(
    record: M145CommunicationRecord,
    casilla: CasillaDefinition,
    *,
    operation: PinnedAuthorityOperation,
) -> list[M145CommunicationValidationIssue]:
    value = record.field_values.get(casilla.id)
    if casilla.required and (value is None or not value.strip()):
        missing = _issue(
            M145CommunicationValidationIssueKind.MISSING_REQUIRED,
            f"required casilla {casilla.id!r} is missing",
            casilla=casilla,
        )
    else:
        missing = None
    if value is None:
        return [] if missing is None else [missing]
    issues = [] if missing is None else [missing]
    issues.extend(_m145_value_issues(casilla, value, communication_year=record.communication_year, operation=operation))
    return issues


def _m145_value_issues(
    casilla: CasillaDefinition,
    value: str,
    *,
    communication_year: int,
    operation: PinnedAuthorityOperation,
) -> list[M145CommunicationValidationIssue]:
    issues: list[M145CommunicationValidationIssue] = []
    if not casilla.legal_refs or not casilla.source_refs:
        issues.append(
            _issue(
                M145CommunicationValidationIssueKind.MISSING_SOURCE_AUTHORITY,
                f"casilla {casilla.id!r} lacks registry legal/source authority",
                casilla=casilla,
            ),
        )
    value_issue = m145_value_shape_issue(casilla, value, authority=operation)
    if value_issue is not None:
        issues.append(
            _issue(
                M145CommunicationValidationIssueKind.INVALID_VALUE,
                f"casilla {casilla.id!r} {value_issue}",
                casilla=casilla,
            ),
        )
    registry_value_issue = _m145_registry_value_issue(
        casilla,
        value,
        communication_year=communication_year,
        operation=operation,
    )
    if value_issue is None and registry_value_issue is not None:
        issues.append(
            _issue(
                M145CommunicationValidationIssueKind.INVALID_VALUE,
                f"casilla {casilla.id!r} {registry_value_issue}",
                casilla=casilla,
            ),
        )
    if value_issue is None and casilla.data_type not in {"date", "integer", "money", "nif", "text", "year"}:
        issues.append(
            _issue(
                M145CommunicationValidationIssueKind.UNSUPPORTED_DATA_TYPE,
                f"casilla {casilla.id!r} uses unsupported data_type {casilla.data_type!r}",
                casilla=casilla,
            ),
        )
    constraint_issue = m145_constraint_issue(casilla, value)
    if constraint_issue is not None:
        issues.append(
            _issue(
                M145CommunicationValidationIssueKind.INVALID_VALUE,
                f"casilla {casilla.id!r} {constraint_issue}",
                casilla=casilla,
            ),
        )
    return issues


def _m145_registry_value_issue(
    casilla: CasillaDefinition,
    value: str,
    *,
    communication_year: int,
    operation: PinnedAuthorityOperation,
) -> str | None:
    """Validate the M145 family-situation value through its dated fact catalogue."""
    if casilla.semantic_role != _M145_FAMILY_SITUATION_ROLE:
        return None
    try:
        require_situacion_familiar_m145(
            value,
            effective_date=date(communication_year, 12, 31),
            authority=operation,
        )
    except RegistryValidationError as exc:
        return f"value is not a registry-declared Modelo 145 family-situation token: {exc}"
    return None


def _validation_issue_summary(result: M145CommunicationValidationResult) -> str:
    issue_kinds = tuple(issue.kind.value for issue in result.issues)
    return ", ".join(issue_kinds)


def _render_m145_export_record(
    record_definition: ExportRecordDefinition,
    record: M145CommunicationRecord,
    *,
    renderer: FicheroBoeRecordRenderer,
) -> bytes:
    """Render one registry-declared record through the injected renderer.

    Which record to render, and which operator-entered values it carries, are
    this layer's decisions. The fixed-width wire format is not: field
    coordinates, justification, padding and the character set all belong to the
    adapter that owns the AEAT format, and reach us only through
    :class:`FicheroBoeRecordRenderer`.

    The line terminator stays here deliberately. The renderer returns a bare
    body because terminator ownership belongs to whoever knows whether it is
    writing a lone record or one row of a larger file, and the registry
    declares it separately on ``record.line_ending``.
    """
    try:
        body = renderer.render_record_body(record_definition, field_values=record.field_values)
    except ModeloExportError as exc:
        raise M145CommunicationRecordExportError(
            f"Modelo 145 export record {record_definition.id!r} could not be rendered: {exc}",
            context={"export_record_id": record_definition.id, "reason": "canonical_fixed_width_encoder"},
            translated_message="application.modelo.errors.m145_export_record_not_encodable",
            precondition_verdict=m145_record_decision_verdict(
                "record_encodable", {"export_record_id": str(record_definition.id)}
            ),
        ) from exc
    return body + _LINE_ENDINGS[record_definition.line_ending]


def export_m145_communication_record(
    communication_record_id: str,
    *,
    bucket_id: BucketId,
    renderer: FicheroBoeRecordRenderer,
    ports: M145CommunicationRecordsPorts,
    operation: PinnedAuthorityOperation,
    actor: str = _M145_COMMUNICATION_EVENT_ACTOR,
) -> M145CommunicationExportResult:
    """Render one Modelo 145 communication record through the registry export layout.

    ``renderer`` is supplied by the composition root rather than resolved here:
    the fixed-width AEAT wire format is an adapter concern, and importing it
    from this layer is what the port exists to avoid.
    """
    validation = validate_m145_communication_record(
        communication_record_id,
        bucket_id=bucket_id,
        ports=ports,
        operation=operation,
    )
    if not validation.valid:
        _LOGGER.warning(
            "m145 communication record export refused communication_record_id=%s issue_count=%d",
            validation.communication_record_id,
            validation.issue_count,
        )
        raise M145CommunicationRecordValidationError(
            "Modelo 145 communication record cannot be exported until validation passes; "
            f"issues: {_validation_issue_summary(validation)}",
            context={
                "communication_record_id": validation.communication_record_id,
                "issue_count": validation.issue_count,
                "issue_kinds": tuple(issue.kind.value for issue in validation.issues),
            },
            translated_message="application.modelo.errors.m145_export_blocked_by_validation",
            precondition_verdict=m145_record_decision_verdict(
                "record_valid",
                {"issue_count": validation.issue_count, "issue_kinds": _validation_issue_summary(validation)},
            ),
        )
    record = read_m145_communication_record(
        communication_record_id,
        bucket_id=bucket_id,
        ports=ports,
        operation=operation,
    )
    snapshot = snapshot_for_scope(
        communication_year=record.communication_year,
        period_token=record.period_token,
        operation=operation,
    )
    resolved_layout = resolve_export_layout(snapshot)
    layout = resolved_layout.layout
    if layout.format is not ExportLayoutFormat.FIXED_WIDTH:
        raise M145CommunicationRecordExportError(
            f"Modelo 145 export layout {layout.id!r} uses unsupported format {layout.format!r}",
            context={"export_layout_id": layout.id, "format": layout.format, "reason": "unsupported_format"},
            translated_message="application.modelo.errors.m145_export_layout_format_unsupported",
            precondition_verdict=m145_registry_defect_verdict(
                "export_layout_format", {"export_layout_id": str(layout.id), "format": str(layout.format)}
            ),
        )
    records = tuple(sorted(layout.records, key=lambda item: item.order))
    if not records:
        raise M145CommunicationRecordExportError(
            f"Modelo 145 export layout {layout.id!r} declares no records",
            context={"export_layout_id": layout.id, "reason": "no_records"},
            translated_message="application.modelo.errors.m145_export_layout_without_records",
            precondition_verdict=m145_registry_defect_verdict(
                "export_layout_records", {"export_layout_id": str(layout.id)}
            ),
        )
    encodings = {record_definition.encoding for record_definition in records}
    if len(encodings) != 1:
        raise M145CommunicationRecordExportError(
            f"Modelo 145 export layout {layout.id!r} declares mixed encodings: {sorted(encodings)!r}",
            context={"export_layout_id": layout.id, "encodings": tuple(sorted(encodings)), "reason": "encodings"},
            translated_message="application.modelo.errors.m145_export_layout_mixed_encodings",
            precondition_verdict=m145_registry_defect_verdict(
                "export_layout_encoding", {"export_layout_id": str(layout.id)}
            ),
        )
    try:
        refuse_written_shared_owners(layout, registry_snapshot=snapshot, casilla_values=dict(record.field_values))
    except FilingExportError as exc:
        raise M145CommunicationRecordExportError(
            f"Modelo 145 export layout {layout.id!r} would write one box into unrelated cells",
            context={"export_layout_id": layout.id, "reason": "shared_casilla_cells_unadjudicated"},
            translated_message="application.modelo.errors.m145_export_layout_shared_cells",
            precondition_verdict=m145_registry_defect_verdict(
                "shared_casilla_cells", {"export_layout_id": str(layout.id)}
            ),
        ) from exc
    payload = b"".join(
        _render_m145_export_record(record_definition, record, renderer=renderer) for record_definition in records
    )
    result = M145CommunicationExportResult(
        communication_record_id=record.communication_record_id,
        bucket_id=record.bucket_id,
        communication_year=record.communication_year,
        period_token=record.period_token,
        revision_id=record.revision_id,
        export_layout_id=layout.id,
        encoding=records[0].encoding,
        record_count=len(records),
        byte_length=len(payload),
        payload_sha256=sha256_hex(payload),
        payload=payload,
        advisories=validation.advisories,
        legal_refs=tuple(sorted(layout.legal_refs)),
        source_refs=tuple(sorted(layout.source_refs)),
    )
    _emit_m145_communication_event(
        record,
        event_type=BucketEventType.MODELO_145_COMMUNICATION_EXPORTED,
        occurred_at=now(),
        actor=actor,
        ports=ports,
        payload={
            "export_layout_id": result.export_layout_id,
            "payload_sha256": result.payload_sha256,
            "byte_length": str(result.byte_length),
            "record_count": str(result.record_count),
        },
    )
    _LOGGER.info(
        "m145 communication record exported communication_record_id=%s export_layout_id=%s byte_length=%d",
        record.communication_record_id,
        result.export_layout_id,
        result.byte_length,
    )
    return result


def _m145_communication_record_with_updates(
    record: M145CommunicationRecord,
    **updates: object,
) -> M145CommunicationRecord:
    payload = record.model_dump()
    payload.update(updates)
    return M145CommunicationRecord.model_validate(payload)


def mark_m145_communication_record_delivered_to_payer(
    communication_record_id: str,
    *,
    bucket_id: BucketId,
    ports: M145CommunicationRecordsPorts,
    operation: PinnedAuthorityOperation,
    actor: str = _M145_COMMUNICATION_EVENT_ACTOR,
) -> M145CommunicationRecord:
    """Mark one valid local communication record as delivered to the payer."""
    repository = ports.record_repository
    record = _require_m145_record_coordinates_current(
        repository.resolve(communication_record_id),
        operation=operation,
    )
    if record.state in {
        M145CommunicationRecordState.DELIVERED_TO_PAYER,
        M145CommunicationRecordState.LOCALLY_COMPLETED,
    }:
        _LOGGER.debug(
            "m145 communication record delivery reused state communication_record_id=%s state=%s",
            record.communication_record_id,
            record.state.value,
        )
        return record
    validation = validate_m145_communication_record(
        record.communication_record_id,
        bucket_id=bucket_id,
        ports=ports,
        operation=operation,
    )
    if not validation.valid:
        _LOGGER.warning(
            "m145 communication record delivery refused communication_record_id=%s issue_count=%d",
            record.communication_record_id,
            validation.issue_count,
        )
        raise M145CommunicationRecordValidationError(
            "Modelo 145 communication record cannot be marked delivered to payer until validation passes; "
            f"issues: {_validation_issue_summary(validation)}",
            context={
                "communication_record_id": record.communication_record_id,
                "issue_count": validation.issue_count,
                "issue_kinds": tuple(issue.kind.value for issue in validation.issues),
            },
            translated_message="application.modelo.errors.m145_delivery_blocked_by_validation",
            precondition_verdict=m145_record_decision_verdict(
                "record_valid",
                {"issue_count": validation.issue_count, "issue_kinds": _validation_issue_summary(validation)},
            ),
        )
    transitioned_at = now()
    transitioned = _m145_communication_record_with_updates(
        record,
        state=M145CommunicationRecordState.DELIVERED_TO_PAYER,
        delivered_to_payer_at=transitioned_at,
    )
    # One unit of work: the transitioned record and its history event.
    transition_event = _build_m145_communication_event(
        transitioned,
        event_type=BucketEventType.MODELO_145_COMMUNICATION_DELIVERED_TO_PAYER,
        occurred_at=transitioned_at,
        actor=actor,
    )
    _save_m145_record_with_event(
        ports,
        transitioned,
        transition_event,
    )
    _LOGGER.info(
        "m145 communication record delivered_to_payer communication_record_id=%s",
        transitioned.communication_record_id,
    )
    return transitioned


def mark_m145_communication_record_locally_completed(
    communication_record_id: str,
    *,
    bucket_id: BucketId,
    ports: M145CommunicationRecordsPorts,
    operation: PinnedAuthorityOperation,
    actor: str = _M145_COMMUNICATION_EVENT_ACTOR,
) -> M145CommunicationRecord:
    """Mark one payer-delivered local communication record as locally completed."""
    repository = ports.record_repository
    record = _require_m145_record_coordinates_current(
        repository.resolve(communication_record_id),
        operation=operation,
    )
    if record.state is M145CommunicationRecordState.LOCALLY_COMPLETED:
        _LOGGER.debug(
            "m145 communication record completion reused state communication_record_id=%s state=%s",
            record.communication_record_id,
            record.state.value,
        )
        return record
    if record.state is not M145CommunicationRecordState.DELIVERED_TO_PAYER:
        _LOGGER.warning(
            "m145 communication record completion refused communication_record_id=%s state=%s",
            record.communication_record_id,
            record.state.value,
        )
        raise M145CommunicationRecordTransitionError(
            "Modelo 145 communication record must be delivered to payer before local completion",
            context={"communication_record_id": record.communication_record_id, "state": record.state.value},
            translated_message="application.modelo.errors.m145_record_not_delivered",
            precondition_verdict=m145_record_decision_verdict("record_delivered", {"state": record.state.value}),
        )
    transitioned_at = now()
    transitioned = _m145_communication_record_with_updates(
        record,
        state=M145CommunicationRecordState.LOCALLY_COMPLETED,
        locally_completed_at=transitioned_at,
    )
    # One unit of work: the transitioned record and its history event.
    transition_event = _build_m145_communication_event(
        transitioned,
        event_type=BucketEventType.MODELO_145_COMMUNICATION_LOCALLY_COMPLETED,
        occurred_at=transitioned_at,
        actor=actor,
    )
    _save_m145_record_with_event(
        ports,
        transitioned,
        transition_event,
    )
    _LOGGER.info(
        "m145 communication record locally_completed communication_record_id=%s",
        transitioned.communication_record_id,
    )
    return transitioned


def create_m145_communication_record(
    command: M145CommunicationCreateCommand,
    *,
    bucket_id: BucketId,
    ports: M145CommunicationRecordsPorts,
    operation: PinnedAuthorityOperation,
    actor: str = _M145_COMMUNICATION_EVENT_ACTOR,
) -> M145CommunicationRecord:
    """Persist a bucket-local Modelo 145 communication record.

    Creation stores the operator-provided registry casilla values as a local
    payer communication record. It validates that every value is keyed by a
    casilla declared in the active Modelo 145 registry revision and that every
    amount is written so that it reads one way only, persists the local record,
    and emits the communication-created bucket event.
    """
    snapshot = _snapshot_for_command(command, operation=operation)
    field_values = dict(sorted(command.field_values.items()))
    unknown = tuple(sorted(undeclared_casilla_ids(snapshot.revision, field_values)))
    if unknown:
        _LOGGER.warning(
            "m145 communication record create refused unknown_casilla_count=%d",
            len(unknown),
        )
        raise M145CommunicationRecordValidationError(
            f"Modelo 145 communication record contains undeclared casilla ids: {unknown!r}",
            context={"unknown_casilla_count": len(unknown), "unknown_casillas": unknown},
            translated_message="application.modelo.errors.m145_record_undeclared_casillas",
            precondition_verdict=m145_record_decision_verdict(
                "record_casillas", {"unknown_casilla_count": len(unknown)}
            ),
        )
    _require_m145_entered_amounts(field_values, snapshot.revision, communication_year=command.communication_year)

    record_id = derive_m145_communication_record_id(
        bucket_id=bucket_id,
        communication_year=command.communication_year,
        period_token=command.period_token,
        revision_id=snapshot.revision.id,
        field_values=field_values,
    )
    repository = ports.record_repository
    if repository.exists(record_id):
        _LOGGER.debug(
            "m145 communication record create reused existing communication_record_id=%s",
            record_id,
        )
        return _require_m145_record_coordinates_current(repository.load(record_id), operation=operation)

    record = M145CommunicationRecord(
        communication_record_id=record_id,
        bucket_id=bucket_id,
        communication_year=command.communication_year,
        period_token=command.period_token,
        revision_id=snapshot.revision.id,
        field_values=field_values,
        legal_refs=tuple(sorted(snapshot.revision.legal_refs)),
        source_refs=tuple(sorted(snapshot.revision.source_refs)),
        created_at=now(),
        note=command.note,
    )
    # One unit of work: the transitioned record and its history event.
    transition_event = _build_m145_communication_event(
        record,
        event_type=BucketEventType.MODELO_145_COMMUNICATION_CREATED,
        occurred_at=record.created_at,
        actor=actor,
    )
    _save_m145_record_with_event(
        ports,
        record,
        transition_event,
    )
    _LOGGER.info(
        "m145 communication record created communication_record_id=%s communication_year=%d period=%s",
        record.communication_record_id,
        record.communication_year,
        record.period_token.value,
    )
    return record


__all__ = [
    "M145CommunicationAdvisory",
    "M145CommunicationAdvisoryKind",
    "M145CommunicationCreateCommand",
    "M145CommunicationExportResult",
    "M145CommunicationFieldValue",
    "M145CommunicationRecord",
    "M145CommunicationRecordAmbiguousError",
    "M145CommunicationRecordExportError",
    "M145CommunicationRecordId",
    "M145CommunicationRecordNotFoundError",
    "M145CommunicationRecordState",
    "M145CommunicationRecordTransitionError",
    "M145CommunicationRecordValidationError",
    "M145CommunicationServiceError",
    "M145CommunicationValidationIssue",
    "M145CommunicationValidationIssueKind",
    "M145CommunicationValidationResult",
    "create_m145_communication_record",
    "derive_m145_communication_record_id",
    "export_m145_communication_record",
    "m145_communication_record_advisories",
    "m145_communication_record_object_key",
    "mark_m145_communication_record_delivered_to_payer",
    "mark_m145_communication_record_locally_completed",
    "read_m145_communication_record",
    "validate_m145_communication_record",
]
