"""Relation prefill: resolve registry relations from prior filings.

One of three distinct prefill tiers, NOT to be merged: this is the
RELATION tier (cross-revision aggregations declared as
``relation_prefill`` providers). The other two are the previous-filing
direct-carry tier (:mod:`application.calculations.binding_prefill`)
and the AEAT borrador pre-fill tier (the registry ``aeat_prefilled`` flag,
an AEAT-live source). Each names a different mechanism and source; they
share only the word "prefill".

Sits between the engine and the local observation store. The engine
asks "what's the resolved value of every relation this revision
declares?" and this module answers by consulting a
:class:`RegistrySnapshot` to enumerate the declared relations. The
same-modelo first-period default resolver reads the relations and
bindings declared on one :class:`ModeloRevision` directly:

1. Reading the revision's relations to determine ``source_modelo``,
   ``source_revision_selector``, ``source_periods``, ``source_casilla_id``,
   and ``aggregation.op``.
2. Scanning the local
   :class:`~application.calculations.observations_repository.CalculationObservationRepositoryProtocol`
   for prior :class:`RegistryModeloObservation` filings matching the source
   quadruple.
3. Folding the source filings' casilla values through the declared
   aggregation op (``sum``, ``copy``).
4. Returning a
   :class:`~application.storage.calc_sheets.records.RelationValues`
   record stamped with provenance the apply adapter writes onto the workbook
   so the pull adapter can detect stale prefills.

When no prior filings exist for a relation, the resolver returns a
:class:`~application.storage.calc_sheets.records.RelationValue` with
``value=None`` and ``provenance="operator_manual"`` so the engine emits a
blank cell the operator must fill by hand.

This is the local-tier prefill. The AEAT-live tier (parsing
justificantes from Sede) lives in a separate adapter that produces
the same
:class:`~application.storage.calc_sheets.records.RelationValues`
shape; callers route between tiers based
on the operator's preferences and the local store's coverage.

See Also:
    :class:`~application.calculations.relation_prefill.RelationPrefillSourceResolver`
        Source-mesh adapter that exposes resolved relations as
        :class:`~application.aggregation.source_mesh.CalculationSourceResolution`.
    :func:`domain.calculations.registry.relations.relation_source_requirements`
        Registry authority that derives the source filings required by a
        relation.
    :func:`domain.calculations.registry.relations.relation_prefill_bindings_for_period`
        Bridge from resolved relation values to declared ``relation_prefill``
        binding slots.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, ClassVar, Final, NamedTuple, TypedDict

from ...core.aggregation import BindingSourceKind, CalculationSourceLineageRole
from ...core.casilla_id import CasillaId
from ...core.logging import get_logger
from ...core.modelo import Modelo
from ...core.parsing.dates import parse_iso8601_date
from ...core.period import Period
from ...core.time.clock import now
from ...domain.calculations.registry.applicability import derive_modelo_applicability
from ...domain.calculations.registry.applicability_models import ApplicabilityVerdict
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.binding_terminal_origin import TerminalOriginClass
from ...domain.calculations.registry.bindings import RegistryModeloObservation
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.ids import (
    BindingId,
    LegalRefId,
    ModeloId,
    RelationId,
    SourceRefId,
)
from ...domain.calculations.registry.irpf_regimes import (
    irpf_estimation_regime_directa_normal_token,
    irpf_estimation_regime_directa_simplificada_token,
    irpf_estimation_regime_objetiva_token,
)
from ...domain.calculations.registry.observation_fold import (
    SourceFilingKindEvidence,
    fold_observed_requirement_values,
    gather_observed_requirement_values,
)
from ...domain.calculations.registry.relation_prefill_bindings import RelationPrefillProvider
from ...domain.calculations.registry.relations import (
    RegistryFoldRequirement,
    relation_prefill_bindings_for_period,
    relation_requirement_index,
    relation_source_requirements,
)
from ...domain.calculations.registry.schema import BindingDefinition, RegistrySnapshot
from ...domain.deadlines.errors import ProfileError
from ..aggregation.source_mesh import (
    CalculationSourceContext,
    CalculationSourceProvenance,
    CalculationSourceResolution,
)
from ..aggregation.source_resolution_operations import storage_degradation_resolution
from ..persistence_errors import PersistenceDegradationError
from ..storage.calc_sheets.records import RelationValue, RelationValues, SheetRelationProvenance
from ..user_profile.profile_read_ports import ProfilePathValuesReadPort, ProfileReadPorts
from ..user_profile.projections import projection_for_taxpayer
from .m111_no_retenciones import (
    is_m111_no_retenciones_period,
    m111_no_retenciones_periods_for_bucket,
)
from .modelo_202_base_source import is_modelo_202, modelo_202_form, modelo_202_instalment_has_no_prior_return
from .modelo_202_instalment_relation import instalment_relation_value, modelo_202_modality_for_bucket
from .observations_repository import CalculationObservationRepositoryProtocol
from .relation_prefill_diagnostics import (
    absent_bound_carry_diagnostics,
    relation_target_boxes,
    unresolved_relation_diagnostics,
    unresolved_relation_ids,
)
from .relation_prefill_m202 import (
    modelo_202_first_period_previous_payment_defaults,
)
from .revision_carry_gate import revision_carry_outcome
from .source_filing_kind import source_filing_kind_evidence

if TYPE_CHECKING:
    from .modelo_202_instalment_resolution import Modelo202InstalmentResolver

_ECONOMIC_ACTIVITY_CATEGORY: Final = "actividad_economica"
_log = get_logger(__name__)


class _GatheredObservations(NamedTuple):
    observations: tuple[RegistryModeloObservation, ...]
    filing_kinds: dict[tuple[str, int, str], SourceFilingKindEvidence]


def _gather_observations_for_snapshot(
    snapshot: RegistrySnapshot,
    *,
    operation: PinnedAuthorityOperation,
    repository: CalculationObservationRepositoryProtocol,
    activity_start_date: date | None = None,
    m111_no_retenciones_periods: frozenset[tuple[int, str]] | None = None,
    modelo_202_no_base_instalments: frozenset[tuple[int, str]] = frozenset[tuple[int, str]](),
) -> _GatheredObservations:
    """Collect every observation a relation in ``snapshot.revision`` could need.

    Uses the registry relation requirement resolver to compute the set of
    ``(source_modelo, filing_year, period)`` requirements, and pulls matching
    :class:`RegistryModeloObservation` rows from
    :class:`~application.calculations.observations_repository.CalculationObservationRepositoryProtocol`.
    Returns the union (deduplicated) so the runtime resolver can fold them
    through the declared aggregation in one pass. ``activity_start_date`` scopes
    out source periods strictly before the operator's activity start (a
    mid-year-start filer has no obligation for the pre-start quarters), so the
    gather set matches the scoped requirement set the resolver folds.

    Each kept observation also yields its filing-kind evidence, so the fold can
    prove an absent complementaria-only casilla zero for an admitted original.
    """
    needed: dict[tuple[str, int, str], RegistryModeloObservation] = {}
    filing_kinds: dict[tuple[str, int, str], SourceFilingKindEvidence] = {}
    requirements = scoped_relation_source_requirements(
        snapshot,
        activity_start_date,
        operation=operation,
        m111_no_retenciones_periods=m111_no_retenciones_periods,
        modelo_202_no_base_instalments=modelo_202_no_base_instalments,
    )
    for requirement in requirements:
        for period in requirement.periods:
            payload = repository.load_observation(
                requirement.source_modelo,
                Period.from_year_and_code(requirement.filing_year, period),
            )
            if payload is None:
                continue
            # R2 carry gate (shared with binding-prefill and cross-period
            # clean-state): re-confirm the carried observation's revision stamp
            # against the law-determined revision. A divergent or unreconfirmable
            # stamp is dropped from the fold rather than silently injecting a
            # stale value into the relation.
            obs = payload.observation
            refused = revision_carry_outcome(payload.registry_snapshot_ref, operation=operation).refused
            if refused:
                continue
            key = (obs.modelo, obs.filing_year, obs.period)
            if key not in needed:
                needed[key] = obs
                filing_kinds[key] = source_filing_kind_evidence(payload, operation=operation)
    return _GatheredObservations(observations=tuple(needed.values()), filing_kinds=filing_kinds)


def _provenance_note(
    relation_id: RelationId,
    source_modelo: str,
    source_periods: tuple[str, ...],
    source_year: int,
    resolved_at: datetime,
) -> str:
    period_text = "+".join(source_periods) if source_periods else "(any)"
    when = resolved_at.isoformat()
    return (
        f"prefilled from operator's local filing of modelo {source_modelo} "
        f"{period_text} {source_year} (resolved {when})"
    )


class _RelationGrounding(TypedDict):
    """Registry relation source identity and grounding, keyed for ``RelationValue`` unpacking."""

    source_modelo: ModeloId
    source_casilla_ids: tuple[CasillaId, ...]
    dependency_treatment: str
    legal_refs: tuple[LegalRefId, ...]
    source_refs: tuple[SourceRefId, ...]


def relation_value_grounding(
    binding: BindingDefinition,
    provider: RelationPrefillProvider,
    requirement: RegistryFoldRequirement | None,
) -> _RelationGrounding:
    """Project the fold slot's source identity and grounding onto a scalar value."""
    return {
        "source_modelo": requirement.source_modelo if requirement is not None else provider.source_modelo,
        "source_casilla_ids": (
            requirement.source_casilla_ids if requirement is not None else provider.declared_source_casilla_ids
        ),
        # Carried from the requirement, which already holds the registry's declared
        # treatment. Empty when no requirement resolved it, which is not a treatment.
        "dependency_treatment": (requirement.dependency_treatment or "") if requirement is not None else "",
        "legal_refs": tuple(binding.legal_refs),
        "source_refs": tuple(binding.source_refs),
    }


def _relation_provenance_ref(item: RelationValue) -> str:
    source_modelo = item.source_modelo or "unknown-modelo"
    source_year = str(item.source_filing_year) if item.source_filing_year is not None else "unknown-year"
    source_periods = ",".join(item.source_periods) if item.source_periods else "unknown-period"
    source_casillas = ",".join(item.source_casilla_ids) if item.source_casilla_ids else "unknown-casilla"
    return f"{item.relation}:{source_modelo}:{source_year}:{source_periods}:{source_casillas}"


def _contains_profile_token(raw: str | None, token: str) -> bool | None:
    """Return whether a profile projection value contains ``token``, or None if absent.

    ``raw`` is a :class:`~application.user_profile.profile_read_ports.ProfilePathValuesReadPort`
    projection leaf, always a
    plain ``str`` (the projection renders every fact value to text) or ``None``
    when the fact is absent.
    """
    if raw is None:
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    return token in {item.strip() for item in stripped.replace(";", ",").split(",") if item.strip()}


def economic_activity_conditional_source_modelos(snapshot: RegistrySnapshot) -> frozenset[str]:
    """Return the revision's source modelos whose obligation is conditional on economic activity.

    The revision's ``dependency_classifications`` rows are the authority for
    WHICH cross-period source modelos exist only when the taxpayer carries on an
    economic activity - the mutually exclusive pagos-fraccionados pair (M130
    estimación directa / M131 estimación objetiva). Reading them keeps the
    candidate set owned by the :class:`ModeloRevision` under calculation rather
    than by a modelo list written into this module.

    Deliberately NARROWER than the clean-state gate's ``_non_filer_modelos``,
    which also carries the ``taxpayer_files_source = false`` arm (the suffered
    retenciones sources a payer files, such as Modelo 184 on Modelo 100). Those sources
    must never reach the zero-resolution below: they are absent because the
    PAYER files them, not because no obligation exists, and the retención the
    taxpayer suffered is a real credit that must be declared. Their relations
    stay unresolved and operator-supplied; folding them in as zero would strip
    the credit from the declaration.

    ``snapshot`` is a :class:`RegistrySnapshot`.
    """
    return frozenset(
        classification.source_modelo
        for classification in snapshot.revision.dependency_classifications
        if classification.conditional_on_economic_activity
    )


def not_applicable_source_modelos_for_bucket(
    snapshot: RegistrySnapshot,
    bucket_id: str,
    *,
    profile_path_values_reader: ProfilePathValuesReadPort,
    authority: GovernedFactSource,
) -> frozenset[str]:
    """Return the revision's economic-activity-conditional sources not applicable to the bucket.

    The registry classification bounds the candidate set
    (:func:`economic_activity_conditional_source_modelos`); the profile decides
    the verdict within it. No actividad económica means no quarterly
    pagos-fraccionado obligation at all; estimación directa means M130 applies
    and M131 does not; estimación objetiva means M131 applies and M130 does not
    (RIRPF art. 110 - the two methods are mutually exclusive). Every arm
    intersects the registry candidate set, so a source the revision does not
    declare conditional can never be suppressed here.

    Fail-closed throughout: an absent profile, undeclared income categories, and
    an economic activity whose estimation regime is undeclared all return the
    empty set, leaving every source enforced and its relation unresolved rather
    than folding in a zero the operator never declared.

    ``snapshot`` is a :class:`RegistrySnapshot`.
    """
    candidates = economic_activity_conditional_source_modelos(snapshot)
    if not candidates:
        return frozenset[str]()
    values = profile_path_values_reader.load_path_values(bucket_id=bucket_id)
    if values is None:
        return frozenset[str]()

    has_economic_activity = _contains_profile_token(
        values.get("taxpayer_type.irpf_income_categories"),
        _ECONOMIC_ACTIVITY_CATEGORY,
    )
    if has_economic_activity is False:
        return candidates
    if has_economic_activity is None:
        return frozenset[str]()

    estimation_regime = (values.get("irpf.estimation_regime") or "").strip()
    if estimation_regime in {
        irpf_estimation_regime_directa_normal_token(authority=authority),
        irpf_estimation_regime_directa_simplificada_token(authority=authority),
    }:
        return candidates & frozenset({str(Modelo("131"))})
    if estimation_regime == irpf_estimation_regime_objetiva_token(authority=authority):
        return candidates & frozenset({str(Modelo("130"))})
    return frozenset[str]()


def _registry_not_applicable_source_modelos(
    snapshot: RegistrySnapshot,
    context: CalculationSourceContext,
    *,
    operation: PinnedAuthorityOperation,
) -> frozenset[str]:
    """Return the conditional sources the registry's applicability rule positively excludes for the profile.

    The rule is the one the overview reads, so a source modelo the taxpayer is exempt from for the
    whole ejercicio (RIRPF art. 109.2 for Modelo 130) resolves its relation to a proven zero the way
    a pre-activity source does. Only a positive ``NOT_APPLICABLE`` verdict counts: an incomplete or
    undetermined verdict, a derivation that cannot run, or a context with no profile leaves the
    relation unresolved.
    """
    if context.profile is None:
        return frozenset[str]()
    try:
        taxpayer = projection_for_taxpayer(
            context.profile.record,
            schema=operation.profile_schema(),
            as_of=date(context.filing_year, 12, 31),
            authority=operation,
        )
    except ProfileError:
        return frozenset[str]()
    excluded: set[str] = set()
    for modelo in sorted(economic_activity_conditional_source_modelos(snapshot)):
        try:
            verdict = derive_modelo_applicability(
                taxpayer,
                modelo,
                reference_date=date(context.filing_year, 12, 31),
                operation=operation,
            ).verdict
        except (TypeError, ValueError, RegistryValidationError):
            continue
        if verdict is ApplicabilityVerdict.NOT_APPLICABLE:
            excluded.add(modelo)
    return frozenset(excluded)


def _parse_canonical_iso_date(raw: str | None) -> date | None:
    """Parse a canonical ISO-8601 ``censo.*`` date projection value, or ``None``."""
    return parse_iso8601_date(raw)


def _modelo_202_no_base_instalments(
    snapshot: RegistrySnapshot,
    bucket_id: str,
    *,
    activity_start_date: date | None,
    operation: PinnedAuthorityOperation,
    profile_path_values_reader: ProfilePathValuesReadPort,
) -> frozenset[tuple[int, str]]:
    """Return the Modelo 202 instalments the target reads that owe no modalidad-cuota payment.

    Engine-side counterpart of the clean-state suppression: under modalidad cuota
    (LIS art. 40.2) an instalment whose base binding reads only periods that
    ended before the declared activity start has no earlier return to take a
    base from, so no pago fraccionado and no Modelo 202 was owed for it. That is
    every instalment of the first IS year and the first instalment of the
    second. The modality comes from the WIZARD-FREE profile projection through
    the single modality definition
    (:func:`~cadrumo.domain.calculations.registry.applicability_modelo202.modelo_202_modality_from_path_values`).
    Fail-closed: a missing profile, an unparsable entity type, a missing
    activity-start date or any modality other than ``ART_40_2_OPTIONAL`` names
    no instalment, so the relation keeps demanding the filings.
    """
    from ...domain.calculations.registry.applicability_modelo202 import Modelo202Modality

    if activity_start_date is None:
        return frozenset[tuple[int, str]]()
    instalments = tuple(
        Period.from_year_and_code(requirement.filing_year, token)
        for requirement in relation_source_requirements(
            snapshot.revision,
            filing_year=snapshot.filing_year,
            period=snapshot.period,
        )
        if is_modelo_202(requirement.source_modelo, operation=operation)
        for token in requirement.periods
    )
    if not instalments:
        return frozenset[tuple[int, str]]()
    modality = modelo_202_modality_for_bucket(
        bucket_id,
        filing_year=snapshot.filing_year,
        operation=operation,
        profile_path_values_reader=profile_path_values_reader,
    )
    if modality is not Modelo202Modality.ART_40_2_OPTIONAL:
        return frozenset[tuple[int, str]]()
    return frozenset(
        (instalment.filing_year, instalment.registry_token)
        for instalment in instalments
        if modelo_202_instalment_has_no_prior_return(
            instalment,
            activity_start_date=activity_start_date,
            operation=operation,
        )
    )


def activity_start_date_for_bucket(
    bucket_id: str,
    *,
    profile_path_values_reader: ProfilePathValuesReadPort,
) -> date | None:
    """Operator-declared activity-start date for ``bucket_id``, or ``None``.

    Reads ``censo.activity_start_date`` off the WIZARD-FREE profile projection
    (:class:`~application.user_profile.profile_read_ports.ProfilePathValuesReadPort`)
    — the SAME value the cross-period
    clean-state gate partitions against (the verify gate threads it in as
    ``workflow_profile.activity_start_date``), so gate and engine share one
    activity-start source with no wizard-catalogue dependency. Fail-safe: a
    missing profile or an absent / malformed date returns ``None`` — no period is
    scoped and the resolver keeps its full all-quarters behaviour (never a silent
    drop).
    """
    values = profile_path_values_reader.load_path_values(bucket_id=bucket_id)
    if values is None:
        return None
    return _parse_canonical_iso_date(values.get("censo.activity_start_date"))


def scoped_relation_source_requirements(
    snapshot: RegistrySnapshot,
    activity_start_date: date | None,
    *,
    operation: PinnedAuthorityOperation,
    m111_no_retenciones_periods: frozenset[tuple[int, str]] | None = None,
    modelo_202_no_base_instalments: frozenset[tuple[int, str]] = frozenset[tuple[int, str]](),
) -> tuple[RegistryFoldRequirement, ...]:
    """Return ``relation_source_requirements`` with no-obligation periods scoped out.

    A quarterly source period STRICTLY before the operator-declared activity
    start is a period in which the taxpayer had no filing obligation, so its
    absence must NOT unresolve the whole fold (the partial-year-start
    enhancement for a mid-year-start filer). Reuses the cross-period clean-state
    gate's ``period_strictly_before_activity_start`` predicate - one shared
    partition governs both the gate and the relation fold-in
    (one-aggregation-path; no parallel scoping math). Non-calendar instalment
    claves (1P/2P/3P) have no date span and are never scoped, so sociedad
    Modelo 202 cumulation is unaffected. A genuinely-absent IN-SCOPE quarter
    still unresolves the requirement downstream, preserving
    ``no-silent-under-declaration``. Returns the requirements unchanged when
    ``activity_start_date`` is ``None`` (the common full-year / fail-closed
    case). Explicit M111 no-retenciones period attestations also scope out only
    the named source periods: AEAT instructions say no M111 should be presented
    when no subject rents were paid, so M190 can fold the remaining filed
    quarters without requiring a nonexistent blank M111. Modelo 202 instalments
    named in ``modelo_202_no_base_instalments`` owed no modalidad-cuota payment,
    so they are scoped out of a Modelo 202 fold the same way.

    Core types:
    :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
    """
    requirements = relation_source_requirements(
        snapshot.revision,
        filing_year=snapshot.filing_year,
        period=snapshot.period,
    )
    attested_m111_periods = m111_no_retenciones_periods or frozenset()
    if activity_start_date is None and not attested_m111_periods and not modelo_202_no_base_instalments:
        return requirements

    scoped: list[RegistryFoldRequirement] = []
    for requirement in requirements:
        scoped_requirement = _scope_relation_requirement(
            requirement,
            activity_start_date=activity_start_date,
            m111_no_retenciones_periods=attested_m111_periods,
            modelo_202_no_base_instalments=modelo_202_no_base_instalments,
            operation=operation,
        )
        if scoped_requirement is not None:
            scoped.append(scoped_requirement)
    return tuple(scoped)


def _scope_relation_requirement(
    requirement: RegistryFoldRequirement,
    *,
    activity_start_date: date | None,
    m111_no_retenciones_periods: frozenset[tuple[int, str]],
    modelo_202_no_base_instalments: frozenset[tuple[int, str]],
    operation: PinnedAuthorityOperation,
) -> RegistryFoldRequirement | None:
    kept = _kept_relation_periods(
        requirement,
        activity_start_date=activity_start_date,
        m111_no_retenciones_periods=m111_no_retenciones_periods,
        modelo_202_no_base_instalments=modelo_202_no_base_instalments,
        operation=operation,
    )
    if len(kept) == len(requirement.periods):
        return requirement
    if not kept:
        # Every source period is outside the obligation. Dropping the
        # requirement keeps its min-length period invariant intact; the
        # relation then resolves to None as before.
        return None
    kept_filing = tuple(period for period in requirement.filing_periods if period.registry_token in kept)
    return requirement.model_copy(update={"periods": kept, "filing_periods": kept_filing})


def _kept_relation_periods(
    requirement: RegistryFoldRequirement,
    *,
    activity_start_date: date | None,
    m111_no_retenciones_periods: frozenset[tuple[int, str]],
    operation: PinnedAuthorityOperation,
    modelo_202_no_base_instalments: frozenset[tuple[int, str]] = frozenset[tuple[int, str]](),
) -> tuple[str, ...]:
    return tuple(
        token
        for token in requirement.periods
        if not _relation_period_scoped_out(
            requirement.source_modelo,
            requirement.filing_year,
            token,
            activity_start_date=activity_start_date,
            m111_no_retenciones_periods=m111_no_retenciones_periods,
            modelo_202_no_base_instalments=modelo_202_no_base_instalments,
            operation=operation,
        )
    )


def _relation_period_scoped_out(
    source_modelo: str,
    filing_year: int,
    period_token: str,
    *,
    activity_start_date: date | None,
    m111_no_retenciones_periods: frozenset[tuple[int, str]],
    modelo_202_no_base_instalments: frozenset[tuple[int, str]],
    operation: PinnedAuthorityOperation,
) -> bool:
    """Return whether a relation source period is absent by explicit no-obligation evidence."""
    if (filing_year, period_token) in modelo_202_no_base_instalments and is_modelo_202(
        source_modelo, operation=operation
    ):
        return True
    if is_m111_no_retenciones_period(
        source_modelo=source_modelo,
        filing_year=filing_year,
        period_token=period_token,
        attested_periods=m111_no_retenciones_periods,
        operation=operation,
    ):
        return True
    if activity_start_date is None:
        return False
    from .cross_period_models import period_strictly_before_activity_start

    return period_strictly_before_activity_start(
        Period.from_year_and_code(filing_year, period_token),
        activity_start_date,
    )


def _pre_activity_requirements_by_relation(
    snapshot: RegistrySnapshot,
    activity_start_date: date | None,
    *,
    operation: PinnedAuthorityOperation,
) -> dict[RelationId, RegistryFoldRequirement]:
    """Index relations whose economic-activity-conditional source periods all precede the activity start.

    Such a source modelo had no obligation in any of its periods, so the relation
    is positively not applicable rather than unresolved. Only the revision's
    economic-activity-conditional sources qualify: a source a payer files
    (suffered retenciones) is not made absent by the activity start. Without a
    declared activity start nothing is indexed, so unknown applicability stays
    unresolved.
    """
    if activity_start_date is None:
        return {}
    conditional = economic_activity_conditional_source_modelos(snapshot)
    candidates = tuple(
        requirement
        for requirement in relation_source_requirements(
            snapshot.revision,
            filing_year=snapshot.filing_year,
            period=snapshot.period,
        )
        if requirement.source_modelo in conditional
        and not _kept_relation_periods(
            requirement,
            activity_start_date=activity_start_date,
            m111_no_retenciones_periods=frozenset[tuple[int, str]](),
            operation=operation,
        )
    )
    return dict(relation_requirement_index(candidates))


def _default_activity_start_date(activity_start_date: date | None) -> date | None:
    """Return the caller-supplied activity date without consulting global state."""
    return activity_start_date


def _default_m111_no_retenciones_periods(
    m111_no_retenciones_periods: frozenset[tuple[int, str]] | None,
    *,
    snapshot: RegistrySnapshot,
) -> frozenset[tuple[int, str]]:
    """Return explicit schedule attestations; no implicit active bucket is read."""
    del snapshot
    return m111_no_retenciones_periods or frozenset[tuple[int, str]]()


def _default_not_applicable_source_modelos(
    snapshot: RegistrySnapshot,
    not_applicable_source_modelos: frozenset[str] | None,
) -> frozenset[str]:
    """Return explicit profile applicability facts; no implicit active bucket is read."""
    del snapshot
    return not_applicable_source_modelos or frozenset[str]()


def _unresolved_relation_value(
    binding: BindingDefinition,
    *,
    requirement: RegistryFoldRequirement | None,
    grounding: _RelationGrounding,
    target_year: int,
    source_periods: tuple[str, ...],
    resolved_at: datetime,
    source_modelo: str,
    modelo_202_no_base_instalments: frozenset[tuple[int, str]],
    not_applicable_source_modelos: frozenset[str],
    pre_activity_requirement: RegistryFoldRequirement | None,
    operation: PinnedAuthorityOperation,
) -> RelationValue:
    if requirement is None and pre_activity_requirement is not None:
        return RelationValue(
            relation=binding.id,
            value=Decimal("0"),
            provenance=SheetRelationProvenance.OPERATOR_MANUAL,
            source_filing_year=target_year,
            source_periods=source_periods,
            **grounding,
            resolved_at=resolved_at,
            note=(
                f"source modelo {pre_activity_requirement.source_modelo} is not applicable: every source "
                "period precedes the activity start; relation resolved to 0 without a synthetic filing"
            ),
        )
    if (
        requirement is None
        and source_periods
        and all((target_year, token) in modelo_202_no_base_instalments for token in source_periods)
        and is_modelo_202(source_modelo, operation=operation)
    ):
        return RelationValue(
            relation=binding.id,
            value=Decimal("0"),
            provenance=SheetRelationProvenance.OPERATOR_MANUAL,
            source_filing_year=target_year,
            source_periods=source_periods,
            **grounding,
            resolved_at=resolved_at,
            note=(
                "modalidad cuota (LIS art. 40.2) with no earlier return to take a base from: no Modelo 202 "
                "pago-fraccionado obligation in any instalment; relation resolved to 0 (see verify advisory)"
            ),
        )
    if requirement is not None and requirement.source_modelo in not_applicable_source_modelos:
        return RelationValue(
            relation=binding.id,
            value=Decimal("0"),
            provenance=SheetRelationProvenance.OPERATOR_MANUAL,
            source_filing_year=target_year,
            source_periods=source_periods,
            **grounding,
            resolved_at=resolved_at,
            note=(
                f"source modelo {requirement.source_modelo} is not applicable for the bucket "
                "profile; relation resolved to 0 without a synthetic filing"
            ),
        )
    return RelationValue(relation=binding.id, value=None, **grounding)


def _relation_value_for_relation(
    binding: BindingDefinition,
    provider: RelationPrefillProvider,
    *,
    requirements_by_relation: Mapping[BindingId, RegistryFoldRequirement],
    resolved_map: Mapping[BindingId, _ResolvedRelation],
    resolved_at: datetime,
    modelo_202_no_base_instalments: frozenset[tuple[int, str]],
    not_applicable_source_modelos: frozenset[str],
    pre_activity_requirements: Mapping[RelationId, RegistryFoldRequirement],
    filing_year: int,
    operation: PinnedAuthorityOperation,
    instalment_resolver: Modelo202InstalmentResolver | None = None,
) -> RelationValue:
    requirement = requirements_by_relation.get(binding.id)
    pre_activity_requirement = pre_activity_requirements.get(binding.id) if requirement is None else None
    described = requirement if requirement is not None else pre_activity_requirement
    target_year = described.filing_year if described is not None else filing_year
    source_periods = described.periods if described is not None else provider.required_source_periods
    grounding = relation_value_grounding(binding, provider, described)
    resolved = resolved_map.get(binding.id)
    if resolved is None:
        unresolved = _unresolved_relation_value(
            binding,
            requirement=requirement,
            grounding=grounding,
            target_year=target_year,
            source_periods=source_periods,
            resolved_at=resolved_at,
            source_modelo=provider.source_modelo,
            modelo_202_no_base_instalments=modelo_202_no_base_instalments,
            not_applicable_source_modelos=not_applicable_source_modelos,
            pre_activity_requirement=pre_activity_requirement,
            operation=operation,
        )
        if unresolved.value is not None:
            return unresolved
        instalment_value = instalment_relation_value(
            unresolved,
            provider,
            filing_year=filing_year,
            resolved_at=resolved_at,
            instalment_resolver=instalment_resolver,
            operation=operation,
        )
        return unresolved if instalment_value is None else instalment_value
    return RelationValue(
        relation=binding.id,
        value=Decimal(resolved.value),
        provenance=SheetRelationProvenance.LOCAL_FILING,
        source_filing_year=target_year,
        source_periods=source_periods,
        **grounding,
        resolved_at=resolved_at,
        note=_provenance_note(
            binding.id,
            provider.source_modelo,
            source_periods,
            target_year,
            resolved_at,
        )
        + _proven_zero_note(resolved.proven_zero),
    )


def _proven_zero_note(proven_zero: tuple[tuple[str, CasillaId], ...]) -> str:
    """Name each source casilla the fold read as zero because its filing is an original."""
    if not proven_zero:
        return ""
    listed = ", ".join(f"casilla {casilla_id} of {period}" for period, casilla_id in proven_zero)
    return f"; {listed} proven zero by original filing kind"


def _relation_values_for_snapshot(
    snapshot: RegistrySnapshot,
    *,
    requirements_by_relation: Mapping[RelationId, RegistryFoldRequirement],
    resolved_map: Mapping[RelationId, _ResolvedRelation],
    resolved_at: datetime,
    modelo_202_no_base_instalments: frozenset[tuple[int, str]],
    not_applicable_source_modelos: frozenset[str],
    pre_activity_requirements: Mapping[RelationId, RegistryFoldRequirement],
    operation: PinnedAuthorityOperation,
    instalment_resolver: Modelo202InstalmentResolver | None = None,
) -> tuple[RelationValue, ...]:
    return tuple(
        _relation_value_for_relation(
            binding,
            provider,
            requirements_by_relation=requirements_by_relation,
            resolved_map=resolved_map,
            resolved_at=resolved_at,
            modelo_202_no_base_instalments=modelo_202_no_base_instalments,
            not_applicable_source_modelos=not_applicable_source_modelos,
            pre_activity_requirements=pre_activity_requirements,
            filing_year=snapshot.filing_year,
            operation=operation,
            instalment_resolver=instalment_resolver,
        )
        for binding, provider in relation_prefill_bindings_for_period(snapshot.revision, period=snapshot.period)
    )


def resolve_relations_from_local_store(
    snapshot: RegistrySnapshot,
    *,
    operation: PinnedAuthorityOperation,
    repository: CalculationObservationRepositoryProtocol,
    captured_at: datetime | None = None,
    modelo_202_no_base_instalments: frozenset[tuple[int, str]] = frozenset[tuple[int, str]](),
    activity_start_date: date | None = None,
    m111_no_retenciones_periods: frozenset[tuple[int, str]] | None = None,
    not_applicable_source_modelos: frozenset[str] | None = None,
    modelo_202_instalment_resolver: Modelo202InstalmentResolver | None = None,
) -> RelationValues:
    """Build a relation-value record from the local observation store.

    Args:
        snapshot: The :class:`RegistrySnapshot` whose declared relations are
            resolved from prior observation records in the local store.
        operation: The caller-owned generation-pinned authority operation used
            for relation selection and carry-coordinate checks.
        repository: The composed observation repository capability.
        captured_at: Optional timestamp for relation provenance. Defaults to
            the current clock.
        modelo_202_no_base_instalments: Modelo 202 ``(year, period)``
            instalments that owed no modalidad-cuota payment because their
            art. 40.2 base reads only periods before the activity start. They
            are scoped out of a Modelo 202 fold; when every instalment a
            relation reads is named, the otherwise-unresolved relation
            resolves to ``0``. A resolved value is never overridden.
        activity_start_date: When set (IRPF-1), source periods strictly before the
            operator's activity start are scoped out of every relation requirement,
            so a mid-year-start filer folds only the quarters it actually had an
            obligation for instead of leaving the annual fold unresolved. ``None``
            (the default / fail-closed case) keeps the full all-quarters behaviour.
        m111_no_retenciones_periods: Explicit ``(year, period)`` M111 no-obligation
            attestations. Each named source period is removed from M111 relation
            folds only; unknown/non-M111 periods keep the normal filing-grade
            requirement.
        not_applicable_source_modelos: Source modelos positively determined as
            not applicable for this bucket profile. M100's mutually exclusive
            M130/M131 pagos-fraccionados relations use this to resolve the absent
            leg to explicit zero instead of requiring fake zero filings.
        modelo_202_instalment_resolver: Resolves one Modelo 202 instalment of
            the ejercicio. A binding that reads a single instalment and that
            neither the fold nor a rule above resolves takes ``0.00`` when the instalment's own
            verdict says nothing was owed, with that verdict as its grounds,
            and otherwise stays unresolved with the instalment's reason.
            ``None`` leaves every unfolded instalment to the rules above.

    Returns a
    :class:`~application.storage.calc_sheets.records.RelationValues`
    whose ``values`` tuple has one
    :class:`~application.storage.calc_sheets.records.RelationValue` per
    relation declared in the snapshot's revision, with provenance stamped per
    entry. Relations the local store cannot resolve get ``value=None`` and
    ``provenance="operator_manual"`` so the engine emits a blank cell the
    operator can fill by hand.
    """
    repo = repository
    when = captured_at if captured_at is not None else now()
    activity_start_date = _default_activity_start_date(activity_start_date)
    m111_no_retenciones_periods = _default_m111_no_retenciones_periods(
        m111_no_retenciones_periods,
        snapshot=snapshot,
    )
    not_applicable_source_modelos = _default_not_applicable_source_modelos(
        snapshot,
        not_applicable_source_modelos,
    )
    # A filed instalment is folded whatever the profile says: only an absent one is scoped out.
    modelo_202_no_base_instalments = frozenset(
        (year, token)
        for year, token in modelo_202_no_base_instalments
        if repo.load_observation(modelo_202_form(operation=operation), Period.from_year_and_code(year, token)) is None
    )
    gathered = _gather_observations_for_snapshot(
        snapshot,
        operation=operation,
        repository=repo,
        activity_start_date=activity_start_date,
        m111_no_retenciones_periods=m111_no_retenciones_periods,
        modelo_202_no_base_instalments=modelo_202_no_base_instalments,
    )
    requirements_by_relation = relation_requirement_index(
        scoped_relation_source_requirements(
            snapshot,
            activity_start_date,
            operation=operation,
            m111_no_retenciones_periods=m111_no_retenciones_periods,
            modelo_202_no_base_instalments=modelo_202_no_base_instalments,
        ),
    )
    resolved_map = _resolve_available_relation_values(
        gathered,
        requirements_by_relation=requirements_by_relation,
    )
    values = _relation_values_for_snapshot(
        snapshot,
        requirements_by_relation=requirements_by_relation,
        resolved_map=resolved_map,
        resolved_at=when,
        modelo_202_no_base_instalments=modelo_202_no_base_instalments,
        not_applicable_source_modelos=not_applicable_source_modelos,
        pre_activity_requirements=_pre_activity_requirements_by_relation(
            snapshot,
            activity_start_date,
            operation=operation,
        ),
        operation=operation,
        instalment_resolver=modelo_202_instalment_resolver,
    )
    return RelationValues(values=values)


class _ResolvedRelation(NamedTuple):
    value: Decimal
    proven_zero: tuple[tuple[str, CasillaId], ...]


def _resolve_available_relation_values(
    gathered: _GatheredObservations,
    *,
    requirements_by_relation: dict[RelationId, RegistryFoldRequirement],
) -> dict[RelationId, _ResolvedRelation]:
    """Resolve each relation requirement independently from available observations."""
    by_requirement = {requirement: requirement for requirement in requirements_by_relation.values()}
    resolved: dict[RelationId, _ResolvedRelation] = {}
    for requirement in by_requirement:
        try:
            gathered_values = gather_observed_requirement_values(
                requirement,
                gathered.observations,
                source_filing_kinds=gathered.filing_kinds,
            )
            value = _ResolvedRelation(
                value=fold_observed_requirement_values(requirement, gathered_values.values),
                proven_zero=gathered_values.proven_zero,
            )
        except RegistryValidationError as exc:
            # A requirement with no single observed source filing stays
            # operator-manual. This is a developer breadcrumb only: the
            # operator-facing form rides the typed Notice channel
            # (aeat-cli-contract) as a
            # relation-prefill advisory built in the resolver boundary from the
            # unresolved set, not this stderr log — which was also
            # environment-inconsistent (present under one logging config, absent
            # under another), making replay goldens unportable.
            _log.debug(
                "relation prefill: relation requirement %s remains operator-manual: %s",
                requirement.target_bindings,
                exc,
            )
            continue
        for relation_id in requirement.target_bindings:
            resolved[relation_id] = value
    return resolved


class _RelationPrefillContextInputs(NamedTuple):
    activity_start_date: date | None
    m111_no_retenciones_periods: frozenset[tuple[int, str]]
    not_applicable_source_modelos: frozenset[str]
    modelo_202_no_base_instalments: frozenset[tuple[int, str]]


def _snapshot_for_context(
    registry_snapshot: RegistrySnapshot | None,
    context: CalculationSourceContext,
    *,
    operation: PinnedAuthorityOperation,
) -> RegistrySnapshot:
    if registry_snapshot is not None:
        return registry_snapshot
    return operation.reading_snapshot(
        context.modelo,
        filing_year=context.filing_year,
        period=context.period.registry_token,
    )


def _relation_prefill_context_inputs(
    snapshot: RegistrySnapshot,
    context: CalculationSourceContext,
    *,
    operation: PinnedAuthorityOperation,
    profile_path_values_reader: ProfilePathValuesReadPort,
) -> _RelationPrefillContextInputs:
    bucket_id = context.bucket_id
    activity_start_date = activity_start_date_for_bucket(
        bucket_id,
        profile_path_values_reader=profile_path_values_reader,
    )
    return _RelationPrefillContextInputs(
        activity_start_date=activity_start_date,
        m111_no_retenciones_periods=m111_no_retenciones_periods_for_bucket(
            bucket_id,
            profile_path_values_reader=profile_path_values_reader,
        ),
        not_applicable_source_modelos=not_applicable_source_modelos_for_bucket(
            snapshot,
            bucket_id,
            profile_path_values_reader=profile_path_values_reader,
            authority=operation,
        )
        | _registry_not_applicable_source_modelos(snapshot, context, operation=operation),
        modelo_202_no_base_instalments=_modelo_202_no_base_instalments(
            snapshot,
            bucket_id,
            activity_start_date=activity_start_date,
            operation=operation,
            profile_path_values_reader=profile_path_values_reader,
        ),
    )


def _resolve_context_relation_values(
    snapshot: RegistrySnapshot,
    *,
    context: CalculationSourceContext,
    repository: CalculationObservationRepositoryProtocol,
    captured_at: datetime | None,
    inputs: _RelationPrefillContextInputs,
    operation: PinnedAuthorityOperation,
    modelo_202_instalment_resolver: Modelo202InstalmentResolver | None,
) -> RelationValues:
    return resolve_relations_from_local_store(
        snapshot,
        operation=operation,
        repository=repository,
        captured_at=captured_at or context.calculated_at,
        modelo_202_no_base_instalments=inputs.modelo_202_no_base_instalments,
        activity_start_date=inputs.activity_start_date,
        m111_no_retenciones_periods=inputs.m111_no_retenciones_periods,
        not_applicable_source_modelos=inputs.not_applicable_source_modelos,
        modelo_202_instalment_resolver=modelo_202_instalment_resolver,
    )


def _relation_prefill_resolution(
    *,
    snapshot: RegistrySnapshot,
    context: CalculationSourceContext,
    relation_values: RelationValues,
    activity_start_date: date | None,
    m111_no_retenciones_periods: frozenset[tuple[int, str]],
    operation: PinnedAuthorityOperation,
    resolver_id: str,
    owned_sources: tuple[BindingSourceKind, ...],
) -> CalculationSourceResolution:
    requirements_by_relation = relation_requirement_index(
        scoped_relation_source_requirements(
            snapshot,
            activity_start_date,
            operation=operation,
            m111_no_retenciones_periods=m111_no_retenciones_periods,
        ),
    )
    resolved = tuple(item for item in relation_values.values if item.value is not None)
    unresolved = unresolved_relation_ids(
        snapshot,
        relation_values=relation_values,
        requirements_by_relation=requirements_by_relation,
        modelo_id=context.modelo,
        authority=operation,
    )
    target_boxes = relation_target_boxes(snapshot, unresolved.formula_fed | unresolved.orphaned | unresolved.bound)
    # The fold slot IS the binding now, so the resolved map is already the
    # binding-value map: no second materialisation step can disagree with it.
    resolved_relation_values = {item.relation: item.value for item in resolved if item.value is not None}
    binding_values = {
        **modelo_202_first_period_previous_payment_defaults(
            snapshot.revision,
            modelo=context.modelo,
            filing_year=snapshot.filing_year,
            period=context.period.registry_token,
            operation=operation,
        ),
        **resolved_relation_values,
    }
    return CalculationSourceResolution(
        resolver_id=resolver_id,
        owned_sources=owned_sources,
        relation_values=resolved_relation_values,
        unresolved_relation_ids=tuple(sorted(unresolved.formula_fed)),
        binding_values=binding_values,
        diagnostics=unresolved_relation_diagnostics(
            unresolved_relation_ids=unresolved.formula_fed,
            requirements_by_relation=requirements_by_relation,
            target_boxes=target_boxes,
            resolver_id=resolver_id,
        )
        + unresolved_relation_diagnostics(
            unresolved_relation_ids=unresolved.orphaned,
            requirements_by_relation=requirements_by_relation,
            target_boxes=target_boxes,
            resolver_id=resolver_id,
        )
        + absent_bound_carry_diagnostics(
            unresolved_relation_ids=unresolved.bound,
            requirements_by_relation=requirements_by_relation,
            target_boxes=target_boxes,
            resolver_id=resolver_id,
        ),
        provenance=tuple(
            CalculationSourceProvenance(
                resolver_id=resolver_id,
                resolved_binding_source=BindingSourceKind.RELATION_PREFILL,
                contributor_source_kind="relation_prefill",
                contributor_binding_source=BindingSourceKind.RELATION_PREFILL,
                lineage_role=CalculationSourceLineageRole.PRIMARY,
                # Every value this resolver produces is read off a filed
                # modelo casilla observation; naming that origin class lets the
                # terminal-origin audit compare it against the binding's
                # authored expectation instead of inferring it.
                terminal_origin=TerminalOriginClass.FILED_MODELO_CASILLA,
                source_ref=_relation_provenance_ref(item),
                parent_source_ref=None,
                relation_id=item.relation,
                source_modelo=item.source_modelo,
                source_filing_year=item.source_filing_year,
                source_periods=item.source_periods,
                source_casilla_ids=item.source_casilla_ids,
                legal_refs=item.legal_refs,
                source_refs=item.source_refs,
                dependency_treatment=item.dependency_treatment,
            )
            for item in resolved
        ),
    )


class RelationPrefillSourceResolver:
    """Source-mesh adapter for local ``relation_prefill`` values.

    Resolves registry relations through :func:`resolve_relations_from_local_store`,
    materialises resolved relation values into declared target-binding slots, and
    returns a :class:`~application.aggregation.source_mesh.CalculationSourceResolution`
    carrying relation values, binding values, diagnostics for unresolved formula
    relations, and provenance for local
    :class:`RegistryModeloObservation` filings.
    """

    resolver_id: ClassVar[str] = "relation_prefill"
    owned_sources: ClassVar[tuple[BindingSourceKind, ...]] = (BindingSourceKind.RELATION_PREFILL,)

    def __init__(
        self,
        *,
        repository: CalculationObservationRepositoryProtocol,
        profile_read_ports: ProfileReadPorts,
        operation: PinnedAuthorityOperation,
        registry_snapshot: RegistrySnapshot | None = None,
        captured_at: datetime | None = None,
        modelo_202_instalment_resolver: Modelo202InstalmentResolver | None = None,
    ) -> None:
        """Initialize the resolver with its composed repositories, profile projection and instalment port."""
        self._repository = repository
        self._modelo_202_instalment_resolver = modelo_202_instalment_resolver
        self._operation = operation
        self._profile_read_ports = profile_read_ports
        self._registry_snapshot = registry_snapshot
        self._captured_at = captured_at

    def resolve(self, context: CalculationSourceContext) -> CalculationSourceResolution:
        """Resolve ``relation_prefill`` values from the local store for ``context``.

        Returns:
            The resolved :class:`~application.aggregation.source_mesh.CalculationSourceResolution`
            carrying relation values, binding values, diagnostics for
            unresolved formula relations, and provenance for local filings.
        """
        snapshot = _snapshot_for_context(self._registry_snapshot, context, operation=self._operation)
        try:
            inputs = _relation_prefill_context_inputs(
                snapshot,
                context,
                operation=self._operation,
                profile_path_values_reader=self._profile_read_ports.path_values,
            )
            relation_values = _resolve_context_relation_values(
                snapshot,
                context=context,
                repository=self._repository,
                captured_at=self._captured_at,
                inputs=inputs,
                operation=self._operation,
                modelo_202_instalment_resolver=self._modelo_202_instalment_resolver,
            )
        except PersistenceDegradationError as exc:
            return storage_degradation_resolution(
                resolver_id=self.resolver_id,
                owned_sources=self.owned_sources,
                source_kinds=self.owned_sources,
                error=exc,
            )
        return _relation_prefill_resolution(
            snapshot=snapshot,
            context=context,
            relation_values=relation_values,
            activity_start_date=inputs.activity_start_date,
            m111_no_retenciones_periods=inputs.m111_no_retenciones_periods,
            operation=self._operation,
            resolver_id=self.resolver_id,
            owned_sources=self.owned_sources,
        )


__all__ = [
    "RelationPrefillSourceResolver",
    "resolve_relations_from_local_store",
    "scoped_relation_source_requirements",
]
