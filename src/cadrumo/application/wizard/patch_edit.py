"""Atomic application judge for a scripted wizard profile patch.

Core types: :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel

from ...core.operator_action_enums import ActionEvidenceProvenance, NoRecoveryOutcome
from ...domain.user_profile.values import ProfileSetupState, UserProfileFact, UserProfileRecord
from ..user_profile.edit_baseline import require_profile_edit_baseline
from ..user_profile.fact_write import (
    JudgedProfileFactChanges,
    ProfileFactWriteDoor,
    judge_profile_fact_changes,
    publish_profile_fact_changes,
)
from ..user_profile.filing_baseline import missing_filing_baseline_flag_groups
from ..user_profile.profile_record_repository import ProfileRecordRepository
from ..user_profile.projections import record_to_path_values
from ..user_profile.validation import refuse_unwritable_profile_values
from .descendant_count_question import admit_descendant_count_answer
from .errors import WizardMissingFlagError, WizardPreconditionCondition, wizard_no_action_verdict
from .imputation_election import ELECTION_QUESTION_IDS, election_changes
from .models import WizardFlow
from .persistence import profile_values_from_patch, project_answers, serialise_answers

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource


class WizardPatchPersister(Protocol):
    """The command's application-owned patch route, including an installed runtime route."""

    def __call__(
        self,
        *,
        profile_id: str,
        supplied: Mapping[str, str],
        colegio_concertado: bool | None,
    ) -> tuple[dict[str, str], bool]:
        """Persist the named patch and return values plus whether it changed."""
        ...


def format_missing_flags(missing: tuple[str, ...]) -> str:
    """Render missing question ids as the actual ``--flag`` spellings."""
    return " ".join(f"--{question_id}" for question_id in missing)


def missing_filing_baseline_flag_groups_for_flow(
    flow: WizardFlow, answers: BaseModel, *, authority: PinnedAuthorityOperation
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return missing filing flags split into identity and Modelo groups."""
    profile_path_flags = {
        question.profile_key: question.id
        for section in flow.sections
        for question in section.questions
        if question.profile_key is not None
    }
    return missing_filing_baseline_flag_groups(
        serialise_answers(flow, answers), profile_path_flags=profile_path_flags, authority=authority
    )


def require_filing_baseline(
    flow: WizardFlow,
    answers: BaseModel,
    *,
    authority: PinnedAuthorityOperation,
    standing: BaseModel | None = None,
) -> None:
    """Refuse a complete-profile candidate lacking its filing baseline.

    ``standing`` is the record a patch changes. A baseline detail it already
    misses is a completeness gap the readiness surfaces name, not a reason to
    refuse an unrelated save -- a requirement added after the profile was
    completed must not lock every later edit of it -- so only a gap the patch
    itself opens refuses, as the fact write door judges.
    """
    identity_missing, conditional_missing = missing_filing_baseline_flag_groups_for_flow(
        flow, answers, authority=authority
    )
    if standing is not None:
        standing_identity, standing_conditional = missing_filing_baseline_flag_groups_for_flow(
            flow, standing, authority=authority
        )
        identity_missing = tuple(flag for flag in identity_missing if flag not in standing_identity)
        conditional_missing = tuple(flag for flag in conditional_missing if flag not in standing_conditional)
    missing = (*identity_missing, *conditional_missing)
    if not missing:
        return
    raise WizardMissingFlagError(
        translated_message=(
            "application.wizard.errors.edit_missing_filing_baseline"
            if identity_missing
            else "application.wizard.errors.edit_missing_modelo_requirements"
        ),
        context={"flow_id": flow.id, "missing": missing, "missing_flags": format_missing_flags(missing)},
        precondition_verdict=wizard_no_action_verdict(
            condition=WizardPreconditionCondition.FILING_BASELINE_COMPLETE,
            facts={"filing_baseline_complete": False, "missing_flag_count": len(missing)},
            provenance=ActionEvidenceProvenance.RUNTIME_OBSERVATION,
            outcome=NoRecoveryOutcome.OPERATOR_DECISION,
        ),
    )


def refuse_foral_ccaa(
    canonical: Mapping[str, str],
    explicit_flags: Mapping[str, str],
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """Reject foral CCAA tokens before persistence or prompting."""
    ccaa_token = canonical.get("tax-residence-ccaa") or explicit_flags.get("tax-residence-ccaa")
    if ccaa_token is None:
        return
    from ...core.text_fold import fold_diacritics
    from ...domain.calculations.registry.ccaa_catalogue import resolve_ccaa_catalogue
    from ...domain.contribuyente.errors import ForalRegimeError

    normalized = fold_diacritics(ccaa_token.strip().casefold().replace(" ", "_").replace("-", "_"))
    if resolve_ccaa_catalogue(authority=operation).is_foral_alias(normalized):
        raise ForalRegimeError(ccaa_token)


def cleared_profile_paths(flow: WizardFlow, supplied: Mapping[str, str]) -> tuple[str, ...]:
    """Retain explicit blank optional answers as clear operations.

    The dated election answers are not here: clearing one clears one ejercicio,
    which :func:`~cadrumo.application.wizard.imputation_election.election_changes` states.
    """
    questions = {question.id: question for question in flow.answerable_questions()}
    return tuple(
        question.profile_key
        for question_id, raw in supplied.items()
        if (question := questions.get(question_id)) is not None
        and question.profile_key is not None
        and question.id not in ELECTION_QUESTION_IDS
        and not raw.strip()
    )


def validate_profile_patch(
    *,
    flow: WizardFlow,
    current_values: Mapping[str, str],
    setup_state: ProfileSetupState,
    supplied: Mapping[str, str],
    colegio_concertado: bool | None,
    operation: PinnedAuthorityOperation,
) -> tuple[UserProfileFact, ...]:
    """Judge a proposed patch against authorized facts without opening storage.

    Frontends may use this for immediate diagnostics. The authoritative writer
    repeats the same judge against its CAS-checked record before publication.
    A value its own field refuses wherever it is written is refused here in
    the write door's keyed words, before any surface carries it in a request.
    """
    refuse_foral_ccaa(supplied, supplied, operation=operation)
    patched_values = profile_values_from_patch(flow, supplied, authority=operation)
    admit_descendant_count_answer(supplied, current_values)
    if colegio_concertado is not None:
        patched_values["withholding.colegio_concertado"] = "true" if colegio_concertado else "false"
    refuse_unwritable_profile_values(patched_values, schema=operation.profile_decode_context().schema)
    cleared_paths = cleared_profile_paths(flow, supplied)
    merged_values = dict(current_values)
    merged_values.update(patched_values)
    for path in cleared_paths:
        merged_values.pop(path, None)
    if setup_state is not ProfileSetupState.INCOMPLETE:
        require_filing_baseline(
            flow,
            project_answers(flow, merged_values),
            authority=operation,
            standing=project_answers(flow, current_values),
        )
    return (
        *(UserProfileFact(path=path, value=value) for path, value in patched_values.items()),
        *(UserProfileFact(path=path, value=None) for path in cleared_paths),
        *election_changes(flow, supplied, authority=operation),
    )


_TAX_ID_REFUSALS: frozenset[str] = frozenset({"invalid_tax_id"})
_CHOICE_REFUSALS: frozenset[str] = frozenset({"select_unknown", "checkbox_unknown"})


def validate_profile_field_answer(flow: WizardFlow, *, path: str, value: str, authority: GovernedFactSource) -> str:
    """Judge one profile field's value by the question that asks it, and return its canonical form.

    A field the setup flow asks is judged by that question's own validator,
    whichever surface supplies it: a NIF by its check character, a closed set
    by its declared answers. A field no question asks, a dated election and a
    blank value (a clear) pass unchanged to the write door's schema judgement.

    Raises:
        ProfileFieldValueRefusedError: The question refuses the value; the
            refusal names the field and why, never the value.
    """
    from ...core.i18n.render import tr
    from ...domain.user_profile.labels import profile_field_label_key
    from ..user_profile.fact_reading import ProfileFieldValueRefusalKind, ProfileFieldValueRefusedError
    from .errors import WizardValidationError
    from .widgets import validate_widget_answer

    if not value.strip():
        return value
    question = next(
        (
            question
            for section in flow.sections
            for question in section.questions
            if question.profile_key == path and question.id not in ELECTION_QUESTION_IDS
        ),
        None,
    )
    if question is None:
        return value
    try:
        return validate_widget_answer(question, value, authority=authority)
    except WizardValidationError as error:
        reason = str(error.args[0]).removeprefix("wizard.errors.") if error.args else ""
        kind = (
            ProfileFieldValueRefusalKind.TAX_ID
            if reason in _TAX_ID_REFUSALS
            else ProfileFieldValueRefusalKind.CHOICE
            if reason in _CHOICE_REFUSALS
            else ProfileFieldValueRefusalKind.VALUE
        )
        section_key, _, field_key = path.partition(".")
        raise ProfileFieldValueRefusedError(
            path=path,
            field_label=tr(profile_field_label_key(section_key, field_key)),
            kind=kind,
            choices=", ".join(tr(str(choice.label)) for choice in question.choices),
        ) from None


def judge_profile_patch(
    *,
    flow: WizardFlow,
    profile_id: str,
    expected_revision: int,
    expected_content_digest: str,
    supplied: Mapping[str, str],
    colegio_concertado: bool | None,
    operation: PinnedAuthorityOperation,
) -> JudgedProfileFactChanges:
    """Judge one exact patch against the current record and the fact write door, writing nothing."""
    profile_decode_context = operation.profile_decode_context()
    current = ProfileRecordRepository.for_current_session(
        profile_id, profile_decode_context=profile_decode_context
    ).load(profile_id)
    require_profile_edit_baseline(
        current,
        expected_revision=expected_revision,
        expected_content_digest=expected_content_digest,
        field_paths=tuple(
            question.profile_key
            for question in flow.answerable_questions()
            if question.id in supplied and question.profile_key is not None
        )
        + (("withholding.colegio_concertado",) if colegio_concertado is not None else ()),
    )
    changes = validate_profile_patch(
        flow=flow,
        current_values=record_to_path_values(current),
        setup_state=current.setup_state,
        supplied=supplied,
        colegio_concertado=colegio_concertado,
        operation=operation,
    )
    return judge_profile_fact_changes(
        profile_id=profile_id,
        current=current,
        changes=changes,
        schema=profile_decode_context.schema,
        authority=operation,
    )


def publish_profile_patch(
    judged: JudgedProfileFactChanges, *, profile_id: str, operation: PinnedAuthorityOperation
) -> UserProfileRecord:
    """CAS-publish a judged patch onto the record it was judged against."""
    return publish_profile_fact_changes(
        profile_id=profile_id,
        judged=judged,
        door=ProfileFactWriteDoor.PATCH,
        profile_decode_context=operation.profile_decode_context(),
        authority=operation,
    )


def apply_profile_patch(
    *,
    flow: WizardFlow,
    profile_id: str,
    expected_revision: int,
    expected_content_digest: str,
    supplied: Mapping[str, str],
    colegio_concertado: bool | None,
    operation: PinnedAuthorityOperation,
) -> UserProfileRecord:
    """Validate and CAS-publish one exact patch through the shared fact writer."""
    judged = judge_profile_patch(
        flow=flow,
        profile_id=profile_id,
        expected_revision=expected_revision,
        expected_content_digest=expected_content_digest,
        supplied=supplied,
        colegio_concertado=colegio_concertado,
        operation=operation,
    )
    return publish_profile_patch(judged, profile_id=profile_id, operation=operation)


__all__ = [
    "WizardPatchPersister",
    "apply_profile_patch",
    "cleared_profile_paths",
    "format_missing_flags",
    "judge_profile_patch",
    "missing_filing_baseline_flag_groups_for_flow",
    "publish_profile_patch",
    "refuse_foral_ccaa",
    "require_filing_baseline",
    "validate_profile_field_answer",
    "validate_profile_patch",
]
