"""Explainer and format-hint content contract for the setup flow."""

from __future__ import annotations

import pytest

from cadrumo.application.wizard.models import WizardFlow
from cadrumo.application.wizard.tests.registry_setup_flow_support import registry_setup_flow as registry_setup_flow

from ....core.config import override_settings
from ....core.flows import CheckpointAvailability, FlowMode, FlowWidgetKind
from ....core.i18n.render import tr
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.calculations.registry.setup_profile_bindings import wizard_page_declarations
from ...flows.copy import assemble_page_copy
from ...flows.definition import FlowPage
from ...flows.engine import answer, start_flow
from ...flows.validators import FlowValidatorChecks
from ...flows.wizard_projection import flow_definition_from_wizard_flow
from ..format_hints import PAGE_FORMAT_HINTS, PAGE_WIDGET_KINDS, attach_format_hints

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_LOCALES = ("en", "es", "ca", "hu")


def _definition(*, registry_setup_flow: WizardFlow, authority: GovernedFactSource):
    return attach_format_hints(
        flow_definition_from_wizard_flow(
            registry_setup_flow,
            checkpoint={
                FlowMode.CREATE: CheckpointAvailability.UNAVAILABLE,
                FlowMode.MODIFY: CheckpointAvailability.UNAVAILABLE,
            },
        ),
        authority=authority,
    )


def test_every_declared_choice_description_resolves_in_all_locales(*, registry_setup_flow: WizardFlow) -> None:
    """A description ref that does not resolve would refuse loudly at render."""
    checked = 0
    for section in registry_setup_flow.sections:
        for question in section.questions:
            for choice in question.choices:
                if choice.description is None:
                    continue
                for locale in _LOCALES:
                    with override_settings(cadrumo_output_language=locale):
                        rendered = tr(str(choice.description))
                    assert rendered != str(choice.description), (choice.value, locale)
                    checked += 1
    assert checked >= 25 * len(_LOCALES)


def test_decision_pages_carry_choice_explainers(*, registry_setup_flow: WizardFlow) -> None:
    """The pick-consequence pages each explain every offered option."""
    fully_described = {
        "entity-type",
        "irpf-income-categories",
        "iva-regime",
        "irpf-estimation-regime",
        "fiscal-residency",
        "situacion-familiar",
        "taxpayer-disability-grade",
        "taxation-type",
    }
    for section in registry_setup_flow.sections:
        for question in section.questions:
            if question.id in fully_described:
                assert question.choices, question.id
                missing = [c.value for c in question.choices if c.description is None]
                assert not missing, (question.id, missing)


def test_format_hints_attach_to_exactly_the_mapped_pages(
    operation: PinnedAuthorityOperation, *, registry_setup_flow: WizardFlow
) -> None:
    definition = _definition(registry_setup_flow=registry_setup_flow, authority=operation)
    hinted: dict[str, str] = {}
    for section in definition.sections:
        for item in section.items:
            if isinstance(item, FlowPage) and item.format_hint is not None:
                hinted[item.id] = item.format_hint.ref
    declared = {
        page: fields["format_hint"]
        for page, fields in wizard_page_declarations(authority=operation).items()
        if "format_hint" in fields
    }
    assert hinted == dict(PAGE_FORMAT_HINTS) | declared


def test_widget_kinds_assigned_to_exactly_the_mapped_pages(
    operation: PinnedAuthorityOperation, *, registry_setup_flow: WizardFlow
) -> None:
    """DATE / DECIMAL land on exactly the mapped pages and nowhere else.

    The bridge never emits DATE or DECIMAL (the wizard widget set has no
    such members), so every shape-validated page in the decorated
    definition originates from :data:`PAGE_WIDGET_KINDS`.
    """
    definition = _definition(registry_setup_flow=registry_setup_flow, authority=operation)
    shape_widgets = {FlowWidgetKind.DATE, FlowWidgetKind.DECIMAL}
    assigned: dict[str, FlowWidgetKind] = {}
    for section in definition.sections:
        for item in section.items:
            if isinstance(item, FlowPage) and item.widget in shape_widgets:
                assigned[item.id] = item.widget
    declared = {
        page: FlowWidgetKind(fields["widget_kind"])
        for page, fields in wizard_page_declarations(authority=operation).items()
        if "widget_kind" in fields and FlowWidgetKind(fields["widget_kind"]) in shape_widgets
    }
    assert assigned == dict(PAGE_WIDGET_KINDS) | declared


def test_shape_widget_pages_stay_valid_non_choice_pages(
    operation: PinnedAuthorityOperation, *, registry_setup_flow: WizardFlow
) -> None:
    """Every overridden page keeps ``answer_type = str`` and no choices."""
    definition = _definition(registry_setup_flow=registry_setup_flow, authority=operation)
    overridden = {
        item.id: item
        for section in definition.sections
        for item in section.items
        if getattr(item, "id", "") in PAGE_WIDGET_KINDS
    }
    assert set(overridden) == set(PAGE_WIDGET_KINDS)
    for page_id, page in overridden.items():
        assert isinstance(page, FlowPage), page_id
        assert page.answer_type is str, page_id
        assert page.choices == (), page_id


def test_date_page_shape_validation_refuses_then_commits_through_the_engine(
    operation: PinnedAuthorityOperation, *, registry_setup_flow: WizardFlow
) -> None:
    """Drive a real DATE page: malformed refuses as a verdict, ISO commits."""
    definition = _definition(registry_setup_flow=registry_setup_flow, authority=operation)
    # The alta date is asked of a profile carrying on an activity.
    state = answer(
        definition,
        start_flow(definition, mode=FlowMode.CREATE),
        "entity-type",
        "legal_entity",
        checks=FlowValidatorChecks.governed(authority=operation),
    )

    rejected = answer(
        definition, state, "activity-start-date", "not-a-date", checks=FlowValidatorChecks.governed(authority=operation)
    )
    assert "activity-start-date" not in rejected.answers
    verdicts = rejected.verdicts["activity-start-date"]
    assert len(verdicts) == 1
    assert verdicts[0].ok is False
    assert verdicts[0].message_key == "flows.errors.invalid_date"

    committed = answer(
        definition, state, "activity-start-date", "2020-12-31", checks=FlowValidatorChecks.governed(authority=operation)
    )
    assert committed.answers["activity-start-date"] == "2020-12-31"
    assert "activity-start-date" not in committed.verdicts


def test_decimal_page_shape_validation_refuses_then_commits_through_the_engine(
    operation: PinnedAuthorityOperation, *, registry_setup_flow: WizardFlow
) -> None:
    """Drive a real DECIMAL page: non-numeric refuses as a verdict, Decimal commits."""
    definition = _definition(registry_setup_flow=registry_setup_flow, authority=operation)
    state = start_flow(definition, mode=FlowMode.CREATE)

    rejected = answer(
        definition,
        state,
        "incn-prior-12-months",
        "not-a-number",
        checks=FlowValidatorChecks.governed(authority=operation),
    )
    assert "incn-prior-12-months" not in rejected.answers
    verdicts = rejected.verdicts["incn-prior-12-months"]
    assert len(verdicts) == 1
    assert verdicts[0].ok is False
    assert verdicts[0].message_key == "flows.errors.invalid_decimal"

    committed = answer(
        definition, state, "incn-prior-12-months", "1234.56", checks=FlowValidatorChecks.governed(authority=operation)
    )
    assert committed.answers["incn-prior-12-months"] == "1234.56"
    assert "incn-prior-12-months" not in committed.verdicts


def test_tax_id_page_copy_carries_the_identity_hint_in_spanish(
    operation: PinnedAuthorityOperation, *, registry_setup_flow: WizardFlow
) -> None:
    definition = _definition(registry_setup_flow=registry_setup_flow, authority=operation)
    page = next(
        item for section in definition.sections for item in section.items if getattr(item, "id", "") == "tax-id"
    )
    assert isinstance(page, FlowPage)
    with override_settings(cadrumo_output_language="es"):
        copy = assemble_page_copy(page)
    assert copy.format_hint is not None and copy.format_hint, "tax-id page must carry a resolved format hint"
    assert "12345678Z" in copy.format_hint
