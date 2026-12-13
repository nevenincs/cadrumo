"""Modelo 193 overview applicability for capital-income withholding payers."""

from __future__ import annotations

import pytest

from ....domain.calculations.registry.applicability import derive_modelo_applicability
from ....domain.calculations.registry.applicability_models import ApplicabilityVerdict
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import latest_period_end
from ....domain.contribuyente.entity_type import EntityType, LegalEntityForm
from ....domain.deadlines.models import IVARegime, TaxpayerProfile

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]


def test_modelo_193_tracks_modelo_123_capital_income_payer_fact() -> None:
    profile = TaxpayerProfile(
        tax_id="B00015016",
        entity_type=EntityType.from_registry("legal_entity"),
        legal_entity_form=LegalEntityForm.from_registry("sl"),
        iva_regime=IVARegime("GENERAL"),
        pays_capital_income_with_retencion=True,
    )

    with bundled_indexed_authority().operation() as operation:
        quarterly = derive_modelo_applicability(profile, "123", reference_date=latest_period_end(), operation=operation)
    with bundled_indexed_authority().operation() as operation:
        annual = derive_modelo_applicability(profile, "193", reference_date=latest_period_end(), operation=operation)

    assert quarterly.verdict is ApplicabilityVerdict.APPLICABLE
    assert annual.verdict is ApplicabilityVerdict.APPLICABLE
    assert annual.legal_refs == (
        "ley-35-2006:art-25",
        "ley-35-2006:art-99",
        "orden-eha-3377-2011:art-1",
        "rd-439-2007:art-108",
        "rd-439-2007:art-90",
        "ley-35-2006:art-101",
        "ley-58-2003:art-93",
    )


def test_modelo_193_is_incomplete_when_capital_income_payer_fact_is_undeclared() -> None:
    profile = TaxpayerProfile(
        tax_id="B00015016",
        entity_type=EntityType.from_registry("legal_entity"),
        legal_entity_form=LegalEntityForm.from_registry("sl"),
        iva_regime=IVARegime("GENERAL"),
    )

    with bundled_indexed_authority().operation() as operation:
        result = derive_modelo_applicability(profile, "193", reference_date=latest_period_end(), operation=operation)

    assert result.verdict is ApplicabilityVerdict.INCOMPLETE
