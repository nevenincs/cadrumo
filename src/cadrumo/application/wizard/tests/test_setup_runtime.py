"""Scripted-answer round-trip tests for the setup flow on the flow substrate.

These tests verify that the scripted intent driver walks the projected
setup definition in the declared order, skips conditional questions when
``visible_when`` is not satisfied, builds a typed answers model that
validates, and that ``serialise_answers`` + ``project_answers`` round-trip
the canonical-token representation back to the same typed model.
"""

from __future__ import annotations

from collections import deque

import pytest

from cadrumo.application.wizard.models import WizardFlow
from cadrumo.application.wizard.tests.registry_setup_flow_support import registry_setup_flow as registry_setup_flow
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo.domain.deadlines.profiles import FILING_CADENCE_LARGE_COMPANY_PATH, filing_cadence_profile_required_paths

from ....core.flows import FlowMode
from ....domain.contribuyente.entity_type import LegalEntityForm
from ....domain.user_profile.setup_answers import PROFILE_OUTPUT_LANGUAGE_PATH, SetupAnswers
from ....domain.user_profile.tests.schema_value_support import REQUIRED_PROFILE_PLACEHOLDERS
from ...flows.errors import FlowAnswerError, FlowSubmitError
from ...flows.scripted import run_scripted_flow
from ...flows.validators import FlowValidatorChecks
from ..commands import (
    answers_model_from_canonical,
    force_pages_visible,
    project_scripted_answers,
    setup_flow_definition,
)
from ..descendant_group import DESCENDANTS_COUNT_PAGE_ID
from ..models import WizardWidget
from ..persistence import project_answers, serialise_answers

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def default_tokens(*, registry_setup_flow: WizardFlow) -> dict[str, str]:
    """Every descriptor default, keyed by question id — the quiet-path seed."""

    return {
        question.id: question.default or ""
        for section in registry_setup_flow.sections
        for question in section.questions
        if question.default is not None
    }


def _drive_scripted(
    canonical: dict[str, str], *, force_visible: frozenset[str] = frozenset(), registry_setup_flow: WizardFlow
) -> tuple[SetupAnswers, dict[str, str]]:
    """Drive a non-interactive walk through the shared flow substrate.

    Mirrors the production non-interactive command path: project the
    catalogue onto the flow definition, force any explicitly-supplied
    gated questions visible, project the canonical dict into the
    driver's own visible-sequence token order, run the scripted intent
    driver, and coerce the committed answers through the one typed
    projection every frontend shares.

    Returns the typed answers plus the committed page-keyed answer map —
    a question the walk visited carries a key in the map, a gate-hidden
    question is absent.
    """
    with bundled_indexed_authority().operation() as operation:
        definition = force_pages_visible(setup_flow_definition(registry_setup_flow, operation=operation), force_visible)
        tokens, _intended = project_scripted_answers(definition, canonical, mode=FlowMode.CREATE)
        state, _projection = run_scripted_flow(
            definition,
            tokens,
            mode=FlowMode.CREATE,
            checks=FlowValidatorChecks.governed(authority=operation),
            defaults=default_tokens(registry_setup_flow=registry_setup_flow),
        )
        committed = dict(state.answers)
        answers = answers_model_from_canonical(registry_setup_flow, committed, authority=operation)
        assert isinstance(answers, SetupAnswers)
        return answers, committed


def _scripted_answers_for_individual_declaration(*, registry_setup_flow: WizardFlow) -> deque[str]:
    """Build the ordered scripted token queue for an individual taxation profile.

    The order matches the scripted driver's visible-sequence walk over the
    projected setup definition: the identidad section is walked first, so
    ``entity-type`` fixes the natural-person path before every later
    section's gated questions. Conditional spouse questions tied to
    ``taxation_type == "2"`` are never visited, so they do NOT appear in
    the queue. Shared by sibling test modules that drive the substrate
    with a positional token queue.
    """

    canonical = individual_declaration_canonical()
    with bundled_indexed_authority().operation() as operation:
        definition = setup_flow_definition(registry_setup_flow, operation=operation)
        _tokens, intended = project_scripted_answers(definition, canonical, mode=FlowMode.CREATE)
    # The shared fixture carries no token for the descendant count page:
    # the sibling scripted-walk helper defaults that page in walk order, so
    # a positional token for it would misfeed the next visible page.
    return deque(token for key, token in intended.items() if key != DESCENDANTS_COUNT_PAGE_ID)


_ACTIVITY_START = str(REQUIRED_PROFILE_PLACEHOLDERS["censo.activity_start_date"])
"""An alta before every supported year, owed by any profile carrying on an activity."""


def individual_declaration_canonical() -> dict[str, str]:
    """Build the canonical answer set for an individual taxation profile.

    Conditional spouse questions tied to ``taxation_type == "2"`` stay
    gate-hidden, so the driver never visits them. The ``activity``
    question is visible because the declared IRPF income categories
    include ``actividad_economica``.
    """

    return {
        # -- identidad --
        "output-language": "en",
        "entity-type": "natural_person",
        # legal-entity-form gate-hidden (conditional on entity-type == legal_entity)
        "tax-id": "12345678Z",
        "name": "Operator",
        "surnames": "Doe",
        # -- residence --
        "fiscal-residency": "resident_irpf",
        "tax-residence-jurisdiction-scope": "common_regime",
        "tax-residence-ccaa": "madrid",
        "address-postcode": "28001",
        # -- actividad --
        "irpf-income-categories": "actividad_economica,capital_inmobiliario",
        "activity": "Software development",
        "activity-start-date": _ACTIVITY_START,
        "incn-prior-12-months": "",
        # -- IVA --
        "iva-regime": "GENERAL",
        "iva-m303-regime-composition": "general",
        "iva-roi-enrolled": "false",
        "iva-oss-enrolled": "false",
        "iva-group-member-enrolled": "false",
        "iva-group-dominant-entity-enrolled": "false",
        "iva-sii-enrolled": "false",
        "iva-redeme-enrolled": "false",
        "iva-intracommunity-operations-exceed-50000-eur": "false",
        "iva-cash-accounting-regime-enrolled": "false",
        "iva-voluntary-sii-enrolled": "false",
        "iva-hydrocarbon-deposit-advance-payment-deduction-entitled": "false",
        # -- enrollment --
        "enrollment-large-company": "false",
        "enrollment-public-administration-budget-gt-6000000": "false",
        # -- familia --
        "taxation-type": "1",
        "taxpayer-sex": "",
        "taxpayer-marital-status": "",
        "situacion-familiar": "soltero",
        "taxpayer-birth-date": "",
        "taxpayer-disability-grade": "",
        "taxpayer-death-date": "",
        "family-descendants-eu-eea-deduction": "false",
        "family-minor-children-in-unit": "false",
        # -- obligations --
        "has-employees": "false",
        "pays-professionals-with-retencion": "false",
        "art109-activity-income-withholding-ge-70pct": "false",
        "pays-rent-with-retencion": "false",
        "pays-capital-income-with-retencion": "false",
        "modelo-111-no-retenciones-periods": "",
        "irpf-estimation-regime": "directa_normal",
        "irpf-special-regime": "general",
        "does-intracomunitario": "false",
        "third-party-transactions-above-347-threshold": "false",
        "bienes-extranjero-above-threshold": "false",
        "monedas-virtuales-extranjero-above-threshold": "false",
        # -- preferencias --
        "cloud-evidence-upload": "false",
        "llm-vision": "true",
        "google-export": "true",
    }


def test_output_language_is_the_first_page_of_the_flow(*, registry_setup_flow: WizardFlow) -> None:
    """The operator chooses the output language before anything else renders.

    The language question must open the flow so the chosen locale can be
    activated for the remainder of the walk; it therefore heads the first
    section and appears nowhere else.
    """
    first_section = registry_setup_flow.sections[0]
    first_question = first_section.questions[0]
    assert first_question.id == "output-language"
    assert first_question.profile_key == PROFILE_OUTPUT_LANGUAGE_PATH
    all_ids = [question.id for section in registry_setup_flow.sections for question in section.questions]
    assert all_ids.count("output-language") == 1


def test_scripted_walk_collects_visible_questions_in_order(*, registry_setup_flow: WizardFlow) -> None:
    answers, _committed = _drive_scripted(individual_declaration_canonical(), registry_setup_flow=registry_setup_flow)
    assert answers.tax_id == "12345678Z"
    assert answers.activity == "Software development"
    assert answers.output_language == "en"


def test_scripted_walk_skips_spouse_questions_when_declaration_is_individual(
    *, registry_setup_flow: WizardFlow
) -> None:
    _answers, committed = _drive_scripted(individual_declaration_canonical(), registry_setup_flow=registry_setup_flow)
    # Every spouse question is joint-gated; none is visited for an
    # individual declaration (taxation_type != "2").
    assert "spouse-tax-id" not in committed
    assert "spouse-name" not in committed
    assert "spouse-eu-eea-resident" not in committed
    assert "spouse-non-resident-irpf" not in committed
    assert "spouse-disability-grade" not in committed


def test_scripted_driver_rejects_unconsumed_tokens(*, registry_setup_flow: WizardFlow) -> None:
    """A queue longer than the visible walk raises overflow, counts only."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        definition = setup_flow_definition(registry_setup_flow, operation=_authority_operation_for_test)
        tokens, _intended = project_scripted_answers(
            definition,
            individual_declaration_canonical(),
            mode=FlowMode.CREATE,
        )
        with pytest.raises(FlowAnswerError) as excinfo:
            run_scripted_flow(
                definition,
                [*tokens, "orphan"],
                mode=FlowMode.CREATE,
                checks=FlowValidatorChecks.governed(authority=_authority_operation_for_test),
                defaults=default_tokens(registry_setup_flow=registry_setup_flow),
            )
        assert excinfo.value.translated_message == "application.flows.errors.scripted_queue_overflow"
        assert excinfo.value.context == {
            "remaining_count": 1,
            "consumed_count": len(tokens),
        }
        assert "orphan" not in str(excinfo.value.context)


def test_serialised_answers_round_trip_via_project_answers(*, registry_setup_flow: WizardFlow) -> None:
    answers, _committed = _drive_scripted(individual_declaration_canonical(), registry_setup_flow=registry_setup_flow)
    canonical = serialise_answers(registry_setup_flow, answers)
    rebuilt = project_answers(registry_setup_flow, canonical)
    assert isinstance(rebuilt, SetupAnswers)
    assert rebuilt.tax_id == answers.tax_id
    assert rebuilt.iva_regime == answers.iva_regime
    assert rebuilt.tax_residence_ccaa == answers.tax_residence_ccaa


def test_canonical_dict_only_carries_profile_bound_keys(*, registry_setup_flow: WizardFlow) -> None:
    answers, _committed = _drive_scripted(individual_declaration_canonical(), registry_setup_flow=registry_setup_flow)
    canonical = serialise_answers(registry_setup_flow, answers)
    assert "identity.tax_id" in canonical
    assert canonical["identity.tax_id"] == "12345678Z"
    assert canonical[PROFILE_OUTPUT_LANGUAGE_PATH] == "en"
    assert "tax_residence.ccaa" in canonical
    assert canonical["tax_residence.ccaa"] == "madrid"
    # Non-profile-bound questions don't surface in the canonical map
    non_profile_questions = {
        question.id.replace("-", "_")
        for section in registry_setup_flow.sections
        for question in section.questions
        if question.profile_key is None
    }
    for key in non_profile_questions:
        assert key not in canonical


def test_scripted_walk_visits_joint_taxation_spouse_questions(*, registry_setup_flow: WizardFlow) -> None:
    """When ``taxation_type == "2"``, the spouse questions become visible."""

    joint = individual_declaration_canonical()
    joint.update(
        {
            "irpf-income-categories": "actividad_economica,trabajo",
            "taxation-type": "2",
            # spouse joint-conditional questions are NOW visible
            "spouse-tax-id": "X0001502F",
            "spouse-name": "Spouse",
            "spouse-surnames": "Doe",
            "spouse-birth-date": "",
            "spouse-sex": "",
            "spouse-disability-grade": "",
            "spouse-non-resident-irpf": "false",
            # spouse-eu-eea-resident stays gate-hidden (non-resident=False)
        },
    )
    answers, committed = _drive_scripted(joint, registry_setup_flow=registry_setup_flow)
    assert "spouse-tax-id" in committed
    assert "spouse-name" in committed
    assert "spouse-eu-eea-resident" not in committed
    assert answers.spouse_tax_id == "X0001502F"


def test_iva_regime_has_no_implicit_runtime_default(*, registry_setup_flow: WizardFlow) -> None:
    """A profile must declare its IVA regime explicitly."""

    iva_question = next(
        q for section in registry_setup_flow.sections for q in section.questions if q.id == "iva-regime"
    )
    assert iva_question.widget is WizardWidget.SELECT
    assert iva_question.default is None


def _non_interactive_canonical(explicit: dict[str, str], *, registry_setup_flow: WizardFlow) -> dict[str, str]:
    """Seed descriptor defaults, then layer the operator's explicit flags.

    Mirrors the ``--accept-defaults`` create path: the canonical dict is
    every descriptor default plus the operator's explicit flag values.
    """

    seeded = default_tokens(registry_setup_flow=registry_setup_flow)
    seeded.update(explicit)
    return seeded


_LEGAL_ENTITY_FLAGS: dict[str, str] = {
    "entity-type": "legal_entity",
    "legal-entity-form": "sl",
    "tax-id": "B00015032",
    "activity": "consultoria",
    "activity-start-date": _ACTIVITY_START,
    "tax-residence-jurisdiction-scope": "common_regime",
}


def test_legal_entity_intra_section_gate_walks_legal_entity_form(*, registry_setup_flow: WizardFlow) -> None:
    """A legal entity reveals ``legal-entity-form`` even though its gate
    names ``entity-type`` in the *same* section.

    The driver re-evaluates visibility after every commit, so an
    intra-section gate sees the answer to an earlier question in the
    same section. A section-wide upfront evaluation hid this question.
    """

    canonical = _non_interactive_canonical(_LEGAL_ENTITY_FLAGS, registry_setup_flow=registry_setup_flow)
    explicit = frozenset(_LEGAL_ENTITY_FLAGS)
    answers, committed = _drive_scripted(canonical, force_visible=explicit, registry_setup_flow=registry_setup_flow)
    assert "legal-entity-form" in committed
    assert answers.legal_entity_form == LegalEntityForm.from_registry("sl")


def test_legal_entity_does_not_walk_spouse_or_irpf_personal_questions(*, registry_setup_flow: WizardFlow) -> None:
    """A legal entity is never asked the spouse / personal-IRPF or the
    IRPF income-category questions — they are gated to natural persons."""

    canonical = _non_interactive_canonical(_LEGAL_ENTITY_FLAGS, registry_setup_flow=registry_setup_flow)
    explicit = frozenset(_LEGAL_ENTITY_FLAGS)
    _answers, committed = _drive_scripted(canonical, force_visible=explicit, registry_setup_flow=registry_setup_flow)
    for hidden in (
        "irpf-income-categories",
        "taxation-type",
        "taxpayer-sex",
        "taxpayer-marital-status",
        "spouse-tax-id",
        "spouse-non-resident-irpf",
        "family-minor-children-in-unit",
    ):
        assert hidden not in committed, hidden


def test_explicit_flag_forces_a_gated_question_visible(*, registry_setup_flow: WizardFlow) -> None:
    """An explicitly-supplied flag is honoured even when its
    ``visible_when`` gate would hide the question.

    ``activity`` is gated behind the economic-activity declaration; a
    legal entity reaches it via the ``entity_type == legal_entity``
    clause, but a natural person with no actividad_economica only gets
    it asked because the operator named ``--activity`` on the command
    line (``force_visible``)."""

    flags = {
        "entity-type": "natural_person",
        "irpf-income-categories": "capital_inmobiliario",
        "tax-id": "12345678Z",
        "activity": "explicitly supplied",
        "tax-residence-jurisdiction-scope": "common_regime",
        "name": "Ana",
        "surnames": "Test Operator",
    }
    canonical = _non_interactive_canonical(flags, registry_setup_flow=registry_setup_flow)
    explicit = frozenset(flags)
    answers, committed = _drive_scripted(canonical, force_visible=explicit, registry_setup_flow=registry_setup_flow)
    assert "activity" in committed
    assert answers.activity == "explicitly supplied"


def test_landlord_without_activity_flag_is_not_asked_for_activity(*, registry_setup_flow: WizardFlow) -> None:
    """A pure landlord (only capital_inmobiliario, no --activity flag)
    is never asked for an economic activity — the gate stays closed."""

    flags = {
        "entity-type": "natural_person",
        "irpf-income-categories": "capital_inmobiliario",
        "tax-id": "12345678Z",
        "tax-residence-jurisdiction-scope": "common_regime",
        "name": "Ana",
        "surnames": "Test Operator",
    }
    canonical = _non_interactive_canonical(flags, registry_setup_flow=registry_setup_flow)
    explicit = frozenset(flags)
    answers, committed = _drive_scripted(canonical, force_visible=explicit, registry_setup_flow=registry_setup_flow)
    assert "activity" not in committed
    assert answers.activity == ""


def test_payer_fact_questions_carry_no_default_so_an_unanswered_walk_stays_undeclared(
    *, registry_setup_flow: WizardFlow
) -> None:
    """A non-interactive walk that omits the payer-fact answers writes no ``false``."""
    payer_fact_ids = (
        "third-party-transactions-above-347-threshold",
        "bienes-extranjero-above-threshold",
        "monedas-virtuales-extranjero-above-threshold",
        "premio-loteria-gravamen-especial-sin-retencion",
    )
    assert not set(payer_fact_ids) & set(default_tokens(registry_setup_flow=registry_setup_flow))
    canonical = {key: value for key, value in individual_declaration_canonical().items() if key not in payer_fact_ids}

    answers, committed = _drive_scripted(canonical, registry_setup_flow=registry_setup_flow)

    assert answers.third_party_transactions_above_347_threshold == ""
    assert answers.monedas_virtuales_extranjero_above_threshold == ""
    assert answers.premio_loteria_gravamen_especial_sin_retencion == ""
    assert "premio-loteria-gravamen-especial-trimestres" not in committed


@pytest.mark.parametrize(("token", "expected"), (("true", True), ("false", False)))
def test_payer_fact_answers_still_write_a_declared_yes_or_no(
    token: str,
    expected: bool,
    *,
    registry_setup_flow: WizardFlow,
) -> None:
    canonical = {
        **individual_declaration_canonical(),
        "third-party-transactions-above-347-threshold": token,
        "premio-loteria-gravamen-especial-sin-retencion": token,
    }
    if expected:
        canonical["premio-loteria-gravamen-especial-trimestres"] = "2025-3T|2025-1T"

    answers, committed = _drive_scripted(canonical, registry_setup_flow=registry_setup_flow)

    assert answers.third_party_transactions_above_347_threshold is expected
    assert answers.premio_loteria_gravamen_especial_sin_retencion is expected
    if expected:
        assert answers.premio_loteria_gravamen_especial_trimestres == "2025-1T|2025-3T"
    else:
        assert "premio-loteria-gravamen-especial-trimestres" not in committed


def test_a_malformed_quarter_answer_is_refused_at_the_boundary(*, registry_setup_flow: WizardFlow) -> None:
    canonical = {
        **individual_declaration_canonical(),
        "premio-loteria-gravamen-especial-sin-retencion": "true",
        "premio-loteria-gravamen-especial-trimestres": "2025Q1",
    }

    with pytest.raises(FlowSubmitError) as refused:
        _drive_scripted(canonical, registry_setup_flow=registry_setup_flow)
    assert refused.value.context is not None
    assert refused.value.context["blocking_count"] == 1
    # The same walk with a well-formed quarter submits (see the yes/no test above),
    # so the one blocking issue is the malformed quarter.


def test_a_general_regime_walk_is_not_asked_the_modelo_303_composition(*, registry_setup_flow: WizardFlow) -> None:
    """The general regime settles the composition, so the walk never visits that question."""
    canonical = individual_declaration_canonical()
    del canonical["iva-m303-regime-composition"]

    _answers, committed = _drive_scripted(canonical, registry_setup_flow=registry_setup_flow)

    assert committed["iva-regime"] == "GENERAL"
    assert "iva-m303-regime-composition" not in committed


def test_a_simplified_regime_walk_is_still_asked_the_modelo_303_composition(*, registry_setup_flow: WizardFlow) -> None:
    """A simplified filer may also carry general-regime activities, so the walk asks."""
    canonical = individual_declaration_canonical()
    canonical["iva-regime"] = "SIMPLIFICADO"
    canonical["iva-m303-regime-composition"] = "mixed"

    answers, committed = _drive_scripted(canonical, registry_setup_flow=registry_setup_flow)

    assert committed["iva-m303-regime-composition"] == "mixed"
    assert answers.iva_m303_regime_composition == "mixed"


def _without_iva(canonical: dict[str, str]) -> dict[str, str]:
    return {key: value for key, value in canonical.items() if not key.startswith("iva-")} | {"iva-regime": ""}


def _owed_by_definition(committed: dict[str, str], registry_setup_flow: WizardFlow) -> bool:
    """Ask the completeness definition itself whether the committed answers owe the condition."""
    keys = {
        question.id: question.profile_key
        for section in registry_setup_flow.sections
        for question in section.questions
        if question.profile_key is not None
    }
    values = {keys[qid]: token for qid, token in committed.items() if qid in keys and token != ""}
    with bundled_indexed_authority().operation() as operation, validating_governed_facts(operation):
        return FILING_CADENCE_LARGE_COMPANY_PATH in filing_cadence_profile_required_paths(values)


@pytest.mark.parametrize(
    ("iva", "payer"),
    [(False, None), (True, None), (False, "has-employees"), (False, "pays-non-resident-income-with-retencion")],
)
def test_the_large_company_question_is_asked_exactly_where_completeness_owes_it(
    iva: bool, payer: str | None, *, registry_setup_flow: WizardFlow
) -> None:
    canonical = individual_declaration_canonical()
    if not iva:
        canonical = _without_iva(canonical)
    if payer is not None:
        canonical[payer] = "true"

    _answers, committed = _drive_scripted(canonical, registry_setup_flow=registry_setup_flow)

    asked = "enrollment-large-company" in committed
    assert asked == (iva or payer is not None)
    assert asked == _owed_by_definition(committed, registry_setup_flow)


def test_a_walk_that_owes_the_large_company_answer_cannot_leave_it_blank(*, registry_setup_flow: WizardFlow) -> None:
    canonical = individual_declaration_canonical()
    canonical["enrollment-large-company"] = ""

    with pytest.raises((FlowAnswerError, FlowSubmitError)):
        _drive_scripted(canonical, registry_setup_flow=registry_setup_flow)
