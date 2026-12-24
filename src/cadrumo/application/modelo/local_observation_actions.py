"""Operator-supplied local filed observations for calculation prefill.

This module records local, non-official observations in the pending-local
layer of the cross-period calculation observation store, and clears them again.
Each recorded figure is an audited override: it names the actor, the reason and
what it replaced, and the official layer it may sit above is never destroyed.
It deliberately does not create a
:class:`ModeloRecord` and does not stamp :class:`ExternalEvidence`: the values are
operator-supplied scratch/local inputs that can feed relation and
``previous_filing`` calculation prefill, but they must never satisfy the
filing-grade clean-state proof that requires AEAT-backed evidence.

Each persisted observation is grounded against the law-determined
:class:`ModeloRevision` -- resolved structurally via ``select_revision``,
never a filing-grade snapshot, since recording a non-official local
observation is not itself a filing act -- and stored as provenance-bearing
:class:`CasillaObservation` rows, while the source kind stays explicitly
non-official.

See Also:
    :func:`~application.modelo.filed_revision_observation.prepare_filed_revision_observation`:
        Local-filing projection that uses ``app_filing`` rather than
        operator-manual source.
    :mod:`~application.calculations.cross_period_clean_state`:
        Classifies local observations as non-official for filing-grade readiness.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, ValidationError

from ...core.casilla_id import CasillaId, validated_casilla_id
from ...core.decimal.grammar import try_parse_canonical_decimal
from ...core.i18n.render import tr
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...core.time.clock import now
from ...domain.buckets.event import BucketEvent, BucketEventObjectType, BucketEventType
from ...domain.buckets.event_repository import bucket_event_history_write
from ...domain.buckets.protocols import BucketEventHistoryRepositoryProtocol
from ...domain.calculations.registry.bindings import (
    CasillaObservation,
    CasillaObservationValueKind,
    RegistryModeloObservation,
)
from ...domain.calculations.registry.casilla_membership import (
    casilla_noncanonical_reference_targets,
    casillas_by_id,
    format_noncanonical_casilla_reference,
    text_family_casilla_ids,
)
from ...domain.calculations.registry.errors import (
    RegistrySnapshotError,
    RegistryValidationError,
)
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.ids import RevisionId
from ...domain.calculations.registry.schema import ModeloRevision
from ...domain.calculations.registry.schema_scalars import validate_registry_text_scalar
from ...domain.calculations.registry.schema_surfaces import CasillaDefinition
from ...domain.modelos.codes import ModeloCode
from ...domain.modelos.work_unit_repository import WorkUnitCatalogueRepositoryProtocol
from ..calculations.m303_carry_ingress import (
    OperatorDispositionGap,
    m303_carry_derived_casilla_ids,
    operator_attested_m303_disposition,
)
from ..calculations.observations_repository import (
    CalculationObservationRepositoryProtocol,
    ObservationEnvelopePayload,
    ObservationOverride,
    ObservationSourceKind,
    ResultDispositionProjection,
    member_observation_key,
)
from .filing_import_refusal_profiles import FilingImportRefusalCause
from .filing_import_refusals import local_observation_refusal
from .modelo_bucket_events import build_modelo_bucket_event
from .registry_helpers import NUMERIC_CASILLA_DATA_TYPES
from .work_address_errors import ModeloWorkSelectorError
from .work_selection import ModeloWorkSelectionMode, ModeloWorkSelectorRequest, select_modelo_work_resolution

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.calculations.registry.schema_form_layouts import FormLayoutDefinition
    from .action_errors import ModeloLocalObservationError


@dataclass(frozen=True, slots=True)
class LocalObservationPorts:
    """Persistence authorities one operator observation override reads and co-commits."""

    bucket_id: str
    observation_repository: CalculationObservationRepositoryProtocol
    bucket_event_repository: BucketEventHistoryRepositoryProtocol
    work_unit_repository: WorkUnitCatalogueRepositoryProtocol


LOCAL_OBSERVATION_ACTION_CARRIES_DETAIL: Mapping[str, bool] = {
    "recorded": True,
    "cleared": False,
}
"""Whether each local-observation outcome carries the observation's own detail.

Recording an override states a revision, a source kind and the values it
overrides; clearing one states none of them, because the layer it removed is
what held them. The two results below are the typed halves of that split, and
this mapping is what a projection of either consults rather than restating it.
"""


class ModeloLocalObservationResult(BaseModel):
    """Result of recording one operator-supplied local observation.

    ``casilla_values`` is the record that now stands, as persisted: for a
    Modelo 303 that includes the kept rows of the record it restates and the
    carry rows derived from the stated figures, not only the stated casillas.
    """

    model_config = STRICT_FROZEN_CONFIG

    modelo: str
    filing_year: int
    period: Period
    member_nif: str | None = None
    revision_id: RevisionId
    observation_key: str
    source_kind: ObservationSourceKind
    casilla_values: dict[CasillaId, Decimal | str] = Field(min_length=1)
    captured_at: datetime
    captured_by: str
    override: ObservationOverride
    official_evidence: bool = False
    filing_record_created: bool = False
    aeat_accepted: bool = False


class ModeloLocalObservationClearResult(BaseModel):
    """Result of clearing one operator override from the pending-local layer."""

    model_config = STRICT_FROZEN_CONFIG

    modelo: str
    filing_year: int
    period: Period
    member_nif: str | None = None
    observation_key: str
    cleared_override: ObservationOverride
    cleared_at: datetime
    cleared_by: str
    reason: str
    effective_source_kind: ObservationSourceKind | None = None


def record_operator_local_observation[CasillaKey](
    *,
    modelo: str,
    filing_year: int,
    period: Period,
    casilla_values: Mapping[CasillaKey, object],
    reason: str,
    actor: str,
    ports: LocalObservationPorts,
    operation: PinnedAuthorityOperation,
    member_nif: str | None = None,
    clock: datetime | None = None,
) -> ModeloLocalObservationResult:
    """Persist an audited operator figure in the pending-local layer of one coordinate.

    The observation is grounded against the law-determined
    :class:`ModeloRevision` for ``modelo`` / ``filing_year`` /
    ``period``. Every supplied key must be a casilla id declared by that
    revision, or a printed number (including the revision's form-layout box
    number) naming exactly one; each value is typed by the casilla's declared
    data type. Every refused casilla is named in one refusal before the
    observation store is touched. Any modelo is recordable this way, 303
    included: the figure stays a local, non-official observation.

    A hand-recorded Modelo 303 is the operator's attestation of that return,
    so it carries the result disposition its own casillas decide and feeds the
    next period's compensación and the annual partition as ``operator_manual``
    evidence, never as official or justificante evidence. Restating some
    casillas of a stored 303 keeps the rest of that record, so one corrected
    figure never drops the carry; the carry pair itself is derived again.

    The persisted envelope uses ``source_kind="operator_manual"`` and carries
    the revision id as its stamp plus an :class:`ObservationOverride` naming
    the actor, the reason, and the envelope that was effective before. An
    official layer stays stored underneath. Calculation prefill then resolves
    the operator values, while cross-period clean-state verification still
    treats them as non-official local evidence. The envelope and a
    ``modelo.observation.overridden`` event commit together.

    Returns:
        A :class:`ModeloLocalObservationResult` describing the persisted local
        observation stamp.
    """
    captured_by, stated_reason = _required_audit_text(actor=actor, reason=reason)
    _require_period_year(filing_year=filing_year, period=period)
    revision = _load_revision(modelo=modelo, filing_year=filing_year, period=period, operation=operation)
    canonical_values = canonical_casilla_values(
        revision=revision,
        casilla_values=casilla_values,
        form_layout=operation.form_layout(modelo, revision.id),
    )
    observations = _observation_rows(revision=revision, casilla_values=canonical_values)
    captured_at = clock or now()
    key = member_observation_key(modelo, period, member_nif)
    repo = ports.observation_repository
    replaced = repo.load_observation_layers(modelo, period, member_nif=member_nif).effective
    carry_return = modelo == form_for_role("iva.periodic", authority=operation)
    if carry_return:
        observations = _restated_over_replaced(
            observations,
            replaced=replaced,
            revision=revision,
            derived=m303_carry_derived_casilla_ids(
                filing_year=filing_year, period=period.registry_token, operation=operation
            ),
        )
    observation = RegistryModeloObservation(
        modelo=modelo,
        filing_year=filing_year,
        period=period.registry_token,
        observations=observations,
    )
    result_disposition = (
        _attested_disposition(observation, replaced=replaced, revision=revision, operation=operation)
        if carry_return
        else None
    )
    override = ObservationOverride(
        actor=captured_by,
        reason=stated_reason,
        recorded_at=captured_at,
        replaced_source_kind=replaced.source_kind if replaced is not None else None,
        replaced_values=(
            {casilla_id: str(value) for casilla_id, value in replaced.observation.casilla_values.items()}
            if replaced is not None
            else {}
        ),
    )
    payload = repo.prepare_observation_envelope(
        observation,
        source_kind=ObservationSourceKind.OPERATOR_MANUAL,
        captured_at=captured_at,
        stamped_revision_id=revision.id,
        member_nif=member_nif,
        source_metadata={
            "local_observation_kind": "operator_supplied",
            "captured_by": captured_by,
            "official_evidence": "false",
            "filing_record_created": "false",
        },
        result_disposition=result_disposition,
        override=override,
        operation=operation,
    )
    replaced_kind = override.replaced_source_kind
    event = _override_event(
        ports=ports,
        event_type=BucketEventType.MODELO_OBSERVATION_OVERRIDDEN,
        modelo=modelo,
        period=period,
        member_nif=member_nif,
        actor=captured_by,
        occurred_at=captured_at,
        extra={
            "reason": stated_reason,
            "replaced_source_kind": replaced_kind.value if replaced_kind is not None else "",
            "casilla_count": str(len(canonical_values)),
        },
    )
    repo.secure_object_repository.apply_batch(
        (
            repo.to_secure_object_write(payload),
            bucket_event_history_write(ports.bucket_event_repository, (event,)),
        ),
    )
    return ModeloLocalObservationResult(
        modelo=modelo,
        filing_year=filing_year,
        period=period,
        member_nif=member_nif,
        revision_id=revision.id,
        observation_key=key,
        source_kind=ObservationSourceKind.OPERATOR_MANUAL,
        casilla_values={row.casilla_id: row.value for row in payload.observation.observations},
        captured_at=captured_at,
        captured_by=captured_by,
        override=override,
    )


def clear_operator_local_observation(
    modelo: str,
    filing_year: int,
    period: Period,
    *,
    member_nif: str | None = None,
    reason: str,
    actor: str,
    ports: LocalObservationPorts,
    clock: datetime | None = None,
) -> ModeloLocalObservationClearResult:
    """Remove the operator override from the pending-local layer of one coordinate.

    The official layer, when stored, becomes effective again. The removal and a
    ``modelo.observation.override_cleared`` event commit together.

    Raises:
        ModeloLocalObservationError: The coordinate holds no operator override
            in its pending-local layer, or the actor or reason is blank.
    """
    cleared_by, stated_reason = _required_audit_text(actor=actor, reason=reason)
    _require_period_year(filing_year=filing_year, period=period)
    repo = ports.observation_repository
    layers = repo.load_observation_layers(modelo, period, member_nif=member_nif)
    pending = layers.pending_local
    if pending is None or pending.override is None:
        raise local_observation_refusal(
            FilingImportRefusalCause.OVERRIDE,
            translated_message="application.modelo.errors.local_observation_override_missing",
            context={"modelo": modelo, "filing_year": filing_year, "period": period.registry_token},
        )
    cleared_at = clock or now()
    event = _override_event(
        ports=ports,
        event_type=BucketEventType.MODELO_OBSERVATION_OVERRIDE_CLEARED,
        modelo=modelo,
        period=period,
        member_nif=member_nif,
        actor=cleared_by,
        occurred_at=cleared_at,
        extra={
            "reason": stated_reason,
            "cleared_override_actor": pending.override.actor,
            "cleared_override_recorded_at": pending.override.recorded_at.isoformat(),
        },
    )
    repo.secure_object_repository.apply_batch(
        (
            *repo.clear_pending_local(modelo, period, member_nif=member_nif),
            bucket_event_history_write(ports.bucket_event_repository, (event,)),
        ),
    )
    return ModeloLocalObservationClearResult(
        modelo=modelo,
        filing_year=filing_year,
        period=period,
        member_nif=member_nif,
        observation_key=member_observation_key(modelo, period, member_nif),
        cleared_override=pending.override,
        cleared_at=cleared_at,
        cleared_by=cleared_by,
        reason=stated_reason,
        effective_source_kind=layers.official.source_kind if layers.official is not None else None,
    )


def _required_audit_text(*, actor: str, reason: str) -> tuple[str, str]:
    stated_actor = actor.strip()
    if not stated_actor:
        raise local_observation_refusal(
            FilingImportRefusalCause.AUDIT_TEXT,
            translated_message="application.modelo.errors.local_observation_actor_blank",
        )
    stated_reason = reason.strip()
    if not stated_reason:
        raise local_observation_refusal(
            FilingImportRefusalCause.AUDIT_TEXT,
            translated_message="application.modelo.errors.local_observation_reason_blank",
        )
    return stated_actor, stated_reason


def _require_period_year(*, filing_year: int, period: Period) -> None:
    if period.filing_year != filing_year:
        raise local_observation_refusal(
            FilingImportRefusalCause.COORDINATE,
            translated_message="application.modelo.errors.external_import_source_period_mismatch",
            context={"filing_year": filing_year, "period": period.registry_token},
        )


def _active_work_unit_id(ports: LocalObservationPorts, *, modelo: str, period: Period) -> str:
    """Return the one active work unit of the coordinate, or ``""`` when there is none or several."""
    try:
        resolution = select_modelo_work_resolution(
            ModeloWorkSelectorRequest(
                bucket_id=ports.bucket_id,
                modelo=ModeloCode(modelo),
                filing_year=period.filing_year,
                period=period,
            ),
            catalogue=ports.work_unit_repository.load(),
            bucket_id=ports.bucket_id,
            mode=ModeloWorkSelectionMode.ACTIVE_NATURAL,
        )
    except ModeloWorkSelectorError:
        return ""
    return resolution.work_unit.work_unit_id if resolution.work_unit is not None else ""


def _override_event(
    *,
    ports: LocalObservationPorts,
    event_type: BucketEventType,
    modelo: str,
    period: Period,
    member_nif: str | None,
    actor: str,
    occurred_at: datetime,
    extra: Mapping[str, str],
) -> BucketEvent:
    work_unit_id = _active_work_unit_id(ports, modelo=modelo, period=period)
    if work_unit_id:
        object_type, object_id = BucketEventObjectType.WORK_UNIT, work_unit_id
    else:
        object_type, object_id = BucketEventObjectType.BUCKET, ports.bucket_id
    return build_modelo_bucket_event(
        bucket_id=ports.bucket_id,
        event_type=event_type,
        occurred_at=occurred_at,
        actor=actor,
        object_type=object_type,
        object_id=object_id,
        payload={
            "work_unit_id": work_unit_id,
            "modelo": modelo,
            "filing_year": str(period.filing_year),
            "period": period.registry_token,
            "member_scoped": "true" if member_nif is not None else "false",
            **extra,
        },
    )


def _load_revision(
    *,
    modelo: str,
    filing_year: int,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> ModeloRevision:
    try:
        return operation.revision_for_context(modelo, filing_year=filing_year, period=period.registry_token)
    except RegistrySnapshotError as exc:
        raise local_observation_refusal(
            FilingImportRefusalCause.REVISION_AVAILABILITY,
            message=(
                f"local observation cannot be recorded because the registry revision is missing for "
                f"modelo={modelo!r} filing_year={filing_year} period={period.registry_token!r}"
            ),
            context={"modelo": modelo, "filing_year": filing_year, "period": period.registry_token},
        ) from exc


def _require_local_observation_values[CasillaKey](casilla_values: Mapping[CasillaKey, object]) -> None:
    """Require at least one operator value before touching registry state."""
    if not casilla_values:
        raise local_observation_refusal(
            FilingImportRefusalCause.OBSERVED_VALUES,
            translated_message="errors.error.error_modelos",
            context={"casilla_value_count": 0},
        )


class CasillaRefusalReason(StrEnum):
    """Why one stated casilla was not recorded; each names its context entry and words."""

    MALFORMED = "malformed"
    UNKNOWN = "unknown"
    AMBIGUOUS = "ambiguous"
    REPEATED = "repeated"
    NOT_AMOUNT = "not_amount"
    INVALID_TEXT = "invalid_text"
    UNSUPPORTED_TYPE = "unsupported_type"
    DECIDES_DISPOSITION = "decides_disposition"


_REFUSAL_WORDS_KEY = "application.modelo.errors.local_observation_casilla_refusal"
_CASILLAS_REFUSED_KEY = "application.modelo.errors.local_observation_casillas_refused"
# One context value stays well inside the public error-detail bound, which
# drops an over-long entry whole; the rest of a long list is counted instead.
_MAX_LISTED_TEXT = 1_500


@dataclass(slots=True)
class _CasillaFaults:
    """Every stated casilla the revision refuses, grouped by reason in the order stated."""

    by_reason: dict[CasillaRefusalReason, list[str]]

    def add(self, reason: CasillaRefusalReason, item: str) -> None:
        self.by_reason.setdefault(reason, []).append(item)

    def raise_if_any(self, revision: ModeloRevision) -> None:
        if self.by_reason:
            raise self.refusal(revision)

    def refusal(self, revision: ModeloRevision) -> ModeloLocalObservationError:
        context: dict[str, object] = {"revision_id": revision.id}
        sentences: list[str] = []
        refused_count = 0
        for reason in CasillaRefusalReason:
            items = self.by_reason.get(reason)
            if items is None:
                continue
            refused_count += len(items)
            listed = _bounded_listing(items)
            context[f"{reason.value}_casillas"] = listed
            sentences.append(tr(f"{_REFUSAL_WORDS_KEY}.{reason.value}", casillas=listed))
        context["refused_casilla_count"] = refused_count
        context["refused_casillas"] = "; ".join(sentences)
        return local_observation_refusal(
            FilingImportRefusalCause.OBSERVED_CASILLAS,
            translated_message=_CASILLAS_REFUSED_KEY,
            context=context,
        )


def _bounded_listing(items: list[str]) -> str:
    """Join ``items``, counting those past the bound rather than dropping the whole entry."""
    listed: list[str] = []
    length = 0
    for item in items:
        if listed and length + len(item) + 2 > _MAX_LISTED_TEXT:
            break
        listed.append(item[:_MAX_LISTED_TEXT])
        length += len(item) + 2
    omitted = len(items) - len(listed)
    text = ", ".join(listed)
    return text if not omitted else f"{text} (+{omitted})"


def _resolve_casilla_id(
    key: object,
    *,
    declared: Mapping[CasillaId, CasillaDefinition],
    revision: ModeloRevision,
    form_layout: FormLayoutDefinition | None,
    faults: _CasillaFaults,
) -> CasillaId | None:
    """Return the canonical id ``key`` names: itself, or the one casilla its printed number names."""
    try:
        casilla_id = validated_casilla_id(key, surface="local observation casilla")
    except ValueError:
        faults.add(CasillaRefusalReason.MALFORMED, repr(key))
        return None
    if casilla_id in declared:
        return casilla_id
    targets = casilla_noncanonical_reference_targets(revision, casilla_id, form_layout)
    if len(targets) == 1:
        return targets[0]
    if targets:
        faults.add(CasillaRefusalReason.AMBIGUOUS, format_noncanonical_casilla_reference(casilla_id, targets))
    else:
        faults.add(CasillaRefusalReason.UNKNOWN, casilla_id)
    return None


def _typed_casilla_value(
    stated: CasillaId,
    casilla: CasillaDefinition,
    value: object,
    *,
    faults: _CasillaFaults,
) -> Decimal | str | None:
    """Type ``value`` by the casilla's declared data type: an amount, or validated text."""
    data_type = str(casilla.data_type)
    if data_type in NUMERIC_CASILLA_DATA_TYPES:
        amount = _decimal_amount(value)
        if amount is None:
            faults.add(CasillaRefusalReason.NOT_AMOUNT, stated)
        return amount
    if casilla.id in text_family_casilla_ids((casilla,)):
        text = value if isinstance(value, str) else str(value) if isinstance(value, Decimal) else None
        if text is None:
            faults.add(CasillaRefusalReason.INVALID_TEXT, stated)
            return None
        try:
            return validate_registry_text_scalar(data_type, text)
        except (RegistryValidationError, ValidationError, TypeError, ValueError):
            faults.add(CasillaRefusalReason.INVALID_TEXT, stated)
            return None
    faults.add(CasillaRefusalReason.UNSUPPORTED_TYPE, f"{stated} ({data_type})")
    return None


def _decimal_amount(value: object) -> Decimal | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, str):
        return try_parse_canonical_decimal(value, max_fraction_digits=2)
    return None


def canonical_casilla_values[CasillaKey](
    *,
    revision: ModeloRevision,
    casilla_values: Mapping[CasillaKey, object],
    form_layout: FormLayoutDefinition | None = None,
) -> dict[CasillaId, Decimal | str]:
    """Validate and return registry-canonical local observation values.

    ``revision`` is a :class:`ModeloRevision`; ``form_layout`` is its own form
    layout, whose printed box numbers name casillas too. A key is a canonical
    ``casilla.id`` or a printed number naming exactly one casilla. Each value is
    typed by the casilla's declared data type: an amount for a numeric casilla,
    validated text for a text casilla. Every refused casilla is named, with why,
    in one refusal; nothing is recorded while any is refused.
    """
    _require_local_observation_values(casilla_values)
    declared = casillas_by_id(revision)
    faults = _CasillaFaults(by_reason={})
    canonical: dict[CasillaId, Decimal | str] = {}
    stated_by_id: dict[CasillaId, str] = {}
    for key, value in casilla_values.items():
        casilla_id = _resolve_casilla_id(
            key, declared=declared, revision=revision, form_layout=form_layout, faults=faults
        )
        if casilla_id is None:
            continue
        stated = str(key)
        first = stated_by_id.setdefault(casilla_id, stated)
        if first != stated:
            faults.add(CasillaRefusalReason.REPEATED, f"{first}, {stated} -> {casilla_id}")
            continue
        typed = _typed_casilla_value(stated, declared[casilla_id], value, faults=faults)
        if typed is not None:
            canonical[casilla_id] = typed
    faults.raise_if_any(revision)
    return canonical


def _restated_over_replaced(
    stated: tuple[CasillaObservation, ...],
    *,
    replaced: ObservationEnvelopePayload | None,
    revision: ModeloRevision,
    derived: frozenset[CasillaId],
) -> tuple[CasillaObservation, ...]:
    """The replaced record's rows the operator did not restate, then the stated ones.

    Rows the carry ingress derives itself are left out, so it derives them
    again from the figures that now stand.
    """
    if replaced is None or replaced.stamped_revision_id != revision.id:
        return stated
    restated = {item.casilla_id for item in stated}
    kept = tuple(
        item
        for item in replaced.observation.observations
        if item.casilla_id not in restated and item.casilla_id not in derived
    )
    return (*kept, *stated)


def _attested_disposition(
    observation: RegistryModeloObservation,
    *,
    replaced: ObservationEnvelopePayload | None,
    revision: ModeloRevision,
    operation: PinnedAuthorityOperation,
) -> ResultDispositionProjection:
    """The disposition a hand-recorded Modelo 303 attests, or a refusal naming the casilla that decides it."""
    decided = operator_attested_m303_disposition(
        observation,
        replaced=replaced.result_disposition if replaced is not None else None,
        operation=operation,
    )
    if isinstance(decided, OperatorDispositionGap):
        faults = _CasillaFaults(by_reason={})
        faults.add(CasillaRefusalReason.DECIDES_DISPOSITION, decided.casilla_id)
        raise faults.refusal(revision)
    return decided


def _observation_rows(
    *,
    revision: ModeloRevision,
    casilla_values: Mapping[CasillaId, Decimal | str],
) -> tuple[CasillaObservation, ...]:
    declared = casillas_by_id(revision)
    rows: list[CasillaObservation] = []
    for casilla_id, value in casilla_values.items():
        casilla = declared[casilla_id]
        try:
            rows.append(
                CasillaObservation(
                    casilla_id=casilla_id,
                    value_kind=(
                        CasillaObservationValueKind.TEXT
                        if isinstance(value, str)
                        else CasillaObservationValueKind.DECIMAL
                    ),
                    value=value,
                    legal_refs=casilla.legal_refs,
                    source_refs=casilla.source_refs,
                ),
            )
        except (RegistryValidationError, ValidationError, TypeError, ValueError) as exc:
            raise local_observation_refusal(
                FilingImportRefusalCause.OBSERVED_CASILLAS,
                translated_message="errors.error.error_modelos",
                context={"casilla": casilla_id, "revision_id": revision.id},
            ) from exc
    return tuple(rows)


__all__ = [
    "CasillaRefusalReason",
    "LocalObservationPorts",
    "ModeloLocalObservationClearResult",
    "ModeloLocalObservationResult",
    "canonical_casilla_values",
    "clear_operator_local_observation",
    "record_operator_local_observation",
]
