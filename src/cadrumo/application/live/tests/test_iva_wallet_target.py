"""The wallet target is the profile's next open Modelo 303 declaration, judged on that modelo's windows alone."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

import pytest

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.form_codes import form_for_role
from ....domain.deadlines.engine import DeadlineEngine, next_deadline
from ....domain.deadlines.models import ModeloDeadline, TaxpayerProfile
from ....domain.deadlines.profiles import taxpayer_profile_from_mapping
from ..iva_wallet_target import next_iva_wallet_target

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_TAX_ID = "12345678Z"


def _general_regime_filer(operation: PinnedAuthorityOperation) -> TaxpayerProfile:
    return taxpayer_profile_from_mapping(
        {
            "identity.tax_id": _TAX_ID,
            "activities.description": "consultoría",
            "tax_residence.jurisdiction_scope": "common_regime",
            "iva.regime": "GENERAL",
            "iva.m303_regime_composition": "general",
            "enrollment.large_company": "false",
            "iva.roi_enrolled": "false",
            "iva.redeme_enrolled": "false",
            "iva.cash_accounting_regime_enrolled": "false",
            "iva.voluntary_sii_enrolled": "false",
            "iva.hydrocarbon_deposit_advance_payment_deduction_entitled": "false",
        },
        tax_id_default=_TAX_ID,
        authority=operation,
    )


def _unanswered_profile(operation: PinnedAuthorityOperation) -> TaxpayerProfile:
    return taxpayer_profile_from_mapping({"identity.tax_id": _TAX_ID}, tax_id_default=_TAX_ID, authority=operation)


def _whole_schedule_target(
    profile: TaxpayerProfile, *, today: date, operation: PinnedAuthorityOperation
) -> Period | None:
    """The target read off every modelo's schedule, filtered to Modelo 303 afterwards: an independent oracle."""
    modelo = form_for_role("iva.periodic", authority=operation)
    engine = DeadlineEngine(authority=operation)
    found: list[ModeloDeadline] = []
    for year in sorted(operation.supported_filing_years().years):
        if not today.year - 1 <= year <= today.year:
            continue
        schedule = engine.compute(profile, year, today=today)
        own = schedule.model_copy(
            update={"obligations": tuple(item for item in schedule.obligations if str(item.modelo) == modelo)}
        )
        upcoming = next_deadline(own, today)
        if upcoming is not None:
            found.append(upcoming)
    if not found:
        return None
    return min(
        found, key=lambda item: (item.adjusted_closes_on, item.period.filing_year, item.period.registry_token)
    ).period


@pytest.mark.parametrize("profile_factory", [_general_regime_filer, _unanswered_profile], ids=["general", "unanswered"])
def test_the_target_is_the_whole_schedule_target_on_every_supported_year(
    profile_factory: Callable[[PinnedAuthorityOperation], TaxpayerProfile],
    authority_operation: PinnedAuthorityOperation,
) -> None:
    profile = profile_factory(authority_operation)
    served = 0
    for year in sorted(authority_operation.supported_filing_years().years):
        for month, day in ((1, 10), (2, 1), (4, 25), (7, 21), (10, 31), (12, 31)):
            today = date(year, month, day)
            target = next_iva_wallet_target(profile, today=today, operation=authority_operation)
            assert target == _whole_schedule_target(profile, today=today, operation=authority_operation), today
            served += target is not None
    if profile_factory is _general_regime_filer:
        assert served


def test_selecting_a_modelo_keeps_exactly_its_part_of_the_whole_schedule(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    modelo = form_for_role("iva.periodic", authority=authority_operation)
    engine = DeadlineEngine(authority=authority_operation)
    profile = _general_regime_filer(authority_operation)
    for year in sorted(authority_operation.supported_filing_years().years):
        today = date(year, 6, 30)
        whole = engine.compute(profile, year, today=today)
        selected = engine.compute(profile, year, today=today, modelos=frozenset({modelo}))
        assert selected.obligations == tuple(item for item in whole.obligations if str(item.modelo) == modelo)
        assert selected.undetermined == tuple(item for item in whole.undetermined if str(item.modelo) == modelo)
