"""Lifecycle mutations for modelo work units.

This module creates, lists, renames, and discards
:class:`~WorkUnit` records in the
:class:`~cadrumo.domain.modelos.work_unit_repository.WorkUnitCatalogueRepositoryProtocol`.
Each mutating action emits a typed event through
:class:`~cadrumo.domain.buckets.protocols.BucketEventHistoryRepositoryProtocol`, giving
:func:`cadrumo.application.modelo.history.assemble_work_unit_history` a complete
timeline from creation through discard.

The lifecycle layer mutates the work-unit catalogue only. It does not choose
visible filing targets (see :mod:`cadrumo.application.modelo.work_addressing`),
does not decide unsupported-modelo or applicability policy (see
:mod:`cadrumo.application.modelo.work_create_policy`), and does not persist
calculation revisions or filing records. Creation still performs the profile
readiness and registry revision/period gates before inserting the work unit, so
programmatic callers observe the same safety boundary as the CLI.

See Also:
    :mod:`cadrumo.application.modelo.work_addressing`:
        Resolves natural or exact operator targets before lifecycle mutation.
    :func:`cadrumo.application.modelo.history.assemble_work_unit_history`:
        Reads the emitted bucket events into a chronological work-unit timeline.
    :class:`CalculationRevision`:
        Defines calculation attempts and current/filed pointers under a work unit.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING

from pydantic import BaseModel, field_validator, model_validator

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.identifier_grammar import NamespacedId
from ...core.identity.hex_ids import CalculationRevisionId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.operator_action_enums import (
    ActionArgumentSource,
    ActionArgumentStatus,
    ActionEvidenceProvenance,
    NoRecoveryOutcome,
)
from ...core.period import Period
from ...core.time.clock import now as clock_utc_now
from ...domain.buckets.event import BucketEvent, BucketEventObjectType, BucketEventType
from ...domain.buckets.event_repository import bucket_event_history_write
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.censo_modelos import censo_ownership_refusing_work_units
from ...domain.calculations.registry.ids import RevisionId
from ...domain.contribuyente.ccaa import CCAA
from ...domain.modelos.codes import ModeloCode
from ...domain.modelos.repository import upsert_work_unit
from ...domain.modelos.work_unit import WorkUnit, WorkUnitCatalogue, WorkUnitState, derive_work_unit_id
from ...domain.modelos.work_unit_repository import WorkUnitCatalogueRepositoryProtocol
from ..operator_actions.models import ActionArgumentBinding, ActionReference, ConditionEvidence
from .action_errors import (
    CalculationRevisionNotFoundError,
    WorkUnitAlreadyDiscardedError,
    WorkUnitMutationRefusedError,
    WorkUnitNotFoundError,
)
from .lifecycle_clock_gate import (
    ModeloLifecycleClockOperation,
    require_lifecycle_clock_not_before,
    work_unit_ordering_instants,
)
from .modelo_bucket_events import build_modelo_bucket_event
from .preconditions import build_modelo_precondition_failure_for_scenario
from .registry_resources import reject_unknown_period_for_revision, reject_unknown_revision
from .work_lifecycle_ports import WorkLifecyclePorts

if TYPE_CHECKING:
    from .work_profile import ModeloWorkProfile


class ActiveWorkUnitUse(StrEnum):
    """Application operations that require a mutable work-unit lifecycle state."""

    CALCULATE = "calculate"
    IMPORT = "import"


class RevisionParentOperation(StrEnum):
    """Revision operations that require an active parent work unit."""

    VERIFY = "verify"
    FILE = "file"


@dataclass(frozen=True)
class _ActiveWorkUnitRefusal:
    """Canonical command-specific projection for one rejected discarded state."""

    subject_leaf_key: str
    scenario_id: str
    evidence_id: str
    translated_message: str


_ACTIVE_WORK_UNIT_REFUSALS: Mapping[ActiveWorkUnitUse, _ActiveWorkUnitRefusal] = MappingProxyType(
    {
        ActiveWorkUnitUse.CALCULATE: _ActiveWorkUnitRefusal(
            subject_leaf_key="modelo.work.calculate",
            scenario_id="modelo.work.calculate.lifecycle.discarded",
            evidence_id="modelo.work.calculate.lifecycle.observation",
            translated_message="application.modelo.errors.work_unit_discarded_cannot_calculate",
        ),
        ActiveWorkUnitUse.IMPORT: _ActiveWorkUnitRefusal(
            subject_leaf_key="modelo.filing_record.import",
            scenario_id="modelo.filing_record.import.lifecycle.discarded",
            evidence_id="modelo.filing_record.import.lifecycle.observation",
            translated_message="application.modelo.errors.work_unit_discarded_cannot_import",
        ),
    }
)


_REVISION_PARENT_DISCARDED_REFUSALS: Mapping[RevisionParentOperation, _ActiveWorkUnitRefusal] = MappingProxyType(
    {
        RevisionParentOperation.VERIFY: _ActiveWorkUnitRefusal(
            subject_leaf_key="modelo.work.verify",
            scenario_id="modelo.work.verify.calculation_revision.work_unit_target_discarded",
            evidence_id="modelo.work.verify.calculation_revision.addressing",
            translated_message="application.modelo.errors.calculation_revision_parent_work_unit_discarded",
        ),
        RevisionParentOperation.FILE: _ActiveWorkUnitRefusal(
            subject_leaf_key="modelo.work.file",
            scenario_id="modelo.work.file.calculation_revision.work_unit_target_discarded",
            evidence_id="modelo.work.file.calculation_revision.addressing",
            translated_message="application.modelo.errors.calculation_revision_parent_work_unit_discarded",
        ),
    }
)


class ModeloWorkLifecycleContinuation(BaseModel):
    """Application-owned forward path for one observed work-unit lifecycle state.

    The lifecycle service owns whether an observed work-unit state admits a
    concrete following action. The CLI only localizes this record and resolves
    its declared action through the live operator surface; it cannot choose a
    different action or manufacture a target argument.
    """

    model_config = STRICT_FROZEN_CONFIG

    notice_code: NamespacedId
    summary_locale_key: NamespacedId
    evidence: ConditionEvidence
    action: ActionReference | None = None
    argument_bindings: tuple[ActionArgumentBinding, ...] = ()
    no_recovery_outcome: NoRecoveryOutcome | None = None

    @field_validator("argument_bindings")
    @classmethod
    @pydantic_validation_boundary
    def _canonicalize_argument_bindings(
        cls,
        value: tuple[ActionArgumentBinding, ...],
    ) -> tuple[ActionArgumentBinding, ...]:
        """Require a unique, fully materialized continuation target."""
        names = tuple(item.argument_name for item in value)
        if len(set(names)) != len(names):
            raise ValueError("lifecycle continuation action argument names must be unique")
        if any(item.status is not ActionArgumentStatus.RESOLVED for item in value):
            raise ValueError("lifecycle continuation actions require resolved argument bindings")
        return tuple(sorted(value, key=lambda item: item.argument_name))

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_action_or_explicit_outcome(self) -> ModeloWorkLifecycleContinuation:
        """Keep each observed continuation either executable or explicitly closed."""
        if (self.action is None) == (self.no_recovery_outcome is None):
            raise ValueError("lifecycle continuation requires exactly one action or no_recovery_outcome")
        if self.action is None:
            if self.argument_bindings:
                raise ValueError("closed lifecycle continuations cannot carry action arguments")
            return self

        _validate_continuation_argument_bindings(self)
        return self


def _validate_continuation_argument_bindings(continuation: ModeloWorkLifecycleContinuation) -> None:
    for binding in continuation.argument_bindings:
        if binding.source is not ActionArgumentSource.VERDICT_CONTEXT:
            raise ValueError("lifecycle continuation arguments must derive from continuation evidence")
        source_key = binding.source_key
        if source_key is None:
            raise ValueError("lifecycle continuation arguments must name the evidence key they read")
        evidence_value = continuation.evidence.values.get(source_key)
        if evidence_value is None and source_key not in continuation.evidence.values:
            raise ValueError("lifecycle continuation arguments must reference an evidence fact")
        if type(binding.value) is not type(evidence_value) or binding.value != evidence_value:
            raise ValueError("lifecycle continuation argument value must match its evidence fact")


def _continuation_evidence(
    *,
    condition_id: str,
    evidence_id: str,
    values: Mapping[str, str | int | bool],
) -> ConditionEvidence:
    """Build the strictly factual state observation behind one continuation."""
    return ConditionEvidence(
        condition_id=condition_id,
        evidence_id=evidence_id,
        provenance=ActionEvidenceProvenance.APPLICATION_STATE,
        values=values,
    )


def lifecycle_continuation_for_work_list(
    work_units: Sequence[WorkUnit],
) -> ModeloWorkLifecycleContinuation:
    """Return the only honest continuation for a work-unit list observation."""
    work_unit_count = len(work_units)
    evidence = _continuation_evidence(
        condition_id="modelo.work.list.selection",
        evidence_id="modelo.work.list.observation",
        values={"work_unit_count": work_unit_count},
    )
    if work_unit_count == 0:
        return ModeloWorkLifecycleContinuation(
            notice_code="modelo.work.list.selection_required",
            summary_locale_key="cli.app.modelo.work.list_no_active_work_summary",
            evidence=evidence,
            no_recovery_outcome=NoRecoveryOutcome.OPERATOR_DECISION,
        )
    if work_unit_count != 1:
        return ModeloWorkLifecycleContinuation(
            notice_code="modelo.work.list.selection_required",
            summary_locale_key="cli.app.modelo.work.list_selection_required_summary",
            evidence=evidence,
            no_recovery_outcome=NoRecoveryOutcome.OPERATOR_DECISION,
        )

    work_unit = work_units[0]
    evidence = _continuation_evidence(
        condition_id="modelo.work.list.selection",
        evidence_id="modelo.work.list.observation",
        values={"work_unit_count": work_unit_count, "work_unit_id": work_unit.work_unit_id},
    )
    return ModeloWorkLifecycleContinuation(
        notice_code="modelo.work.list.next_action",
        summary_locale_key="cli.app.modelo.work.list_single_status_summary",
        evidence=evidence,
        action=ActionReference(action_id="operator.modelo.work.status"),
        argument_bindings=(
            ActionArgumentBinding(
                argument_name="work_unit_id",
                status=ActionArgumentStatus.RESOLVED,
                value=work_unit.work_unit_id,
                source=ActionArgumentSource.VERDICT_CONTEXT,
                source_key="work_unit_id",
            ),
        ),
    )


def lifecycle_continuation_for_work_history(
    work_unit: WorkUnit,
) -> ModeloWorkLifecycleContinuation:
    """Return the canonical state-inspection continuation for one history observation."""
    evidence = _continuation_evidence(
        condition_id="modelo.work.history.inspection",
        evidence_id="modelo.work.history.observation",
        values={"work_unit_id": work_unit.work_unit_id},
    )
    return ModeloWorkLifecycleContinuation(
        notice_code="modelo.work.history.next_action",
        summary_locale_key="cli.app.modelo.work.history_next_action_summary",
        evidence=evidence,
        action=ActionReference(action_id="operator.modelo.work.status"),
        argument_bindings=(
            ActionArgumentBinding(
                argument_name="work_unit_id",
                status=ActionArgumentStatus.RESOLVED,
                value=work_unit.work_unit_id,
                source=ActionArgumentSource.VERDICT_CONTEXT,
                source_key="work_unit_id",
            ),
        ),
    )


def lifecycle_continuation_for_work_status(
    work_unit: WorkUnit,
) -> ModeloWorkLifecycleContinuation:
    """Return calculation when the real calculation guard admits this unit, else its replacement."""
    facts: dict[str, str | int] = {"work_unit_id": work_unit.work_unit_id, "work_unit_state": work_unit.state.value}
    if work_unit.state is WorkUnitState.DESCARTADO:
        arguments = replacement_action_arguments(work_unit)
        return ModeloWorkLifecycleContinuation(
            notice_code="modelo.work.status.action_unavailable",
            summary_locale_key="cli.app.modelo.work.status_discarded_summary",
            evidence=_continuation_evidence(
                condition_id="modelo.work.status.calculation",
                evidence_id="modelo.work.status.observation",
                values={**facts, **arguments},
            ),
            action=ActionReference(action_id="operator.modelo.work.create"),
            argument_bindings=tuple(
                ActionArgumentBinding(
                    argument_name=name,
                    status=ActionArgumentStatus.RESOLVED,
                    value=value,
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key=name,
                )
                for name, value in arguments.items()
            ),
        )
    evidence = _continuation_evidence(
        condition_id="modelo.work.status.calculation",
        evidence_id="modelo.work.status.observation",
        values=facts,
    )
    if work_unit.state is not WorkUnitState.BORRADOR:
        raise ValueError(f"unhandled work-unit lifecycle state: {work_unit.state.value}")
    return ModeloWorkLifecycleContinuation(
        notice_code="modelo.work.status.next_action",
        summary_locale_key="cli.app.modelo.work.status_calculate_summary",
        evidence=evidence,
        action=ActionReference(action_id="operator.modelo.work.calculate"),
        argument_bindings=(
            ActionArgumentBinding(
                argument_name="work_unit_id",
                status=ActionArgumentStatus.RESOLVED,
                value=work_unit.work_unit_id,
                source=ActionArgumentSource.VERDICT_CONTEXT,
                source_key="work_unit_id",
            ),
        ),
    )


def _default_name(*, modelo: str, filing_year: int, period: Period) -> str:
    """Return the default display name for a fresh work unit."""
    return f"{modelo}-{filing_year}-{period.registry_token}"


def reject_superseded_censo_modelo(*, modelo: str, operation: PinnedAuthorityOperation) -> None:
    """Refuse a work unit for a censo modelo its registry ownership marks as superseded.

    Every creation entry calls this before resolving a revision, so the refusal
    names the superseded modelo and its successor rather than surfacing as a
    missing registry revision.
    """
    ownership = censo_ownership_refusing_work_units(modelo, operation=operation)
    if ownership is None:
        return
    evidence_values: dict[str, str | int | bool] = {
        "modelo": modelo,
        "superseded_by": ownership.superseded_by or "",
        "active_work_unit_allowed": False,
    }
    raise WorkUnitMutationRefusedError(
        translated_message="application.modelo.errors.work_unit_create_superseded_modelo",
        context=evidence_values,
        precondition_failure=build_modelo_precondition_failure_for_scenario(
            subject_leaf_key="modelo.work.create",
            scenario_id="modelo.work.create.censo.modelo_superseded",
            evidence_id="modelo.work.create.censo.ownership",
            evidence_values=evidence_values,
            provenance=ActionEvidenceProvenance.REGISTRY_RECORD,
        ),
    )


def _require_matching_creation_year(modelo: str, filing_year: int, period: Period, revision_id: RevisionId) -> None:
    if period.filing_year != filing_year:
        evidence_values = {
            "modelo": modelo,
            "filing_year": filing_year,
            "period_year": period.filing_year,
            "period": period.registry_token,
            "revision_id": revision_id,
            "filing_year_matches_period": False,
        }
        raise WorkUnitMutationRefusedError(
            translated_message="application.modelo.errors.work_unit_filing_year_period_mismatch",
            context=evidence_values,
            precondition_failure=build_modelo_precondition_failure_for_scenario(
                subject_leaf_key="modelo.work.create",
                scenario_id="modelo.work.create.period.filing_year.mismatch",
                evidence_id="modelo.work.create.period.observation",
                evidence_values=evidence_values,
                provenance=ActionEvidenceProvenance.APPLICATION_STATE,
            ),
        )


def create_work_unit(
    *,
    bucket_id: str,
    modelo: str,
    filing_year: int,
    period: Period,
    revision_id: RevisionId,
    name: str | None = None,
    actor: str = "system",
    causante_ccaa: CCAA | None = None,
    ports: WorkLifecyclePorts,
    operation: PinnedAuthorityOperation,
    clock: datetime | None = None,
    enforce_applicability: bool = True,
    profile: ModeloWorkProfile | None = None,
) -> WorkUnit:
    """Create or load the :class:`WorkUnit` for an exact filing target key.

    The key is ``bucket_id`` + ``modelo`` + ``filing_year`` + ``period`` +
    ``revision_id``. The revision id must be known to the bundled registry, the
    period must be declared for that revision, and the revision id must be the
    law-determined revision that
    :func:`~cadrumo.application.modelo.work_addressing.law_selected_revision_for_work_target`
    would select for ``(modelo, filing_year, period)`` alone -- this door
    re-confirms that pairing itself rather than trusting a caller to have
    resolved it, since a caller holding a stale or hand-picked revision id for
    the right modelo and a declared period would otherwise build a work unit
    under the wrong year's norms with no signal. The active profile must also
    be ready for the requested modelo work before any record is inserted.

    If the key already has a unit in use, that record is returned without
    emitting another creation event. Otherwise a BORRADOR work unit is inserted
    and a ``MODELO_WORK_UNIT_CREATED`` bucket event is appended.

    A DESCARTADO unit is never returned and never reopened. Where the target's
    last unit was discarded, the new one has an identity of its own and names
    the discarded one it replaces, in the record and in its creation event; the
    discarded unit stays as it was for audit.
    """
    reject_superseded_censo_modelo(modelo=modelo, operation=operation)
    _require_matching_creation_year(modelo, filing_year, period, revision_id)
    from .profile_readiness_gate import (
        require_existing_profile_baseline_ready_for_modelo_work,
        require_profile_ready_for_modelo_work,
    )

    profile_decode_context = operation.profile_decode_context()
    require_existing_profile_baseline_ready_for_modelo_work(
        bucket_id=bucket_id,
        modelo=modelo,
        filing_year=filing_year,
        period=period,
        enforce_applicability=enforce_applicability,
        profile_decode_context=profile_decode_context,
        operation=operation,
        profile=profile,
        revision_id=revision_id,
        for_filing=False,
    )
    reject_unknown_revision(modelo=modelo, revision_id=revision_id, operation=operation)
    reject_unknown_period_for_revision(modelo=modelo, revision_id=revision_id, period=period, operation=operation)
    from .work_addressing import law_selected_revision_for_work_target

    law_selected_revision_for_work_target(
        modelo=modelo,
        filing_year=filing_year,
        period=period,
        requested_revision_id=revision_id,
        operation=operation,
    )

    require_profile_ready_for_modelo_work(
        bucket_id=bucket_id,
        modelo=modelo,
        revision_id=revision_id,
        filing_year=filing_year,
        period=period,
        enforce_applicability=enforce_applicability,
        profile_decode_context=profile_decode_context,
        operation=operation,
        profile=profile,
        for_filing=False,
    )
    repo = ports.work_unit_repository
    bv_repo = ports.bucket_event_repository
    # Revisioned: the catalogue is composed into the co-commit below with the
    # creation event, so it cannot use a self-committing mutation, and an
    # unguarded read would rewrite the singleton row over a work unit another
    # caller created in between.
    catalogue, catalogue_revision_id = repo.load_revisioned()
    existing = catalogue.live_unit(bucket_id=bucket_id, modelo=modelo, period=period, revision_id=revision_id)
    if existing is not None:
        return existing
    unit = new_work_unit(
        catalogue,
        bucket_id=bucket_id,
        modelo=modelo,
        period=period,
        revision_id=revision_id,
        name=name,
        clock=clock or clock_utc_now(),
        causante_ccaa=causante_ccaa,
    )
    # One unit of work: the new work unit and MODELO_WORK_UNIT_CREATED. Emitted
    # through a separate write, an event-storage failure left the unit durable
    # while the history had no record that it was ever created.
    repo.save_with_secure_object_writes(
        upsert_work_unit(catalogue, unit),
        (bucket_event_history_write(bv_repo, (work_unit_created_event(unit, actor=actor),)),),
        expected_revision_id=catalogue_revision_id,
    )
    return unit


def new_work_unit(
    catalogue: WorkUnitCatalogue,
    *,
    bucket_id: str,
    modelo: str,
    period: Period,
    revision_id: RevisionId,
    clock: datetime,
    name: str | None = None,
    causante_ccaa: CCAA | None = None,
) -> WorkUnit:
    """Build the next unit for a filing target already admitted by its caller.

    ``catalogue`` is the :class:`WorkUnitCatalogue` the unit is about to join;
    it states which discarded unit of the target, if any, the new one replaces.
    """
    replaced = catalogue.discarded_unit_to_replace(bucket_id=bucket_id, modelo=modelo, period=period)
    replaced_id = None if replaced is None else replaced.work_unit_id
    return WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=bucket_id,
            modelo=modelo,
            filing_year=period.filing_year,
            period=period,
            revision_id=revision_id,
            replaces_work_unit_id=replaced_id,
        ),
        bucket_id=bucket_id,
        modelo=ModeloCode(modelo),
        filing_year=period.filing_year,
        period=period,
        revision_id=revision_id,
        name=name.strip()
        if name is not None and name
        else _default_name(modelo=modelo, filing_year=period.filing_year, period=period),
        created_at=clock,
        updated_at=clock,
        causante_ccaa=causante_ccaa,
        replaces_work_unit_id=replaced_id,
    )


def work_unit_created_event(unit: WorkUnit, *, actor: str) -> BucketEvent:
    """Build the creation event for the transaction that first saves the unit."""
    replaces = {} if unit.replaces_work_unit_id is None else {"replaces_work_unit_id": unit.replaces_work_unit_id}
    return build_modelo_bucket_event(
        bucket_id=unit.bucket_id,
        event_type=BucketEventType.MODELO_WORK_UNIT_CREATED,
        occurred_at=unit.created_at,
        actor=actor,
        object_type=BucketEventObjectType.WORK_UNIT,
        object_id=unit.work_unit_id,
        payload={
            "modelo": str(unit.modelo),
            "filing_year": str(unit.filing_year),
            "period": unit.period.registry_token,
            "revision_id": unit.revision_id,
            "name": unit.name,
            **replaces,
        },
    )


def list_work_units(
    *,
    bucket_id: str | None = None,
    include_discarded: bool = False,
    ports: WorkLifecyclePorts,
) -> tuple[WorkUnit, ...]:
    """Return :class:`WorkUnit` records, optionally filtered to one bucket.

    Discarded work units are hidden by default so operator-facing discovery sees
    only active draft roots. Pass ``include_discarded=True`` for audit/history
    views that need the abandoned records.
    """
    repo = ports.work_unit_repository
    catalogue = repo.load()
    units = tuple(
        unit
        for unit in catalogue.values()
        if (bucket_id is None or unit.bucket_id == bucket_id)
        and (include_discarded or unit.state is WorkUnitState.BORRADOR)
    )
    return tuple(
        sorted(
            units,
            key=lambda u: (
                u.bucket_id,
                u.filing_year,
                str(u.modelo),
                u.period.registry_token,
            ),
        ),
    )


def _work_unit_in_repository_bucket(
    work_unit_id: str,
    *,
    repository: WorkUnitCatalogueRepositoryProtocol,
    catalogue: WorkUnitCatalogue | None = None,
) -> WorkUnit:
    """Return the work unit addressed by ``work_unit_id`` within this bucket.

    :class:`WorkUnitCatalogue` may hold rows for more than one bucket -- which is
    why :func:`list_work_units` takes a bucket filter -- but the single-subject
    surfaces looked units up by id alone. A caller bound to bucket A could
    therefore read, rename, or discard a valid bucket-B unit and emit a
    lifecycle event scoped to B, bypassing the bucket authority at the command
    boundary entirely.

    A unit belonging to another bucket is reported as NOT FOUND rather than as a
    refusal: from this repository's scope it genuinely is not addressable, and a
    distinct refusal would confirm the existence of a work unit in a bucket the
    caller has no claim on.

    The check is skipped only when the repository resolved no bucket of its own,
    where there is no scope to compare against.
    """
    if catalogue is None:
        catalogue = repository.load()
    unit = catalogue.get(work_unit_id)
    repository_bucket = repository.bucket_id
    if unit is None or (repository_bucket is not None and unit.bucket_id != repository_bucket):
        raise WorkUnitNotFoundError(
            translated_message="application.modelo.errors.work_unit_not_found",
            context={"work_unit_id": work_unit_id},
        )
    return unit


def _work_unit_lifecycle_facts(work_unit: WorkUnit) -> dict[str, str | int]:
    """Return the primitive state coordinates carried by every lifecycle refusal."""
    return {
        "work_unit_id": work_unit.work_unit_id,
        "work_unit_state": work_unit.state.value,
        "modelo": str(work_unit.modelo),
        "filing_year": work_unit.filing_year,
        "period": work_unit.period.registry_token,
        "revision_id": work_unit.revision_id,
    }


def replacement_action_arguments(work_unit: WorkUnit) -> dict[str, str | int]:
    """Return the arguments that create the replacement of a discarded :class:`WorkUnit`."""
    return {
        "modelo": str(work_unit.modelo),
        "year": work_unit.filing_year,
        "period": work_unit.period.registry_token,
    }


def require_active_work_unit(
    work_units: WorkUnitCatalogue,
    *,
    work_unit_id: str,
    repository_bucket_id: str | None,
    use: ActiveWorkUnitUse,
) -> WorkUnit:
    """Resolve one scoped active work unit or raise its declared lifecycle refusal.

    Calculation and external-import operations share this guard so a discarded
    state has one authority for addressability, typed facts, and the declared
    verdict, which names the creation of the unit that replaces it. Callers
    select only their operation identity; they cannot recreate the
    state predicate or its action/no-recovery outcome.
    """
    work_unit = work_units.get(work_unit_id)
    if work_unit is None or (repository_bucket_id is not None and work_unit.bucket_id != repository_bucket_id):
        raise WorkUnitNotFoundError(
            translated_message="application.modelo.errors.work_unit_not_found",
            context={"work_unit_id": work_unit_id},
        )
    if work_unit.state is WorkUnitState.BORRADOR:
        return work_unit
    if work_unit.state is not WorkUnitState.DESCARTADO:
        raise ValueError(f"unhandled work-unit lifecycle state: {work_unit.state.value}")

    refusal = _ACTIVE_WORK_UNIT_REFUSALS[use]
    evidence_values = _work_unit_lifecycle_facts(work_unit)
    raise WorkUnitMutationRefusedError(
        translated_message=refusal.translated_message,
        context=evidence_values,
        precondition_failure=build_modelo_precondition_failure_for_scenario(
            subject_leaf_key=refusal.subject_leaf_key,
            scenario_id=refusal.scenario_id,
            evidence_id=refusal.evidence_id,
            evidence_values=evidence_values,
            provenance=ActionEvidenceProvenance.PERSISTED_STATE,
            action_argument_values=replacement_action_arguments(work_unit),
        ),
    )


def require_revision_parent_active(
    *,
    work_unit: WorkUnit,
    calculation_revision_id: CalculationRevisionId,
    operation: RevisionParentOperation,
) -> WorkUnit:
    """Admit a verify/file revision only while its persisted parent work unit is active."""
    if work_unit.state is WorkUnitState.BORRADOR:
        return work_unit
    if work_unit.state is not WorkUnitState.DESCARTADO:
        raise ValueError(f"unhandled work-unit lifecycle state: {work_unit.state.value}")
    refusal = _REVISION_PARENT_DISCARDED_REFUSALS[operation]
    evidence_values = {
        **_work_unit_lifecycle_facts(work_unit),
        "calculation_revision_id": calculation_revision_id,
    }
    raise CalculationRevisionNotFoundError(
        translated_message=refusal.translated_message,
        context=evidence_values,
        precondition_failure=build_modelo_precondition_failure_for_scenario(
            subject_leaf_key=refusal.subject_leaf_key,
            scenario_id=refusal.scenario_id,
            evidence_id=refusal.evidence_id,
            evidence_values=evidence_values,
            provenance=ActionEvidenceProvenance.PERSISTED_STATE,
            action_argument_values=replacement_action_arguments(work_unit),
        ),
    )


def get_work_unit(
    work_unit_id: str,
    *,
    ports: WorkLifecyclePorts,
) -> WorkUnit:
    """Return one :class:`WorkUnit` by id or raise :class:`WorkUnitNotFoundError`.

    Scoped to the repository's own bucket: a unit belonging to another bucket is
    not addressable here and reads as not found.
    """
    repo = ports.work_unit_repository
    return _work_unit_in_repository_bucket(work_unit_id, repository=repo)


def rename_work_unit(
    work_unit_id: str,
    new_name: str,
    *,
    actor: str,
    ports: WorkLifecyclePorts,
    clock: datetime | None = None,
    expected: WorkUnit | None = None,
) -> WorkUnit:
    """Update a :class:`WorkUnit` display name and emit a rename event.

    Discarded work units are immutable through this lifecycle surface.
    Successful renames preserve the content-addressed work-unit id and update
    only display metadata plus ``updated_at``.

    When an operator approved an observed unit, ``expected`` must still equal
    the loaded unit before any lifecycle event or encrypted write is prepared.
    The catalogue revision guards a concurrent change after this comparison.

    Scoped to the repository's own bucket: a unit belonging to another bucket is
    not addressable here, so an A-bound caller cannot rename a B unit and emit a
    B-scoped rename event.
    """
    repo = ports.work_unit_repository
    bv_repo = ports.bucket_event_repository
    # Revisioned: the catalogue is composed into the co-commit below with the
    # lifecycle event, so it cannot use a self-committing mutation, and an
    # unguarded read rewrites the whole singleton row over a unit another
    # caller created or changed in between.
    catalogue, catalogue_revision_id = repo.load_revisioned()
    existing = _work_unit_in_repository_bucket(work_unit_id, repository=repo, catalogue=catalogue)
    if expected is not None and expected != existing:
        raise WorkUnitMutationRefusedError(
            translated_message="errors.refused.modelo_work_rename_approval_stale",
            context={"work_unit_id": work_unit_id},
        )
    if existing.state is WorkUnitState.DESCARTADO:
        evidence_values = _work_unit_lifecycle_facts(existing)
        raise WorkUnitMutationRefusedError(
            translated_message="application.modelo.errors.work_unit_mutation_refused",
            context=evidence_values,
            precondition_failure=build_modelo_precondition_failure_for_scenario(
                subject_leaf_key="modelo.work.rename",
                scenario_id="modelo.work.rename.lifecycle.discarded",
                evidence_id="modelo.work.rename.lifecycle.observation",
                evidence_values=evidence_values,
                provenance=ActionEvidenceProvenance.PERSISTED_STATE,
                action_argument_values=replacement_action_arguments(existing),
            ),
        )
    now = clock or clock_utc_now()
    require_lifecycle_clock_not_before(
        now,
        operation=ModeloLifecycleClockOperation.RENAME,
        instants=work_unit_ordering_instants(existing),
    )
    cleaned_name = new_name.strip()
    cleaned_actor = actor.strip()
    renamed = existing.model_copy(update={"name": cleaned_name, "updated_at": now})
    # One unit of work: the renamed unit and MODELO_WORK_UNIT_RENAMED.
    renamed_event = build_modelo_bucket_event(
        bucket_id=renamed.bucket_id,
        event_type=BucketEventType.MODELO_WORK_UNIT_RENAMED,
        occurred_at=now,
        actor=cleaned_actor,
        object_type=BucketEventObjectType.WORK_UNIT,
        object_id=renamed.work_unit_id,
        payload={
            "modelo": str(renamed.modelo),
            "filing_year": str(renamed.filing_year),
            "period": renamed.period.registry_token,
            "previous_name": existing.name,
            "new_name": cleaned_name,
        },
    )
    repo.save_with_secure_object_writes(
        upsert_work_unit(catalogue, renamed),
        (bucket_event_history_write(bv_repo, (renamed_event,)),),
        expected_revision_id=catalogue_revision_id,
    )
    return renamed


def discard_work_unit(
    work_unit_id: str,
    *,
    actor: str,
    reason: str | None = None,
    ports: WorkLifecyclePorts,
    clock: datetime | None = None,
    expected: WorkUnit | None = None,
) -> WorkUnit:
    """Transition a :class:`WorkUnit` to ``DESCARTADO`` and emit a discard event.

    Discard is a durable state transition, not a physical delete. The work-unit
    record remains available for history/audit reads, a later create for the same
    filing target opens a new unit that replaces it, repeated discards refuse
    with :class:`WorkUnitAlreadyDiscardedError`, and active-listing callers must
    opt in with ``include_discarded=True`` to see the abandoned root.

    Scoped to the repository's own bucket: a unit belonging to another bucket is
    not addressable here, so an A-bound caller cannot discard a B unit and emit a
    B-scoped discard event.
    """
    repo = ports.work_unit_repository
    bv_repo = ports.bucket_event_repository
    # Revisioned: the catalogue is composed into the co-commit below with the
    # lifecycle event, so it cannot use a self-committing mutation, and an
    # unguarded read rewrites the whole singleton row over a unit another
    # caller created or changed in between.
    catalogue, catalogue_revision_id = repo.load_revisioned()
    existing = _work_unit_in_repository_bucket(work_unit_id, repository=repo, catalogue=catalogue)
    if expected is not None and expected != existing:
        raise WorkUnitMutationRefusedError(
            translated_message="errors.refused.modelo_work_discard_approval_stale",
            context={"work_unit_id": work_unit_id},
        )
    if existing.state is WorkUnitState.DESCARTADO:
        evidence_values = _work_unit_lifecycle_facts(existing)
        raise WorkUnitAlreadyDiscardedError(
            translated_message="application.modelo.errors.work_unit_already_discarded",
            context=evidence_values,
            precondition_failure=build_modelo_precondition_failure_for_scenario(
                subject_leaf_key="modelo.work.discard",
                scenario_id="modelo.work.discard.lifecycle.already_discarded",
                evidence_id="modelo.work.discard.lifecycle.observation",
                evidence_values=evidence_values,
                provenance=ActionEvidenceProvenance.PERSISTED_STATE,
            ),
        )
    now = clock or clock_utc_now()
    require_lifecycle_clock_not_before(
        now,
        operation=ModeloLifecycleClockOperation.DISCARD,
        instants=work_unit_ordering_instants(existing),
    )
    discarded = existing.model_copy(
        update={
            "state": WorkUnitState.DESCARTADO,
            "discarded_at": now,
            "discarded_by": actor.strip(),
            "discard_reason": reason.strip() if (reason is not None and reason) else None,
            "updated_at": now,
        },
    )
    # One unit of work: the discarded unit and MODELO_WORK_UNIT_DISCARDED.
    discarded_event = build_modelo_bucket_event(
        bucket_id=discarded.bucket_id,
        event_type=BucketEventType.MODELO_WORK_UNIT_DISCARDED,
        occurred_at=now,
        actor=discarded.discarded_by or actor.strip(),
        object_type=BucketEventObjectType.WORK_UNIT,
        object_id=discarded.work_unit_id,
        payload={
            "modelo": str(discarded.modelo),
            "filing_year": str(discarded.filing_year),
            "period": discarded.period.registry_token,
            "reason": discarded.discard_reason or "",
        },
    )
    repo.save_with_secure_object_writes(
        upsert_work_unit(catalogue, discarded),
        (bucket_event_history_write(bv_repo, (discarded_event,)),),
        expected_revision_id=catalogue_revision_id,
    )
    return discarded
