"""The new-declaration choices name the answer an undecided modelo is waiting on.

Modelo 130 is the pago fraccionado of estimación directa and Modelo 131 that of
estimación objetiva (Orden EHA/672/2007 arts. 1 and 3). Estimación objetiva
applies to the activities its order lists unless the taxpayer renounces it
(LIRPF art. 31), so an unanswered method decides neither: both stay offered,
outside the modelos the list shows as the filer's, each naming the estimation
regime as the answer it needs. Read through the real capture door.
"""

from __future__ import annotations

from datetime import date
from typing import Any, cast
from uuid import UUID

import pytest

from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.deadlines.models import TaxpayerProfile
from ....domain.deadlines.plazo import resolve_filing_window
from ....domain.user_profile.labels import profile_field_label_key
from ....domain.user_profile.values import (
    ProfileSetupState,
    UserProfileFact,
    UserProfileRecord,
    create_user_profile_record,
)
from ...tests.workbench_generation_support import PROFILE_ID, Repository, plain_generation_door
from ...user_profile.projections import projection_for_taxpayer
from ..declaration_targets import registry_deadline
from ..declarations_list_operation import (
    ModeloDeclarationsListProjectionV1,
    ModeloDeclarationsListRequest,
    project_declarations_list,
)
from ..work_create_policy import taxpayer_work_create_applicability_refusal

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_FACTS: dict[str, object] = {
    "identity.tax_id": "12345678Z",
    "taxpayer_type.entity_type": "natural_person",
    "taxpayer_type.irpf_income_categories": "actividad_economica",
    "activities.description": "Servicios profesionales",
    "censo.activity_start_date": date(filing_year_envelope().floor, 1, 10).isoformat(),
    "iva.regime": "GENERAL",
    "iva.m303_regime_composition": "general",
    "iva.redeme_enrolled": False,
    "iva.sii_enrolled": False,
    "iva.cash_accounting_regime_enrolled": False,
    "iva.voluntary_sii_enrolled": False,
    "iva.hydrocarbon_deposit_advance_payment_deduction_entitled": False,
    "tax_residence.jurisdiction_scope": "common_regime",
    "tax_residence.autonomous_community": "madrid",
}


def _record(operation: PinnedAuthorityOperation, facts: dict[str, object]) -> UserProfileRecord:
    return create_user_profile_record(
        context=operation.profile_create_context(),
        profile_id=PROFILE_ID,
        setup_state=ProfileSetupState.COMPLETE,
        facts=tuple(UserProfileFact(path=path, value=value) for path, value in facts.items()),
    )


def _taxpayer(operation: PinnedAuthorityOperation, facts: dict[str, object]) -> TaxpayerProfile:
    return projection_for_taxpayer(_record(operation, facts), schema=operation.profile_schema(), authority=operation)


def _list(
    operation: PinnedAuthorityOperation,
    facts: dict[str, object],
    language: OutputLanguage = OutputLanguage.EN,
) -> ModeloDeclarationsListProjectionV1:
    door = plain_generation_door(operation, profile=cast(Any, Repository(_record(operation, facts))))
    inputs = door.read_declaration_list_inputs()
    assert inputs.workspace is not None
    request = ModeloDeclarationsListRequest(profile_id=UUID(PROFILE_ID), output_language=language)
    return project_declarations_list(
        request,
        inputs.workspace,
        inputs.calendar,
        dated_by_registry=lambda modelo, period: registry_deadline(modelo, period, operation=operation),
    )


def _regime_words() -> str:
    return tr(profile_field_label_key("irpf", "estimation_regime"), locale=OutputLanguage.EN.value)


def test_an_unanswered_regime_leaves_130_and_131_waiting_on_it(operation: PinnedAuthorityOperation) -> None:
    listed = _list(operation, _FACTS)

    for modelo in ("130", "131"):
        targets = [target for target in listed.creation_targets if target.modelo == modelo]
        assert targets, f"Modelo {modelo} is not offered at all"
        assert all(
            any(
                question.label == _regime_words() and question.next_step.path == "irpf.estimation_regime"
                for question in target.profile_requirements
            )
            for target in targets
        ), modelo
        assert all(target.profile_requirements_words for target in targets), modelo
        assert not any(target.expected for target in targets), modelo


def test_a_stated_regime_is_not_asked_again(operation: PinnedAuthorityOperation) -> None:
    listed = _list(operation, {**_FACTS, "irpf.estimation_regime": "directa_simplificada"})

    for modelo in ("130", "131"):
        targets = [target for target in listed.creation_targets if target.modelo == modelo]
        assert targets, f"Modelo {modelo} is not offered at all"
        assert not any(_regime_words() in target.profile_requirements for target in targets), modelo
    # The stated method excludes Modelo 131, which is then not the filer's.
    assert not any(target.expected for target in listed.creation_targets if target.modelo == "131")


def test_an_undecided_130_still_shows_when_each_quarter_closes(operation: PinnedAuthorityOperation) -> None:
    # Orden EHA/672/2007 art. 7: the first three quarters' pagos fraccionados are filed from the 1st to the 20th
    # of the month after the quarter (a closing day off work moves to the next business day). The calendar lists no
    # 130 while the method is unanswered, yet each quarter still closes then, so the dialog says that day, never
    # that the calendar covers other dates.
    listed = _list(operation, _FACTS)
    targets = [target for target in listed.creation_targets if target.modelo == "130"]
    assert targets, "Modelo 130 is not offered at all"

    for target in targets:
        period = Period.from_year_and_code(target.filing_year, target.period_code)
        window = resolve_filing_window("130", target.filing_year, period, authority=operation)
        assert window is not None, (target.filing_year, target.period_code)
        assert target.deadline == registry_deadline("130", period, operation=operation)
        assert target.deadline is not None and target.deadline >= window.closes_on
        assert target.deadline_text is not None and target.deadline_missing_words is None
        if target.period_code == "1T":
            # The 20th of April, or the business day it moves to.
            assert date(target.filing_year, 4, 20) <= window.closes_on < date(target.filing_year, 5, 1)


@pytest.mark.parametrize("language", tuple(OutputLanguage))
def test_a_modelo_the_regime_rules_out_is_shown_with_why(
    operation: PinnedAuthorityOperation, language: OutputLanguage
) -> None:
    # A directa filer does not present the Modelo 131 (Orden EHA/672/2007 art. 3); the list keeps it offered so
    # the filer reads why, in the creation gate's own words.
    listed = _list(operation, {**_FACTS, "irpf.estimation_regime": "directa_simplificada"}, language)

    ruled_out = [target for target in listed.creation_targets if target.modelo == "131"]
    assert ruled_out, "Modelo 131 is not offered at all"
    for target in ruled_out:
        refusal = taxpayer_work_create_applicability_refusal(
            "131",
            period=Period.from_year_and_code(target.filing_year, target.period_code),
            taxpayer=_taxpayer(operation, {**_FACTS, "irpf.estimation_regime": "directa_simplificada"}),
            operation=operation,
        )
        assert refusal is not None, target.filing_year
        assert target.not_applicable_words == tr(
            "workspace.declarations.list.new.not_applicable", locale=language.value, reason=refusal.reason
        )
    # The Modelo 130 the regime does select may be created.
    assert all(target.not_applicable_words is None for target in listed.creation_targets if target.modelo == "130")


def test_an_undecided_modelo_stays_creatable(operation: PinnedAuthorityOperation) -> None:
    listed = _list(operation, _FACTS)

    for modelo in ("130", "131"):
        targets = [target for target in listed.creation_targets if target.modelo == modelo]
        assert targets, f"Modelo {modelo} is not offered at all"
        assert all(target.not_applicable_words is None for target in targets), modelo
