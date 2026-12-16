"""Grounded tests for the Art. 82 LIRPF unidad-familiar flow validator.

The setup flow re-homes the Art. 82.1.2ª joint-taxation legal check as a
``familia`` section-exit cross-field validator. Every expected outcome here is
derived from the legal rule (Art. 82.1 LIRPF), never from the validator's own
output:

- Art. 82.1.1ª: a married couple not legally separated may opt for conjunta as
  a couple; children are optional.
- Art. 82.1.2ª: in legal-separation or no-marriage-bond cases the only conjunta
  path is the monoparental unit, which requires qualifying children. The
  no-marriage-bond trigger is registration-agnostic, so a de-facto couple
  (registered or not) is a monoparental-only situation exactly like soltero /
  separado-divorciado.

The tests exercise the domain modality helper, the registered validator closure
in isolation, the decorator that wires it onto the real projected setup
definition, and the live engine section-exit boundary (block then clear) — no
mocks; the real registry and engine fire.
"""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from cadrumo.application.wizard.models import WizardFlow
from cadrumo.application.wizard.tests.registry_setup_flow_support import registry_setup_flow as registry_setup_flow
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.situacion_familiar_catalogue import situacion_familiar_monoparental_required
from cadrumo.domain.contribuyente.renta_codes import SituacionFamiliar

from ....core.flows import CheckpointAvailability, CopyRefKind, FlowMode, FlowWidgetKind
from ...flows.definition import CopyRef, FlowDefinition, FlowPage, FlowSection
from ...flows.engine import SECTION_VERDICT_PREFIX, answer, next_page, start_flow
from ...flows.validators import FlowValidatorChecks, ValidationVerdict, resolve_cross_field_validator
from ...flows.wizard_projection import flow_definition_from_wizard_flow
from ..commands import SETUP_CHECKPOINT
from ..setup_legal_validators import (
    SETUP_UNIDAD_FAMILIAR_VALIDATOR_ID,
    attach_setup_legal_validators,
    validate_unidad_familiar_conjunta,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_JOINT = "2"
_INDIVIDUAL = "1"

_FAMILIA_SECTION_ID = "familia"
_TAXATION_TYPE_PAGE = "taxation-type"
_SITUACION_FAMILIAR_PAGE = "situacion-familiar"
_MINOR_CHILDREN_PAGE = "family-minor-children-in-unit"
_MONOPARENTAL_KEY = "wizard.setup.verifier.monoparental_requires_hijos_warning"


# ---------------------------------------------------------------------------
# Domain modality helper — grounded in Art. 82.1
# ---------------------------------------------------------------------------


def test_monoparental_required_is_registration_agnostic(authority_operation: PinnedAuthorityOperation) -> None:
    """Art. 82.1.2ª keys the monoparental modality on the absence of a marriage
    bond, so every non-married situation — including a de-facto couple whether
    or not it is registered — is monoparental-only; only CASADO opts as a
    couple (Art. 82.1.1ª)."""
    assert (
        situacion_familiar_monoparental_required(
            SituacionFamiliar.from_registry("casado"), authority=authority_operation
        )
        is False
    )
    for situacion in (
        SituacionFamiliar.from_registry("soltero"),
        SituacionFamiliar.from_registry("separado_divorciado"),
        SituacionFamiliar.from_registry("pareja_hecho_registrada"),
        SituacionFamiliar.from_registry("pareja_hecho_no_registrada"),
    ):
        assert situacion_familiar_monoparental_required(situacion, authority=authority_operation) is True, situacion


# ---------------------------------------------------------------------------
# Registered validator closure — grounded scenarios
# ---------------------------------------------------------------------------


def _verdicts(
    taxation: str, situacion: str, minor_children: str, *, authority: PinnedAuthorityOperation
) -> tuple[ValidationVerdict, ...]:
    return validate_unidad_familiar_conjunta(
        {
            _TAXATION_TYPE_PAGE: taxation,
            _SITUACION_FAMILIAR_PAGE: situacion,
            _MINOR_CHILDREN_PAGE: minor_children,
        },
        authority=authority,
    )


def _has_failure(verdicts: tuple[ValidationVerdict, ...]) -> bool:
    return any(not verdict.ok for verdict in verdicts)


def test_joint_non_married_without_children_fails(authority_operation: PinnedAuthorityOperation) -> None:
    """Art. 82.1.2ª: a joint declaration for a non-married situation with no
    minor children cannot form a unidad familiar — every such situation fails."""
    for situacion in (
        SituacionFamiliar.from_registry("soltero"),
        SituacionFamiliar.from_registry("separado_divorciado"),
        SituacionFamiliar.from_registry("pareja_hecho_registrada"),
        SituacionFamiliar.from_registry("pareja_hecho_no_registrada"),
    ):
        verdicts = _verdicts(_JOINT, situacion.value, "false", authority=authority_operation)
        assert _has_failure(verdicts), situacion
        failure = next(v for v in verdicts if not v.ok)
        assert failure.message_key == _MONOPARENTAL_KEY
        assert failure.context["check"] == "monoparental_requires_hijos"
        fields = failure.context["fields"]
        assert isinstance(fields, list)
        assert "situacion_familiar" in fields


def test_joint_non_married_with_children_passes(authority_operation: PinnedAuthorityOperation) -> None:
    """Art. 82.1.2ª is satisfied when the monoparental unit has qualifying
    children."""
    for situacion in (
        SituacionFamiliar.from_registry("soltero"),
        SituacionFamiliar.from_registry("pareja_hecho_no_registrada"),
    ):
        verdicts = _verdicts(_JOINT, situacion.value, "true", authority=authority_operation)
        assert not _has_failure(verdicts), situacion


def test_married_joint_passes_without_children(authority_operation: PinnedAuthorityOperation) -> None:
    """Art. 82.1.1ª: a married couple opts for conjunta as a couple; children
    are optional, so a childless married joint declaration must not fail."""
    verdicts = _verdicts(
        _JOINT, SituacionFamiliar.from_registry("casado").value, "false", authority=authority_operation
    )
    assert not _has_failure(verdicts)


def test_individual_taxation_never_fails(authority_operation: PinnedAuthorityOperation) -> None:
    """The rule scopes to joint declarations; an individual declaration with a
    childless non-married situation is out of scope and passes."""
    verdicts = _verdicts(
        _INDIVIDUAL, SituacionFamiliar.from_registry("soltero").value, "false", authority=authority_operation
    )
    assert not _has_failure(verdicts)


def test_blank_situacion_passes(authority_operation: PinnedAuthorityOperation) -> None:
    """An undeclared family situation cannot be assessed against Art. 82 and is
    not refused at the boundary."""
    assert not _has_failure(_verdicts(_JOINT, "", "false", authority=authority_operation))


def test_antitautology_children_flag_flips_the_verdict(authority_operation: PinnedAuthorityOperation) -> None:
    """A tautological check would return the same outcome regardless of the
    children fact; the monoparental rule must diverge on it."""
    without = _verdicts(
        _JOINT, SituacionFamiliar.from_registry("soltero").value, "false", authority=authority_operation
    )
    with_children = _verdicts(
        _JOINT, SituacionFamiliar.from_registry("soltero").value, "true", authority=authority_operation
    )
    assert _has_failure(without) and not _has_failure(with_children)


def test_verdict_context_carries_only_check_and_fields(authority_operation: PinnedAuthorityOperation) -> None:
    """The redacted verdict never leaks a raw answer — only the stable check
    token and code-identifier field names."""
    failure = next(
        v
        for v in _verdicts(
            _JOINT, SituacionFamiliar.from_registry("soltero").value, "false", authority=authority_operation
        )
        if not v.ok
    )
    assert set(failure.context) <= {"check", "fields"}


# ---------------------------------------------------------------------------
# Registration + real projected-definition wiring
# ---------------------------------------------------------------------------


def test_validator_is_registered_under_its_id(authority_operation: PinnedAuthorityOperation) -> None:
    resolved = resolve_cross_field_validator(SETUP_UNIDAD_FAMILIAR_VALIDATOR_ID)
    assert _has_failure(
        resolved({_TAXATION_TYPE_PAGE: _JOINT, _SITUACION_FAMILIAR_PAGE: "soltero"}, authority=authority_operation)
    )


def test_attach_wires_the_validator_onto_the_real_familia_section(*, registry_setup_flow: WizardFlow) -> None:
    """The decorator names the validator only on the real projected setup
    flow's familia section, leaving every other section untouched."""
    definition = attach_setup_legal_validators(
        flow_definition_from_wizard_flow(registry_setup_flow, checkpoint=dict(SETUP_CHECKPOINT)),
    )
    familia = next(section for section in definition.sections if section.id == _FAMILIA_SECTION_ID)
    assert SETUP_UNIDAD_FAMILIAR_VALIDATOR_ID in familia.exit_validator_ids
    for section in definition.sections:
        if section.id != _FAMILIA_SECTION_ID:
            assert SETUP_UNIDAD_FAMILIAR_VALIDATOR_ID not in section.exit_validator_ids


def test_attach_is_idempotent(*, registry_setup_flow: WizardFlow) -> None:
    once = attach_setup_legal_validators(
        flow_definition_from_wizard_flow(registry_setup_flow, checkpoint=dict(SETUP_CHECKPOINT)),
    )
    twice = attach_setup_legal_validators(once)
    familia = next(section for section in twice.sections if section.id == _FAMILIA_SECTION_ID)
    assert familia.exit_validator_ids.count(SETUP_UNIDAD_FAMILIAR_VALIDATOR_ID) == 1


# ---------------------------------------------------------------------------
# Live engine section-exit boundary — block then clear
# ---------------------------------------------------------------------------


def _copy(ref: str = "wizard.setup.familia.title") -> CopyRef:
    return CopyRef(kind=CopyRefKind.LOCALE_KEY, ref=ref)


def _text_page(page_id: str) -> FlowPage:
    return FlowPage(id=page_id, widget=FlowWidgetKind.TEXT, prompt=_copy(), answer_type=str, required=False)


class _Answers(BaseModel):
    """Trivial answers model; only its type identity is consumed by the engine."""


def _drive_definition() -> FlowDefinition:
    familia = FlowSection(
        id=_FAMILIA_SECTION_ID,
        title=_copy(),
        items=(
            _text_page(_TAXATION_TYPE_PAGE),
            _text_page(_SITUACION_FAMILIAR_PAGE),
            _text_page(_MINOR_CHILDREN_PAGE),
        ),
    )
    trailing = FlowSection(id="preferencias", title=_copy(), items=(_text_page("theme"),))
    definition = FlowDefinition(
        id="setup",
        title=_copy(),
        description=_copy(),
        sections=(familia, trailing),
        answers_model=_Answers,
        checkpoint={
            FlowMode.CREATE: CheckpointAvailability.AVAILABLE,
            FlowMode.MODIFY: CheckpointAvailability.UNAVAILABLE,
        },
    )
    return attach_setup_legal_validators(definition)


def test_engine_section_exit_blocks_monoparental_without_children_then_clears(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """Driving the real engine: leaving familia with a childless non-married
    joint declaration is blocked at the boundary (Art. 82.1.2ª); declaring
    children clears it and the cursor advances into the next section."""
    definition = _drive_definition()
    checks = FlowValidatorChecks.governed(authority=authority_operation)
    state = start_flow(definition, mode=FlowMode.CREATE)
    state = answer(definition, state, _TAXATION_TYPE_PAGE, _JOINT, checks=checks)
    state = next_page(definition, state, checks=checks)
    state = answer(
        definition, state, _SITUACION_FAMILIAR_PAGE, SituacionFamiliar.from_registry("soltero").value, checks=checks
    )
    state = next_page(definition, state, checks=checks)
    state = answer(definition, state, _MINOR_CHILDREN_PAGE, "false", checks=checks)

    blocked = next_page(definition, state, checks=checks)
    section_key = f"{SECTION_VERDICT_PREFIX}{_FAMILIA_SECTION_ID}"
    assert blocked.cursor == _MINOR_CHILDREN_PAGE
    assert section_key in blocked.verdicts

    fixed = answer(definition, blocked, _MINOR_CHILDREN_PAGE, "true", checks=checks)
    advanced = next_page(definition, fixed, checks=checks)
    assert advanced.cursor == "theme"
    assert section_key not in advanced.verdicts
