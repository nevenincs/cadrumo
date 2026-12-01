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
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.user_profile.labels import profile_field_label_key
from ....domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from ...tests.workbench_generation_support import PROFILE_ID, Repository, plain_generation_door
from ..declarations_list_operation import (
    ModeloDeclarationsListProjectionV1,
    ModeloDeclarationsListRequest,
    project_declarations_list,
)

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


def _list(operation: PinnedAuthorityOperation, facts: dict[str, object]) -> ModeloDeclarationsListProjectionV1:
    record = create_user_profile_record(
        context=operation.profile_create_context(),
        profile_id=PROFILE_ID,
        setup_state=ProfileSetupState.COMPLETE,
        facts=tuple(UserProfileFact(path=path, value=value) for path, value in facts.items()),
    )
    door = plain_generation_door(operation, profile=cast(Any, Repository(record)))
    inputs = door.read_declaration_list_inputs()
    assert inputs.workspace is not None
    request = ModeloDeclarationsListRequest(profile_id=UUID(PROFILE_ID), output_language=OutputLanguage.EN)
    return project_declarations_list(request, inputs.workspace, inputs.calendar)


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
