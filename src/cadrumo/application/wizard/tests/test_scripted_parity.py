"""Scripted-vs-interactive parity over the one shared flow definition.

The non-interactive wizard paths (``--quiet`` / ``--accept-defaults``) and
the interactive frontends now drive the SAME projected
:class:`~cadrumo.application.flows.definition.FlowDefinition` through the SAME engine.
These tests prove the two drivers cannot diverge: the scripted intent
driver (:func:`~cadrumo.application.flows.scripted.run_scripted_flow`) and a
page-by-page :func:`~cadrumo.application.flows.engine.answer` walk over the same
definition and the same intended answers produce byte-identical answer maps
and the same submit eligibility. The refusal contract is pinned too — a
starved required page and a trailing unconsumed token both raise
:class:`~cadrumo.application.flows.errors.FlowAnswerError`.

No mocks: the real ``SETUP_FLOW`` descriptor, the real substrate bridge and
decorators (through the production
:func:`~cadrumo.application.wizard.commands.setup_flow_definition`), and
the real engine transitions. The intended answers are the specification
(operator inputs), never a copy of a driver's output.
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from cadrumo.application.wizard.models import WizardFlow
from cadrumo.application.wizard.tests.registry_setup_flow_support import registry_setup_flow as registry_setup_flow
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.flows import FlowMode
from ....domain.user_profile.tests.schema_value_support import REQUIRED_PROFILE_PLACEHOLDERS
from ...flows.definition import FlowDefinition
from ...flows.engine import FlowState, answer, jump_to, next_page, start_flow, visible_sequence
from ...flows.errors import FlowAnswerError
from ...flows.review import review
from ...flows.scripted import run_scripted_flow
from ...flows.validators import FlowValidatorChecks
from ..commands import project_scripted_answers, setup_flow_definition

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


_ACTIVITY_START = str(REQUIRED_PROFILE_PLACEHOLDERS["censo.activity_start_date"])

# An autónomo: a natural person whose declared income categories include
# ``actividad_economica``, which GATE-REVEALS the ``activity`` page, and who
# leaves the optional ``notes`` page unset so it falls to its descriptor
# default — one gate-revealed page and one optional-page default.
_INDIVIDUAL_CANONICAL: dict[str, str] = {
    "output-language": "en",
    "entity-type": "natural_person",
    "tax-id": "12345678Z",
    "name": "Operator",
    "surnames": "Doe",
    "fiscal-residency": "resident_irpf",
    "tax-residence-jurisdiction-scope": "common_regime",
    "tax-residence-ccaa": "madrid",
    "address-postcode": "28001",
    "irpf-income-categories": "actividad_economica,capital_inmobiliario",
    "activity": "Software development",
    "activity-start-date": _ACTIVITY_START,
    "iva-regime": "GENERAL",
    "iva-m303-regime-composition": "general",
    "iva-redeme-enrolled": "false",
    "iva-cash-accounting-regime-enrolled": "false",
    "iva-voluntary-sii-enrolled": "false",
    "iva-hydrocarbon-deposit-advance-payment-deduction-entitled": "false",
    "enrollment-large-company": "false",
    "taxation-type": "1",
    "situacion-familiar": "soltero",
    "irpf-estimation-regime": "directa_normal",
    "irpf-special-regime": "general",
}

# A legal entity: ``entity-type == legal_entity`` GATE-REVEALS the
# intra-section ``legal-entity-form`` page and hides every natural-person /
# spouse / IRPF-personal page. ``incn-prior-12-months`` is left unset.
_LEGAL_ENTITY_CANONICAL: dict[str, str] = {
    "output-language": "en",
    "entity-type": "legal_entity",
    "legal-entity-form": "sl",
    "tax-id": "B00015032",
    "legal-name": "Acme SL",
    "activity": "Consultoria",
    "activity-start-date": _ACTIVITY_START,
    "fiscal-residency": "resident_irpf",
    "tax-residence-jurisdiction-scope": "common_regime",
    "tax-residence-ccaa": "madrid",
    "address-postcode": "28001",
    "iva-regime": "GENERAL",
    "iva-m303-regime-composition": "general",
    "iva-redeme-enrolled": "false",
    "iva-cash-accounting-regime-enrolled": "false",
    "iva-voluntary-sii-enrolled": "false",
    "iva-hydrocarbon-deposit-advance-payment-deduction-entitled": "false",
    "enrollment-large-company": "false",
    "irpf-estimation-regime": "directa_normal",
}


def _drive_interactive(
    definition: FlowDefinition, intended: Mapping[str, str], *, mode: FlowMode, checks: FlowValidatorChecks
) -> FlowState:
    """Drive the engine page-by-page like an interactive frontend would.

    Walks the visible sequence from the top, committing each page's intended
    answer through :func:`answer` exactly as a live frontend commits an
    operator's keystrokes, re-reading the sequence after every commit so a
    gate-revealed page is picked up the moment it appears.
    """
    state = start_flow(definition, mode=mode)
    while True:
        target = next(
            (entry for entry in visible_sequence(definition, state) if entry.key not in state.answers),
            None,
        )
        if target is None:
            return state
        raw = intended.get(target.key, target.page.default or "")
        state = answer(definition, jump_to(definition, state, target.key), target.key, raw, checks=checks)
        state = next_page(definition, state, checks=checks)


@pytest.mark.parametrize(
    "canonical",
    [_INDIVIDUAL_CANONICAL, _LEGAL_ENTITY_CANONICAL],
    ids=["individual", "legal_entity"],
)
def test_scripted_and_interactive_walks_agree(canonical: dict[str, str], *, registry_setup_flow: WizardFlow) -> None:
    """The scripted driver and a page-by-page walk agree on answers and eligibility."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        definition = setup_flow_definition(registry_setup_flow, operation=_authority_operation_for_test)
        tokens, intended = project_scripted_answers(definition, canonical, mode=FlowMode.CREATE)

        scripted_state, scripted_projection = run_scripted_flow(
            definition,
            tokens,
            mode=FlowMode.CREATE,
            checks=FlowValidatorChecks.governed(authority=_authority_operation_for_test),
        )
        interactive_state = _drive_interactive(
            definition,
            intended,
            mode=FlowMode.CREATE,
            checks=FlowValidatorChecks.governed(authority=_authority_operation_for_test),
        )
        interactive_projection = review(
            definition, interactive_state, checks=FlowValidatorChecks.governed(authority=_authority_operation_for_test)
        )

        assert dict(scripted_state.answers) == dict(interactive_state.answers)
        assert scripted_projection.submit_eligible == interactive_projection.submit_eligible
        # A valid answer set submits from both drivers; a driver that silently
        # produced a half-answered state would flip this and fail.
        assert scripted_projection.submit_eligible is True
        # The gate-revealed page was actually walked, proving the parity is not
        # vacuous over an empty branch.
        gate_revealed = "activity" if canonical is _INDIVIDUAL_CANONICAL else "legal-entity-form"
        assert gate_revealed in scripted_state.answers


def test_scripted_walk_refuses_a_starved_required_page(*, registry_setup_flow: WizardFlow) -> None:
    """An empty queue that reaches a required page raises the underflow refusal."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        definition = setup_flow_definition(registry_setup_flow, operation=_authority_operation_for_test)

        with pytest.raises(FlowAnswerError) as caught:
            # ``tax-id`` is the first unconditionally-required page and carries no
            # default; the empty queue starves it once the optional openers blank.
            run_scripted_flow(
                definition,
                [],
                mode=FlowMode.CREATE,
                checks=FlowValidatorChecks.governed(authority=_authority_operation_for_test),
            )

        assert caught.value.translated_message == "application.flows.errors.scripted_queue_underflow"
        assert caught.value.context is not None
        assert caught.value.context["page_key"] == "tax-id"


def test_scripted_walk_refuses_trailing_unconsumed_tokens(*, registry_setup_flow: WizardFlow) -> None:
    """A queue longer than the visible sequence raises the overflow refusal."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        definition = setup_flow_definition(registry_setup_flow, operation=_authority_operation_for_test)
        tokens, _intended = project_scripted_answers(definition, _INDIVIDUAL_CANONICAL, mode=FlowMode.CREATE)

        with pytest.raises(FlowAnswerError) as caught:
            run_scripted_flow(
                definition,
                [*tokens, "orphan-token"],
                mode=FlowMode.CREATE,
                checks=FlowValidatorChecks.governed(authority=_authority_operation_for_test),
            )

        assert caught.value.translated_message == "application.flows.errors.scripted_queue_overflow"
        assert caught.value.context is not None
        assert caught.value.context["remaining_count"] == 1
        # Counts only — a canonical token can carry a secret and must never ride
        # in the diagnostic.
        assert "orphan-token" not in str(caught.value.context)
