"""A calculation refusal names a profile fact by its profile label and the declaration's period in words.

The filer reads "Modelo 100 · Anual <year>" and "Fecha de nacimiento", never the
period code, the binding identifier or the profile field path, which travel only
as structured coordinates. The words come out the same when the refusal is
raised and when an edit settles under it after its values were admitted. Real
published registry, real profile schema, real catalogues.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from ....core.config import override_settings
from ....core.errors.error_codes import resolve_error_message
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import extract_placeholders, lookup_translation, tr
from ....core.period import Period
from ....domain.calculations.registry.errors import RegistryValidationError
from ....domain.calculations.registry.schema import RegistrySnapshot
from ....domain.calculations.registry.tests.authored_editions import newest_authored_edition
from ....domain.calculations.registry.tests.published_authority import published_profile_schema, published_snapshot
from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from ..calculation_profile_facts import profile_fact_path
from ..edit_downstream_refusal import downstream_refusal, downstream_refusal_error
from ..profile_fact_input import PROFILE_FACT_INPUT_REQUIRED_MESSAGE_LOCALE_KEY, profile_fact_input_required
from ..work_missing_input import ModeloWorkMissingInputError

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_MODELO = "100"
_BUCKET = "0f5a2c4e-1b3d-4e6f-8a9b-0c1d2e3f4a5b"
#: Each Modelo 100 binding the registry sources from one profile fact, and the fact's schema address.
_PROFILE_FACT_BINDINGS = (
    ("renta-profile-taxpayer-birth-date", "renta_taxpayer.birth_date", "errors.calc.date_binding_value_missing"),
    ("renta-profile-tax-residence-ccaa", "tax_residence.ccaa", "errors.calc.enum_binding_value_missing"),
)
_ANNUAL_WORDS = {OutputLanguage.ES: "Anual", OutputLanguage.EN: "Annual"}


def _snapshot_and_unit() -> tuple[RegistrySnapshot, WorkUnit]:
    year = newest_authored_edition(_MODELO)
    snapshot = published_snapshot(_MODELO, filing_year=year, period="0A")
    period = Period.from_year_and_code(year, "0A")
    revision_id = str(snapshot.revision.id)
    clock = datetime(year + 1, 4, 2, 9, 0, tzinfo=UTC)
    unit = WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=_BUCKET, modelo=_MODELO, filing_year=year, period=period, revision_id=revision_id
        ),
        bucket_id=_BUCKET,
        modelo=ModeloCode(_MODELO),
        filing_year=year,
        period=period,
        revision_id=revision_id,
        name=f"{_MODELO}-{year}-0A",
        created_at=clock,
        updated_at=clock,
    )
    return snapshot, unit


def _refusal(binding_id: str, engine_key: str) -> ModeloWorkMissingInputError:
    snapshot, unit = _snapshot_and_unit()
    missing = ModeloWorkMissingInputError.from_registry_error(
        RegistryValidationError(
            f"binding {binding_id!r} has no supplied value",
            translated_message=engine_key,
            context={"binding_id": binding_id},
        )
    )
    assert missing is not None
    path = profile_fact_path(snapshot.revision, missing.binding_id, published_profile_schema())
    assert path is not None
    return profile_fact_input_required(missing, work_unit=unit, paths=(path,))


def _assert_plain(words: str, *, binding_id: str, path: str, year: int, language: OutputLanguage) -> None:
    label = lookup_translation(f"profile.schema.field.{path}.label", locale=language.value)
    assert label is not None and label
    assert label in words
    assert f"{_ANNUAL_WORDS[language]} {year}" in words
    assert f"Modelo {_MODELO} · " in words
    for raw in (binding_id, path, " 0A", "0A "):
        assert raw not in words
    assert not extract_placeholders(words)


@pytest.mark.parametrize(("binding_id", "path", "engine_key"), _PROFILE_FACT_BINDINGS)
@pytest.mark.parametrize("language", [OutputLanguage.ES, OutputLanguage.EN])
def test_the_refusal_names_the_fact_by_its_profile_label_and_the_period_in_words(
    binding_id: str, path: str, engine_key: str, language: OutputLanguage
) -> None:
    with override_settings(cadrumo_output_language=language.value):
        refusal = _refusal(binding_id, engine_key)
        words = resolve_error_message(refusal, locale=language.value)

    assert refusal.translated_message == PROFILE_FACT_INPUT_REQUIRED_MESSAGE_LOCALE_KEY
    context = refusal.context
    assert context is not None
    year = context["filing_year"]
    assert isinstance(year, int)
    _assert_plain(words, binding_id=binding_id, path=path, year=year, language=language)
    # The coordinates stay as structured data beside the words.
    assert context["binding_id"] == binding_id
    assert context["profile_fields"] == path
    assert context["period"] == "0A"


@pytest.mark.parametrize(("binding_id", "path", "engine_key"), _PROFILE_FACT_BINDINGS)
@pytest.mark.parametrize("language", [OutputLanguage.ES, OutputLanguage.EN])
def test_an_edit_settling_under_the_refusal_words_it_again_from_its_coordinates(
    binding_id: str, path: str, engine_key: str, language: OutputLanguage
) -> None:
    with override_settings(cadrumo_output_language=OutputLanguage.ES.value):
        kept = downstream_refusal(_refusal(binding_id, engine_key))

    assert kept.message_key == PROFILE_FACT_INPUT_REQUIRED_MESSAGE_LOCALE_KEY
    carried = {entry.key: entry.value for entry in kept.context}
    assert carried["profile_fields"] == path
    assert carried["period"] == "0A"
    assert "profile_facts" not in carried and "period_words" not in carried
    with override_settings(cadrumo_output_language=language.value):
        words = resolve_error_message(downstream_refusal_error(kept), locale=language.value)
    _assert_plain(words, binding_id=binding_id, path=path, year=int(carried["filing_year"]), language=language)


@pytest.mark.parametrize("language", [OutputLanguage.ES, OutputLanguage.EN])
def test_an_earlier_period_and_a_stored_return_read_in_words_after_the_edit_settles(language: OutputLanguage) -> None:
    year = newest_authored_edition("130")
    unfiled = RegistryValidationError(
        "synthetic",
        translated_message="application.modelo.errors.prior_period_unfiled",
        context={"modelo": "130", "filing_year": year, "period": "2T", "unfiled_period": "1T"},
    )
    unobserved = RegistryValidationError(
        "synthetic",
        translated_message="application.modelo.errors.previous_filing_unobserved_unprinted",
        context={
            "modelo": "303",
            "filing_year": year,
            "period": "2T",
            "binding_id": "synthetic-carry",
            "source_modelo": "303",
            "source_filing_year": year,
            "source_period": "1T",
            "source_boxes": "110",
        },
    )
    first_quarter = tr("workspace.modelo.period.quarter_1", year=year, locale=language.value)
    second_quarter = tr("workspace.modelo.period.quarter_2", year=year, locale=language.value)
    for error in (unfiled, unobserved):
        kept = downstream_refusal(error)
        assert kept.message_key == error.translated_message
        with override_settings(cadrumo_output_language=language.value):
            words = resolve_error_message(downstream_refusal_error(kept), locale=language.value)
        assert first_quarter in words
        assert second_quarter in words
        assert "1T" not in words and "2T" not in words
        assert not extract_placeholders(words)
