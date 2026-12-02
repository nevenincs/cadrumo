"""Refusal of a calculation whose input is a profile fact the profile does not state.

A binding the registry sources from one profile fact has no value of its own
to supply on the declaration: the filer states the fact in the profile and the
calculation reads it. The refusal therefore names the fact by the label the
profile shows it with and the declaration by its modelo and period in words,
says to state the fact in the profile, and serves the profile door for that
fact instead of the declaration's binding listing. The profile field path, the
binding and the period code travel only as structured coordinates.
"""

from __future__ import annotations

from typing import Final

from ...domain.modelos.work_unit import WorkUnit
from ...domain.user_profile.field_path_labels import PROFILE_FIELD_PATH_LIST_SEPARATOR, profile_field_paths_label
from ..operations.error_detail import served_words_language
from ..operator_actions.preconditions import profile_required_facts_missing_verdict
from .period_wording import filing_period_words
from .profile_readiness_gate import open_profile_path_step
from .work_missing_input import ModeloWorkMissingInputError

PROFILE_FACT_INPUT_REQUIRED_MESSAGE_LOCALE_KEY: Final[str] = "application.modelo.errors.input_required_profile_fact"
"""The sentence naming the profile fact by its profile label and saying to state it in the profile."""


def profile_fact_input_required(
    missing: ModeloWorkMissingInputError, *, work_unit: WorkUnit, paths: tuple[str, ...]
) -> ModeloWorkMissingInputError:
    """The refusal of ``missing`` as the profile facts at ``paths`` the profile leaves unstated.

    ``paths`` are every profile field the calculation is owed, the one
    ``missing`` reads first, so the filer states them all in one go. The words
    name the facts by their profile labels and the declaration by its period in
    words, both worded again from the profile field paths and the period
    coordinates wherever the refusal travels, and say to state them in the
    profile. The next step opens the first fact's profile edit and a further
    step each other's.
    """
    if not paths:
        raise ValueError("a profile fact refusal names at least one profile field")
    modelo = str(work_unit.modelo)
    language = served_words_language()
    return ModeloWorkMissingInputError(
        missing,
        binding_id=missing.binding_id,
        translated_message=PROFILE_FACT_INPUT_REQUIRED_MESSAGE_LOCALE_KEY,
        context={
            "modelo": modelo,
            "filing_year": work_unit.filing_year,
            "period": work_unit.period.registry_token,
            "period_words": filing_period_words(work_unit.period, locale=language.value),
            "binding_id": missing.binding_id,
            "profile_fields": PROFILE_FIELD_PATH_LIST_SEPARATOR.join(paths),
            "profile_facts": profile_field_paths_label(paths, locale=language.value),
        },
        precondition_verdict=profile_required_facts_missing_verdict(modelo=modelo, field_paths=paths),
        next_step=open_profile_path_step(paths[0]),
        further_steps=tuple(open_profile_path_step(path) for path in paths[1:]),
    )


__all__ = ["PROFILE_FACT_INPUT_REQUIRED_MESSAGE_LOCALE_KEY", "profile_fact_input_required"]
