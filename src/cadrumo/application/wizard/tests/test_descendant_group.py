"""Real-engine coverage for the descendant repeating group.

The descendant group is a substrate-only construct (the one-shot wizard
catalogue has no repeating-group primitive), so these tests drive the
pure flow engine over the operation-scoped production descendant group and
count page: the count answer gates the instance pages, the instance
answers project through
:func:`~cadrumo.application.wizard.persistence.descendant_facts_from_answers`, and the
NIF page validates through the canonical identity authority. Expected
fact keys and values are the documented ``renta_family.descendiente.{n}.*``
shape, derived from the specification, never from running the projection
under test.
"""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from ....core.flows import (
    CheckpointAvailability,
    CopyRefKind,
    FlowMode,
    FlowWidgetKind,
)
from ....core.models import STRICT_FROZEN_CONFIG
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.descendant_disability_catalogue import accepted_descendant_disability_grades
from ....domain.calculations.registry.descendant_relacion_catalogue import (
    descendant_relacion_adoption_token,
    descendant_relacion_tokens,
    require_descendant_relacion,
)
from ....domain.calculations.registry.entity_type import (
    entity_type_legal_entity_token,
    entity_type_natural_person_token,
)
from ....domain.contribuyente.household_person_name import household_person_name_limit
from ...flows.definition import CopyRef, FlowChoice, FlowDefinition, FlowPage, FlowSection
from ...flows.engine import FlowState, answer, start_flow, visible_sequence
from ...flows.validators import FlowValidatorChecks, resolve_cross_field_validator
from ...workflow.errors import WorkflowInputMismatchError
from ..descendant_group import (
    ALTA_POSTERIOR_INVALID_RANGE_LOCALE_KEY,
    DESCENDANT_ENTRY_EVENT_VALIDATOR_ID,
    DESCENDANT_GUARDERIA_SPEND_VALIDATOR_ID,
    DESCENDANTS_COUNT_PAGE_ID,
    DESCENDANTS_GROUP_ID,
    ENTRY_BEFORE_BIRTH_LOCALE_KEY,
    ENTRY_IN_FUTURE_LOCALE_KEY,
    ENTRY_RELACION_MISMATCH_LOCALE_KEY,
    GASTOS_BOTH_DECLARED_LOCALE_KEY,
    GASTOS_INVALID_NEGATIVE_LOCALE_KEY,
    GASTOS_MENSUALES_INVALID_LOCALE_KEY,
    MESES_INVALID_RANGE_LOCALE_KEY,
    NAME_TOO_LONG_LOCALE_KEY,
    RENTAS_INVALID_NEGATIVE_LOCALE_KEY,
    RENTAS_NOT_A_VALID_AMOUNT_LOCALE_KEY,
    attach_descendant_group,
    build_descendant_count_page,
    build_descendant_group,
)
from ..persistence import descendant_facts_from_answers

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_NIF_INVALID_KEY = "wizard.errors.invalid_tax_id"
_VALID_NIF = "00000000T"  # 00000000 mod 23 == 0 -> control letter T
_INVALID_NIF = "12345678A"  # correct control letter is Z, so A is malformed


class _ProbeAnswers(BaseModel):
    model_config = STRICT_FROZEN_CONFIG


def _ref(key: str) -> CopyRef:
    return CopyRef(kind=CopyRefKind.LOCALE_KEY, ref=key)


def _entity_type_page(authority_operation: PinnedAuthorityOperation) -> FlowPage:
    return FlowPage(
        id="entity-type",
        widget=FlowWidgetKind.SELECT,
        prompt=_ref("wizard.setup.taxpayer-type.entity-type.prompt"),
        choices=(
            FlowChoice(
                value=entity_type_natural_person_token(authority=authority_operation).value,
                label=_ref("probe.natural.label"),
            ),
            FlowChoice(
                value=entity_type_legal_entity_token(authority=authority_operation).value,
                label=_ref("probe.legal.label"),
            ),
        ),
        required=False,
        answer_type=str,
    )


def _probe_definition(authority_operation: PinnedAuthorityOperation) -> FlowDefinition:
    """A familia-only definition carrying the production count page and group.

    Constructed through the :class:`FlowDefinition` constructor so every
    model validator runs — proving the count-source wiring and the count
    page's ``entity-type`` gate resolve to earlier pages.
    """
    with bundled_indexed_authority().operation() as operation:
        return FlowDefinition(
            id="descendant-probe",
            title=_ref("probe.title"),
            description=_ref("probe.description"),
            sections=(
                FlowSection(
                    id="familia",
                    title=_ref("probe.familia.title"),
                    items=(
                        _entity_type_page(authority_operation=authority_operation),
                        build_descendant_count_page(operation),
                        build_descendant_group(operation),
                    ),
                ),
            ),
            answers_model=_ProbeAnswers,
            checkpoint={
                FlowMode.CREATE: CheckpointAvailability.AVAILABLE,
                FlowMode.MODIFY: CheckpointAvailability.UNAVAILABLE,
            },
        )


def _descendant_facts(answers: dict[str, str]) -> list[tuple[str, str]]:
    """Project answers under the same real authority seam as the production door."""

    with bundled_indexed_authority().operation() as operation:
        return descendant_facts_from_answers(answers, operation=operation)


def _attach(base: FlowDefinition) -> FlowDefinition:
    """Attach the operation-scoped group for a test definition."""

    with bundled_indexed_authority().operation() as operation:
        return attach_descendant_group(base, operation=operation)


def _visible_keys(definition: FlowDefinition, state: FlowState) -> set[str]:
    return {entry.key for entry in visible_sequence(definition, state)}


def test_count_two_projects_the_exact_documented_fact_shape(authority_operation: PinnedAuthorityOperation) -> None:
    definition = _probe_definition(authority_operation=authority_operation)
    state = start_flow(definition, mode=FlowMode.CREATE)
    state = answer(
        definition,
        state,
        "entity-type",
        entity_type_natural_person_token(authority=authority_operation).value,
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes-count",
        "3",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )

    # Instance 0: menor de tres years old in 2024, disabled, guardería spend.
    state = answer(
        definition,
        state,
        "descendientes#0.birth-date",
        "2023-05-10",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes#0.discapacidad",
        "33",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes#0.convivencia",
        "true",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes#0.custodia-compartida",
        "false",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes#0.meses-madre-trabajo",
        "1-6",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes#0.alta-posterior-nacimiento-mes",
        "1",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes#0.gastos-guarderia",
        "900",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )

    # Instance 1: older adopted child under shared custody, carrying a NIF.
    #
    # NOTE: the walk grows to a third instance below rather than moving the
    # monthly map onto one of these two. Instance 0 already declares an annual
    # figure and the two spend shapes are mutually exclusive, so reusing it
    # would have swapped one page's coverage for another's.
    state = answer(
        definition,
        state,
        "descendientes#1.birth-date",
        "2015-03-01",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    # The inscription page is GATED on this instance's relación, so the answer
    # has to precede it -- answering it first is not test convenience, it is the
    # gate being real: without it the engine refuses the target as not visible.
    state = answer(
        definition,
        state,
        "descendientes#1.relacion",
        require_descendant_relacion("adoptado", authority=authority_operation).value,
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes#1.inscripcion-registro-civil",
        "2016-06-01",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes#1.fallecimiento",
        "2024-06-15",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes#1.convivencia",
        "true",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes#1.custodia-compartida",
        "true",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes#1.nif",
        _VALID_NIF,
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )

    # Instance 2: the child who turns three in the period. The monthly map is
    # ANSWERED here, not merely reachable: three pages added earlier in this
    # campaign shipped visible and never given a value, so the walk proved only
    # that they rendered. What has to hold is that the answer lands as a fact.
    # The range form is used because it is the shape a taxpayer reads off a
    # certificate, and it is the half a parser could drop while still honouring
    # bare months.
    state = answer(
        definition,
        state,
        "descendientes#2.birth-date",
        "2021-04-15",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes#2.convivencia",
        "true",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes#2.custodia-compartida",
        "false",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes#2.gastos-guarderia-mensuales",
        "5-8:210;1:180",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )

    for key in state.verdicts:
        assert not key.startswith("descendientes"), f"unexpected verdict on {key}: {state.verdicts[key]}"

    projected = dict(_descendant_facts(state.answers))

    expected = {
        "renta_family.descendiente.0.birth_date": "2023-05-10",
        "renta_family.descendiente.0.discapacidad": "33",
        "renta_family.descendiente.0.convivencia": "true",
        "renta_family.descendiente.0.meses_madre_trabajo": "01;02;03;04;05;06",
        "renta_family.descendiente.0.alta_posterior_nacimiento_mes": "1",
        "renta_family.descendiente.0.gastos_guarderia": "900",
        "renta_family.descendiente.1.birth_date": "2015-03-01",
        "renta_family.descendiente.1.relacion": "adoptado",
        "renta_family.descendiente.1.inscripcion_registro_civil": "2016-06-01",
        "renta_family.descendiente.1.fallecimiento": "2024-06-15",
        "renta_family.descendiente.1.convivencia": "true",
        "renta_family.descendiente.1.custodia_compartida": "true",
        "renta_family.descendiente.1.nif": _VALID_NIF,
        "renta_family.descendiente.2.birth_date": "2021-04-15",
        "renta_family.descendiente.2.convivencia": "true",
        # Stored in the canonical expanded form regardless of the range typed
        # above, so the same map entered two ways is one set of stored bytes.
        "renta_family.descendiente.2.gastos_guarderia_mensuales": "01:180;05:210;06:210;07:210;08:210",
        "renta_family.descendientes_count": "3",
    }
    # The Art. 81 bis sum is deliberately absent. It is derived at calculate
    # time from the per-child figure above, and the write door refuses it, so
    # projecting it here would refuse this whole batch.
    assert projected == expected


def test_the_monthly_guarderia_page_commits_a_range_and_refuses_a_bad_map(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The flattened month map is a real answer channel, not a rendered page.

    One page carries the WHOLE map because a per-month sub-question inside the
    per-descendant group is a nested repetition the substrate has no primitive
    for. The grammar validator is what carries the structure the widget cannot,
    so it is the thing that has to hold.
    """
    definition = _probe_definition(authority_operation=authority_operation)
    state = _one_descendant_state(definition, authority_operation=authority_operation)

    committed = answer(
        definition,
        state,
        "descendientes#0.gastos-guarderia-mensuales",
        "9-12:210;1:180",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    assert committed.answers["descendientes#0.gastos-guarderia-mensuales"] == "9-12:210;1:180"
    assert "descendientes#0.gastos-guarderia-mensuales" not in committed.verdicts

    rejected = answer(
        definition,
        state,
        "descendientes#0.gastos-guarderia-mensuales",
        "13:210",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    assert [v.message_key for v in rejected.verdicts["descendientes#0.gastos-guarderia-mensuales"]] == [
        GASTOS_MENSUALES_INVALID_LOCALE_KEY
    ]
    assert "descendientes#0.gastos-guarderia-mensuales" not in rejected.answers


def test_the_wizard_grammar_is_the_domain_grammar(authority_operation: PinnedAuthorityOperation) -> None:
    """A shape one door accepts is a shape every door accepts.

    The page-local alternative would be a second reader, and this exact surface
    has already shipped the failure that produces: a value one door honoured and
    another silently treated differently. Driving the wizard's own verdict from
    shapes the domain parser decides keeps them one rule rather than two that
    agree today.
    """
    from ....core.errors.hierarchy import ProfileAnswerTypeError
    from ....domain.contribuyente.guarderia_mensual import parse_guarderia_mensual

    definition = _probe_definition(authority_operation=authority_operation)
    state = _one_descendant_state(definition, authority_operation=authority_operation)
    key = "descendientes#0.gastos-guarderia-mensuales"

    for candidate in ("1:100", "9-12:210;1:180", "12:0", "13:100", "12-9:100", "1:100;1:200", "nonsense"):
        try:
            parse_guarderia_mensual(candidate, field="probe")
        except ProfileAnswerTypeError:
            domain_accepts = False
        else:
            domain_accepts = True
        wizard_accepts = (
            key
            in answer(
                definition, state, key, candidate, checks=FlowValidatorChecks.governed(authority=authority_operation)
            ).answers
        )
        assert wizard_accepts is domain_accepts, f"{candidate!r}: wizard and domain disagree"


def test_declaring_both_spend_shapes_blocks_submit_and_names_the_annual_page(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The record's one-authority-per-child rule, held before the persist path.

    A per-answer validator cannot see this: the annual figure is only wrong in
    the presence of a map on a sibling page. Left to the record it would raise
    from inside persist, which reads as a crash rather than a correction.

    The verdict points at the ANNUAL page because the monthly map is the
    authority where it exists — it is the only shape that can express the period
    the child turns three, so the annual figure is the one to drop.
    """
    definition = _probe_definition(authority_operation=authority_operation)
    state = _one_descendant_state(definition, authority_operation=authority_operation)
    state = answer(
        definition,
        state,
        "descendientes#0.gastos-guarderia",
        "900",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes#0.gastos-guarderia-mensuales",
        "1:100",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )

    validator = resolve_cross_field_validator(DESCENDANT_GUARDERIA_SPEND_VALIDATOR_ID)
    verdicts = validator(state.answers, authority=authority_operation)

    assert [v.message_key for v in verdicts] == [GASTOS_BOTH_DECLARED_LOCALE_KEY]
    assert all(v.context.get("page") == "gastos-guarderia" for v in verdicts)


def test_a_zero_annual_answer_does_not_collide_with_a_monthly_map(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """Zero states no annual spend, so it contradicts nothing.

    Refusing it would block an operator who typed ``0`` on the annual page
    before reaching the monthly one — a walk order the flow permits.
    """
    definition = _probe_definition(authority_operation=authority_operation)
    state = _one_descendant_state(definition, authority_operation=authority_operation)
    state = answer(
        definition,
        state,
        "descendientes#0.gastos-guarderia",
        "0",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes#0.gastos-guarderia-mensuales",
        "1:100",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )

    validator = resolve_cross_field_validator(DESCENDANT_GUARDERIA_SPEND_VALIDATOR_ID)

    assert all(v.passed for v in validator(state.answers, authority=authority_operation))


def test_the_guarderia_spend_validator_is_named_on_the_attached_definition(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """A registered validator nothing names is a guard that never runs."""
    base = FlowDefinition(
        id="descendant-guarderia-splice",
        title=_ref("probe.title"),
        description=_ref("probe.description"),
        sections=(
            FlowSection(
                id="familia",
                title=_ref("probe.familia.title"),
                items=(_entity_type_page(authority_operation=authority_operation),),
            ),
        ),
        answers_model=_ProbeAnswers,
        checkpoint={
            FlowMode.CREATE: CheckpointAvailability.AVAILABLE,
            FlowMode.MODIFY: CheckpointAvailability.UNAVAILABLE,
        },
    )

    attached = _attach(base)

    assert DESCENDANT_GUARDERIA_SPEND_VALIDATOR_ID in attached.flow_validator_ids
    # Idempotent, like its sibling: re-applying must not duplicate either id.
    assert _attach(attached).flow_validator_ids == attached.flow_validator_ids


def test_invalid_descendant_nif_refuses_and_valid_commits(authority_operation: PinnedAuthorityOperation) -> None:
    definition = _probe_definition(authority_operation=authority_operation)
    state = start_flow(definition, mode=FlowMode.CREATE)
    state = answer(
        definition,
        state,
        "entity-type",
        entity_type_natural_person_token(authority=authority_operation).value,
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes-count",
        "1",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes#0.birth-date",
        "2020-01-01",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )

    rejected = answer(
        definition,
        state,
        "descendientes#0.nif",
        _INVALID_NIF,
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    assert "descendientes#0.nif" in rejected.verdicts
    assert [v.message_key for v in rejected.verdicts["descendientes#0.nif"]] == [_NIF_INVALID_KEY]
    assert "descendientes#0.nif" not in rejected.answers

    committed = answer(
        definition,
        state,
        "descendientes#0.nif",
        _VALID_NIF,
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    assert "descendientes#0.nif" not in committed.verdicts
    assert committed.answers["descendientes#0.nif"] == _VALID_NIF


def test_count_zero_hides_the_group_entirely(authority_operation: PinnedAuthorityOperation) -> None:
    definition = _probe_definition(authority_operation=authority_operation)
    state = start_flow(definition, mode=FlowMode.CREATE)
    state = answer(
        definition,
        state,
        "entity-type",
        entity_type_natural_person_token(authority=authority_operation).value,
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes-count",
        "0",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )

    visible = _visible_keys(definition, state)
    assert not any(key.startswith("descendientes#") for key in visible)
    # Zero descendants still emits the count aggregate, and nothing else.
    assert dict(_descendant_facts(state.answers)) == {"renta_family.descendientes_count": "0"}


def test_count_page_hidden_for_a_legal_entity(authority_operation: PinnedAuthorityOperation) -> None:
    definition = _probe_definition(authority_operation=authority_operation)
    state = start_flow(definition, mode=FlowMode.CREATE)
    state = answer(
        definition,
        state,
        "entity-type",
        entity_type_legal_entity_token(authority=authority_operation).value,
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )

    visible = _visible_keys(definition, state)
    assert "descendientes-count" not in visible
    assert not any(key.startswith("descendientes#") for key in visible)


def test_descendant_free_answer_map_writes_no_descendant_fact() -> None:
    # The group was never reached: no count answer present, so the
    # projection contributes nothing (not even a zero count).
    assert _descendant_facts({"tax-id": _VALID_NIF}) == []


def test_attach_descendant_group_splices_count_then_group_into_familia(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    base = FlowDefinition(
        id="descendant-splice",
        title=_ref("probe.title"),
        description=_ref("probe.description"),
        sections=(
            FlowSection(
                id="familia",
                title=_ref("probe.familia.title"),
                items=(_entity_type_page(authority_operation=authority_operation),),
            ),
        ),
        answers_model=_ProbeAnswers,
        checkpoint={
            FlowMode.CREATE: CheckpointAvailability.AVAILABLE,
            FlowMode.MODIFY: CheckpointAvailability.UNAVAILABLE,
        },
    )
    attached = _attach(base)
    familia = next(section for section in attached.sections if section.id == "familia")
    assert familia.items[-2].id == DESCENDANTS_COUNT_PAGE_ID
    assert familia.items[-1].id == DESCENDANTS_GROUP_ID


def _one_descendant_state(definition: FlowDefinition, authority_operation: PinnedAuthorityOperation):
    state = start_flow(definition, mode=FlowMode.CREATE)
    state = answer(
        definition,
        state,
        "entity-type",
        entity_type_natural_person_token(authority=authority_operation).value,
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    state = answer(
        definition,
        state,
        "descendientes-count",
        "1",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    return answer(
        definition,
        state,
        "descendientes#0.birth-date",
        "2022-01-01",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )


def test_the_name_page_stores_the_collapsed_name_and_refuses_one_past_the_design_length(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    definition = _probe_definition(authority_operation=authority_operation)
    state = _one_descendant_state(definition, authority_operation=authority_operation)
    with bundled_indexed_authority().operation() as operation:
        limit = household_person_name_limit(authority=operation)

    rejected = answer(
        definition,
        state,
        "descendientes#0.apellidos-nombre",
        "O" * (limit + 1),
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    verdicts = rejected.verdicts["descendientes#0.apellidos-nombre"]
    assert [v.message_key for v in verdicts] == [NAME_TOO_LONG_LOCALE_KEY]
    assert "O" * limit not in repr(verdicts)
    assert "descendientes#0.apellidos-nombre" not in rejected.answers

    committed = answer(
        definition,
        state,
        "descendientes#0.apellidos-nombre",
        " Ortega  Navarro   Pablo ",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    assert "descendientes#0.apellidos-nombre" not in committed.verdicts
    projected = dict(_descendant_facts(committed.answers))
    assert projected["renta_family.descendiente.0.apellidos_nombre"] == "Ortega Navarro Pablo"


def test_meses_out_of_range_refuses_as_a_verdict_and_valid_commits(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    definition = _probe_definition(authority_operation=authority_operation)
    state = _one_descendant_state(definition, authority_operation=authority_operation)

    rejected = answer(
        definition,
        state,
        "descendientes#0.meses-madre-trabajo",
        "15",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    assert [v.message_key for v in rejected.verdicts["descendientes#0.meses-madre-trabajo"]] == [
        MESES_INVALID_RANGE_LOCALE_KEY
    ]
    assert "descendientes#0.meses-madre-trabajo" not in rejected.answers

    committed = answer(
        definition,
        state,
        "descendientes#0.meses-madre-trabajo",
        "1-6",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    assert committed.answers["descendientes#0.meses-madre-trabajo"] == "1-6"


def test_alta_posterior_month_refuses_out_of_range_and_commits_valid_month(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    definition = _probe_definition(authority_operation=authority_operation)
    state = _one_descendant_state(definition, authority_operation=authority_operation)

    rejected = answer(
        definition,
        state,
        "descendientes#0.alta-posterior-nacimiento-mes",
        "13",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    assert [v.message_key for v in rejected.verdicts["descendientes#0.alta-posterior-nacimiento-mes"]] == [
        ALTA_POSTERIOR_INVALID_RANGE_LOCALE_KEY
    ]
    assert "descendientes#0.alta-posterior-nacimiento-mes" not in rejected.answers

    committed = answer(
        definition,
        state,
        "descendientes#0.alta-posterior-nacimiento-mes",
        "1",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    assert committed.answers["descendientes#0.alta-posterior-nacimiento-mes"] == "1"


def test_negative_gastos_refuses_as_a_verdict(authority_operation: PinnedAuthorityOperation) -> None:
    definition = _probe_definition(authority_operation=authority_operation)
    state = _one_descendant_state(definition, authority_operation=authority_operation)

    rejected = answer(
        definition,
        state,
        "descendientes#0.gastos-guarderia",
        "-5",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    assert [v.message_key for v in rejected.verdicts["descendientes#0.gastos-guarderia"]] == [
        GASTOS_INVALID_NEGATIVE_LOCALE_KEY
    ]
    assert "descendientes#0.gastos-guarderia" not in rejected.answers


def test_rentas_cents_figure_commits(authority_operation: PinnedAuthorityOperation) -> None:
    """The rentas page accepts a two-decimal figure -- unlike gastos-guarderia.

    ``rentas_anuales_euros`` is genuinely ``Decimal`` on the domain model and
    Art. 58.1's ceiling comparison is strict (``>``), so a taxpayer must be
    able to enter a figure like ``8000.01`` precisely rather than round to a
    whole euro, which could silently flip mínimo eligibility either way.
    """
    definition = _probe_definition(authority_operation=authority_operation)
    state = _one_descendant_state(definition, authority_operation=authority_operation)

    committed = answer(
        definition,
        state,
        "descendientes#0.rentas-anuales",
        "8000.01",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    assert committed.answers["descendientes#0.rentas-anuales"] == "8000.01"


def test_rentas_over_precise_figure_refuses_as_a_verdict(authority_operation: PinnedAuthorityOperation) -> None:
    """A third fraction digit refuses: it is genuinely ambiguous, not merely precise.

    A Spanish thousands grouping is always exactly three digits, so a figure
    at that precision cannot be told apart from a grouped whole-euro amount;
    the money-specific cap this validator applies (beyond the DECIMAL
    widget's own, uncapped grammar check) refuses it rather than guessing.
    """
    definition = _probe_definition(authority_operation=authority_operation)
    state = _one_descendant_state(definition, authority_operation=authority_operation)

    rejected = answer(
        definition,
        state,
        "descendientes#0.rentas-anuales",
        "8000.123",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    assert [v.message_key for v in rejected.verdicts["descendientes#0.rentas-anuales"]] == [
        RENTAS_NOT_A_VALID_AMOUNT_LOCALE_KEY
    ]
    assert "descendientes#0.rentas-anuales" not in rejected.answers


def test_negative_rentas_refuses_as_a_verdict(authority_operation: PinnedAuthorityOperation) -> None:
    definition = _probe_definition(authority_operation=authority_operation)
    state = _one_descendant_state(definition, authority_operation=authority_operation)

    rejected = answer(
        definition,
        state,
        "descendientes#0.rentas-anuales",
        "-1.50",
        checks=FlowValidatorChecks.governed(authority=authority_operation),
    )
    assert [v.message_key for v in rejected.verdicts["descendientes#0.rentas-anuales"]] == [
        RENTAS_INVALID_NEGATIVE_LOCALE_KEY
    ]
    assert "descendientes#0.rentas-anuales" not in rejected.answers


def test_adoption_before_birth_refuses_at_flow_scope(authority_operation: PinnedAuthorityOperation) -> None:
    validator = resolve_cross_field_validator(DESCENDANT_ENTRY_EVENT_VALIDATOR_ID)
    verdicts = validator(
        {
            "descendientes#0.birth-date": "2020-05-10",
            "descendientes#0.inscripcion-registro-civil": "2010-01-01",
        },
        authority=authority_operation,
    )
    assert [v.message_key for v in verdicts if not v.ok] == [ENTRY_BEFORE_BIRTH_LOCALE_KEY]


def test_adoption_in_future_refuses_at_flow_scope(authority_operation: PinnedAuthorityOperation) -> None:
    validator = resolve_cross_field_validator(DESCENDANT_ENTRY_EVENT_VALIDATOR_ID)
    verdicts = validator(
        {
            "descendientes#0.birth-date": "2020-05-10",
            "descendientes#0.inscripcion-registro-civil": "2999-01-01",
        },
        authority=authority_operation,
    )
    assert [v.message_key for v in verdicts if not v.ok] == [ENTRY_IN_FUTURE_LOCALE_KEY]


def test_valid_adoption_pair_passes_flow_scope(authority_operation: PinnedAuthorityOperation) -> None:
    validator = resolve_cross_field_validator(DESCENDANT_ENTRY_EVENT_VALIDATOR_ID)
    verdicts = validator(
        {
            "descendientes#0.birth-date": "2015-03-01",
            "descendientes#0.inscripcion-registro-civil": "2016-06-01",
        },
        authority=authority_operation,
    )
    assert all(v.ok for v in verdicts)


def test_attach_descendant_group_names_the_adoption_flow_validator(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    base = FlowDefinition(
        id="descendant-flowval",
        title=_ref("probe.title"),
        description=_ref("probe.description"),
        sections=(
            FlowSection(
                id="familia",
                title=_ref("probe.familia.title"),
                items=(_entity_type_page(authority_operation=authority_operation),),
            ),
        ),
        answers_model=_ProbeAnswers,
        checkpoint={
            FlowMode.CREATE: CheckpointAvailability.AVAILABLE,
            FlowMode.MODIFY: CheckpointAvailability.UNAVAILABLE,
        },
    )
    attached = _attach(base)
    assert attached.flow_validator_ids.count(DESCENDANT_ENTRY_EVENT_VALIDATOR_ID) == 1

    # Idempotent on the flow validator id: a definition already naming it is
    # not given a duplicate.
    pre_named = base.model_copy(update={"flow_validator_ids": (DESCENDANT_ENTRY_EVENT_VALIDATOR_ID,)})
    assert _attach(pre_named).flow_validator_ids.count(DESCENDANT_ENTRY_EVENT_VALIDATOR_ID) == 1


def test_attach_descendant_group_refuses_without_a_familia_section(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    base = FlowDefinition(
        id="descendant-nofamilia",
        title=_ref("probe.title"),
        description=_ref("probe.description"),
        sections=(
            FlowSection(
                id="identidad",
                title=_ref("probe.id.title"),
                items=(_entity_type_page(authority_operation=authority_operation),),
            ),
        ),
        answers_model=_ProbeAnswers,
        checkpoint={
            FlowMode.CREATE: CheckpointAvailability.AVAILABLE,
            FlowMode.MODIFY: CheckpointAvailability.UNAVAILABLE,
        },
    )
    with pytest.raises(ValueError, match="familia"):
        _attach(base)


def _refusal_of(answers: dict[str, str]) -> WorkflowInputMismatchError:
    with pytest.raises(WorkflowInputMismatchError) as raised:
        _descendant_facts(answers)
    return raised.value


def _one_descendant(**pages: str) -> dict[str, str]:
    answers = {"descendientes-count": "1", "descendientes#0.birth-date": "2018-04-02"}
    answers.update({f"descendientes#0.{page}": value for page, value in pages.items()})
    return answers


def test_an_ungoverned_disability_grade_refuses_naming_its_page(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    accepted = accepted_descendant_disability_grades(authority=authority_operation)
    refusal = _refusal_of(_one_descendant(discapacidad=str(max(accepted) + 1)))
    assert refusal.translated_message == "flows.errors.select_unknown"
    assert refusal.context is not None
    assert refusal.context["page_id"] == "discapacidad"


def test_a_governed_disability_grade_is_kept(authority_operation: PinnedAuthorityOperation) -> None:
    grade = min(accepted_descendant_disability_grades(authority=authority_operation))
    facts = dict(_descendant_facts(_one_descendant(discapacidad=str(grade))))
    assert facts["renta_family.descendiente.0.discapacidad"] == str(grade)


def test_an_inscription_on_a_non_adoptive_relacion_refuses_rather_than_dropping(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    adoption = descendant_relacion_adoption_token(authority=authority_operation)
    other = next(t for t in descendant_relacion_tokens(authority=authority_operation) if t != adoption)
    refusal = _refusal_of(
        _one_descendant(relacion=other.value, **{"inscripcion-registro-civil": "2019-01-10"}),
    )
    assert refusal.translated_message == ENTRY_RELACION_MISMATCH_LOCALE_KEY
    assert refusal.context is not None
    assert refusal.context["page_id"] == "inscripcion-registro-civil"


def test_an_acogimiento_without_a_relacion_refuses(authority_operation: PinnedAuthorityOperation) -> None:
    refusal = _refusal_of(_one_descendant(**{"acogimiento-resolucion": "2019-01-10"}))
    assert refusal.translated_message == ENTRY_RELACION_MISMATCH_LOCALE_KEY
    assert refusal.context is not None
    assert refusal.context["page_id"] == "acogimiento-resolucion"


def test_an_inscription_with_the_adoptive_relacion_is_kept(authority_operation: PinnedAuthorityOperation) -> None:
    adoption = descendant_relacion_adoption_token(authority=authority_operation)
    facts = dict(
        _descendant_facts(
            _one_descendant(relacion=adoption.value, **{"inscripcion-registro-civil": "2019-01-10"}),
        ),
    )
    assert "2019-01-10" in facts.values()


def test_an_entry_date_before_birth_refuses_at_persistence(authority_operation: PinnedAuthorityOperation) -> None:
    adoption = descendant_relacion_adoption_token(authority=authority_operation)
    refusal = _refusal_of(
        _one_descendant(relacion=adoption.value, **{"inscripcion-registro-civil": "2010-01-10"}),
    )
    assert refusal.translated_message == ENTRY_BEFORE_BIRTH_LOCALE_KEY


def test_both_guarderia_shapes_refuse_at_persistence() -> None:
    refusal = _refusal_of(
        _one_descendant(**{"gastos-guarderia": "900", "gastos-guarderia-mensuales": "9-12:210"}),
    )
    assert refusal.translated_message == GASTOS_BOTH_DECLARED_LOCALE_KEY


def test_an_unreadable_descendant_count_refuses() -> None:
    refusal = _refusal_of({"descendientes-count": "dos"})
    assert refusal.translated_message == "flows.errors.invalid_integer"
