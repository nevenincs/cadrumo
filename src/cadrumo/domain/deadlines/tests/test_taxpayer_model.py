"""Roundtrip and anti-tautology tests for the three-axis taxpayer model.

Covers the entity-type, IRPF income-category, tax-regime, and
special-enrolment fields added to :class:`TaxpayerProfile`. Each new
typed field is populated with a non-default value, pushed through the
real pydantic JSON persistence cycle, and asserted equal with strict
model equality. The anti-tautology proofs delete or mutate a field in
the on-disk payload and assert the drift surfaces.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from ....core.aggregation import ThirdPartyDeclarationRole
from ....core.period import Period
from ...calculations.registry.applicability import derive_tax_route
from ...calculations.registry.applicability_routes import TaxRoute
from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.errors import RegistryValidationError
from ...calculations.registry.governed_fact_boundary import (
    load_governed_model,
    load_governed_model_json,
    validate_governed_model,
)
from ...calculations.registry.schema_base import DateAxis
from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ...calculations.registry.tests.published_authority import (
    PublishedGovernedFactSource,
    published_supported_filing_years,
)
from ...calculations.registry.third_party_declaration_roles import third_party_declaration_role_choices
from ...contribuyente.entity_type import EntityType, LegalEntityForm
from ...contribuyente.renta_codes import FiscalResidency
from ..errors import DeadlineValidationError
from ..fact_context import DeadlineFactResolutionContext
from ..models import (
    CrossPeriodGroupMemberRoster,
    IrpfEstimationRegime,
    IrpfIncomeCategory,
    IrpfSpecialRegime,
    IVARegime,
    M303RegimeComposition,
    M303TaxTerritory,
    ModeloIVAProfile,
    TaxpayerProfile,
    evaluate_multiple_pagadores_obligation,
    resolve_multiple_pagadores_reduced_limit,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]

_YEAR = filing_year_envelope().horizon
_ON = date(_YEAR, 12, 31)
_ELECTION_DATE = date(filing_year_envelope().floor, 1, 15)
"""The day an impatriado election starts: any date inside the envelope serves the window arithmetic."""


def _deadline_facts(filing_year: int) -> DeadlineFactResolutionContext:
    coordinate = date(filing_year, 12, 31)
    return DeadlineFactResolutionContext(PublishedGovernedFactSource(), coordinate, coordinate)


def _fully_populated_taxpayer() -> TaxpayerProfile:
    """A TaxpayerProfile with every taxpayer axis set to a non-default value.

    entity_type, legal_entity_form, irpf_income_categories,
    irpf_estimation_regime, iva_regime (REAGP, the new member), and the
    SII, REDEME, and IVA-group enrolment flags are all non-default so
    a save-drops-field / load-re-defaults-field regression surfaces as
    model inequality.
    """

    return TaxpayerProfile(
        tax_id="B00015016",
        entity_type=EntityType.from_registry("legal_entity"),
        declaration_roles=frozenset({ThirdPartyDeclarationRole.from_registry("third_party_fee_collector")}),
        legal_entity_form=LegalEntityForm.from_registry("cooperativa"),
        irpf_income_categories=frozenset(
            {
                IrpfIncomeCategory.from_registry("capital_inmobiliario"),
                IrpfIncomeCategory.from_registry("pension"),
                IrpfIncomeCategory.from_registry("trabajo"),
            },
        ),
        irpf_estimation_regime=IrpfEstimationRegime.from_registry("directa_simplificada"),
        iva_regime=IVARegime("REAGP"),
        iva=ModeloIVAProfile(
            tax_territory=M303TaxTerritory.from_registry("common_regime"),
            regime_composition=M303RegimeComposition.from_registry("general"),
            roi_enrolled=True,
            oss_enrolled=True,
            group_member_enrolled=True,
            group_dominant_entity_enrolled=True,
            sii_enrolled=True,
            redeme_enrolled=True,
            intracommunity_operations_exceed_50000_eur=True,
            cash_accounting_regime_enrolled=False,
            voluntary_sii_enrolled=False,
            hydrocarbon_deposit_advance_payment_deduction_entitled=False,
        ),
        cross_period_group_member_rosters=(
            CrossPeriodGroupMemberRoster(
                source_modelo="322",
                filing_year=_YEAR,
                period=Period.from_year_and_code(_YEAR, "12"),
                member_nifs=("B00010082", "A00010009"),
            ),
        ),
    )


class TestTaxpayerModelRoundTrip:
    """The new typed axes survive a strict pydantic JSON roundtrip."""

    def test_every_new_axis_round_trips_with_strict_equality(self, operation: PinnedAuthorityOperation) -> None:
        original = _fully_populated_taxpayer()
        restored = load_governed_model_json(TaxpayerProfile, original.model_dump_json(), authority=operation)
        assert restored == original
        # Spot-check each axis explicitly so a regression names the axis.
        assert restored.entity_type == EntityType.from_registry("legal_entity")
        assert restored.declaration_roles == frozenset(
            {ThirdPartyDeclarationRole.from_registry("third_party_fee_collector")}
        )
        assert restored.legal_entity_form == LegalEntityForm.from_registry("cooperativa")
        assert restored.irpf_income_categories == frozenset(
            {
                IrpfIncomeCategory.from_registry("capital_inmobiliario"),
                IrpfIncomeCategory.from_registry("pension"),
                IrpfIncomeCategory.from_registry("trabajo"),
            },
        )
        assert restored.irpf_estimation_regime == IrpfEstimationRegime.from_registry("directa_simplificada")
        assert restored.iva_regime == IVARegime("REAGP")
        iva = restored.iva
        assert iva is not None
        assert iva.group_member_enrolled is True
        assert iva.group_dominant_entity_enrolled is True
        assert iva.sii_enrolled is True
        assert iva.redeme_enrolled is True
        assert restored.cross_period_group_member_rosters == (
            CrossPeriodGroupMemberRoster(
                source_modelo="322",
                filing_year=_YEAR,
                period=Period.from_year_and_code(_YEAR, "12"),
                member_nifs=("A00010009", "B00010082"),
            ),
        )

    def test_objetiva_regime_round_trips_as_structured_axis(self, operation: PinnedAuthorityOperation) -> None:
        """An OBJETIVA regime survives without a derived boolean side channel."""

        original = TaxpayerProfile(
            tax_id="X0001500M",
            iva_regime=IVARegime("SIMPLIFICADO"),
            irpf_estimation_regime=IrpfEstimationRegime.from_registry("objetiva"),
        )
        restored = load_governed_model_json(TaxpayerProfile, original.model_dump_json(), authority=operation)
        assert restored == original
        assert restored.irpf_estimation_regime == IrpfEstimationRegime.from_registry("objetiva")


class TestObjectiveEstimationRegimeAxis:
    """Objective estimation is represented by the structured regime axis only."""

    def test_objetiva_regime_is_the_current_objective_estimation_signal(self) -> None:
        profile = TaxpayerProfile(
            tax_id="X0001500M",
            iva_regime=IVARegime("GENERAL"),
            irpf_estimation_regime=IrpfEstimationRegime.from_registry("objetiva"),
        )
        assert profile.irpf_estimation_regime == IrpfEstimationRegime.from_registry("objetiva")

    def test_directa_regime_is_not_objective_estimation(self) -> None:
        profile = TaxpayerProfile(
            tax_id="X0001500M",
            iva_regime=IVARegime("GENERAL"),
            irpf_estimation_regime=IrpfEstimationRegime.from_registry("directa_normal"),
        )
        assert profile.irpf_estimation_regime == IrpfEstimationRegime.from_registry("directa_normal")

    def test_old_objective_estimation_boolean_is_rejected(self) -> None:
        """The retired objective-estimation boolean is no longer a profile input."""

        with pytest.raises(ValidationError, match=r"uses_objective_estimation_irpf"):
            TaxpayerProfile.model_validate(
                {
                    "tax_id": "X0001500M",
                    "iva_regime": IVARegime("GENERAL"),
                    "uses_objective_estimation_irpf": True,
                },
            )


class TestTaxpayerModelAntiTautology:
    """Mutating or dropping a new field in the payload surfaces on reload."""

    def test_dropped_enrolment_field_re_reads_as_unanswered_and_surfaces_inequality(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        """Deleting sii_enrolled from the payload makes the reload differ.

        If this test passed with the field deleted, the roundtrip would
        be tautological — a save-drops-field regression would be
        invisible.
        """

        original = _fully_populated_taxpayer()
        payload = json.loads(original.model_dump_json())
        del payload["iva"]["sii_enrolled"]
        reloaded = load_governed_model_json(TaxpayerProfile, json.dumps(payload), authority=operation)
        # The enrolment is three-state, so the dropped field re-reads as
        # unanswered rather than as the taxpayer's own no.
        iva = reloaded.iva
        assert iva is not None
        assert iva.sii_enrolled is None
        # Strict equality therefore breaks — the proof the roundtrip bites.
        assert reloaded != original

    def test_mutated_income_category_surfaces_inequality(self, operation: PinnedAuthorityOperation) -> None:
        """Swapping an income-category token in the payload breaks equality."""

        original = _fully_populated_taxpayer()
        payload = json.loads(original.model_dump_json())
        payload["irpf_income_categories"] = [IrpfIncomeCategory.from_registry("actividad_economica").value]
        reloaded = load_governed_model_json(TaxpayerProfile, json.dumps(payload), authority=operation)
        assert reloaded.irpf_income_categories != original.irpf_income_categories
        assert reloaded != original

    def test_unknown_income_category_token_is_rejected(self) -> None:
        """An income-category token outside the closed set is rejected."""

        original = _fully_populated_taxpayer()
        payload = json.loads(original.model_dump_json())
        payload["irpf_income_categories"] = ["not_a_real_category"]
        with pytest.raises(ValidationError):
            TaxpayerProfile.model_validate_json(json.dumps(payload))

    def test_unknown_entity_type_token_is_rejected(self) -> None:
        """An entity-type token outside the closed set is rejected."""

        original = _fully_populated_taxpayer()
        payload = json.loads(original.model_dump_json())
        payload["entity_type"] = "alien_lifeform"
        with pytest.raises(ValidationError):
            TaxpayerProfile.model_validate_json(json.dumps(payload))


class TestImpatriado:
    """SCHEMA-001: IMPATRIADO requires special_regime_start_date."""

    def test_impatriado_without_start_date_is_rejected(self, operation: PinnedAuthorityOperation) -> None:
        """Validating IMPATRIADO without a start date raises DeadlineValidationError.

        This enforces the Art. 93 / RIRPF Art. 116 requirement that the
        election date is known so beckham_window_active can compute the
        6-year expiry. A missing date must surface at governed-fact validation,
        not silently default.
        """

        with pytest.raises(DeadlineValidationError, match=r"special_regime_start_date is required"):
            validate_governed_model(
                TaxpayerProfile(
                    tax_id="X0001500M",
                    entity_type=EntityType.from_registry("natural_person"),
                    iva_regime=IVARegime("GENERAL"),
                    irpf_special_regime=IrpfSpecialRegime.from_registry("impatriado"),
                    # special_regime_start_date intentionally omitted
                ),
                authority=operation,
            )

    def test_impatriado_with_start_date_is_accepted(self) -> None:
        """IMPATRIADO with a start date is a valid profile."""

        profile = TaxpayerProfile(
            tax_id="X0001500M",
            entity_type=EntityType.from_registry("natural_person"),
            iva_regime=IVARegime("GENERAL"),
            irpf_special_regime=IrpfSpecialRegime.from_registry("impatriado"),
            special_regime_start_date=_ELECTION_DATE,
        )
        assert profile.irpf_special_regime == IrpfSpecialRegime.from_registry("impatriado")
        assert profile.special_regime_start_date == _ELECTION_DATE

    def test_general_regime_without_start_date_is_accepted(self) -> None:
        """General-regime profile with no start date is fine — the validator
        only fires for IMPATRIADO."""

        profile = TaxpayerProfile(
            tax_id="X0001500M",
            iva_regime=IVARegime("GENERAL"),
            irpf_special_regime=IrpfSpecialRegime.from_registry("general"),
        )
        assert profile.special_regime_start_date is None

    def test_none_regime_without_start_date_is_accepted(self) -> None:
        """A profile with no special-regime declaration accepts no start date."""

        profile = TaxpayerProfile(
            tax_id="X0001500M",
            iva_regime=IVARegime("GENERAL"),
        )
        assert profile.irpf_special_regime is None
        assert profile.special_regime_start_date is None

    def test_impatriado_roundtrip_preserves_start_date(self, operation: PinnedAuthorityOperation) -> None:
        """IMPATRIADO + start_date survive the pydantic dict cycle unchanged.

        The non-default election date (2023-01-15) ensures a
        save-drops-field / load-re-defaults-field regression surfaces as
        strict inequality rather than passing silently.

        Dict roundtrip (model_dump / load_governed_model) preserves Python date
        objects; JSON roundtrip is unsuitable because strict=True rejects
        ISO strings for date fields.
        """

        original = TaxpayerProfile(
            tax_id="X0001500M",
            entity_type=EntityType.from_registry("natural_person"),
            iva_regime=IVARegime("GENERAL"),
            irpf_special_regime=IrpfSpecialRegime.from_registry("impatriado"),
            special_regime_start_date=_ELECTION_DATE,
        )
        restored = load_governed_model(TaxpayerProfile, original.model_dump(), authority=operation)
        assert restored == original

    def test_anti_tautology_dropping_start_date_breaks_equality(self, operation: PinnedAuthorityOperation) -> None:
        """Dropping special_regime_start_date from the dict payload raises
        a validation error — confirming the roundtrip gate is functional.

        SCHEMA-001 validator fires and rejects the reload with IMPATRIADO
        but no start_date, which is the exact regression the guard prevents.
        """

        original = TaxpayerProfile(
            tax_id="X0001500M",
            entity_type=EntityType.from_registry("natural_person"),
            iva_regime=IVARegime("GENERAL"),
            irpf_special_regime=IrpfSpecialRegime.from_registry("impatriado"),
            special_regime_start_date=_ELECTION_DATE,
        )
        payload = original.model_dump()
        del payload["special_regime_start_date"]
        # SCHEMA-001 validator rejects IMPATRIADO without start_date.
        with pytest.raises(DeadlineValidationError, match=r"special_regime_start_date is required"):
            load_governed_model(TaxpayerProfile, payload, authority=operation)


class TestBeckhamWindow:
    """WINDOW-001: beckham_window_active oracle tests (RIRPF Art. 116.1).

    Window = start_date.year <= today.year <= start_date.year + 5.
    The election year opens a six-year window, inclusive; the seventh year is expired.
    """

    def _impatriado(self) -> TaxpayerProfile:
        return TaxpayerProfile(
            tax_id="X0001500M",
            entity_type=EntityType.from_registry("natural_person"),
            iva_regime=IVARegime("GENERAL"),
            irpf_special_regime=IrpfSpecialRegime.from_registry("impatriado"),
            special_regime_start_date=_ELECTION_DATE,
        )

    def test_impatriado_window_boundaries(self, operation: PinnedAuthorityOperation) -> None:
        cases = (
            (date(_ELECTION_DATE.year, 6, 1), True),
            (date(_ELECTION_DATE.year + 4, 12, 31), True),
            (date(_ELECTION_DATE.year + 5, 12, 31), True),
            (date(_ELECTION_DATE.year + 6, 1, 1), False),
            (date(_ELECTION_DATE.year - 1, 12, 31), False),
        )
        profile = self._impatriado()
        for today, expected in cases:
            assert profile.beckham_window_active(today, authority=operation) is expected, today

    def test_general_regime_profile_is_always_outside_window(self, operation: PinnedAuthorityOperation) -> None:
        from datetime import date

        profile = TaxpayerProfile(
            tax_id="X0001500M",
            iva_regime=IVARegime("GENERAL"),
            irpf_special_regime=IrpfSpecialRegime.from_registry("general"),
        )
        assert profile.beckham_window_active(date(_YEAR, 5, 27), authority=operation) is False

    def test_profile_without_special_regime_is_always_outside_window(self, operation: PinnedAuthorityOperation) -> None:
        from datetime import date

        profile = TaxpayerProfile(tax_id="X0001500M", iva_regime=IVARegime("GENERAL"))
        assert profile.beckham_window_active(date(_YEAR, 5, 27), authority=operation) is False


class TestNonResidentAxis:
    """IRNR-001: fiscal_residency / country_of_fiscal_residence axis.

    TRLIRNR RDLeg 5/2004 Art. 2 defines non-residency; this class asserts
    the validator, the dated ue_eee_status_on reading, and the roundtrip contract.
    """

    def test_non_resident_without_country_is_rejected(self, operation: PinnedAuthorityOperation) -> None:
        with pytest.raises(DeadlineValidationError, match=r"country_of_fiscal_residence is required"):
            validate_governed_model(
                TaxpayerProfile(
                    tax_id="X0001500M",
                    iva_regime=IVARegime("GENERAL"),
                    fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
                    country_of_fiscal_residence=None,
                ),
                authority=operation,
            )

    def test_non_resident_with_country_is_accepted(self) -> None:
        # GB is post-Brexit non-EU/EEA; representante fiscal required.
        profile = TaxpayerProfile(
            tax_id="X0001500M",
            iva_regime=IVARegime("GENERAL"),
            fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
            country_of_fiscal_residence="GB",
            representante_fiscal_nif="12345678Z",
            representante_fiscal_nombre="Test Representative",
        )
        assert profile.fiscal_residency == FiscalResidency.from_registry("non_resident_irnr")
        assert profile.country_of_fiscal_residence == "GB"

    def test_ue_eee_status_true_for_eu_member(self, operation: PinnedAuthorityOperation) -> None:
        profile = TaxpayerProfile(
            tax_id="X0001500M",
            iva_regime=IVARegime("GENERAL"),
            fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
            country_of_fiscal_residence="FR",
        )
        assert profile.ue_eee_status_on(_ON, authority=operation) is True

    def test_ue_eee_status_false_for_gb_post_brexit(self, operation: PinnedAuthorityOperation) -> None:
        # GB left the EU/EEA on 2020-12-31; representante is required.
        profile = TaxpayerProfile(
            tax_id="X0001500M",
            iva_regime=IVARegime("GENERAL"),
            fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
            country_of_fiscal_residence="GB",
            representante_fiscal_nif="12345678Z",
            representante_fiscal_nombre="Test Representative",
        )
        assert profile.ue_eee_status_on(_ON, authority=operation) is False

    def test_ue_eee_status_false_when_country_none(self, operation: PinnedAuthorityOperation) -> None:
        profile = TaxpayerProfile(tax_id="12345678Z", iva_regime=IVARegime("GENERAL"))
        assert profile.ue_eee_status_on(_ON, authority=operation) is False

    def test_non_resident_roundtrip_preserves_fiscal_residency_and_country(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        original = TaxpayerProfile(
            tax_id="X0001500M",
            iva_regime=IVARegime("GENERAL"),
            fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
            country_of_fiscal_residence="DE",
        )
        restored = load_governed_model_json(TaxpayerProfile, original.model_dump_json(), authority=operation)
        assert restored == original

    def test_anti_tautology_dropping_country_breaks_when_non_resident(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        # Verify the anti-tautology contract: removing country_of_fiscal_residence
        # from a NON_RESIDENT_IRNR payload must surface as a DeadlineValidationError.
        original = TaxpayerProfile(
            tax_id="X0001500M",
            iva_regime=IVARegime("GENERAL"),
            fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
            country_of_fiscal_residence="IT",
        )
        payload = json.loads(original.model_dump_json())
        del payload["country_of_fiscal_residence"]
        with pytest.raises(DeadlineValidationError, match=r"country_of_fiscal_residence is required"):
            load_governed_model_json(TaxpayerProfile, json.dumps(payload), authority=operation)


class TestRepresentanteFiscalAxis:
    """IRNR-002: representante_fiscal_nif / representante_fiscal_nombre axis.

    Art. 47 LGT + Art. 10 TRLIRNR RDLeg 5/2004: non-EU/EEA non-residents
    must appoint a fiscal representative in Spain. This class asserts the
    validator, the roundtrip contract, and the anti-tautology proof.
    """

    def test_non_eu_non_resident_without_representante_is_rejected(self, operation: PinnedAuthorityOperation) -> None:
        # GB is outside EU/EEA post-Brexit; representative required.
        with pytest.raises(
            DeadlineValidationError, match=r"representante_fiscal_nif and representante_fiscal_nombre required"
        ):
            validate_governed_model(
                TaxpayerProfile(
                    tax_id="X0001500M",
                    iva_regime=IVARegime("GENERAL"),
                    fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
                    country_of_fiscal_residence="GB",
                    representante_fiscal_nif=None,
                    representante_fiscal_nombre=None,
                ),
                authority=operation,
            )

    def test_non_eu_non_resident_with_partial_representante_is_rejected(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        with pytest.raises(DeadlineValidationError, match=r"representante_fiscal_nombre required"):
            validate_governed_model(
                TaxpayerProfile(
                    tax_id="X0001500M",
                    iva_regime=IVARegime("GENERAL"),
                    fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
                    country_of_fiscal_residence="GB",
                    representante_fiscal_nif="12345678Z",
                    representante_fiscal_nombre=None,
                ),
                authority=operation,
            )

    def test_non_eu_non_resident_with_full_representante_is_accepted(self) -> None:
        profile = TaxpayerProfile(
            tax_id="X0001500M",
            iva_regime=IVARegime("GENERAL"),
            fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
            country_of_fiscal_residence="GB",
            representante_fiscal_nif="12345678Z",
            representante_fiscal_nombre="John Smith",
        )
        assert profile.representante_fiscal_nif == "12345678Z"
        assert profile.representante_fiscal_nombre == "John Smith"

    def test_eu_non_resident_does_not_require_representante(self) -> None:
        # FR is EU — representative not required.
        profile = TaxpayerProfile(
            tax_id="X0001500M",
            iva_regime=IVARegime("GENERAL"),
            fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
            country_of_fiscal_residence="FR",
        )
        assert profile.representante_fiscal_nif is None
        assert profile.representante_fiscal_nombre is None

    def test_resident_irpf_does_not_require_representante(self) -> None:
        profile = TaxpayerProfile(tax_id="12345678Z", iva_regime=IVARegime("GENERAL"))
        assert profile.representante_fiscal_nif is None
        assert profile.representante_fiscal_nombre is None

    def test_representante_roundtrip_preserves_fields(self, operation: PinnedAuthorityOperation) -> None:
        original = TaxpayerProfile(
            tax_id="X0001500M",
            iva_regime=IVARegime("GENERAL"),
            fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
            country_of_fiscal_residence="US",
            representante_fiscal_nif="87654321A",
            representante_fiscal_nombre="Jane Doe",
        )
        restored = load_governed_model_json(TaxpayerProfile, original.model_dump_json(), authority=operation)
        assert restored == original

    def test_anti_tautology_dropping_representante_nif_breaks_non_eu_non_resident(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        original = TaxpayerProfile(
            tax_id="X0001500M",
            iva_regime=IVARegime("GENERAL"),
            fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
            country_of_fiscal_residence="US",
            representante_fiscal_nif="87654321A",
            representante_fiscal_nombre="Jane Doe",
        )
        payload = json.loads(original.model_dump_json())
        del payload["representante_fiscal_nif"]
        with pytest.raises(DeadlineValidationError, match=r"representante_fiscal_nif"):
            load_governed_model_json(TaxpayerProfile, json.dumps(payload), authority=operation)


class TestMultiplePagadoresObligation:
    """Art. 96.3 LIRPF filing obligation: >= 2 pagadores AND secondary income > 1500.

    Expected values derive from Art. 96.3 Ley 35/2006 (LIRPF) which establishes
    the 1,500 EUR threshold for secondary pagador income that triggers mandatory
    Modelo 100 filing.  No threshold values are hand-invented here.
    """

    def test_multiple_pagadores_threshold_cases(self) -> None:
        cases = (
            (1, Decimal("18000"), False),
            (2, Decimal("1600"), True),
            (3, Decimal("1600"), True),
            (2, Decimal("1500"), False),
            (2, Decimal("1500.01"), True),
            (2, Decimal("1499"), False),
            (None, Decimal("2000"), False),
            (2, None, False),
            (None, None, False),
        )
        for pagadores_count, secondary_income, expected in cases:
            assert (
                evaluate_multiple_pagadores_obligation(
                    pagadores_count,
                    secondary_income,
                    None,
                    filing_year=_YEAR,
                    facts=_deadline_facts(_YEAR),
                )
                is expected
            ), (
                pagadores_count,
                secondary_income,
            )


class TestMultiplePagadoresReducedLimitSchedule:
    """Art. 96.3 LIRPF per-year reduced work-income exemption limit.

    Expected values derive from the dated statutory schedule, not hand
    computation: 14.000 EUR base (Art. 96.3 LIRPF, post-Ley 26/2014),
    raised to 15.000 EUR for 2023 (Ley 31/2022 PGE-2023, BOE-A-2022-22128)
    and to 15.876 EUR for 2024 onward (RD-Ley 4/2024, BOE-A-2024-13066;
    confirmed by the bundled consolidated LIRPF art-96 corpus, "15.876
    euros").
    """

    def test_reduced_limit_schedule(self) -> None:
        cases = (
            (2022, Decimal("14000")),
            (2023, Decimal("15000")),
            (2024, Decimal("15876")),
            (2025, Decimal("15876")),
        )
        for year, expected in cases:
            assert resolve_multiple_pagadores_reduced_limit(year, facts=_deadline_facts(year)) == expected, year

    def test_reduced_limit_below_the_floor_resolves(self) -> None:
        support = published_supported_filing_years()
        assert support is not None
        filing_year = support.floor - 1
        assert resolve_multiple_pagadores_reduced_limit(filing_year, facts=_deadline_facts(filing_year)) > 0

    def test_reduced_limit_fails_closed_past_the_published_mapping(self) -> None:
        support = published_supported_filing_years()
        assert support is not None
        filing_year = support.horizon + 1
        with pytest.raises(RegistryValidationError, match=f"has no entry for {filing_year}"):
            resolve_multiple_pagadores_reduced_limit(filing_year, facts=_deadline_facts(filing_year))

    def test_reduced_limit_resolution_retains_mapping_provenance(self) -> None:
        resolved = _deadline_facts(_YEAR).resolved_mapping("lirpf-work-income-multiple-pagadores-reduced-limit")
        assert resolved.date_axis is DateAxis.FILING_PERIOD
        assert resolved.effective_date == date(_YEAR, 12, 31)
        assert resolved.legal_refs == ("ley-35-2006:art-96",)
        assert resolved.source_refs


class TestMultiplePagadoresObligationWithTotalIncome:
    """Art. 96.2.a)/96.3 LIRPF obligation: total income vs the applicable limit.

    The multiple-pagadores situation never obliges a filing by itself — it
    lowers the work-income exemption limit from the general 22.000 EUR to the
    per-year reduced limit. The obligation arises only when total work income
    exceeds the applicable reduced limit. Expected limits derive from the dated
    statutory schedule (see TestMultiplePagadoresReducedLimitSchedule); no
    threshold is hand-invented.
    """

    def test_total_income_obligation_cases(self) -> None:
        cases = (
            (2, Decimal("1600"), Decimal("18000"), 2024, True),
            (2, Decimal("1600"), Decimal("10000"), 2024, False),
            (2, Decimal("1600"), Decimal("16000"), 2024, True),
            (2, Decimal("1600"), Decimal("15500"), 2023, True),
            (2, Decimal("1600"), Decimal("15500"), 2024, False),
            (1, Decimal("0"), Decimal("18000"), 2024, False),
            (2, Decimal("1500"), Decimal("18000"), 2024, False),
            (2, Decimal("1600"), None, 2024, True),
        )
        for pagadores_count, secondary_income, total_income, year, expected in cases:
            assert (
                evaluate_multiple_pagadores_obligation(
                    pagadores_count,
                    secondary_income,
                    total_income,
                    filing_year=year,
                    facts=_deadline_facts(year),
                )
                is expected
            ), (
                pagadores_count,
                secondary_income,
                total_income,
                year,
            )


class TestThirdPartyDeclarationRoleOrthogonality:
    """`ThirdPartyDeclarationRole` must never change the tax-selection consequence.

    `EntityType` selects the tax route (see :func:`derive_tax_route`); a
    Modelo 347 filer-role membership is a SEPARATE, coexisting fact. The
    proof is not merely that the two fields hold independent values -- it is
    that the actual tax-route DERIVATION a real consumer runs is unchanged
    by every possible role membership, singly and combined.
    """

    def test_every_role_combination_leaves_the_legal_entity_tax_route_unchanged(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        baseline = TaxpayerProfile(
            tax_id="B00015016",
            entity_type=EntityType.from_registry("legal_entity"),
            iva_regime=IVARegime("GENERAL"),
        )
        assert derive_tax_route(baseline, authority=operation) is TaxRoute.IMPUESTO_SOCIEDADES

        role_choices = third_party_declaration_role_choices(effective_date=date(_YEAR, 12, 31), authority=operation)
        all_roles = frozenset(role_choices)
        for role in (*role_choices, None):
            roles = all_roles if role is None else frozenset({role})
            colegio_profesional = TaxpayerProfile(
                tax_id="B00015016",
                entity_type=EntityType.from_registry("legal_entity"),
                iva_regime=IVARegime("GENERAL"),
                declaration_roles=roles,
            )
            assert derive_tax_route(colegio_profesional, authority=operation) is TaxRoute.IMPUESTO_SOCIEDADES
            assert colegio_profesional.entity_type == EntityType.from_registry("legal_entity")

    def test_every_role_combination_leaves_the_natural_person_tax_route_unchanged(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        """The same proof for IRPF, so the axis is orthogonal on both routes it could distort."""
        role_choices = third_party_declaration_role_choices(effective_date=date(_YEAR, 12, 31), authority=operation)
        all_roles = frozenset(role_choices)
        for role in (*role_choices, None):
            roles = all_roles if role is None else frozenset({role})
            profile = TaxpayerProfile(
                tax_id="12345678Z",
                entity_type=EntityType.from_registry("natural_person"),
                iva_regime=IVARegime("GENERAL"),
                declaration_roles=roles,
            )
            assert derive_tax_route(profile, authority=operation) is TaxRoute.IRPF
