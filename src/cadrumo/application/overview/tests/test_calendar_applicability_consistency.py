"""Regression test: build_overview_calendar and build_overview_explain agree.

Asserts that for the same profile, the ``ApplicabilityVerdict`` derived
by :func:`build_overview_calendar` (which calls
:func:`derive_modelo_applicability` internally for each obligation in
the schedule) matches the verdict returned by
:func:`build_overview_explain` for every modelo the deadline engine
produces an obligation for.

The test pins the CURRENT agreement state. A future regression where
one surface diverges from the other will be caught immediately.

Design:
- Uses ``show_suppressed=True`` so the calendar captures ALL modelos —
  both applicable (``entries``) and filtered (``suppressed_entries``).
- Calls ``build_overview_explain`` for each captured modelo and compares
  verdicts.
- Tests the core persona set (autónomo, sociedad limitada, landlord,
  attribution entity) to cover all four :class:`ApplicabilityVerdict`
  branches across the rule table.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

import pytest

from ....domain.calculations.registry.applicability_models import ApplicabilityVerdict
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.contribuyente.entity_type import EntityType
from ....domain.deadlines.models import (
    IrpfEstimationRegime,
    IrpfIncomeCategory,
    IVARegime,
    ModeloEnrollment,
    TaxpayerProfile,
)
from ..calendar import build_overview_calendar
from ..calendar_models import OverviewCalendarRange
from ..explain import build_overview_explain

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_CALENDAR_RANGE = OverviewCalendarRange(
    from_date=date(_YEAR, 1, 1),
    to_date=date(_YEAR, 12, 31),
)
_TODAY = date(_YEAR, 4, 1)
# The cadence is stated so every window carries the modelo's applicability: an
# unanswered large-company fact holds the cadence-decided windows as undecided
# rows, which say nothing about applicability and are tested where that
# question is.
_STATED_CADENCE = ModeloEnrollment(large_company=False)


def _autonomo() -> TaxpayerProfile:
    return TaxpayerProfile(
        tax_id="X0001500M",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("actividad_economica")}),
        irpf_estimation_regime=IrpfEstimationRegime.from_registry("directa_normal"),
        iva_regime=IVARegime("GENERAL"),
        enrollment=_STATED_CADENCE,
    )


def _sociedad_limitada() -> TaxpayerProfile:
    return TaxpayerProfile(
        tax_id="B00015016",
        entity_type=EntityType.from_registry("legal_entity"),
        irpf_income_categories=frozenset(),
        iva_regime=IVARegime("GENERAL"),
        enrollment=_STATED_CADENCE,
    )


def _landlord() -> TaxpayerProfile:
    return TaxpayerProfile(
        tax_id="X0001004S",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("capital_inmobiliario")}),
        iva_regime=IVARegime("GENERAL"),
        enrollment=_STATED_CADENCE,
    )


def _attribution_entity() -> TaxpayerProfile:
    return TaxpayerProfile(
        tax_id="E00015008",
        entity_type=EntityType.from_registry("attribution_entity"),
        irpf_income_categories=frozenset(),
        iva_regime=IVARegime("GENERAL"),
        enrollment=_STATED_CADENCE,
    )


def _collect_verdicts_from_calendar(
    profile: TaxpayerProfile,
    *,
    operation: PinnedAuthorityOperation,
) -> dict[str, ApplicabilityVerdict]:
    """Build a calendar with suppressed entries and collect verdict per modelo.

    Returns {modelo: verdict} for all modelos the engine produced at
    least one obligation for, merging applicable and suppressed entries.
    When the same modelo appears in both active and suppressed (impossible
    by construction but guarded), the applicable verdict wins.
    """
    cal = build_overview_calendar(
        profile,
        _CALENDAR_RANGE,
        operation=operation,
        today=_TODAY,
        show_suppressed=True,
    )
    verdicts: dict[str, ApplicabilityVerdict] = {}
    for entry in cal.suppressed_entries:
        verdicts[entry.modelo] = entry.verdict
    # Applicable entries overwrite any suppressed entry for the same modelo
    for entry in cal.entries:
        verdicts[entry.modelo] = ApplicabilityVerdict.APPLICABLE
    return verdicts


def _collect_verdicts_from_explain(
    profile: TaxpayerProfile,
    modelos: set[str],
    *,
    operation: PinnedAuthorityOperation,
) -> dict[str, ApplicabilityVerdict]:
    """Call build_overview_explain for each modelo and collect the verdict."""
    verdicts: dict[str, ApplicabilityVerdict] = {}
    for modelo in modelos:
        explain = build_overview_explain(profile, modelo=modelo, year=_YEAR, operation=operation)
        verdicts[modelo] = explain.verdict
    return verdicts


@pytest.mark.parametrize(
    "profile_factory",
    [
        _autonomo,
        _sociedad_limitada,
        _landlord,
        _attribution_entity,
    ],
    ids=["autonomo", "sociedad_limitada", "landlord", "attribution_entity"],
)
def test_calendar_and_explain_agree_on_applicability_verdict(
    profile_factory: Callable[[], TaxpayerProfile],
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """Calendar and explain surfaces agree on the verdict for every modelo.

    For every modelo the deadline engine produces an obligation for (in
    any verdict state), the applicability verdict returned by the calendar
    path must be identical to the verdict returned by the explain path.

    This pins the agreement state as of the contract landing commit. A
    regression in either surface will be caught by this test.
    """
    profile = profile_factory()
    calendar_verdicts = _collect_verdicts_from_calendar(profile, operation=authority_operation)

    assert calendar_verdicts, (
        f"No obligations produced for profile {profile.entity_type}; "
        "either the registry has no deadline windows or the calendar range "
        "covers no registered modelos. Check _CALENDAR_RANGE and registry data."
    )

    explain_verdicts = _collect_verdicts_from_explain(
        profile,
        set(calendar_verdicts),
        operation=authority_operation,
    )

    mismatches: list[str] = []
    for modelo in sorted(calendar_verdicts):
        cal_verdict = calendar_verdicts[modelo]
        exp_verdict = explain_verdicts.get(modelo)
        if exp_verdict is None:
            mismatches.append(f"  {modelo}: calendar={cal_verdict.value!r} explain=MISSING")
        elif cal_verdict is not exp_verdict:
            mismatches.append(f"  {modelo}: calendar={cal_verdict.value!r} explain={exp_verdict.value!r}")

    if mismatches:
        formatted = "\n".join(mismatches)
        pytest.fail(
            f"calendar and explain disagree on applicability verdict for profile {profile.entity_type}:\n{formatted}",
        )


def test_an_excluded_modelo_stays_listed_as_suppressed_while_its_cadence_is_unanswered(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """A landlord owes no Modelo 303 whatever the cadence question's answer, so it is listed as excluded.

    The unanswered large-company fact decides which 303 schedule would apply and
    leaves every window undetermined; the exclusion is the reason given, and no
    door leads to a question whose answer would not change it.
    """
    calendar = build_overview_calendar(
        _landlord().model_copy(update={"enrollment": ModeloEnrollment()}),
        _CALENDAR_RANGE,
        operation=authority_operation,
        today=_TODAY,
        show_suppressed=True,
    )

    excluded = [entry for entry in calendar.suppressed_entries if str(entry.modelo) == "303"]
    assert excluded
    assert {entry.verdict for entry in excluded} == {ApplicabilityVerdict.NOT_APPLICABLE}
    assert all(entry.reason and not entry.actions for entry in excluded)
    assert "303" not in {str(entry.modelo) for entry in calendar.entries}


def test_derive_modelo_applicability_is_the_shared_implementation() -> None:
    """Both surfaces call the same derive_modelo_applicability function.

    Structural pin: the function imported via the explain module and the
    function imported via the calendar module are identity-equal. This
    ensures both surfaces use the same rule table and there is no
    divergence path through a separate implementation.
    """
    from inspect import getclosurevars

    from .. import calendar as calendar_module

    calendar_fn = calendar_module.derive_modelo_applicability
    explain_fn = getclosurevars(build_overview_explain).globals["derive_modelo_applicability"]

    assert calendar_fn is explain_fn, (
        "calendar and explain modules import different derive_modelo_applicability "
        "objects — they may use separate rule tables and produce divergent verdicts"
    )
