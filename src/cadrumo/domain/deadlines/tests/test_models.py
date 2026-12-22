"""Unit tests for the strict pydantic v2 models in :mod:`cadrumo.domain.deadlines.models`.

Verifies the strictness invariants of
:class:`cadrumo.domain.deadlines.TaxpayerProfile` (extra fields,
immutability, strict bool/enum coercion), the date-ordering
invariants of :class:`cadrumo.domain.deadlines.ModeloDeadline`, and
that :class:`cadrumo.domain.deadlines.Schedule` survives a JSON round
trip.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from ....core.period import Period
from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.errors import RegistryValidationError
from ...calculations.registry.governed_fact_boundary import load_governed_model, load_governed_model_json
from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ..errors import ProfileError
from ..festivos import DeadlineHolidayCoverage
from ..models import (
    IVARegime,
    M303RegimeComposition,
    M303TaxTerritory,
    ModeloDeadline,
    ModeloEnrollment,
    ModeloIVAProfile,
    ObligationStatus,
    Schedule,
    TaxpayerProfile,
)
from ..profiles import taxpayer_profile_from_mapping

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]
_YEAR = filing_year_envelope().horizon
_P_YEAR_1T = Period.from_year_and_code(_YEAR, "1T")


def _profile() -> TaxpayerProfile:
    return TaxpayerProfile(
        tax_id="X0001500M",
        iva_regime=IVARegime("GENERAL"),
        has_employees=True,
        pays_professionals_with_retencion=False,
        art109_activity_income_withholding_ge_70pct=False,
        pays_rent_with_retencion=True,
        does_intracomunitario=False,
        third_party_transactions_above_347_threshold=False,
        bienes_extranjero_above_threshold=False,
    )


class TestTaxpayerProfile:
    """Strictness invariants for :class:`TaxpayerProfile`."""

    def test_extra_fields_rejected(self) -> None:
        with pytest.raises(ValidationError, match=r"Extra inputs are not permitted"):
            TaxpayerProfile.model_validate(
                {
                    "tax_id": "12345678Z",
                    "iva_regime": "GENERAL",
                    "has_employees": True,
                    "pays_professionals_with_retencion": False,
                    "art109_activity_income_withholding_ge_70pct": False,
                    "pays_rent_with_retencion": False,
                    "does_intracomunitario": False,
                    "third_party_transactions_above_347_threshold": False,
                    "bienes_extranjero_above_threshold": False,
                    "extra_field": "nope",
                },
            )

    def test_frozen(self) -> None:
        profile = _profile()
        with pytest.raises(ValidationError, match=r"frozen"):
            profile.tax_id = "Y9876543K"

    def test_strict_rejects_int_for_bool(self) -> None:
        with pytest.raises(ValidationError, match=r"valid boolean"):
            TaxpayerProfile.model_validate(
                {
                    "tax_id": "12345678Z",
                    "iva_regime": "GENERAL",
                    "has_employees": 1,
                    "pays_professionals_with_retencion": False,
                    "art109_activity_income_withholding_ge_70pct": False,
                    "pays_rent_with_retencion": False,
                    "does_intracomunitario": False,
                    "third_party_transactions_above_347_threshold": False,
                    "bienes_extranjero_above_threshold": False,
                },
            )

    def test_iva_regime_must_be_known(self, operation: PinnedAuthorityOperation) -> None:
        with pytest.raises(RegistryValidationError, match=r"IVA regime 'WHATEVER' is not declared"):
            load_governed_model(
                TaxpayerProfile,
                {
                    "tax_id": "12345678Z",
                    "iva_regime": "WHATEVER",
                    "has_employees": False,
                    "pays_professionals_with_retencion": False,
                    "art109_activity_income_withholding_ge_70pct": False,
                    "pays_rent_with_retencion": False,
                    "does_intracomunitario": False,
                    "third_party_transactions_above_347_threshold": False,
                    "bienes_extranjero_above_threshold": False,
                },
                authority=operation,
            )

    def test_modelo_iva_profile_keeps_an_unanswered_redeme_unanswered(self) -> None:
        block = ModeloIVAProfile.model_validate(
            {
                "tax_territory": M303TaxTerritory.from_registry("common_regime"),
                "regime_composition": M303RegimeComposition.from_registry("general"),
                "cash_accounting_regime_enrolled": False,
                "voluntary_sii_enrolled": False,
                "hydrocarbon_deposit_advance_payment_deduction_entitled": False,
            },
        )

        assert block.redeme_enrolled is None

    def test_the_filing_projection_refuses_an_unanswered_redeme(self, operation: PinnedAuthorityOperation) -> None:
        answered = {
            "tax.id": "12345678Z",
            "activity": "design",
            "tax_residence.jurisdiction_scope": "common_regime",
            "iva.regime": "GENERAL",
            "iva.m303_regime_composition": "general",
            "iva.redeme_enrolled": "false",
            "iva.cash_accounting_regime_enrolled": "false",
            "iva.voluntary_sii_enrolled": "false",
            "iva.hydrocarbon_deposit_advance_payment_deduction_entitled": "false",
        }
        values = {path: value for path, value in answered.items() if path != "iva.redeme_enrolled"}

        assert taxpayer_profile_from_mapping(answered, tax_id_default="12345678Z", authority=operation).iva is not None
        with pytest.raises(ProfileError, match=r"iva\.redeme_enrolled"):
            taxpayer_profile_from_mapping(values, tax_id_default="12345678Z", authority=operation)
        read = taxpayer_profile_from_mapping(
            values, tax_id_default="12345678Z", withhold_unanswered_iva_block=True, authority=operation
        )
        assert read.iva is not None
        assert read.iva.redeme_enrolled is None
        assert read.iva_block_unanswered_paths == ("iva.redeme_enrolled",)

    def test_mapping_projection_preserves_enrollment_and_schedule_facts(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        profile = taxpayer_profile_from_mapping(
            {
                "tax.id": "12345678Z",
                "activity": "design",
                "tax_residence.jurisdiction_scope": "common_regime",
                "iva.regime": "SIMPLIFICADO",
                "iva.m303_regime_composition": "simplified",
                "iva.redeme_enrolled": "false",
                "iva.cash_accounting_regime_enrolled": "false",
                "iva.voluntary_sii_enrolled": "false",
                "iva.hydrocarbon_deposit_advance_payment_deduction_entitled": "false",
                "has_employees": "true",
                "art109_activity_income_withholding_ge_70pct": "true",
                "pays_rent_with_retencion": "true",
                "does_intracomunitario": "true",
                "iva.roi_enrolled": "true",
                "iva.oss_enrolled": "false",
                "iva.group_member_enrolled": "true",
                "iva.group_dominant_entity_enrolled": "true",
                "iva.intracommunity_operations_exceed_50000_eur": "true",
                "enrollment.large_company": "true",
                "enrollment.public_administration_budget_gt_6000000": "false",
            },
            tax_id_default="00000000T",
            authority=operation,
        )

        assert profile.tax_id == "12345678Z"
        assert profile.iva_regime == IVARegime("SIMPLIFICADO")
        assert profile.has_employees is True
        assert profile.art109_activity_income_withholding_ge_70pct is True
        assert profile.pays_rent_with_retencion is True
        assert profile.does_intracomunitario is True
        assert profile.iva == ModeloIVAProfile(
            tax_territory=M303TaxTerritory.from_registry("common_regime"),
            regime_composition=M303RegimeComposition.from_registry("simplified"),
            roi_enrolled=True,
            oss_enrolled=False,
            group_member_enrolled=True,
            group_dominant_entity_enrolled=True,
            intracommunity_operations_exceed_50000_eur=True,
            redeme_enrolled=False,
            cash_accounting_regime_enrolled=False,
            voluntary_sii_enrolled=False,
            hydrocarbon_deposit_advance_payment_deduction_entitled=False,
        )
        assert profile.enrollment == ModeloEnrollment(large_company=True)


class TestModeloDeadline:
    """Window-order and field invariants for :class:`ModeloDeadline`."""

    def test_opens_after_closes_rejected(self) -> None:
        with pytest.raises(ValidationError, match=r"opens_on .* is after closes_on"):
            ModeloDeadline(
                modelo="303",
                period=_P_YEAR_1T,
                opens_on=date(_YEAR, 4, 21),
                closes_on=date(_YEAR, 4, 20),
                adjusted_closes_on=date(_YEAR, 4, 20),
                holiday_coverage=DeadlineHolidayCoverage.NATIONAL_ONLY,
                shift_reason="business_day",
                payment_cutoff_on=None,
                status=ObligationStatus.UPCOMING,
            )

    def test_payment_after_closes_rejected(self) -> None:
        with pytest.raises(ValidationError, match=r"payment_cutoff_on .* is after closes_on"):
            ModeloDeadline(
                modelo="303",
                period=_P_YEAR_1T,
                opens_on=date(_YEAR, 4, 1),
                closes_on=date(_YEAR, 4, 20),
                adjusted_closes_on=date(_YEAR, 4, 20),
                holiday_coverage=DeadlineHolidayCoverage.NATIONAL_ONLY,
                shift_reason="business_day",
                payment_cutoff_on=date(_YEAR, 4, 25),
                status=ObligationStatus.UPCOMING,
            )


class TestScheduleRoundTrip:
    """Pydantic v2 JSON round-trip preserves the full schedule shape."""

    def test_round_trip_equality(self, operation: PinnedAuthorityOperation) -> None:
        obligation = ModeloDeadline(
            modelo="303",
            period=_P_YEAR_1T,
            opens_on=date(_YEAR, 4, 1),
            closes_on=date(_YEAR, 4, 20),
            adjusted_closes_on=date(_YEAR, 4, 20),
            holiday_coverage=DeadlineHolidayCoverage.NATIONAL_ONLY,
            shift_reason="business_day",
            payment_cutoff_on=date(_YEAR, 4, 15),
            status=ObligationStatus.UPCOMING,
            boe_references=("BOE-Orden-IVA-autoliquidacion",),
        )
        schedule = Schedule(
            profile=_profile(),
            year=_YEAR,
            obligations=(obligation,),
            generated_at=datetime(_YEAR, 1, 1, 12, 0, 0, tzinfo=UTC),
        )
        payload = schedule.model_dump_json()
        restored = load_governed_model_json(Schedule, payload, authority=operation)
        assert restored == schedule
