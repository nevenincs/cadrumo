"""Profile readiness gate for filing-grade modelo work.

Loads the active :class:`domain.user_profile.values.UserProfileRecord`, builds a
:class:`application.user_profile.commands.ProfilePreflightReport`, projects
local-work applicability through :class:`domain.deadlines.models.TaxpayerProfile`,
and raises :class:`application.modelo.action_errors.ModeloProfileReadinessError` before
filing-grade work proceeds when required profile facts are missing. The
revision-specific preflight branch may receive a :class:`ModeloRevision` that
has already been resolved by an operator-facing readiness surface. The same gate
also refuses Modelo 130 and Modelo 303 target periods whose date span ends
before the profile's ``censo.activity_start_date``; those pre-activity periods
have no filing obligation and must not produce stale work, calculation,
verification, filing, or export state.

See Also:
    :func:`require_profile_ready_for_work_unit`:
        Replays the same readiness checks for an existing
        :class:`~WorkUnit`.
    :class:`application.user_profile.commands.ProfilePreflightReport`:
        User-profile preflight result consumed by this application gate.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from datetime import date
from typing import TYPE_CHECKING, TypedDict

from pydantic import ValidationError

from ...core.errors.severity import BaseSeverity
from ...core.external_constants import OutputLanguage
from ...core.i18n.render import tr
from ...core.parsing.dates import parse_iso8601_date
from ...core.period import Period
from ...core.time.clock import today_madrid
from ...domain.calculations.registry.applicability_models import TaxpayerModelFact
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.errors import RegistrySnapshotError
from ...domain.calculations.registry.form_codes import form_for_role, forms_for_role
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource, validating_governed_facts
from ...domain.calculations.registry.ids import RevisionId
from ...domain.calculations.registry.irpf_income_categories import irpf_income_category_actividad_economica_token
from ...domain.calculations.registry.profile_grounding import (
    ProfileKeyGrounding,
)
from ...domain.calculations.registry.schedules import (
    schedule_fields_decided_by_period_operations,
    unresolved_schedule_deciding_fields,
)
from ...domain.calculations.registry.schema import ModeloRevision
from ...domain.contribuyente.entity_type import entity_type_natural_person_token
from ...domain.deadlines.errors import DeadlineValidationError
from ...domain.modelos.work_unit import WorkUnit
from ...domain.user_profile.errors import ProfileFactUnreadableError, ProfileNotFoundError
from ...domain.user_profile.labels import profile_field_label_key
from ...domain.user_profile.schema import ProfileSchemaDefinition
from ...domain.user_profile.values import ProfileSetupState, UserProfileRecord, section_field_key
from ..filing.producer_profile_facts import IDENTITY_NAME_PATH, IDENTITY_SURNAMES_PATH
from ..operations.error_detail import served_words_language
from ..operations.next_step import (
    OperationCompleteProfileSetupStepV1,
    OperationNextStepWording,
    OperationOpenProfileFieldStepV1,
    is_profile_field_path,
)
from ..operator_actions.models import PreconditionVerdict
from ..operator_actions.preconditions import profile_required_facts_missing_verdict, profile_setup_incomplete_verdict
from ..user_profile.commands import ProfilePreflightReport, ProfilePreflightRequirement, ProfileValidationIssue
from ..user_profile.completeness import (
    MODELO_SCOPED_PROFILE_PATHS,
    conditional_profile_followup_paths,
    modelo_iva_block_missing_paths,
    profile_completeness_gaps,
    representante_fiscal_missing_paths,
)
from ..user_profile.preflight import (
    ProfilePreflightService,
    build_profile_preflight_requirement,
    deferred_profile_grounding_index,
    format_profile_preflight_requirement,
)
from ..user_profile.profile_read_recorder import profile_values_under
from ..user_profile.profile_record_repository import ProfileRecordRepository, take_invocation_profile_record
from ..user_profile.projections import profile_fact_index, projection_for_taxpayer, record_to_path_values
from ..user_profile.validation import (
    MODELO_WORK_PROFILE_BASELINE_MISSING_CODE,
    ProfileValidationService,
    refuse_overlong_profile_text,
)
from .action_errors import ModeloProfileReadinessError
from .casilla_help import legal_ref_id_citation
from .lifecycle_view_refusal_doors import no_active_profile_verdict
from .period_wording import filing_period_words
from .profile_export_binding import export_identity_missing_paths
from .refusal_door_verdicts import operator_choice_verdict
from .work_create_policy import (
    BLOCKING_APPLICABILITY_VERDICTS,
    derive_work_applicability,
    project_work_taxpayer,
    work_profile_as_of,
)
from .work_profile import ModeloWorkProfile

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority_artifact import ProfileDecodeContext

_PROFILE_ACTIVITY_START_PATH = "censo.activity_start_date"
_PRE_ACTIVITY_LIFECYCLE_ROLE = "pre_activity_lifecycle.modelos"
_FILING_BASELINE_PROFILE_PATHS = ("identity.tax_id",)
_PROFILE_ACTIVITY_DESCRIPTION_PATH = "activities.description"


def _requirement_for_profile_path(
    path: str,
    *,
    selector: str | None = None,
    grounding_index: Mapping[str, ProfileKeyGrounding] | None = None,
    profile_decode_context: ProfileDecodeContext,
) -> ProfilePreflightRequirement:
    """Build one requirement row for a raw (possibly row-indexed) profile path.

    Thin call-site wrapper over the shared
    :func:`application.user_profile.preflight.build_profile_preflight_requirement`,
    resolving the live schema singleton - the one requirement-row builder
    this package and :class:`application.user_profile.preflight.ProfilePreflightService`
    both route through.
    """
    return build_profile_preflight_requirement(
        path,
        schema=profile_decode_context.schema,
        selector=selector,
        grounding_index=grounding_index,
    )


def _dedupe_requirements(
    requirements: tuple[ProfilePreflightRequirement, ...] | list[ProfilePreflightRequirement],
) -> tuple[ProfilePreflightRequirement, ...]:
    seen: set[tuple[str, str]] = set()
    deduped: list[ProfilePreflightRequirement] = []
    for requirement in requirements:
        key = (requirement.section_key, requirement.field_key)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(requirement)
    return tuple(deduped)


def _modelo_work_baseline_paths(
    record: UserProfileRecord, *, modelo: str | None, authority: GovernedFactSource
) -> tuple[str, ...]:
    """Return the universal and target-aware profile baseline paths.

    ``activities.description`` is a real censo fact for economic-activity
    work, but it is not a universal filing precondition. A resident
    pensioner/landlord can legitimately have Modelo 100 as their only
    applicable return and must not invent an activity merely to create it.

    The IRPF estimation method is not part of it: it holds back only the
    revisions that read it, through the preflight report.
    """
    values = record_to_path_values(record)
    income_categories = frozenset(
        token.strip() for token in values.get("taxpayer_type.irpf_income_categories", "").split(",") if token.strip()
    )
    declares_economic_activity = (
        irpf_income_category_actividad_economica_token(authority=authority).value in income_categories
    )
    if modelo is None:
        if (
            values.get("taxpayer_type.entity_type") != entity_type_natural_person_token(authority=authority).value
            or not income_categories
            or declares_economic_activity
        ):
            return (*_FILING_BASELINE_PROFILE_PATHS, _PROFILE_ACTIVITY_DESCRIPTION_PATH)
        return _FILING_BASELINE_PROFILE_PATHS
    if (
        modelo.strip() != form_for_role("renta.annual", authority=authority)
        or not income_categories
        or declares_economic_activity
    ):
        return (*_FILING_BASELINE_PROFILE_PATHS, _PROFILE_ACTIVITY_DESCRIPTION_PATH)
    return _FILING_BASELINE_PROFILE_PATHS


_OPEN_PROFILE_FIELD_LOCALE_KEY = "application.modelo.profile_readiness.next_step.open_profile_field"
_COMPLETE_PROFILE_SETUP_LOCALE_KEY = "application.modelo.profile_readiness.next_step.complete_profile_setup"


def open_profile_field_step(*, path: str, label: str) -> Callable[[OutputLanguage], OperationOpenProfileFieldStepV1]:
    """Offer filling in the profile detail at ``path``, named by its schema ``label``."""

    def worded(language: OutputLanguage) -> OperationOpenProfileFieldStepV1:
        return OperationOpenProfileFieldStepV1(
            path=path,
            words=tr(_OPEN_PROFILE_FIELD_LOCALE_KEY, field=label, locale=language.value),
        )

    return worded


def open_profile_path_step(path: str) -> Callable[[OutputLanguage], OperationOpenProfileFieldStepV1]:
    """Offer filling in the profile detail at ``path``, its label worded in the step's own language."""
    section_key, _, field_key = path.partition(".")

    def worded(language: OutputLanguage) -> OperationOpenProfileFieldStepV1:
        label = tr(profile_field_label_key(section_key, field_key), locale=language.value)
        return OperationOpenProfileFieldStepV1(
            path=path,
            words=tr(_OPEN_PROFILE_FIELD_LOCALE_KEY, field=label, locale=language.value),
        )

    return worded


def complete_profile_setup_step() -> OperationNextStepWording:
    """Offer declaring the profile setup complete, the one door that ends it."""

    def worded(language: OutputLanguage) -> OperationCompleteProfileSetupStepV1:
        return OperationCompleteProfileSetupStepV1(
            words=tr(_COMPLETE_PROFILE_SETUP_LOCALE_KEY, locale=language.value),
        )

    return worded


class _FieldSteps(TypedDict):
    """The steps a readiness refusal is raised with."""

    next_step: OperationNextStepWording | None
    further_steps: tuple[OperationNextStepWording, ...]


def _missing_field_steps(
    missing: tuple[ProfilePreflightRequirement, ...] | list[ProfilePreflightRequirement],
) -> _FieldSteps:
    """The steps a readiness refusal serves: one for each detail it names, the first as its next step.

    The person fills in every detail the refusal names from it, rather than
    asking again after each one to learn the next.
    """
    steps = tuple(
        open_profile_field_step(path=path, label=requirement.label)
        for requirement in missing
        # A requirement whose selector is not a profile fact's own address has
        # no row for a profile surface to open; the refusal's words still name
        # it, and offering an address nothing can show would be worse.
        if is_profile_field_path(path := f"{requirement.section_key}.{requirement.field_key}")
    )
    return _FieldSteps(next_step=steps[0] if steps else None, further_steps=steps[1:])


def _requirements_context(
    requirements: tuple[ProfilePreflightRequirement, ...] | list[ProfilePreflightRequirement],
) -> dict[str, str]:
    """The refusal's words for ``requirements``: the fields to fill in, and apart from them what grounds them.

    The sentence names only the fields. Their legal provisions are a detail
    line of their own, so a refusal reads as what to do, not as a citation list.
    """
    context = {"profile_requirements": ", ".join(requirement.label for requirement in requirements)}
    citations = tuple(
        dict.fromkeys(legal_ref_id_citation(ref) for requirement in requirements for ref in requirement.legal_refs)
    )
    if citations:
        context["legal_refs"] = ", ".join(citations)
    return context


def _missing_facts_verdict(
    modelo: str,
    requirements: tuple[ProfilePreflightRequirement, ...] | list[ProfilePreflightRequirement],
) -> PreconditionVerdict:
    """The profile-questions door for a refusal naming ``requirements``, by canonical field address."""
    return profile_required_facts_missing_verdict(
        modelo=modelo,
        field_paths=tuple(f"{item.section_key}.{item.field_key}" for item in requirements),
    )


def modelo_work_profile_baseline_paths(
    record: UserProfileRecord,
    *,
    modelo: str | None = None,
    authority: GovernedFactSource,
) -> tuple[str, ...]:
    """Return every profile fact filing-grade work for a target requires, filled or not.

    The requirement itself, where
    :func:`modelo_work_profile_baseline_missing_paths` returns the subset the
    record leaves blank. A completeness surface needs both: which fields are
    required decides what it marks, and which are missing decides what it
    counts. Deriving the mark from the missing set alone would unmark a field
    the moment it was filled in.

    Core types:
    :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
    """
    return _modelo_work_baseline_paths(record, modelo=modelo, authority=authority)


def modelo_work_profile_baseline_missing_paths(
    record: UserProfileRecord,
    *,
    modelo: str | None = None,
    authority: GovernedFactSource,
) -> tuple[str, ...]:
    """Return profile facts required before filing-grade work for a target.

    Without a target this returns the profile-status baseline: every
    non-natural entity, an economically active natural person, and an
    incompletely declared natural person need an activity description. A
    natural person with declared non-business income needs only a tax id.
    Targeted Modelo 100 checks use the same distinction; all other targets
    retain the existing censo-activity baseline.

    Args:
        record: Active :class:`domain.user_profile.values.UserProfileRecord`
            projected into schema-path values.
        modelo: Optional target modelo used to resolve conditional baseline
            requirements.
        authority: The pinned authority the registry role routing resolves against.

    The filer identity is not part of it: it enters no figure, so it holds
    back verification and export, not creation or calculation. See
    :func:`filer_identity_missing_paths`.
    """
    values = record_to_path_values(record)

    def has_value(path: str) -> bool:
        if values.get(path, "").strip():
            return True
        # Otherwise the field may be held on an indexed row of its section.
        section = f"{path.partition('.')[0]}."
        return any(
            section_field_key(candidate) == path and bool(value.strip())
            for candidate, value in profile_values_under(values, section).items()
        )

    return tuple(
        path for path in _modelo_work_baseline_paths(record, modelo=modelo, authority=authority) if not has_value(path)
    )


def filer_identity_missing_paths(
    record: UserProfileRecord, *, schema: ProfileSchemaDefinition, authority: GovernedFactSource
) -> tuple[str, ...]:
    """Name the filer identity facts the profile lacks, by the one rule the export admits it by.

    Core type: :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.

    Every return's identification record carries "Apellidos y nombre o razón
    social". Verification and export refuse without it; a surface naming the
    profile's gaps asks this so it names exactly what they would refuse for.
    """
    return export_identity_missing_paths(profile_fact_index(record, schema), schema=schema, authority=authority)


def modelo_work_profile_baseline_validation_issues(
    record: UserProfileRecord, *, authority: GovernedFactSource
) -> tuple[ProfileValidationIssue, ...]:
    """Return profile-status issues for universal modelo-work baseline fields.

    Args:
        record: Active :class:`domain.user_profile.values.UserProfileRecord`
            checked against the filing-grade baseline.
        authority: The pinned authority the registry role routing resolves against.

    Returns:
        Tuple of :class:`application.user_profile.commands.ProfileValidationIssue`
        instances for missing filing-grade baseline facts.
    """
    return tuple(
        ProfileValidationIssue(
            severity=BaseSeverity.ERROR,
            code=MODELO_WORK_PROFILE_BASELINE_MISSING_CODE,
            path=path,
            message=f"modelo work profile baseline field {path} is missing",
        )
        for path in modelo_work_profile_baseline_missing_paths(record, authority=authority)
    )


def _validation_missing_requirements(
    record: UserProfileRecord,
    *,
    grounding_index: Mapping[str, ProfileKeyGrounding] | None = None,
    profile_decode_context: ProfileDecodeContext,
    authority: GovernedFactSource,
) -> tuple[ProfilePreflightRequirement, ...]:
    validation = ProfileValidationService(schema=profile_decode_context.schema, authority=authority).validate_record(
        record
    )
    requirements: list[ProfilePreflightRequirement] = []
    for issue in validation.issues:
        if issue.severity.value != "error":
            continue
        # A modelo-scoped answer holds back only the revisions that read it,
        # which the preflight report decides with the revision in hand.
        if issue.path in MODELO_SCOPED_PROFILE_PATHS:
            continue
        path = issue.path or issue.code
        requirements.append(
            _requirement_for_profile_path(
                path,
                selector=issue.path or f"profile.validation.{issue.code}",
                grounding_index=grounding_index,
                profile_decode_context=profile_decode_context,
            ),
        )
    return tuple(requirements)


def modelo_work_profile_preflight_report(
    *,
    record: UserProfileRecord,
    modelo: str,
    revision_id: RevisionId,
    filing_year: int,
    period: Period,
    revision: ModeloRevision | None = None,
    resolve_revision_when_missing: bool = True,
    profile_decode_context: ProfileDecodeContext,
    operation: PinnedAuthorityOperation,
    for_filing: bool = True,
) -> ProfilePreflightReport:
    """Return the profile-field report enforced by the modelo work creation gate.

    This combines the filing-grade baseline that every modelo work unit needs
    with the modelo/revision-specific profile selectors. Public readiness
    surfaces consume this function so they cannot claim profile readiness before
    :func:`application.modelo.work_lifecycle.create_work_unit` would reject the same active
    profile.

    Args:
        record: Active :class:`domain.user_profile.values.UserProfileRecord`.
        modelo: Modelo code being checked.
        revision_id: Registry revision identifier for the target modelo work.
        filing_year: Filing year for the target period.
        period: Target :class:`core.period.Period` used for registry revision
            resolution and profile selector evaluation.
        revision: Optional :class:`ModeloRevision` supplied when the caller has
            already resolved the target revision.
        resolve_revision_when_missing: Whether to resolve the registry
            revision when ``revision`` is not supplied.
        profile_decode_context: Decode context from the caller-held authority
            operation used to interpret the encrypted profile.
        operation: Caller-held pinned authority operation used to select the
            target revision and profile schema.
        for_filing: Whether the facts the period's own operations settle are
            required too, as filing needs and opening the work does not.

    Returns:
        :class:`application.user_profile.commands.ProfilePreflightReport` combining
        baseline, validation, and modelo/revision-specific missing requirements.
    """
    if revision is None and resolve_revision_when_missing:
        report = _report_for_target(
            record=record,
            modelo=modelo,
            revision_id=revision_id,
            filing_year=filing_year,
            period=period,
            profile_decode_context=profile_decode_context,
            operation=operation,
            for_filing=for_filing,
        )
    else:
        report = ProfilePreflightService(schema=profile_decode_context.schema).report(
            record=record,
            modelo=modelo,
            revision_id=revision_id,
            period=period,
            revision=revision,
            for_filing=for_filing,
        )
    grounding_index = deferred_profile_grounding_index(operation)
    baseline = tuple(
        _requirement_for_profile_path(
            path,
            grounding_index=grounding_index,
            profile_decode_context=profile_decode_context,
        )
        for path in modelo_work_profile_baseline_missing_paths(record, modelo=modelo, authority=operation)
    )
    missing = _dedupe_requirements(
        (
            *baseline,
            *_validation_missing_requirements(
                record,
                grounding_index=grounding_index,
                profile_decode_context=profile_decode_context,
                authority=operation,
            ),
            *report.missing,
        ),
    )
    return report.model_copy(update={"missing": missing, "ready": not missing})


def _report_for_target(
    *,
    record: UserProfileRecord,
    modelo: str,
    revision_id: RevisionId,
    filing_year: int,
    period: Period,
    profile_decode_context: ProfileDecodeContext,
    operation: PinnedAuthorityOperation,
    for_filing: bool,
) -> ProfilePreflightReport:
    try:
        revision = operation.revision_for_context(
            modelo,
            filing_year=filing_year,
            period=period.registry_token,
            revision_id=revision_id,
        )
    except (FileNotFoundError, RegistrySnapshotError):
        revision = None
    return ProfilePreflightService(schema=profile_decode_context.schema).report(
        record=record,
        modelo=modelo,
        revision_id=revision_id,
        period=period,
        revision=revision,
        for_filing=for_filing,
    )


def profile_activity_start_date(record: UserProfileRecord) -> date | None:
    """Read the effective ``censo.activity_start_date`` through the canonical projection.

    Which of several live facts at one path is *effective* is owned by
    :func:`application.user_profile.projections.record_to_path_values`, which orders them by
    ``valid_from`` so the chronologically last window wins. Scanning declaration
    order answers a different question: a record whose later window was declared
    first resolves to the earlier date, and because this value decides whether a
    target period is refused as pre-activity, the disagreement fails open — a
    period before the effective activity start is admitted for work.

    Core types:
    :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
    """
    rendered = record_to_path_values(record).get(_PROFILE_ACTIVITY_START_PATH)
    if rendered is None:
        return None
    return parse_iso8601_date(rendered)


def _require_not_pre_activity_period(
    *,
    record: UserProfileRecord,
    bucket_id: str,
    modelo: str,
    filing_year: int,
    period: Period,
    authority: GovernedFactSource,
) -> None:
    refusal = pre_activity_period_refusal(
        record=record,
        bucket_id=bucket_id,
        modelo=modelo,
        filing_year=filing_year,
        period=period,
        authority=authority,
    )
    if refusal is None:
        return
    message, context = refusal
    # The catalogue sentence is what crosses the runtime to every frontend; the
    # free text alone would leave them only the generic readiness template.
    raise ModeloProfileReadinessError(
        message,
        context=context,
        translated_message="application.modelo.errors.profile_readiness_pre_activity",
        profile_precondition_verdict=operator_choice_verdict("period_before_activity"),
    )


def _governed_facts_scope(authority: GovernedFactSource) -> AbstractContextManager[None]:
    """Judge registry vocabularies against the caller's governed-fact source."""
    return validating_governed_facts(authority)


def taxpayer_projection_missing_paths(
    record: UserProfileRecord,
    *,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> tuple[str, ...]:
    """Return the unanswered profile questions the taxpayer projection cannot be built without.

    Applicability is judged on that projection, so while any is unanswered
    applicability is unknown: a readiness surface reports the questions as
    missing and claims no applicability verdict either way.

    Core types:
    :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
    """
    values = record_to_path_values(record, as_of=work_profile_as_of(period, today=today_madrid()))
    with _governed_facts_scope(operation):
        return (
            *modelo_iva_block_missing_paths(values, authority=operation),
            *representante_fiscal_missing_paths(values, authority=operation),
        )


def require_taxpayer_projection_facts_declared(
    *,
    record: UserProfileRecord,
    modelo: str,
    filing_year: int,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> None:
    """Refuse, naming the first unanswered question, before projecting a profile that cannot be projected.

    Applicability is judged on the taxpayer projection, and that projection
    refuses to build a claimed Modelo IVA block whose required yes/no answers
    are missing rather than guess either answer. A missing answer is the
    operator's to give, so it is refused here as a readiness gap whose door
    opens that question, before any projection or effect.

    Core types:
    :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
    """
    missing_paths = taxpayer_projection_missing_paths(record, period=period, operation=operation)
    if not missing_paths:
        return
    raise profile_paths_missing_refusal(
        missing_paths, modelo=modelo, filing_year=filing_year, period=period, operation=operation
    )


def profile_paths_missing_refusal(
    missing_paths: tuple[str, ...],
    *,
    modelo: str,
    filing_year: int,
    period: Period,
    operation: PinnedAuthorityOperation,
    context: Mapping[str, object] | None = None,
) -> ModeloProfileReadinessError:
    """The readiness refusal naming each unanswered profile fact, whose door opens the first of them.

    ``missing_paths`` are canonical ``section.field`` addresses, in the order
    the refusal names them; ``context`` adds the caller's own coordinates.
    """
    grounding_index = deferred_profile_grounding_index(operation)
    requirements = tuple(
        _requirement_for_profile_path(
            path,
            grounding_index=grounding_index,
            profile_decode_context=operation.profile_decode_context(),
        )
        for path in missing_paths
    )
    return ModeloProfileReadinessError(
        translated_message="application.modelo.errors.profile_readiness_missing",
        context={
            **(context or {}),
            "modelo": modelo,
            "filing_year": filing_year,
            "period": period.registry_token,
            "period_words": filing_period_words(period, locale=served_words_language().value),
            "profile_requirements": ", ".join(
                format_profile_preflight_requirement(requirement) for requirement in requirements
            ),
        },
        profile_precondition_verdict=_missing_facts_verdict(modelo, requirements),
        **_missing_field_steps(requirements),
    )


def _require_modelo_applicable_for_local_work(
    *,
    record: UserProfileRecord,
    bucket_id: str,
    modelo: str,
    filing_year: int,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> None:
    require_taxpayer_projection_facts_declared(
        record=record,
        modelo=modelo,
        filing_year=filing_year,
        period=period,
        operation=operation,
    )
    refusal = modelo_applicability_refusal(
        record=record,
        bucket_id=bucket_id,
        modelo=modelo,
        period=period,
        operation=operation,
    )
    if refusal is None:
        return
    message, context = refusal
    raise ModeloProfileReadinessError(
        message,
        context=context,
        translated_message="application.modelo.errors.profile_readiness_not_applicable",
        profile_precondition_verdict=operator_choice_verdict("modelo_not_applicable"),
    )


def modelo_applicability_refusal(
    *,
    record: UserProfileRecord,
    bucket_id: str,
    modelo: str,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> tuple[str, dict[str, str]] | None:
    """Return the local-work applicability refusal for a target, if any.

    Args:
        record: Active :class:`domain.user_profile.values.UserProfileRecord`
            projected into taxpayer facts for the modelo applicability check.
        bucket_id: Active profile bucket identifier included in the refusal
            context.
        modelo: Modelo code being checked.
        period: Exact filing period of the return.
        operation: Caller-held pinned operation for applicability facts.
    """
    modelo_code = modelo.strip()
    profile = project_work_taxpayer(
        record, schema=operation.profile_schema(), period=period, today=today_madrid(), authority=operation
    )
    applicability = derive_work_applicability(profile, modelo_code, period=period, operation=operation)
    if applicability.verdict not in BLOCKING_APPLICABILITY_VERDICTS:
        return None
    return (
        f"Modelo {modelo_code} is not applicable to the active profile: {applicability.reason}",
        {
            "bucket_id": bucket_id,
            "modelo": modelo_code,
            "applicability_verdict": applicability.verdict.value,
            "legal_refs": ", ".join(applicability.legal_refs),
        },
    )


def pre_activity_period_refusal(
    *,
    record: UserProfileRecord,
    bucket_id: str,
    modelo: str,
    filing_year: int,
    period: Period,
    authority: GovernedFactSource,
) -> tuple[str, dict[str, str | int]] | None:
    """Return the pre-activity lifecycle refusal for a target, if any.

    Args:
        record: Active :class:`domain.user_profile.values.UserProfileRecord`
            carrying the profile facts used to resolve
            ``censo.activity_start_date``.
        bucket_id: Active profile bucket identifier included in the refusal
            context.
        modelo: Modelo code being checked.
        filing_year: Filing year for the target period.
        period: Target :class:`core.period.Period` whose date span is compared
            against the profile activity-start date.
        authority: The pinned authority the registry role routing resolves against.
    """
    modelo_code = modelo.strip()
    if (
        modelo_code not in forms_for_role(_PRE_ACTIVITY_LIFECYCLE_ROLE, authority=authority)
        or not period.has_date_span()
    ):
        return None
    activity_start_date = profile_activity_start_date(record)
    if activity_start_date is None:
        return None
    period_end_date = period.end_date
    if period_end_date >= activity_start_date:
        return None
    return (
        f"Modelo {modelo_code} {filing_year} {period.registry_token} is before the profile "
        f"activity-start date {activity_start_date.isoformat()}; the filing period ends on "
        f"{period_end_date.isoformat()}, so no Modelo {modelo_code} work unit, calculation, or verification "
        "may proceed for this pre-activity period.",
        {
            "bucket_id": bucket_id,
            "modelo": modelo_code,
            "filing_year": filing_year,
            "period": period.registry_token,
            "period_words": filing_period_words(period, locale=served_words_language().value),
            "activity_start_date": activity_start_date.isoformat(),
            "period_end_date": period_end_date.isoformat(),
        },
    )


def _require_profile_filing_ready(
    *,
    record: UserProfileRecord,
    bucket_id: str,
    modelo: str,
    filing_year: int,
    period: Period,
    grounding_index: Mapping[str, ProfileKeyGrounding] | None = None,
    profile_decode_context: ProfileDecodeContext,
    authority: GovernedFactSource,
) -> None:
    """Refuse when a baseline or validation-required profile fact is missing.

    ``grounding_index`` is optional and, when omitted, this stays the
    registry-free check :func:`require_existing_profile_baseline_ready_for_modelo_work`
    relies on. :func:`require_profile_ready_for_modelo_work` passes the
    memoised grounding index so its refusal carries real legal grounding
    instead of a bare label.
    """
    missing: list[ProfilePreflightRequirement] = [
        _requirement_for_profile_path(
            path,
            grounding_index=grounding_index,
            profile_decode_context=profile_decode_context,
        )
        for path in modelo_work_profile_baseline_missing_paths(record, modelo=modelo, authority=authority)
    ]
    seen = {(item.section_key, item.field_key) for item in missing}
    for requirement in _validation_missing_requirements(
        record,
        grounding_index=grounding_index,
        profile_decode_context=profile_decode_context,
        authority=authority,
    ):
        key = (requirement.section_key, requirement.field_key)
        if key not in seen:
            seen.add(key)
            missing.append(requirement)
    if not missing:
        return
    refuse_overlong_profile_text(record, schema=profile_decode_context.schema, authority=authority)
    # These are public schema labels/citations, not the private wizard question
    # ids stored under "missing" and stripped from recorded runtime errors.
    raise ModeloProfileReadinessError(
        translated_message="application.modelo.errors.profile_readiness_missing",
        context={
            "modelo": modelo,
            "filing_year": filing_year,
            "period": period.registry_token,
            "period_words": filing_period_words(period, locale=served_words_language().value),
            **_requirements_context(missing),
        },
        profile_precondition_verdict=_missing_facts_verdict(modelo, missing),
        **_missing_field_steps(missing),
    )


def outstanding_profile_requirements(
    *,
    record: UserProfileRecord,
    modelo: str,
    period: Period,
    revision_id: RevisionId | None,
    filing_year: int,
    operation: PinnedAuthorityOperation,
    profile_decode_context: ProfileDecodeContext,
    for_filing: bool = True,
) -> tuple[ProfilePreflightRequirement, ...]:
    """Every profile fact the readiness gates for this target still owe, all in one answer.

    The gates below refuse one layer at a time: the unfinished setup, the IVA
    questions the taxpayer projection needs, the filing baseline, the schema's
    own rules, and the facts the target revision reads. Each is independent of
    the others' answers, so the filer is owed every one of them at once rather
    than the next layer after filling in the last. ``revision_id`` adds the
    revision's own facts; without it only the revision-free layers are asked.
    ``for_filing`` adds those among them the period's own operations settle.

    Core type: :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
    """
    grounding_index = deferred_profile_grounding_index(operation)
    schema = profile_decode_context.schema
    with _governed_facts_scope(operation):
        values = record_to_path_values(record)
        paths = (
            *modelo_work_profile_baseline_missing_paths(record, modelo=modelo, authority=operation),
            *(
                profile_completeness_gaps(schema, values, authority=operation).paths
                if record.setup_state is ProfileSetupState.INCOMPLETE
                else ()
            ),
            *taxpayer_projection_missing_paths(record, period=period, operation=operation),
        )
        requirements = (
            *(
                _requirement_for_profile_path(
                    path, grounding_index=grounding_index, profile_decode_context=profile_decode_context
                )
                for path in dict.fromkeys(paths)
            ),
            *_validation_missing_requirements(
                record,
                grounding_index=grounding_index,
                profile_decode_context=profile_decode_context,
                authority=operation,
            ),
        )
        if revision_id is not None:
            report = _report_for_target(
                record=record,
                modelo=modelo,
                revision_id=revision_id,
                filing_year=filing_year,
                period=period,
                profile_decode_context=profile_decode_context,
                operation=operation,
                for_filing=for_filing,
            )
            requirements = (*requirements, *report.missing)
    return _dedupe_requirements(requirements)


def open_schedule_facts_decided_by_period_operations(
    *,
    record: UserProfileRecord,
    modelo: str,
    revision_id: RevisionId,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> tuple[str, ...]:
    """The unanswered facts that say which schedule files ``period`` and that its own operations settle.

    Opening and calculating the period proceeds without them; they stay a
    finding the filer is told of, and filing asks for them. ``record`` is the
    profile's :class:`UserProfileRecord`.
    """
    revision = operation.revision_for_context(
        modelo, filing_year=period.filing_year, period=period.registry_token, revision_id=revision_id
    )
    deferred = schedule_fields_decided_by_period_operations(revision)
    if not deferred:
        return ()
    taxpayer = projection_for_taxpayer(record, schema=operation.profile_schema(), authority=operation)
    return tuple(
        fact
        for fact in unresolved_schedule_deciding_fields(revision, taxpayer, period=period.registry_token)
        if fact in deferred
    )


def _applicability_decided_against(
    *, record: UserProfileRecord, bucket_id: str, modelo: str, period: Period, operation: PinnedAuthorityOperation
) -> bool:
    """Whether the stated facts already rule the modelo out, which that refusal says rather than asking for more."""
    if taxpayer_projection_missing_paths(record, period=period, operation=operation):
        return False
    try:
        refusal = modelo_applicability_refusal(
            record=record, bucket_id=bucket_id, modelo=modelo, period=period, operation=operation
        )
    except (ProfileFactUnreadableError, ValidationError, DeadlineValidationError):
        return False
    return refusal is not None


def require_every_profile_fact_stated(
    *,
    record: UserProfileRecord,
    bucket_id: str,
    modelo: str,
    filing_year: int,
    period: Period,
    revision_id: RevisionId | None,
    enforce_applicability: bool,
    operation: PinnedAuthorityOperation,
    profile_decode_context: ProfileDecodeContext,
    for_filing: bool = True,
) -> None:
    """Refuse once, naming every profile fact the target still owes and those that may follow from them.

    The layered gates after this one each refuse for their own facts only;
    run first, this refusal names all of them, with a door to each, and names
    apart the facts a conditional rule may owe once the asked ones are answered
    (:func:`application.user_profile.completeness.conditional_profile_followup_paths`).
    A modelo the stated facts already rule out is left to the applicability
    refusal, which needs no further fact. An unfinished setup also serves its
    declare-complete door last, as the setup gate would ask for it next.

    Core type: :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
    """
    missing = outstanding_profile_requirements(
        record=record,
        modelo=modelo,
        period=period,
        revision_id=revision_id,
        filing_year=filing_year,
        operation=operation,
        profile_decode_context=profile_decode_context,
        for_filing=for_filing,
    )
    if not missing:
        return
    if enforce_applicability and _applicability_decided_against(
        record=record, bucket_id=bucket_id, modelo=modelo, period=period, operation=operation
    ):
        return
    refuse_overlong_profile_text(record, schema=profile_decode_context.schema, authority=operation)
    asked = tuple(f"{item.section_key}.{item.field_key}" for item in missing)
    with _governed_facts_scope(operation):
        followup_paths = conditional_profile_followup_paths(record_to_path_values(record), asked, authority=operation)
    # The filer's name holds back verification and export rather than this
    # work, so it is not asked here; it is named so it is not a surprise later.
    identity_paths = filer_identity_missing_paths(record, schema=profile_decode_context.schema, authority=operation)
    if TaxpayerModelFact.ENTITY_TYPE.value in identity_paths:
        # The entity type selects which name is owed; a natural person's comes from these.
        identity_paths = (*identity_paths, IDENTITY_SURNAMES_PATH, IDENTITY_NAME_PATH)
    followup_paths = tuple(dict.fromkeys((*followup_paths, *(path for path in identity_paths if path not in asked))))
    followups = tuple(
        build_profile_preflight_requirement(path, schema=profile_decode_context.schema).label for path in followup_paths
    )
    context: dict[str, str | int] = {
        "modelo": modelo,
        "filing_year": filing_year,
        "period": period.registry_token,
        "period_words": filing_period_words(period, locale=served_words_language().value),
        **_requirements_context(missing),
    }
    if followups:
        context["profile_followups"] = ", ".join(followups)
    steps = _missing_field_steps(missing)
    if record.setup_state is ProfileSetupState.INCOMPLETE:
        # Filling the facts in does not itself end the setup; its own door does.
        doors = (*(() if steps["next_step"] is None else (steps["next_step"],)), *steps["further_steps"])
        doors = (*doors, complete_profile_setup_step())
        raise ModeloProfileReadinessError(
            translated_message=(_SETUP_INCOMPLETE_FOLLOWUPS_KEY if followups else _SETUP_INCOMPLETE_MISSING_KEY),
            context={"bucket_id": bucket_id, **context},
            profile_precondition_verdict=profile_setup_incomplete_verdict(
                modelo=modelo, missing_required_field_count=len(missing)
            ),
            next_step=doors[0],
            further_steps=doors[1:],
        )
    raise ModeloProfileReadinessError(
        translated_message=_MISSING_FOLLOWUPS_KEY if followups else _MISSING_KEY,
        context=context,
        profile_precondition_verdict=_missing_facts_verdict(modelo, missing),
        **steps,
    )


_MISSING_KEY = "application.modelo.errors.profile_readiness_missing"
_MISSING_FOLLOWUPS_KEY = "application.modelo.errors.profile_readiness_missing_followups"
_SETUP_INCOMPLETE_MISSING_KEY = "application.modelo.errors.profile_readiness_setup_incomplete_missing"
_SETUP_INCOMPLETE_FOLLOWUPS_KEY = "application.modelo.errors.profile_readiness_setup_incomplete_missing_followups"


def load_modelo_work_profile(
    *,
    bucket_id: str,
    profile_decode_context: ProfileDecodeContext,
    use_invocation_record: bool = True,
    migrate_schema: bool = True,
) -> ModeloWorkProfile | None:
    """Load the bucket's profile for modelo work, or ``None`` when no session serves it."""
    try:
        repository = ProfileRecordRepository.for_current_session(
            bucket_id,
            profile_decode_context=profile_decode_context,
        )
        invocation_record = take_invocation_profile_record(bucket_id) if use_invocation_record else None
        record = invocation_record or repository.load(bucket_id, migrate_schema=migrate_schema)
        return ModeloWorkProfile(record=record, profile_decode_context=repository.session.profile_decode_context)
    except ProfileNotFoundError:
        return None


def _load_profile_for_modelo_work(
    *,
    bucket_id: str,
    profile_decode_context: ProfileDecodeContext,
    profile: ModeloWorkProfile | None,
) -> ModeloWorkProfile:
    loaded = profile or load_modelo_work_profile(bucket_id=bucket_id, profile_decode_context=profile_decode_context)
    if loaded is None:
        raise ModeloProfileReadinessError(
            translated_message="application.modelo.errors.profile_readiness_profile_missing",
            context={"bucket_id": bucket_id},
            profile_precondition_verdict=no_active_profile_verdict("profile_readiness_profile"),
        )
    return loaded


def _require_profile_setup_complete(
    *,
    record: UserProfileRecord,
    bucket_id: str,
    modelo: str,
    profile_decode_context: ProfileDecodeContext,
    operation: PinnedAuthorityOperation,
    grounding_index: Mapping[str, ProfileKeyGrounding] | None = None,
) -> None:
    """Refuse setup profiles before any filing-grade readiness checks run."""
    if record.setup_state is not ProfileSetupState.INCOMPLETE:
        return
    schema = profile_decode_context.schema
    # Schema-required and conditional gaps alike: a setup owing only a
    # conditional fact (the large-company answer a claimed IVA block owes)
    # otherwise reached the generic refusal naming nothing to fill in.
    missing_paths = profile_completeness_gaps(schema, record_to_path_values(record), authority=operation).paths
    if missing_paths:
        grounding = grounding_index or {}
        requirements = tuple(
            build_profile_preflight_requirement(path, schema=schema, grounding_index=grounding)
            for path in missing_paths
        )
        raise ModeloProfileReadinessError(
            translated_message="application.modelo.errors.profile_readiness_setup_incomplete_missing",
            context={"bucket_id": bucket_id, "modelo": modelo, **_requirements_context(requirements)},
            profile_precondition_verdict=profile_setup_incomplete_verdict(
                modelo=modelo,
                missing_required_field_count=len(missing_paths),
            ),
            # A setup still missing facts is put right by filling them in, not
            # by declaring it complete: that door refuses while any is blank.
            **_missing_field_steps(requirements),
        )
    raise ModeloProfileReadinessError(
        translated_message="application.modelo.errors.profile_readiness_setup_incomplete",
        context={"bucket_id": bucket_id, "modelo": modelo},
        profile_precondition_verdict=profile_setup_incomplete_verdict(
            modelo=modelo,
            missing_required_field_count=0,
        ),
        next_step=complete_profile_setup_step(),
    )


def _raise_if_profile_preflight_missing(
    report: ProfilePreflightReport,
    *,
    modelo: str,
    filing_year: int,
    period: Period,
) -> None:
    if report.ready:
        return
    raise ModeloProfileReadinessError(
        translated_message="application.modelo.errors.profile_readiness_missing",
        context={
            "modelo": modelo,
            "filing_year": filing_year,
            "period": period.registry_token,
            "period_words": filing_period_words(period, locale=served_words_language().value),
            **_requirements_context(report.missing),
        },
        profile_precondition_verdict=_missing_facts_verdict(modelo, report.missing),
        **_missing_field_steps(report.missing),
    )


def require_profile_ready_for_modelo_work(
    *,
    bucket_id: str,
    modelo: str,
    revision_id: RevisionId,
    filing_year: int,
    period: Period,
    enforce_applicability: bool = True,
    profile_decode_context: ProfileDecodeContext,
    operation: PinnedAuthorityOperation,
    profile: ModeloWorkProfile | None = None,
    for_filing: bool = True,
) -> ModeloWorkProfile:
    """Refuse filing-grade modelo work when the active profile is not eligible.

    Loads the bucket's :class:`domain.user_profile.values.UserProfileRecord`,
    evaluates modelo-specific profile requirements through
    :class:`application.user_profile.commands.ProfilePreflightReport`, and then
    applies the pre-activity period check for lifecycle modelos whose obligation
    starts at ``censo.activity_start_date``. Unlike
    :func:`require_existing_profile_baseline_ready_for_modelo_work`, this gate
    passes the live registry authority through both the baseline/validation
    refusal and the full preflight report, so a raised
    :class:`ModeloProfileReadinessError` carries real ``legal_refs`` for every
    missing field the registry grounds. The complete grounding index is loaded
    only when a missing field actually needs an explanation. ``profile`` is the
    record the calling command already
    loaded for this target; when omitted the gate loads it. Returns the record
    the gate checked, so a caller that let the gate load it passes that same
    record on instead of decrypting it again. ``for_filing`` is stated false by
    the callers that open or calculate the period, which do not need the facts
    its own operations settle; verification, filing and export do.
    """
    loaded = _load_profile_for_modelo_work(
        bucket_id=bucket_id,
        profile_decode_context=profile_decode_context,
        profile=profile,
    )
    record, resolved_profile_decode_context = loaded.record, loaded.profile_decode_context
    require_every_profile_fact_stated(
        record=record,
        bucket_id=bucket_id,
        modelo=modelo,
        filing_year=filing_year,
        period=period,
        revision_id=revision_id,
        enforce_applicability=enforce_applicability,
        operation=operation,
        profile_decode_context=resolved_profile_decode_context,
        for_filing=for_filing,
    )
    grounding_index = deferred_profile_grounding_index(operation)
    _require_profile_setup_complete(
        record=record,
        bucket_id=bucket_id,
        modelo=modelo,
        profile_decode_context=resolved_profile_decode_context,
        operation=operation,
        grounding_index=grounding_index,
    )
    applicability_first = enforce_applicability and modelo.strip() in forms_for_role(
        _PRE_ACTIVITY_LIFECYCLE_ROLE, authority=operation
    )
    if applicability_first:
        _require_modelo_applicable_for_local_work(
            record=record,
            bucket_id=bucket_id,
            modelo=modelo,
            filing_year=filing_year,
            period=period,
            operation=operation,
        )
    _require_profile_filing_ready(
        authority=operation,
        record=record,
        bucket_id=bucket_id,
        modelo=modelo,
        filing_year=filing_year,
        period=period,
        grounding_index=grounding_index,
        profile_decode_context=resolved_profile_decode_context,
    )
    if enforce_applicability and not applicability_first:
        _require_modelo_applicable_for_local_work(
            record=record,
            bucket_id=bucket_id,
            modelo=modelo,
            filing_year=filing_year,
            period=period,
            operation=operation,
        )
    report = modelo_work_profile_preflight_report(
        record=record,
        modelo=modelo,
        revision_id=revision_id,
        filing_year=filing_year,
        period=period,
        profile_decode_context=resolved_profile_decode_context,
        operation=operation,
        for_filing=for_filing,
    )
    _raise_if_profile_preflight_missing(report, modelo=modelo, filing_year=filing_year, period=period)
    _require_not_pre_activity_period(
        authority=operation,
        record=record,
        bucket_id=bucket_id,
        modelo=modelo,
        filing_year=filing_year,
        period=period,
    )
    return loaded


def require_existing_profile_baseline_ready_for_modelo_work(
    *,
    bucket_id: str,
    modelo: str,
    filing_year: int,
    period: Period,
    enforce_applicability: bool = True,
    profile_decode_context: ProfileDecodeContext,
    operation: PinnedAuthorityOperation,
    profile: ModeloWorkProfile | None = None,
    revision_id: RevisionId | None = None,
    for_filing: bool = True,
) -> None:
    """Refuse plainly incomplete existing profiles before registry work.

    This early gate is used by :func:`application.modelo.work_lifecycle.create_work_unit`
    before the registry revision and period are validated. It catches missing
    baseline profile facts, local-work applicability refusals, and pre-activity
    lifecycle periods without requiring a resolvable :class:`ModeloRevision`.
    Missing profiles still pass through so the later full readiness gate can
    raise the canonical missing-profile error. ``profile`` is the record the
    calling command already loaded; when omitted the gate loads it. A known
    ``revision_id`` lets its first refusal name the revision's own facts too, including those the
    period's own operations settle only ``for_filing``.
    """
    loaded = profile or load_modelo_work_profile(bucket_id=bucket_id, profile_decode_context=profile_decode_context)
    if loaded is None:
        return
    record = loaded.record
    require_every_profile_fact_stated(
        record=record,
        bucket_id=bucket_id,
        modelo=modelo,
        filing_year=filing_year,
        period=period,
        revision_id=revision_id,
        enforce_applicability=enforce_applicability,
        operation=operation,
        profile_decode_context=loaded.profile_decode_context,
        for_filing=for_filing,
    )
    applicability_first = enforce_applicability and modelo.strip() in forms_for_role(
        _PRE_ACTIVITY_LIFECYCLE_ROLE, authority=operation
    )
    if applicability_first:
        _require_modelo_applicable_for_local_work(
            record=record,
            bucket_id=bucket_id,
            modelo=modelo,
            filing_year=filing_year,
            period=period,
            operation=operation,
        )
    _require_profile_filing_ready(
        authority=operation,
        record=record,
        bucket_id=bucket_id,
        modelo=modelo,
        filing_year=filing_year,
        period=period,
        profile_decode_context=loaded.profile_decode_context,
    )
    if enforce_applicability and not applicability_first:
        _require_modelo_applicable_for_local_work(
            record=record,
            bucket_id=bucket_id,
            modelo=modelo,
            filing_year=filing_year,
            period=period,
            operation=operation,
        )
    _require_not_pre_activity_period(
        authority=operation,
        record=record,
        bucket_id=bucket_id,
        modelo=modelo,
        filing_year=filing_year,
        period=period,
    )


def require_profile_ready_for_work_unit(
    work_unit: WorkUnit,
    *,
    enforce_applicability: bool = True,
    profile_decode_context: ProfileDecodeContext,
    operation: PinnedAuthorityOperation,
    profile: ModeloWorkProfile | None = None,
    for_filing: bool = True,
) -> ModeloWorkProfile:
    """Run the profile readiness gate for an existing work unit.

    Calculation, verification, filing, and export services call this wrapper so
    a previously created :class:`~WorkUnit` is rechecked
    against the current :class:`domain.user_profile.values.UserProfileRecord`
    before any filing-grade mutation proceeds. Calculation is not ``for_filing``:
    it runs before the period's own operations settle every fact. Returns the checked record.
    """
    return require_profile_ready_for_modelo_work(
        bucket_id=work_unit.bucket_id,
        modelo=str(work_unit.modelo),
        revision_id=work_unit.revision_id,
        filing_year=work_unit.filing_year,
        period=work_unit.period,
        enforce_applicability=enforce_applicability,
        profile_decode_context=profile_decode_context,
        operation=operation,
        profile=profile,
        for_filing=for_filing,
    )


__all__ = [
    "complete_profile_setup_step",
    "filer_identity_missing_paths",
    "load_modelo_work_profile",
    "modelo_applicability_refusal",
    "modelo_work_profile_baseline_missing_paths",
    "modelo_work_profile_baseline_paths",
    "modelo_work_profile_baseline_validation_issues",
    "modelo_work_profile_preflight_report",
    "open_profile_field_step",
    "open_profile_path_step",
    "open_schedule_facts_decided_by_period_operations",
    "outstanding_profile_requirements",
    "pre_activity_period_refusal",
    "profile_activity_start_date",
    "profile_paths_missing_refusal",
    "require_every_profile_fact_stated",
    "require_existing_profile_baseline_ready_for_modelo_work",
    "require_profile_ready_for_modelo_work",
    "require_profile_ready_for_work_unit",
    "require_taxpayer_projection_facts_declared",
    "taxpayer_projection_missing_paths",
]
