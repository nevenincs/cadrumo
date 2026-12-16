"""Modelo lifecycle guard for required calculation bindings.

The gate compares required binding declarations on a registry
:class:`ModeloRevision` with the binding ids resolved for a work-unit action.
Persisted replay checks derive those ids from a saved
:class:`CalculationRevision`.

This gate is deliberately M202-only and hard-blocking, with no exclusion for
``previous_filing`` / ``relation_prefill`` / ``manual_input`` sources — it is
NOT a stricter reimplementation of the generic, all-modelos, non-blocking
silent-zero advisory in
:func:`~cadrumo.application.modelo.calculation_source_staging.expected_but_missing_binding_ids`,
which explicitly excludes those three source kinds. The two gates answer
different questions for different reasons: this one refuses M202 lifecycle
actions outright when a declared binding has no resolved value at
all (Ley 27/2014 art. 40.2/40.3 requires every input of the method in force
present before a pago fraccionado can be computed; a binding only the other
method's section reads is no input), while the generic advisory flags a
narrower "present source produced no value" silent-zero shape across every
modelo without blocking. Collapsing either gate into the other would either
silence M202's hard stop or over-block every other modelo's advisory path —
this is a constraint-shape mismatch, not duplication, and the divergence is
intentional. Do not "fix" it by aligning the two.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from ...core.operator_action_enums import ActionEvidenceProvenance
from ...domain.calculations.registry.applicability_modelo202 import (
    art_40_3_method_applies,
    modelo_202_bindings_outside_method,
    modelo_202_modality_from_path_values,
)
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.ids import BindingId
from ...domain.calculations.registry.schema import BindingDefinition, ModeloRevision
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.work_unit import WorkUnit
from ...domain.user_profile.values import UserProfileFactValue
from ..overview.modelo202_instalment_evidence import art_40_3_election_reader
from ..user_profile.projections import profile_fact_index, record_to_path_values
from .action_errors import ModeloRequiredBindingsMissingError
from .preconditions import build_modelo_precondition_failure
from .profile_binding import resolve_profile_binding_value
from .refusal_door_verdicts import caller_defect_verdict

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from .work_profile import ModeloWorkProfile


def require_modelo_required_bindings_resolved(
    *,
    work_unit: WorkUnit,
    registry_revision: ModeloRevision,
    resolved_binding_ids: Iterable[BindingId],
    action: str,
    profile: ModeloWorkProfile,
    operation: PinnedAuthorityOperation,
) -> None:
    """Refuse M202 lifecycle work when declared bindings are absent.

    Args:
        work_unit: Modelo work unit whose action is being gated.
        registry_revision: Registry :class:`ModeloRevision` declaring the
            required bindings for the target modelo/year/period.
        resolved_binding_ids: Binding ids already supplied by the caller or
            source resolvers.
        action: Operator action name used in the refusal message.
        profile: The checked work profile, whose modality and art. 40.3
            election decide which method's section the instalment fills.
        operation: Caller-held authority operation.
    """
    missing = missing_modelo_required_binding_ids(
        work_unit=work_unit,
        registry_revision=registry_revision,
        resolved_binding_ids=resolved_binding_ids,
        not_required=_bindings_outside_the_method_in_force(
            work_unit, registry_revision, profile=profile, operation=operation
        ),
        authority=operation,
    )
    if not missing:
        return
    _raise_required_bindings_missing(work_unit=work_unit, missing_bindings=missing, action=action)


def require_persisted_revision_required_bindings_resolved(
    *,
    work_unit: WorkUnit,
    revision: CalculationRevision,
    action: str,
    operation: PinnedAuthorityOperation,
    profile: ModeloWorkProfile,
) -> None:
    """Refuse saved M202 revisions whose replay payload lacks required bindings.

    Args:
        work_unit: Modelo work unit whose persisted replay is being gated.
        revision: Saved :class:`CalculationRevision` carrying binding overrides
            from the previous calculation payload.
        action: Operator action name used in the refusal message.
        operation: Caller-held authority operation used to select the exact
            generation-pinned revision.
        profile: The checked work profile the action already loaded.
    """
    if str(work_unit.modelo) != form_for_role("sociedades.instalment", authority=operation):
        return
    registry_revision = operation.revision_for_context(
        str(work_unit.modelo),
        filing_year=work_unit.filing_year,
        period=work_unit.period.registry_token,
    )
    require_modelo_required_bindings_resolved(
        work_unit=work_unit,
        registry_revision=registry_revision,
        resolved_binding_ids=_persisted_binding_ids(revision.binding_overrides),
        action=action,
        profile=profile,
        operation=operation,
    )


def missing_modelo_required_binding_ids(
    *,
    work_unit: WorkUnit,
    registry_revision: ModeloRevision,
    resolved_binding_ids: Iterable[BindingId],
    not_required: frozenset[BindingId] = frozenset[BindingId](),
    authority: GovernedFactSource,
) -> tuple[BindingId, ...]:
    """Return required M202 binding ids absent from a resolved channel set.

    Args:
        work_unit: Modelo work unit whose target determines whether the M202
            required-binding gate applies.
        registry_revision: Registry :class:`ModeloRevision` whose binding
            declarations are inspected.
        resolved_binding_ids: Binding ids available from caller inputs or
            resolved source data.
        not_required: Declared bindings the instalment does not read, because
            only the LIS art. 40 method not in force reads them.
        authority: The pinned authority the registry role routing resolves against.
    """
    if str(work_unit.modelo) != form_for_role("sociedades.instalment", authority=authority):
        return ()
    resolved = frozenset(resolved_binding_ids) | not_required
    return tuple(
        sorted(binding.id for binding in registry_revision.bindings if binding.id not in resolved),
    )


def _bindings_outside_the_method_in_force(
    work_unit: WorkUnit,
    registry_revision: ModeloRevision,
    *,
    profile: ModeloWorkProfile,
    operation: PinnedAuthorityOperation,
) -> frozenset[BindingId]:
    """Return the bindings only the LIS art. 40 method not in force reads.

    The Modelo 202 instructions deduct the earlier instalments (clave [30]) only
    under art. 40.3; under art. 40.2 the instalment is 18 % of the base less the
    result of a declaration it complements. Where the method in force is not
    known, an unstated election or an incomplete modality, every declared
    binding stays required.
    """
    if str(work_unit.modelo) != form_for_role("sociedades.instalment", authority=operation):
        return frozenset[BindingId]()
    record = profile.record
    modality = modelo_202_modality_from_path_values(
        record_to_path_values(record), filing_year=work_unit.filing_year, authority=operation
    )
    elected = art_40_3_election_reader(record, schema=profile.profile_decode_context.schema)(work_unit.period)
    art_40_3 = art_40_3_method_applies(modality, elected=elected)
    if art_40_3 is None:
        return frozenset[BindingId]()
    return modelo_202_bindings_outside_method(
        registry_revision, art_40_3=art_40_3, filing_year=work_unit.filing_year, authority=operation
    )


def resolved_required_profile_binding_values(
    *,
    work_unit: WorkUnit,
    registry_revision: ModeloRevision,
    profile: ModeloWorkProfile,
    authority: GovernedFactSource,
) -> dict[BindingId, Decimal]:
    """Return M202 required profile bindings even when they are not formula-consumed.

    Args:
        work_unit: Modelo work unit whose target determines whether the M202
            required-binding profile lift applies.
        registry_revision: Registry :class:`ModeloRevision` whose required
            profile-sourced binding declarations are inspected.
        profile: The work profile the calculation already loaded and checked.
        authority: The pinned authority the registry role routing resolves against.
    """
    if str(work_unit.modelo) != form_for_role("sociedades.instalment", authority=authority):
        return {}
    facts = profile_fact_index(profile.record, profile.profile_decode_context.schema)
    return _resolved_profile_binding_values(registry_revision, facts)


def _resolved_profile_binding_values(
    registry_revision: ModeloRevision,
    facts: Mapping[str, UserProfileFactValue],
) -> dict[BindingId, Decimal]:
    """Resolve declared profile bindings into the Decimal calculation channel."""
    return dict(
        sorted(
            (binding.id, value)
            for binding in registry_revision.bindings
            if _binding_source_value(binding.source) == "profile"
            if (value := _profile_binding_decimal_value(binding, facts)) is not None
        ),
    )


def _profile_binding_decimal_value(
    binding: BindingDefinition,
    facts: Mapping[str, UserProfileFactValue],
) -> Decimal | None:
    """Project one resolved profile value into the required Decimal channel."""
    value = resolve_profile_binding_value(binding, facts)
    if value is None or isinstance(value, date):
        return None
    if isinstance(value, bool):
        return Decimal("1") if value else Decimal("0")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    return None


def _persisted_binding_ids(binding_overrides: Mapping[BindingId, str]) -> tuple[BindingId, ...]:
    return tuple(sorted(binding_overrides))


def _binding_source_value(source: object) -> str:
    value = getattr(source, "value", source)
    return str(value)


def _raise_required_bindings_missing(
    *,
    work_unit: WorkUnit,
    missing_bindings: tuple[BindingId, ...],
    action: str,
) -> None:
    period = work_unit.period.registry_token
    subject_leaf_key = {
        "calculate": "modelo.work.calculate",
        "verify": "modelo.work.verify",
        "file": "modelo.work.file",
    }.get(action)
    context = {
        "modelo": str(work_unit.modelo),
        "filing_year": work_unit.filing_year,
        "period": period,
        "missing_binding_count": len(missing_bindings),
        "missing_bindings": missing_bindings,
    }
    if subject_leaf_key is None:
        raise ModeloRequiredBindingsMissingError(
            context=context, precondition_verdict=caller_defect_verdict("required_bindings_gate_action")
        )
    raise ModeloRequiredBindingsMissingError(
        context=context,
        precondition_failure=build_modelo_precondition_failure(
            subject_leaf_key=subject_leaf_key,
            condition_id="modelo.work.required_bindings.resolved",
            scenario_id=f"{subject_leaf_key}.required_bindings_missing",
            evidence_id="modelo.work.required_bindings",
            evidence_values={
                "work_unit_id": work_unit.work_unit_id,
                "modelo": str(work_unit.modelo),
                "year": work_unit.filing_year,
                "period": period,
                "missing_binding_count": len(missing_bindings),
                "missing_binding_ids": "|".join(missing_bindings),
            },
            provenance=ActionEvidenceProvenance.REGISTRY_RECORD,
            action_id="operator.modelo.bindings.list",
            action_argument_values={
                "modelo": str(work_unit.modelo),
                "year": work_unit.filing_year,
                "period": period,
            },
        ),
    )
