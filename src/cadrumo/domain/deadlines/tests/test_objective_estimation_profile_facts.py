from __future__ import annotations

from decimal import Decimal

import pytest

from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.governed_fact_boundary import load_governed_model_json
from ..models import IrpfEstimationRegime, IVARegime, TaxpayerProfile
from ..profiles import taxpayer_profile_from_mapping

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]


def test_taxpayer_profile_projects_objective_estimation_exclusion_volumes(operation: PinnedAuthorityOperation) -> None:
    profile = taxpayer_profile_from_mapping(
        {
            "identity.tax_id": "X0001500M",
            "tax_residence.jurisdiction_scope": "common_regime",
            "iva.regime": "GENERAL",
            "iva.m303_regime_composition": "general",
            "iva.redeme_enrolled": "false",
            "iva.cash_accounting_regime_enrolled": "false",
            "iva.voluntary_sii_enrolled": "false",
            "iva.hydrocarbon_deposit_advance_payment_deduction_entitled": "false",
            "irpf.estimation_regime": "objetiva",
            "irpf.objective_estimation_prior_year_gross_income_eur": "250000.01",
            "irpf.objective_estimation_prior_year_invoice_gross_income_eur": "125000.01",
            "irpf.objective_estimation_prior_year_agri_livestock_forest_gross_eur": "250000.01",
            "irpf.objective_estimation_prior_year_purchases_eur": "250000.01",
        },
        tax_id_default="X0001500M",
        authority=operation,
    )

    assert profile.irpf_estimation_regime == IrpfEstimationRegime.from_registry("objetiva")
    assert profile.objective_estimation_prior_year_gross_income_eur == Decimal("250000.01")
    assert profile.objective_estimation_prior_year_invoice_gross_income_eur == Decimal("125000.01")
    assert profile.objective_estimation_prior_year_agri_livestock_forest_gross_eur == Decimal(
        "250000.01",
    )
    assert profile.objective_estimation_prior_year_purchases_eur == Decimal("250000.01")


def test_taxpayer_profile_round_trips_objective_estimation_exclusion_volumes(
    operation: PinnedAuthorityOperation,
) -> None:
    original = TaxpayerProfile(
        tax_id="X0001500M",
        iva_regime=IVARegime("GENERAL"),
        irpf_estimation_regime=IrpfEstimationRegime.from_registry("objetiva"),
        objective_estimation_prior_year_gross_income_eur=Decimal("250000.01"),
        objective_estimation_prior_year_invoice_gross_income_eur=Decimal("125000.01"),
        objective_estimation_prior_year_agri_livestock_forest_gross_eur=Decimal("250000.01"),
        objective_estimation_prior_year_purchases_eur=Decimal("250000.01"),
    )

    restored = load_governed_model_json(TaxpayerProfile, original.model_dump_json(), authority=operation)

    assert restored == original
    assert restored.objective_estimation_prior_year_gross_income_eur == Decimal("250000.01")
    assert restored.objective_estimation_prior_year_invoice_gross_income_eur == Decimal("125000.01")
    assert restored.objective_estimation_prior_year_agri_livestock_forest_gross_eur == Decimal(
        "250000.01",
    )
    assert restored.objective_estimation_prior_year_purchases_eur == Decimal("250000.01")
