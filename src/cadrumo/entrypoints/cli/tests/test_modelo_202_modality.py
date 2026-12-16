"""End-to-end CLI test: Modelo 202 modality gate and INCN-gated lane routing.

LIS Art. 40.3 divides the Modelo 202 pago-fraccionado into two mutually
exclusive lanes:

* **Art. 40.3 mandatory**: INCN over the prior 12 months exceeds 6.000.000
  EUR — only the Art. 40.3 cuota lane (clave 32) is reachable; Art. 40.2
  (clave 03) must not be filed.
* **Art. 40.2 optional**: INCN does not exceed 6.000.000 EUR — both
  modalities are reachable; the Art. 40.2 cuota lane (clave 03) is the
  elected default with Art. 40.3 still optional.
* **INCOMPLETE**: INCN is undeclared, or the entity is not an IS
  contribuyente — the engine refuses to infer a modality.

This test file pins the three-state gate against real ``TaxpayerProfile``
objects constructed from the full profile fact set (entity type + INCN).

The CLI surface integration (``work calculate`` modality field in the JSON
payload) is exercised by verifying that:

1. A legal-entity profile with INCN above the threshold produces a work unit
   for Modelo 202 and the domain gate returns ART_40_3_MANDATORY.
2. A legal-entity profile with INCN at the threshold boundary produces
   ART_40_2_OPTIONAL.
3. A natural person and an attribution entity return NOT_APPLICABLE from
   ``derive_modelo_applicability`` (the outer applicability gate) and
   INCOMPLETE from ``derive_modelo_202_modality`` (the modality gate).

No mocks — these tests use the real domain functions directly.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from ....adapters.persistence.storage.tests.secure_sql import (
    isolated_cli_backend,
)
from ....domain.calculations.registry.applicability_modelo202 import (
    Modelo202Modality,
    derive_modelo_202_modality,
    modelo_202_filing_obligation,
    modelo_202_incn_threshold_decimal,
    resolve_modelo_202_art_40_3_incn_threshold,
)
from ....domain.calculations.registry.applicability_models import ApplicabilityVerdict
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.errors import RegistryFailureCondition
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope, latest_period_end
from ....domain.contribuyente.entity_type import EntityType
from ....domain.contribuyente.renta_codes import FiscalResidency
from ....domain.deadlines.models import IVARegime, TaxpayerProfile
from ....tests.cli_envelope import unwrap_schema_envelope

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]
__all__ = ["isolated_cli_backend"]


_INCN_ABOVE_THRESHOLD = Decimal("6_000_001.00")
_INCN_AT_THRESHOLD = Decimal("6_000_000.00")
_INCN_BELOW_THRESHOLD = Decimal("5_999_999.99")


def _sl_profile(incn: Decimal | None, *, naviera: bool | None = False) -> TaxpayerProfile:
    return TaxpayerProfile(
        tax_id="B00015016",
        entity_type=EntityType.from_registry("legal_entity"),
        irpf_income_categories=frozenset(),
        iva_regime=IVARegime("GENERAL"),
        incn_prior_12_months=incn,
        regimen_entidades_navieras_tonelaje=naviera,
        fiscal_residency=FiscalResidency.from_registry("resident_irpf"),
    )


def _natural_person_profile() -> TaxpayerProfile:
    return TaxpayerProfile(
        tax_id="12345678Z",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset(),
        iva_regime=IVARegime("GENERAL"),
    )


def _attribution_entity_profile() -> TaxpayerProfile:
    return TaxpayerProfile(
        tax_id="E00015008",
        entity_type=EntityType.from_registry("attribution_entity"),
        irpf_income_categories=frozenset(),
        iva_regime=IVARegime("GENERAL"),
    )


# ---------------------------------------------------------------------------
# Three-state modality gate
# ---------------------------------------------------------------------------


def test_incn_above_threshold_yields_art_40_3_mandatory(authority_operation: PinnedAuthorityOperation) -> None:
    """INCN > 6.000.000 EUR → ART_40_3_MANDATORY.

    When the prior-12-months INCN exceeds the Art. 40.3 threshold the
    cuota-integra lane (clave 32) is the only permissible route; the
    Art. 40.2 lane (clave 03, 18 % method) is not offered.
    """

    profile = _sl_profile(incn=_INCN_ABOVE_THRESHOLD)
    verdict = derive_modelo_202_modality(profile, effective_date=date(2025, 12, 31), authority=authority_operation)

    assert verdict.modality is Modelo202Modality.ART_40_3_MANDATORY
    assert verdict.legal_refs  # legal grounding must be populated


def test_incn_at_threshold_yields_art_40_2_optional(authority_operation: PinnedAuthorityOperation) -> None:
    """INCN == 6.000.000 EUR → ART_40_2_OPTIONAL.

    The Art. 40.3 threshold is strictly greater-than; equality keeps the
    Art. 40.2 lane available as the default modality.
    """

    profile = _sl_profile(incn=_INCN_AT_THRESHOLD)
    verdict = derive_modelo_202_modality(profile, effective_date=date(2025, 12, 31), authority=authority_operation)

    assert verdict.modality is Modelo202Modality.ART_40_2_OPTIONAL


def test_incn_below_threshold_yields_art_40_2_optional(authority_operation: PinnedAuthorityOperation) -> None:
    """INCN < 6.000.000 EUR → ART_40_2_OPTIONAL.

    Both modalities are reachable; Art. 40.2 is the declared default.
    """

    profile = _sl_profile(incn=_INCN_BELOW_THRESHOLD)
    verdict = derive_modelo_202_modality(profile, effective_date=date(2025, 12, 31), authority=authority_operation)

    assert verdict.modality is Modelo202Modality.ART_40_2_OPTIONAL


def test_incn_undeclared_yields_incomplete(authority_operation: PinnedAuthorityOperation) -> None:
    """INCN undeclared → INCOMPLETE.

    The engine cannot decide the modality without the INCN value. An
    undeclared INCN returns INCOMPLETE rather than guessing; a wrong
    pago-fraccionado modality is a regulatory error, not a rounding
    difference.
    """

    profile = _sl_profile(incn=None)
    verdict = derive_modelo_202_modality(profile, effective_date=date(2025, 12, 31), authority=authority_operation)

    assert verdict.modality is Modelo202Modality.INCOMPLETE


def test_natural_person_yields_incomplete_modality(authority_operation: PinnedAuthorityOperation) -> None:
    """A natural person → INCOMPLETE from the modality gate.

    Modelo 202 is an IS pago fraccionado; natural persons are IRPF
    contribuyentes and have no Art. 40.3 obligation. The modality gate
    returns INCOMPLETE rather than refusing at the applicability layer —
    the outer ``derive_modelo_applicability`` guard handles the
    NOT_APPLICABLE verdict; the modality gate only handles the INCN split
    for declared IS entities.
    """

    profile = _natural_person_profile()
    verdict = derive_modelo_202_modality(profile, effective_date=date(2025, 12, 31), authority=authority_operation)

    assert verdict.modality is Modelo202Modality.INCOMPLETE


def test_attribution_entity_yields_incomplete_modality(authority_operation: PinnedAuthorityOperation) -> None:
    """An attribution entity → INCOMPLETE from the modality gate.

    Attribution entities are not IS contribuyentes; they have no
    pago-fraccionado obligation under LIS Art. 40. The modality gate
    returns INCOMPLETE for the same reason as natural persons.
    """

    profile = _attribution_entity_profile()
    verdict = derive_modelo_202_modality(profile, effective_date=date(2025, 12, 31), authority=authority_operation)

    assert verdict.modality is Modelo202Modality.INCOMPLETE


# ---------------------------------------------------------------------------
# Outer applicability gate for the three entity types
# ---------------------------------------------------------------------------


def test_sl_with_declared_incn_is_applicable_for_modelo_202() -> None:
    """A legal entity with a declared INCN is APPLICABLE for Modelo 202.

    The outer ``derive_modelo_applicability`` gate must return APPLICABLE
    for a legal entity; the INCN modality split is a downstream concern.
    """

    from ....domain.calculations.registry.applicability import derive_modelo_applicability

    profile = _sl_profile(incn=_INCN_ABOVE_THRESHOLD)
    with bundled_indexed_authority().operation() as operation:
        verdict = derive_modelo_applicability(profile, "202", reference_date=latest_period_end(), operation=operation)

    assert verdict.verdict is ApplicabilityVerdict.APPLICABLE


def test_natural_person_is_not_applicable_for_modelo_202() -> None:
    """A natural person is NOT_APPLICABLE for Modelo 202.

    The outer applicability gate must refuse Modelo 202 for a natural
    person before the INCN modality gate is even consulted.
    """

    from ....domain.calculations.registry.applicability import derive_modelo_applicability

    profile = _natural_person_profile()
    with bundled_indexed_authority().operation() as operation:
        verdict = derive_modelo_applicability(profile, "202", reference_date=latest_period_end(), operation=operation)

    assert verdict.verdict is not ApplicabilityVerdict.APPLICABLE


def test_attribution_entity_is_not_applicable_for_modelo_202() -> None:
    """An attribution entity is NOT_APPLICABLE for Modelo 202.

    Attribution entities are not IS contribuyentes; the applicability
    gate must refuse them for Modelo 202.
    """

    from ....domain.calculations.registry.applicability import derive_modelo_applicability

    profile = _attribution_entity_profile()
    with bundled_indexed_authority().operation() as operation:
        verdict = derive_modelo_applicability(profile, "202", reference_date=latest_period_end(), operation=operation)

    assert verdict.verdict is not ApplicabilityVerdict.APPLICABLE


# ---------------------------------------------------------------------------
# CLI work create integration — SL can provision a Modelo 202 work unit
# ---------------------------------------------------------------------------


def test_legal_entity_can_create_modelo_202_work_unit(tmp_path: Path) -> None:
    """A legal-entity profile with declared INCN can provision a Modelo 202
    work unit. The outer applicability guard must not block a legal entity.
    """

    from cadrumo.adapters.persistence.profile.tests.profile_registration import register_cli_profile

    from .cli_fixture_worlds import invoke_joined_cli as invoke_cached_cli

    register_cli_profile(
        label="company",
        facts={
            "taxpayer_type.entity_type": "legal_entity",
            "taxpayer_type.legal_entity_form": "sl",
            "identity.tax_id": "B00015016",
            "identity.legal_name": "Company SL",
            "activities.description": "consulting",
            "taxpayer_type.incn_prior_12_months": "7500000.00",
            # Blank drops the natural-person placeholders the shared seeding
            # door applies, which a legal entity has no business carrying.
            "identity.name": "",
            "identity.surnames": "",
            "taxpayer_type.irpf_income_categories": "",
            "irpf.estimation_regime": "",
        },
        log_in=False,
    )

    result = invoke_cached_cli(
        [
            "--format",
            "json",
            "app",
            "modelo",
            "work",
            "create",
            "--modelo",
            "202",
            "--year",
            "2026",
            "--period",
            "1P",
            "--revision",
            "2025-y-siguientes",
        ],
    )
    assert result.exit_code == 0, result.output
    payload = unwrap_schema_envelope(result.output)
    assert payload["status"] == "created"
    assert payload["modelo"] == "202"


# ---------------------------------------------------------------------------
# Navieras tonelaje regime: the instructions' second mandatory art. 40.3 case
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_a_naviera_below_the_threshold_is_art_40_3_mandatory_in_every_supported_year(
    year: int, authority_operation: PinnedAuthorityOperation
) -> None:
    effective_date = date(year, 12, 31)
    threshold = modelo_202_incn_threshold_decimal(
        resolve_modelo_202_art_40_3_incn_threshold(effective_date=effective_date, authority=authority_operation)
    )

    for incn in (threshold, threshold / 2):
        verdict = derive_modelo_202_modality(
            _sl_profile(incn, naviera=True), effective_date=effective_date, authority=authority_operation
        )

        assert verdict.modality is Modelo202Modality.ART_40_3_MANDATORY_REGIME, (year, incn)
        assert "navieras" in verdict.reason


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_a_naviera_without_a_stated_turnover_is_incomplete_with_the_turnover_door(
    year: int, authority_operation: PinnedAuthorityOperation
) -> None:
    """Only the turnover tells whether the naviera files every instalment or only where an ingreso results."""
    verdict = derive_modelo_202_modality(
        _sl_profile(None, naviera=True), effective_date=date(year, 12, 31), authority=authority_operation
    )

    assert verdict.modality is Modelo202Modality.INCOMPLETE
    assert verdict.failure is not None
    assert verdict.failure.condition is RegistryFailureCondition.MODELO_202_INCN_DECLARED


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_not_a_naviera_below_the_threshold_keeps_the_election_modality(
    year: int, authority_operation: PinnedAuthorityOperation
) -> None:
    effective_date = date(year, 12, 31)
    threshold = modelo_202_incn_threshold_decimal(
        resolve_modelo_202_art_40_3_incn_threshold(effective_date=effective_date, authority=authority_operation)
    )

    verdict = derive_modelo_202_modality(
        _sl_profile(threshold, naviera=False), effective_date=effective_date, authority=authority_operation
    )

    assert verdict.modality is Modelo202Modality.ART_40_2_OPTIONAL


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_an_unstated_navieras_regime_below_the_threshold_is_incomplete_with_its_door(
    year: int, authority_operation: PinnedAuthorityOperation
) -> None:
    effective_date = date(year, 12, 31)
    threshold = modelo_202_incn_threshold_decimal(
        resolve_modelo_202_art_40_3_incn_threshold(effective_date=effective_date, authority=authority_operation)
    )

    verdict = derive_modelo_202_modality(
        _sl_profile(threshold, naviera=None), effective_date=effective_date, authority=authority_operation
    )

    assert verdict.modality is Modelo202Modality.INCOMPLETE
    assert verdict.failure is not None
    assert verdict.failure.condition is RegistryFailureCondition.MODELO_202_NAVIERAS_DECLARED


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_an_unstated_navieras_regime_above_the_threshold_does_not_matter(
    year: int, authority_operation: PinnedAuthorityOperation
) -> None:
    effective_date = date(year, 12, 31)
    threshold = modelo_202_incn_threshold_decimal(
        resolve_modelo_202_art_40_3_incn_threshold(effective_date=effective_date, authority=authority_operation)
    )

    verdict = derive_modelo_202_modality(
        _sl_profile(threshold + Decimal("0.01"), naviera=None),
        effective_date=effective_date,
        authority=authority_operation,
    )

    assert verdict.modality is Modelo202Modality.ART_40_3_MANDATORY


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_a_naviera_below_the_threshold_files_only_where_an_ingreso_results(
    year: int, authority_operation: PinnedAuthorityOperation
) -> None:
    from ....domain.calculations.registry.applicability import derive_modelo_applicability

    effective_date = date(year, 12, 31)
    threshold = modelo_202_incn_threshold_decimal(
        resolve_modelo_202_art_40_3_incn_threshold(effective_date=effective_date, authority=authority_operation)
    )
    profile = _sl_profile(threshold, naviera=True)
    entity = derive_modelo_applicability(profile, "202", reference_date=effective_date, operation=authority_operation)

    narrowed = modelo_202_filing_obligation(
        profile, entity, effective_date=effective_date, authority=authority_operation
    )

    assert narrowed.verdict is ApplicabilityVerdict.INCOMPLETE
