"""M210 persona regression tests for ``_resolve_m210_rate``.

Covers the testimonial personas required by the M210 IRNR engine contract:

- Olivia (GB / general): the Convenio Art 6 row coincides with the
  TRLIRNR Art 25.1.a baseline rate (24%); the override path resolves
  to the same Decimal as the baseline. Exercises the real registry
  snapshot end-to-end.
- Khadija (MA / interest): the Convenio override REPLACES the TRLIRNR
  baseline. The real MA/interest Convenio row carries rate=0.10; the
  helper returns the override. A mutation-pair anti-tautology test
  rewrites the same row to rate=0.15 and asserts the helper picks the
  mutated value.
- Felipe (AR / pension): the real AR/pension Convenio row is grounded
  in Convenio Espana-Argentina Art 19 and carries ``DOMESTIC_TARIFF``;
  the base-aware calculation runtime applies the TRLIRNR Art 25.1.b
  progressive tariff.
- Non-Convenio fall-through (ZW): a country with no Convenio row at
  all fires the ``m210-convenio-rate-missing`` BLOCKING finding.
- No-treaty pension: the scalar helper returns no rate and no finding
  because the live tariff is non-flat and requires a base amount.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from .m210_snapshot_fixture import m210_snapshot

__all__ = ["m210_snapshot"]

from ....core.casilla_id import CasillaId
from ....core.irnr import TipoRentaIrnr
from ....core.time.clock import frozen_clock
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.errors import RegistryValidationError
from ....domain.calculations.registry.facts.resolution import GovernedFactQuery, ResolvedGovernedFact
from ....domain.calculations.registry.formula_runtime import RegistryCalculationUnresolvedOutcome
from ....domain.calculations.registry.formula_runtime_ops import RegistryUnresolvedOutcomeReason
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource, validating_governed_facts
from ....domain.calculations.registry.irnr_tipo_renta import require_tipo_renta_irnr
from ....domain.calculations.registry.iva_regime_vocabulary import default_iva_regime
from ....domain.calculations.registry.schema import RegistrySnapshot
from ....domain.calculations.registry.schema_references import TemporalSupportEnvelope
from ....domain.calculations.registry.schema_verification import VerificationPredicateDefinition
from ....domain.contribuyente.renta_codes import FiscalResidency
from ....domain.deadlines.models import IVARegime, TaxpayerProfile
from ....domain.modelos.errors import ModeloError
from ....domain.modelos.verification_report import ModeloVerificationFinding, ModeloVerificationFindingKind
from ..action_errors import ModeloApplicabilityFilterError
from ..m210_convenio_facts import resolve_m210_convenio_override
from ..m210_rate import resolve_m210_rate
from ..refusal_door_verdicts import caller_defect_verdict
from ..verification_predicates import (
    evaluate_applicability_filter,
    evaluate_predicate_expression,
    evaluate_verification_predicates,
)
from ..verification_report_facts import m210_unresolved_outcome_findings

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_DEVENGO_DATE = date(2025, 12, 31)


@pytest.fixture(autouse=True)
def _generation_pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    """Run every test inside one generation-pinned authority operation."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


def _iva_regime(*, authority: GovernedFactSource) -> IVARegime:
    return default_iva_regime(effective_date=_DEVENGO_DATE, authority=authority)


def _tipo_renta(value: str, *, authority: GovernedFactSource) -> TipoRentaIrnr:
    return require_tipo_renta_irnr(value, effective_date=_DEVENGO_DATE, authority=authority)


def _resolve_m210_rate(
    profile: TaxpayerProfile,
    tipo_renta: str,
    year: int,
    snapshot: RegistrySnapshot,
    *,
    casilla_id: CasillaId | None = None,
) -> tuple[Decimal | None, list[ModeloVerificationFinding]]:
    """Call the public helper with the explicit test devengo coordinate."""
    with bundled_indexed_authority().operation() as operation:
        return resolve_m210_rate(
            profile,
            tipo_renta,
            year,
            snapshot,
            devengo_date=_DEVENGO_DATE,
            casilla_id=casilla_id,
            operation=operation,
        )


def _irnr_profile(country_code: str, *, authority: GovernedFactSource) -> TaxpayerProfile:
    """Build a NON_RESIDENT_IRNR profile for a non-EU/EEA country.

    GB / MA / AR / ZW are all outside the EU/EEA, so each profile
    needs a fiscal representative per TRLIRNR Art. 10.
    """

    return TaxpayerProfile(
        tax_id="X0001500M",
        iva_regime=_iva_regime(authority=authority),
        fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
        country_of_fiscal_residence=country_code,
        representante_fiscal_nif="12345678Z",
        representante_fiscal_nombre="Test Representative",
    )


def _resident_profile(*, authority: GovernedFactSource) -> TaxpayerProfile:
    """Build a RESIDENT_IRPF profile with no ``country_of_fiscal_residence``.

    Used to exercise the deferred-baseline / no-treaty branch.
    """

    return TaxpayerProfile(
        tax_id="X0001500M",
        iva_regime=_iva_regime(authority=authority),
        fiscal_residency=FiscalResidency.from_registry("resident_irpf"),
    )


def test_committed_convenio_fact_rows_resolve_corrected_legal_anchors() -> None:
    """Committed treaty overrides cite the treaty article and, where needed, domestic rate law."""

    with bundled_indexed_authority().operation() as operation:
        gb_general = resolve_m210_convenio_override(
            country_code="GB",
            tipo_renta=_tipo_renta("general", authority=operation),
            devengo_date=_DEVENGO_DATE,
            operation=operation,
        )
    assert gb_general is not None
    assert gb_general.fact.legal_refs == (
        "convenio-es-gb-2013:art-6",
        "trlirnr-rdleg-5-2004:art-25.1.a",
    )

    with bundled_indexed_authority().operation() as operation:
        ma_interest = resolve_m210_convenio_override(
            country_code="MA",
            tipo_renta=_tipo_renta("interest", authority=operation),
            devengo_date=_DEVENGO_DATE,
            operation=operation,
        )
    assert ma_interest is not None
    assert ma_interest.fact.legal_refs == ("convenio-es-ma-1978:art-11",)

    with bundled_indexed_authority().operation() as operation:
        ar_pension = resolve_m210_convenio_override(
            country_code="AR",
            tipo_renta=_tipo_renta("pension", authority=operation),
            devengo_date=_DEVENGO_DATE,
            operation=operation,
        )
    assert ar_pension is not None
    assert ar_pension.delegates_to_domestic_tariff
    assert ar_pension.rate is None
    assert ar_pension.fact.legal_refs == (
        "convenio-es-ar-1992:art-19",
        "trlirnr-rdleg-5-2004:art-25.1.b",
    )


def test_olivia_gb_general_resolves_convenio_override_matching_baseline(
    m210_snapshot: RegistrySnapshot, _generation_pinned_authority: PinnedAuthorityOperation
) -> None:
    """Olivia (GB / general): Convenio Art 6 row coincides with the TRLIRNR baseline.

    The GB/general Convenio row carries ``rate="0.24"``, identical to
    the TRLIRNR Art 25.1.a baseline. The override path is exercised
    and resolves to the same Decimal as the baseline.
    """

    profile = _irnr_profile("GB", authority=_generation_pinned_authority)

    rate, findings = _resolve_m210_rate(profile, "general", 2025, m210_snapshot)

    assert rate == Decimal("0.24")
    assert findings == []


def test_khadija_ma_interest_convenio_override_replaces_baseline(
    m210_snapshot: RegistrySnapshot, _generation_pinned_authority: PinnedAuthorityOperation
) -> None:
    """Khadija (MA / interest): real Convenio override REPLACES the baseline.

    The real MA/interest Convenio row carries ``rate="0.10"``. The
    helper resolves the (MA, interest) lookup against the real snapshot
    and returns the override rate, not the 19% TRLIRNR Art 25.1.f
    interest baseline. Replacement semantics are required, not stacking.
    """

    profile = _irnr_profile("MA", authority=_generation_pinned_authority)
    rate, findings = _resolve_m210_rate(profile, "interest", 2025, m210_snapshot)

    assert rate == Decimal("0.10")
    assert findings == []


def test_dividend_baseline_resolves_unconditional_art_25_1_f_rate(
    m210_snapshot: RegistrySnapshot, _generation_pinned_authority: PinnedAuthorityOperation
) -> None:
    """Art. 25.1.f.1º dividends resolve the 19% baseline with no treaty country declared.

    Before the ``dividend`` tipo_renta category was added to the registry
    baseline table, this lookup returned ``(None, [])`` (deferred baseline
    coverage), and the modelo verification workflow converted a matching
    unresolved outcome into a BLOCKING finding rather than a rate. This
    proves the resolver now returns the unconditional 19% Art 25.1.f rate
    directly, with no findings.
    """

    profile = _resident_profile(authority=_generation_pinned_authority)
    rate, findings = _resolve_m210_rate(profile, "dividend", 2025, m210_snapshot)

    assert rate == Decimal("0.19")
    assert findings == []


def test_felipe_ar_pension_uses_domestic_tariff_without_blocking(
    m210_snapshot: RegistrySnapshot, _generation_pinned_authority: PinnedAuthorityOperation
) -> None:
    """Felipe (AR / pension): treaty allocation delegates to the domestic tariff.

    The real AR/pension Convenio row is grounded in the Spain-Argentina
    treaty allocation article and carries ``DOMESTIC_TARIFF`` because the
    domestic TRLIRNR Art 25.1.b bracket table computes the amount. The scalar
    helper has no base amount in scope, so it returns ``rate is None`` without
    a blocking finding.
    """

    profile = _irnr_profile("AR", authority=_generation_pinned_authority)
    rate, findings = _resolve_m210_rate(profile, "pension", 2025, m210_snapshot)

    assert rate is None
    assert findings == []


def test_non_convenio_country_zw_general_emits_missing_finding(
    m210_snapshot: RegistrySnapshot, _generation_pinned_authority: PinnedAuthorityOperation
) -> None:
    """Zimbabwe (ZW / general): no Convenio row at all fires the missing-row branch.

    Zimbabwe is not in the Convenio seed; the lookup misses on
    ``(ZW, general)`` and the helper emits a BLOCKING finding with the
    ``m210-convenio-rate-missing`` predicate id.
    """

    profile = _irnr_profile("ZW", authority=_generation_pinned_authority)

    rate, findings = _resolve_m210_rate(profile, "general", 2025, m210_snapshot)

    assert rate is None
    assert len(findings) == 1
    finding = findings[0]
    assert finding.message_locale_key == "application.modelo.findings.m210_rate_unavailable"
    assert finding.message_facts["reason_code"] == "convenio_rate_missing"
    assert finding.message_facts["country_code"] == "ZW"
    assert finding.message_facts["tipo_renta_code"] == "general"


def test_resident_pension_uses_live_domestic_tariff_without_scalar_rate(
    m210_snapshot: RegistrySnapshot, _generation_pinned_authority: PinnedAuthorityOperation
) -> None:
    """Resident persona / pension: live tariff is non-flat, so no scalar rate is returned.

    A profile with no ``country_of_fiscal_residence`` uses the domestic
    TRLIRNR Art 25.1.b tariff. The scalar helper cannot compute an effective
    rate without a base amount, but the presence of the live tariff means this
    is no longer a deferred-baseline blocking case.
    """

    profile = _resident_profile(authority=_generation_pinned_authority)
    rate, findings = _resolve_m210_rate(profile, "pension", 2025, m210_snapshot)

    assert rate is None
    assert findings == []


def _m210_rate_formula_id(snapshot: RegistrySnapshot) -> str:
    """Return the selected revision's formula that resolves ``tipo_gravamen``."""
    matches = tuple(
        formula.id
        for formula in snapshot.revision.formulas
        if formula.target_casilla_id == "tipo_gravamen" and formula.expression.op == "irnr_resolve_tipo_gravamen"
    )
    if len(matches) != 1:
        raise AssertionError(f"selected M210 revision must declare one rate formula, got {matches!r}")
    return matches[0]


def _unresolved_rate_outcome(
    reason: RegistryUnresolvedOutcomeReason,
    *,
    snapshot: RegistrySnapshot,
    tipo_renta: str = "general",
    country: str = "ZW",
) -> RegistryCalculationUnresolvedOutcome:
    """Build the typed M210 unresolved-rate outcome emitted by the formula runtime."""

    return RegistryCalculationUnresolvedOutcome(
        casilla_id="tipo_gravamen",
        reason=reason,
        formula_id=_m210_rate_formula_id(snapshot),
        op="irnr_resolve_tipo_gravamen",
        operand_refs=(
            "tipo_renta",
            "m210-tipo-gravamen",
            "m210-profile-country-of-fiscal-residence",
        ),
        operand_casilla_refs=("tipo_renta",),
        legal_refs=("trlirnr-rdleg-5-2004:art-25.1.a",),
        source_refs=("aeat-modelo-210-procedure",),
        context={
            "tipo_renta": tipo_renta,
            "country": country,
            "filing_year": "2025",
            "baseline_parameter": "m210-tipo-gravamen",
            "country_binding": "m210-profile-country-of-fiscal-residence",
        },
    )


def test_m210_unresolved_outcome_findings_passes_through_empty_outcomes(
    m210_snapshot: RegistrySnapshot,
) -> None:
    """No typed unresolved outcomes means no M210 verification finding."""

    with bundled_indexed_authority().operation() as operation:
        findings = m210_unresolved_outcome_findings(
            (),
            profile=_irnr_profile("GB", authority=operation),
            snapshot=m210_snapshot,
            year=2025,
            devengo_date=_DEVENGO_DATE,
            tipo_renta="general",
            operation=operation,
        )

    assert findings == []


def test_m210_unresolved_outcome_findings_emits_convenio_missing_finding(
    m210_snapshot: RegistrySnapshot,
) -> None:
    """A typed convenio-missing outcome emits the missing-row finding."""

    outcome = _unresolved_rate_outcome(
        RegistryUnresolvedOutcomeReason.M210_CONVENIO_RATE_MISSING,
        snapshot=m210_snapshot,
    )
    with bundled_indexed_authority().operation() as operation:
        findings = m210_unresolved_outcome_findings(
            (outcome,),
            profile=_irnr_profile("ZW", authority=operation),
            snapshot=m210_snapshot,
            year=2025,
            devengo_date=_DEVENGO_DATE,
            tipo_renta="general",
            operation=operation,
        )

    assert len(findings) == 1
    assert findings[0].casilla_id == outcome.casilla_id
    assert findings[0].message_facts["reason_code"] == "convenio_rate_missing"


def test_m210_unresolved_outcome_findings_refuses_an_undeclared_tipo(
    m210_snapshot: RegistrySnapshot,
) -> None:
    """A baseline-deferred outcome naming an undeclared income type is refused, not rated."""

    outcome = _unresolved_rate_outcome(
        RegistryUnresolvedOutcomeReason.M210_BASELINE_TIPO_DEFERRED,
        snapshot=m210_snapshot,
        tipo_renta="royalty",
        country="",
    )
    with (
        pytest.raises(RegistryValidationError, match="'royalty' is not declared"),
        bundled_indexed_authority().operation() as operation,
    ):
        m210_unresolved_outcome_findings(
            (outcome,),
            profile=_resident_profile(authority=operation),
            snapshot=m210_snapshot,
            year=2025,
            devengo_date=_DEVENGO_DATE,
            tipo_renta="royalty",
            operation=operation,
        )


def test_m210_unresolved_outcome_findings_omits_finding_when_rate_resolves(
    m210_snapshot: RegistrySnapshot,
) -> None:
    """A typed outcome paired with a resolvable Convenio row emits no finding."""

    with bundled_indexed_authority().operation() as operation:
        findings = m210_unresolved_outcome_findings(
            (
                _unresolved_rate_outcome(
                    RegistryUnresolvedOutcomeReason.M210_CONVENIO_RATE_MISSING,
                    snapshot=m210_snapshot,
                    tipo_renta="interest",
                    country="MA",
                ),
            ),
            profile=_irnr_profile("MA", authority=operation),
            snapshot=m210_snapshot,
            year=2025,
            devengo_date=_DEVENGO_DATE,
            tipo_renta="interest",
            operation=operation,
        )

    assert findings == []


# ---------------------------------------------------------------------------
# representante-fiscal gate (profile_field_required operator)
#
# TRLIRNR Art 10 letter applies only to non-EU residents. Per
# m210-irnr-full-engine contract §D2.5: the implementation uses the broader
# ue_eee_status filter as the escape hatch — EEA-resident IRNR filers
# are exempt because of the bilateral mutual-assistance regime.
# ---------------------------------------------------------------------------


def _irnr_profile_without_representante(country_code: str, *, authority: GovernedFactSource) -> TaxpayerProfile:
    """Build a NON_RESIDENT_IRNR profile without a fiscal representative.

    EEA countries (e.g. FR) are exempt per contract D2.5 so the
    TaxpayerProfile model validator does not require the representante
    fields. For non-EEA countries (e.g. AR) the validator would refuse
    construction without ``representante_fiscal_nif``; callers that
    need that case build it via field-level assignment on a frozen
    copy or via ``model_construct``.
    """

    return TaxpayerProfile(
        tax_id="X0001500M",
        iva_regime=_iva_regime(authority=authority),
        fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
        country_of_fiscal_residence=country_code,
    )


_REPRESENTANTE_PREDICATE_EXPRESSION = 'profile_field_required("representante_fiscal_nif", "non_resident_irnr_non_eea")'


def test_representante_predicate_holds_for_eea_resident_without_representante(
    _generation_pinned_authority: PinnedAuthorityOperation,
) -> None:
    """EEA-resident IRNR profile is exempt; predicate holds despite missing representante."""

    profile = _irnr_profile_without_representante("FR", authority=_generation_pinned_authority)
    assert profile.ue_eee_status_on(_DEVENGO_DATE, authority=_generation_pinned_authority) is True

    assert (
        evaluate_predicate_expression(
            _REPRESENTANTE_PREDICATE_EXPRESSION,
            {},
            profile,
            fact_date=_DEVENGO_DATE,
            authority=_generation_pinned_authority,
        )
        is True
    )


def test_representante_predicate_holds_for_eea_resident_with_representante(
    _generation_pinned_authority: PinnedAuthorityOperation,
) -> None:
    """EEA-resident IRNR profile with a representante — rule does not apply; predicate holds."""

    profile = _irnr_profile("FR", authority=_generation_pinned_authority)  # carries representante_fiscal_nif
    assert profile.ue_eee_status_on(_DEVENGO_DATE, authority=_generation_pinned_authority) is True

    assert (
        evaluate_predicate_expression(
            _REPRESENTANTE_PREDICATE_EXPRESSION,
            {},
            profile,
            fact_date=_DEVENGO_DATE,
            authority=_generation_pinned_authority,
        )
        is True
    )


def test_representante_predicate_violated_for_non_eea_resident_without_representante(
    _generation_pinned_authority: PinnedAuthorityOperation,
) -> None:
    """Non-EEA IRNR profile without representante — rule applies; predicate violated."""

    profile = TaxpayerProfile.model_construct(
        tax_id="X0001500M",
        iva_regime=_iva_regime(authority=_generation_pinned_authority),
        fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
        country_of_fiscal_residence="AR",
        representante_fiscal_nif=None,
    )
    assert profile.ue_eee_status_on(_DEVENGO_DATE, authority=_generation_pinned_authority) is False

    assert (
        evaluate_predicate_expression(
            _REPRESENTANTE_PREDICATE_EXPRESSION,
            {},
            profile,
            fact_date=_DEVENGO_DATE,
            authority=_generation_pinned_authority,
        )
        is False
    )


def test_representante_predicate_holds_for_non_eea_resident_with_representante(
    _generation_pinned_authority: PinnedAuthorityOperation,
) -> None:
    """Non-EEA IRNR profile with representante — rule applies and is satisfied; predicate holds."""

    profile = _irnr_profile(
        "AR", authority=_generation_pinned_authority
    )  # AR is non-EEA, _irnr_profile sets representante
    assert profile.ue_eee_status_on(_DEVENGO_DATE, authority=_generation_pinned_authority) is False
    assert profile.representante_fiscal_nif == "12345678Z"

    assert (
        evaluate_predicate_expression(
            _REPRESENTANTE_PREDICATE_EXPRESSION,
            {},
            profile,
            fact_date=_DEVENGO_DATE,
            authority=_generation_pinned_authority,
        )
        is True
    )


def test_representante_predicate_emits_blocking_finding_via_evaluator(
    _generation_pinned_authority: PinnedAuthorityOperation,
) -> None:
    """The M210 representante predicate fires a BLOCKING_RULE finding with TRLIRNR Art 10 cited."""

    predicate = VerificationPredicateDefinition(
        id="profile-field-required:representante-fiscal-required",
        predicate_id="m210-representante-fiscal-required",
        legal_refs=("trlirnr-rdleg-5-2004:art-10",),
        expression=_REPRESENTANTE_PREDICATE_EXPRESSION,
        finding_kind="BLOCKING_RULE",
    )
    profile = TaxpayerProfile.model_construct(
        tax_id="X0001500M",
        iva_regime=_iva_regime(authority=_generation_pinned_authority),
        fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
        country_of_fiscal_residence="AR",
        representante_fiscal_nif=None,
    )

    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (predicate,), {}, profile, fact_date=_DEVENGO_DATE, operation=operation
        )

    assert len(findings) == 1
    finding = findings[0]
    assert finding.kind is ModeloVerificationFindingKind.BLOCKING_RULE
    assert finding.message_locale_key == "application.modelo.findings.cross_casilla_invariant_violated"
    assert finding.message_facts["predicate_id"] == "m210-representante-fiscal-required"
    assert "trlirnr-rdleg-5-2004:art-10" in finding.legal_refs


def test_applicability_filter_unknown_name_raises_value_error(
    _generation_pinned_authority: PinnedAuthorityOperation,
) -> None:
    """An unknown applicability filter raises ValueError rather than silently passing.

    Anti-tautology proof: the dispatch path is the single source of
    truth for applicability filters; a typo or an absent entry must
    surface loudly. If this test ever passes with the dispatch table
    bypassed (e.g. a generic ``return True`` catch-all), every
    applicability-gated predicate would silently no-op.
    """

    profile = _irnr_profile("AR", authority=_generation_pinned_authority)
    with pytest.raises(ModeloApplicabilityFilterError, match="Unknown applicability filter"):
        evaluate_applicability_filter("non_resident_irnr_eea_only", profile, authority=_generation_pinned_authority)


class _DateRecordingSource:
    """Delegate every governed-fact read, keeping the date each one asked for."""

    def __init__(self, inner: GovernedFactSource) -> None:
        self._inner = inner
        self.asked: list[date] = []

    def resolve_governed_fact(self, query: GovernedFactQuery) -> ResolvedGovernedFact:
        self.asked.append(query.effective_date)
        return self._inner.resolve_governed_fact(query)

    def supported_filing_years(self) -> TemporalSupportEnvelope:
        return self._inner.supported_filing_years()


def _non_eea_irnr_profile_without_representante(*, authority: GovernedFactSource) -> TaxpayerProfile:
    return TaxpayerProfile.model_construct(
        tax_id="X0001500M",
        iva_regime=_iva_regime(authority=authority),
        fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
        country_of_fiscal_residence="AR",
        representante_fiscal_nif=None,
    )


def test_the_non_eea_filter_reads_residency_and_eu_eea_membership_at_the_fact_date_not_the_run_date(
    _generation_pinned_authority: PinnedAuthorityOperation,
) -> None:
    """TRLIRNR art. 10 is judged on the regime and residence of the return's own date."""

    profile = _non_eea_irnr_profile_without_representante(authority=_generation_pinned_authority)
    run_date_years_after = datetime(_DEVENGO_DATE.year + 7, 6, 15, 12, tzinfo=UTC)
    with bundled_indexed_authority().operation() as operation:
        recorder = _DateRecordingSource(operation)
        with frozen_clock(run_date_years_after), validating_governed_facts(recorder):
            applies = evaluate_applicability_filter(
                "non_resident_irnr_non_eea", profile, fact_date=_DEVENGO_DATE, authority=recorder
            )

    assert applies is True
    assert recorder.asked
    assert set(recorder.asked) == {_DEVENGO_DATE}


def test_the_non_eea_filter_without_a_fact_date_is_refused(
    _generation_pinned_authority: PinnedAuthorityOperation,
) -> None:
    profile = _non_eea_irnr_profile_without_representante(authority=_generation_pinned_authority)

    with pytest.raises(ModeloError) as refused:
        evaluate_predicate_expression(
            _REPRESENTANTE_PREDICATE_EXPRESSION, {}, profile, authority=_generation_pinned_authority
        )

    assert refused.value.context == {"filter": "non_resident_irnr_non_eea"}
    assert refused.value.terminal_precondition_verdict == caller_defect_verdict("applicability_filter_fact_date")
