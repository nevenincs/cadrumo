"""An edit whose value was admitted but whose recalculation refused settles under the recalculation's refusal.

The filer types an amount on a Modelo 130 while the profile, changed since the
edit began, no longer makes the declaration applicable. The value is admitted;
the recalculation refuses under the profile readiness code. The edit settles
under that code with its own door, writes nothing and carries no value: its
sentence needs the profile's requirement words, which do not travel, so the
sentence names the code. A refusal whose sentence names only public registry
coordinates -- a third quarter whose earlier quarters are unfiled -- is served
in its own words, finished, with those coordinates. A value the edit itself
refuses still settles as the edit refusal.

Real behaviour throughout: an isolated encrypted profile, the bundled
authority, the production admission and edit executor.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation

from ....adapters.persistence.storage.tests.profile_capsule_runtime import upsert_test_profile_facts
from ....application.cli_exception_preconditions import nested_terminal_precondition_verdict
from ....application.modelo.action_errors import ModeloEditRefusedError
from ....application.modelo.edit_downstream_refusal import downstream_refusal, downstream_refusal_error
from ....application.modelo.edit_models import (
    ModeloEditDomainRefusalV1,
    ModeloEditRefusalCode,
    ModeloEditScalarAddressV1,
    ModeloEditScalarIntentKind,
    ModeloScalarEditIntentV1,
)
from ....application.modelo.edit_review_wording import edit_refusal_door
from ....application.modelo.period_wording import period_coordinate_words
from ....application.operations.error_detail import UNWORDED_REGISTERED_ERROR_LOCALE_KEY, served_words_language
from ....application.operator_actions.projection import PreconditionVerdictSnapshot
from ....core.casilla_id import validated_casilla_id
from ....core.config import override_settings
from ....core.errors.error_codes import get_registered_error_code, resolve_error_message
from ....core.errors.hierarchy import CadrumoError, RecordedRegisteredError
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import extract_placeholders, tr
from ....core.operations import OperationEffect
from ....core.operator_action_enums import NoRecoveryOutcome
from ....domain.modelos.calculation_revision import CalculationRevision
from ....domain.user_profile.values import UserProfileFact
from ..modelo_operator_work_storage import AppliedEdit, seeded_operator_work

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_READINESS_CODE = "REFUSED_MODELO_PROFILE_READINESS"
#: A synthetic amount the filer types; it must never reach the settled refusal.
_TYPED = "4321.98"


def _set_box_06(value: str) -> ModeloScalarEditIntentV1:
    return ModeloScalarEditIntentV1(
        address=ModeloEditScalarAddressV1(casilla_id=validated_casilla_id("06")),
        kind=ModeloEditScalarIntentKind.SET_TYPED_VALUE,
        value=value,
    )


_PRIOR_PERIOD_CODE = "REFUSED_MODELO_PRIOR_PERIOD_UNFILED"
_PRIOR_PERIOD_KEY = "application.modelo.errors.prior_period_unfiled"


@dataclass(frozen=True, slots=True)
class _Refused:
    applied: AppliedEdit
    head_after: CalculationRevision | None


@pytest.fixture(scope="module")
def refused(tmp_path_factory: pytest.TempPathFactory, operation: PinnedAuthorityOperation) -> _Refused:
    """Admit an edit, then take the declaration out of scope before it applies: the recalculation refuses."""
    with seeded_operator_work(tmp_path_factory.mktemp("downstream")) as work:
        baseline = work.baseline()
        # Objective estimation takes the declaration out of Modelo 130's scope.
        upsert_test_profile_facts(
            work.work_unit.bucket_id, (UserProfileFact(path="irpf.estimation_regime", value="objetiva"),)
        )
        applied = work.apply(scalar=(_set_box_06(_TYPED),), baseline=baseline)
        return _Refused(applied=applied, head_after=work.head())


def _error(refused: _Refused) -> CadrumoError:
    error = refused.applied.refusal
    assert error is not None
    return error


def test_an_admitted_value_whose_recalculation_refuses_settles_under_that_refusal(refused: _Refused) -> None:
    error = _error(refused)

    assert isinstance(error, RecordedRegisteredError)
    assert get_registered_error_code(error).code == _READINESS_CODE
    assert refused.applied.effects[-1] is OperationEffect.NONE
    assert refused.head_after is None


@pytest.mark.parametrize("language", list(OutputLanguage))
def test_the_settled_refusal_is_worded_in_every_language(refused: _Refused, language: OutputLanguage) -> None:
    """The readiness sentence needs the modelo and its legal references, which do not travel,
    so the served words are the sentence that names the refusal's code."""
    words = resolve_error_message(_error(refused), locale=language.value)

    assert words == tr(UNWORDED_REGISTERED_ERROR_LOCALE_KEY, locale=language.value, error_code=_READINESS_CODE)
    assert _READINESS_CODE in words
    assert not extract_placeholders(words)
    assert _TYPED not in words


def test_the_settled_refusal_opens_the_recalculations_door(refused: _Refused) -> None:
    door = nested_terminal_precondition_verdict(_error(refused))

    assert door is not None
    assert door.failed_condition_id == "modelo.refusal.modelo_not_applicable.holds"
    assert door.no_recovery_outcome is NoRecoveryOutcome.OPERATOR_DECISION


@pytest.mark.parametrize("language", list(OutputLanguage))
def test_a_check_refused_downstream_serves_the_door_its_apply_settles_under(
    refused: _Refused, language: OutputLanguage
) -> None:
    """The check's refusal carries the same door as the refused Apply, so a frontend draws it before applying."""
    error = _error(refused)
    domain = ModeloEditDomainRefusalV1(
        code=ModeloEditRefusalCode.VALIDATION_FAILED,
        facts=(_READINESS_CODE,),
        responsible_owner="modelo.edit",
        reconsideration_condition="resolve the calculation precondition the edit could not satisfy, then resubmit",
        downstream=downstream_refusal(error),
    )
    applied_door = nested_terminal_precondition_verdict(error)
    assert applied_door is not None

    door = edit_refusal_door(domain, language)

    assert door == PreconditionVerdictSnapshot.from_verdict(applied_door, language)
    assert door.no_recovery_outcome is NoRecoveryOutcome.OPERATOR_DECISION
    assert door.no_recovery_words is not None
    assert door.no_recovery_words_language is language
    assert _TYPED not in door.model_dump_json()


def test_no_value_reaches_the_settled_refusal(refused: _Refused) -> None:
    error = _error(refused)

    assert error.context == {"error_code": _READINESS_CODE}
    assert _TYPED not in repr(error.args)


def test_a_value_the_edit_refuses_still_settles_as_the_edit_refusal(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with seeded_operator_work(tmp_path) as work:
        applied = work.apply(scalar=(_set_box_06("-100"),))
        head_after = work.head()

    assert type(applied.refusal) is ModeloEditRefusedError
    assert get_registered_error_code(applied.refusal).code == "REFUSED_MODELO_EDIT_REFUSED"
    assert applied.effects[-1] is OperationEffect.NONE
    assert head_after is None


@pytest.fixture(scope="module")
def prior_unfiled(
    tmp_path_factory: pytest.TempPathFactory, operation: PinnedAuthorityOperation
) -> tuple[_Refused, int]:
    """Admit an edit on a third quarter whose earlier quarters are unfiled: the recalculation refuses."""
    with seeded_operator_work(tmp_path_factory.mktemp("prior_unfiled"), period_code="3T") as work:
        applied = work.apply(scalar=(_set_box_06(_TYPED),), baseline=work.baseline())
        return _Refused(applied=applied, head_after=work.head()), work.work_unit.filing_year


#: The public coordinates the earlier-period refusal names, without the filing year the fixture's work unit holds.
_PRIOR_PERIOD_COORDINATES = {"modelo": "130", "period": "3T", "unfiled_period": "1T"}


def _prior_period_words(filing_year: int, language: OutputLanguage) -> dict[str, str]:
    """The words the refusal derives from its period coordinates, as the producer words them in ``language``."""
    return {
        "period_words": period_coordinate_words("3T", filing_year, language),
        "unfiled_period_words": period_coordinate_words("1T", filing_year, language),
    }


@pytest.mark.parametrize("language", list(OutputLanguage))
def test_a_refusal_naming_only_public_coordinates_is_served_in_its_own_words(
    prior_unfiled: tuple[_Refused, int], language: OutputLanguage
) -> None:
    refused, filing_year = prior_unfiled
    error = _error(refused)

    assert get_registered_error_code(error).code == _PRIOR_PERIOD_CODE
    assert refused.head_after is None
    with override_settings(cadrumo_output_language=language.value):
        settled = downstream_refusal_error(downstream_refusal(error))
        words = resolve_error_message(settled, locale=language.value)
    assert words == tr(
        _PRIOR_PERIOD_KEY,
        locale=language.value,
        modelo="130",
        **_prior_period_words(filing_year, language),
    )
    assert not extract_placeholders(words)
    assert _TYPED not in words


def test_only_the_coordinates_the_sentence_names_reach_the_settled_refusal(
    prior_unfiled: tuple[_Refused, int],
) -> None:
    """The kept refusal holds the public coordinates alone; the settled one adds only the words worded from them."""
    refused, filing_year = prior_unfiled
    error = _error(refused)
    coordinates = {**_PRIOR_PERIOD_COORDINATES, "filing_year": str(filing_year)}

    kept = downstream_refusal(error)
    assert {entry.key: entry.value for entry in kept.context} == coordinates
    assert error.context == {**coordinates, **_prior_period_words(filing_year, served_words_language())}
    assert _TYPED not in repr(error.args)
