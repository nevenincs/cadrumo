"""An element's activity is offered from the activities the taxpayer profile declares."""

from __future__ import annotations

import pytest

from cadrumo.application.actividad_asset.profile_activities import declared_activities
from cadrumo.core.tipos_actividad import TipoActividad

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def test_one_declared_activity_is_the_only_one_offered() -> None:
    values = {"activities.0.tipo_actividad": "A05", "activities.0.epigrafe_iae": "751", "irpf.estimation_regime": "x"}

    assert declared_activities(values) == (TipoActividad.A05_PROFESIONALES,)


def test_several_activities_keep_their_row_order_and_repeat_none() -> None:
    values = {
        "activities.10.tipo_actividad": "A01",
        "activities.2.tipo_actividad": "A05",
        "activities.3.tipo_actividad": "A05",
    }

    assert declared_activities(values) == (
        TipoActividad.A05_PROFESIONALES,
        TipoActividad.A01_ARRENDADORES_BIENES_INMUEBLES,
    )


def test_a_row_without_a_known_tipo_offers_nothing_and_no_profile_offers_none() -> None:
    values = {
        "activities.0.epigrafe_iae": "751",
        "activities.1.tipo_actividad": "Z99",
        "activities.2.tipo_actividad": " ",
    }

    assert declared_activities(values) == ()
    assert declared_activities({}) == ()
    assert declared_activities(None) == ()
