"""The RIRPF art. 7 election and the art. 109 coverage the setup flow states for one ejercicio.

The election binds a taxpayer for three years and is stated in each return, so
it is a fact about an ejercicio, not about the profile. The setup flow
therefore asks for the ejercicio next to the answer, and writes the criterion
and the Codigo de Comercio accounting fact dated to that whole ejercicio. An
undated fact states no year and the imputation resolver ignores it.

The RIRPF art. 109 coverage answer is stated the same way. Art. 109.2 to 109.4
release a year's pagos fraccionados on the previous calendar year's income, so
the ejercicio asked for is the one whose payments the answer decides. It has its
own year question, so one change may state the two for different ejercicios.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import TYPE_CHECKING, Final

from ...core.operator_action_enums import ActionEvidenceProvenance, NoRecoveryOutcome
from ...domain.user_profile.setup_answers import ART109_COVERAGE_PROFILE_PATH
from ...domain.user_profile.values import UserProfileFact
from ..user_profile.validation import refuse_unwritable_profile_text
from .errors import WizardMissingFlagError, WizardPreconditionCondition, wizard_no_action_verdict
from .models import WizardFlow, WizardQuestion

if TYPE_CHECKING:
    from pydantic import BaseModel

    from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
    from ...domain.user_profile.schema import ProfileSchemaDefinition

CRITERION_QUESTION_ID: Final[str] = "irpf-activity-income-imputation-criterion"
YEAR_QUESTION_ID: Final[str] = "irpf-activity-income-imputation-year"
ACCOUNTING_QUESTION_ID: Final[str] = "irpf-codigo-comercio-accounting"

ART109_QUESTION_ID: Final[str] = "art109-activity-income-withholding-ge-70pct"
ART109_YEAR_QUESTION_ID: Final[str] = "art109-activity-income-withholding-year"

YEAR_QUESTION_IDS: Final[frozenset[str]] = frozenset({YEAR_QUESTION_ID, ART109_YEAR_QUESTION_ID})
"""Questions whose answer is the ejercicio another answer is stated for."""

ELECTION_QUESTION_IDS: Final[frozenset[str]] = frozenset(
    {CRITERION_QUESTION_ID, ACCOUNTING_QUESTION_ID, ART109_QUESTION_ID} | YEAR_QUESTION_IDS
)
"""Questions whose answers are written by :func:`election_changes`, never as an undated fact."""

CRITERION_PROFILE_PATH: Final[str] = "irpf.activity_income_imputation_criterion"
ACCOUNTING_PROFILE_PATH: Final[str] = "irpf.codigo_comercio_accounting"

_YEAR_QUESTION_BY_STATED: Final[Mapping[str, str]] = {
    CRITERION_QUESTION_ID: YEAR_QUESTION_ID,
    ACCOUNTING_QUESTION_ID: YEAR_QUESTION_ID,
    ART109_QUESTION_ID: ART109_YEAR_QUESTION_ID,
}
_QUESTION_PATHS: Final[Mapping[str, str]] = {
    CRITERION_QUESTION_ID: CRITERION_PROFILE_PATH,
    ACCOUNTING_QUESTION_ID: ACCOUNTING_PROFILE_PATH,
    ART109_QUESTION_ID: ART109_COVERAGE_PROFILE_PATH,
}


def year_question_id(question_id: str) -> str:
    """Return the question naming the ejercicio ``question_id``'s answer is stated for."""
    return _YEAR_QUESTION_BY_STATED[question_id]


def election_changes(
    flow: WizardFlow, supplied: Mapping[str, str], *, authority: GovernedFactSource
) -> tuple[UserProfileFact, ...]:
    """Return the dated fact changes the election answers in ``supplied`` state.

    An answer becomes a fact dated 1 January to 31 December of the stated
    ejercicio; a blank answer becomes a dated fact with no value, which the fact
    writer reads as clearing that ejercicio only. A question absent from
    ``supplied`` is left as stored.

    Raises:
        WizardMissingFlagError: An answer arrived without the ejercicio it is
            stated for.
        WizardValidationError: An ejercicio or an answer is outside what its
            question accepts.
    """
    from .widgets import validate_widget_answer

    questions = _election_questions(flow)
    years = {
        year_id: validate_widget_answer(questions[year_id], supplied.get(year_id, ""), authority=authority)
        for year_id in sorted(YEAR_QUESTION_IDS)
    }
    changes: list[UserProfileFact] = []
    for question_id, year_id in _YEAR_QUESTION_BY_STATED.items():
        if question_id not in supplied:
            continue
        year = years[year_id]
        if not year:
            raise _year_required(flow, year_id)
        window = {"valid_from": date(int(year), 1, 1), "valid_to": date(int(year), 12, 31)}
        question = questions[question_id]
        answer = validate_widget_answer(question, supplied[question_id], authority=authority)
        if question.profile_key is None:
            raise ValueError(f"election question {question_id!r} must be bound to a profile path")
        stated_fact = {"path": question.profile_key, "value": answer or None, **window}
        changes.append(UserProfileFact.model_validate(stated_fact))
    return tuple(changes)


def refuse_unwritable_election_text(supplied: Mapping[str, str], *, schema: ProfileSchemaDefinition) -> None:
    """Refuse an election answer or its ejercicio holding text no profile value holds, before any request carries it.

    Each answer is judged at the field it states, and the ejercicio at the
    field of the answer it dates, the criterion when it dates none, by the
    text rules every value meets. The answer's own value rules stay with
    :func:`election_changes`, which reads the canonical answer rather than the
    text typed.

    Raises:
        ProfileSchemaValidationError: An answer or the ejercicio is past its
            field's bound or holds a character the field refuses; the
            refusal names the field, never the text.
    """
    stated = {
        _QUESTION_PATHS[question_id]: supplied[question_id]
        for question_id in _YEAR_QUESTION_BY_STATED
        if question_id in supplied
    }
    refuse_unwritable_profile_text(stated, schema=schema)
    for year_id in sorted(YEAR_QUESTION_IDS & supplied.keys()):
        dates = [
            _QUESTION_PATHS[question_id] for question_id, year in _YEAR_QUESTION_BY_STATED.items() if year == year_id
        ]
        dated = next((path for path in dates if path in stated), dates[0])
        refuse_unwritable_profile_text({dated: supplied[year_id]}, schema=schema)


def election_answers(answers: BaseModel, *, stored: Mapping[str, str]) -> dict[str, str]:
    """Return the election answers a completed answers model states, as canonical tokens.

    A blank answer is unanswered here, not a clear: a full setup run leaves what
    it did not ask about as stored. So is an answer with no ejercicio that repeats
    the value ``stored`` holds at its path, which is what a run seeded from the
    profile carries for a question nobody changed.
    """
    stated: dict[str, str] = {}
    for question_id in sorted(ELECTION_QUESTION_IDS):
        value = getattr(answers, question_id.replace("-", "_"), "")
        if value == "":
            continue
        stated[question_id] = ("true" if value else "false") if isinstance(value, bool) else str(value)
    for question_id, path in _QUESTION_PATHS.items():
        if _YEAR_QUESTION_BY_STATED[question_id] in stated:
            continue
        if question_id in stated and stored.get(path) == stated[question_id]:
            del stated[question_id]
    return stated


def _election_questions(flow: WizardFlow) -> dict[str, WizardQuestion]:
    questions = {
        question.id: question
        for section in flow.sections
        for question in section.questions
        if question.id in ELECTION_QUESTION_IDS
    }
    if questions.keys() != ELECTION_QUESTION_IDS:
        raise ValueError(f"wizard flow {flow.id!r} does not declare the imputation election questions")
    return questions


def _year_required(flow: WizardFlow, year_question: str) -> WizardMissingFlagError:
    """Refuse an undated answer, naming each way to state it for a year.

    The words are served to every surface, so they are filled only from context
    the error record carries to another process: the flag form stays an
    internal key, and the sentence names the tax year answer and the election
    operation by their protocol tokens instead.
    """
    from ..user_profile.imputation_election_contracts import PROFILE_IMPUTATION_ELECTION_SET_OPERATION_DEFINITION_ID

    context: dict[str, object] = {
        "flow_id": flow.id,
        "missing": (year_question,),
        "missing_flags": f"--{year_question}",
        "year_question": year_question,
    }
    message = "application.wizard.errors.art109_year_required"
    if year_question == YEAR_QUESTION_ID:
        message = "application.wizard.errors.imputation_year_required"
        context["election_operation"] = PROFILE_IMPUTATION_ELECTION_SET_OPERATION_DEFINITION_ID
    return WizardMissingFlagError(
        translated_message=message,
        context=context,
        precondition_verdict=wizard_no_action_verdict(
            condition=WizardPreconditionCondition.REQUIRED_FLAGS_SUPPLIED,
            facts={"required_flags_supplied": False, "missing_flag_count": 1},
            provenance=ActionEvidenceProvenance.RUNTIME_OBSERVATION,
            outcome=NoRecoveryOutcome.OPERATOR_DECISION,
        ),
    )


__all__ = [
    "ACCOUNTING_PROFILE_PATH",
    "ACCOUNTING_QUESTION_ID",
    "ART109_QUESTION_ID",
    "ART109_YEAR_QUESTION_ID",
    "CRITERION_PROFILE_PATH",
    "CRITERION_QUESTION_ID",
    "ELECTION_QUESTION_IDS",
    "YEAR_QUESTION_ID",
    "YEAR_QUESTION_IDS",
    "election_answers",
    "election_changes",
    "refuse_unwritable_election_text",
    "year_question_id",
]
