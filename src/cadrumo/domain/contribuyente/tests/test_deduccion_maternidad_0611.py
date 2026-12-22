"""What survives around the Art. 81 LIRPF deducción maternidad (casilla 0611).

Covers the live arithmetic, the persistence boundary and the flag: the oracle and
anti-tautology cases for ``compute_deduccion_maternidad_0611``, the roundtrip of
``meses_madre_trabajo`` through the fact index, and what the
``--descendiente`` flag accepts.

Art. 81 LIRPF: ``sum(min(meses_trabajados × 100, 1_200))`` per eligible hijo.
Oracle anchoring: two hijos at twelve months each gives 1200 + 1200 = 2400; at
six and twelve, 600 + 1200 = 1800. Anti-tautology: moving meses from zero to six
must move the result from 0 to 600.

The child-side condition is the engine's: the authority grants the deduction "por
cada hijo hasta que el menor alcance los tres anos de edad" to women "que tengan
derecho a la aplicacion del minimo por descendientes". The eligibility cases below
(a child over three, or one not cohabiting, contributes nothing) run against
:meth:`~domain.contribuyente.DescendantInfo.maternidad_contributing_meses`, which
holds that filtering.
"""

from __future__ import annotations

import calendar
from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope, manual_editions_printing
from cadrumo.domain.calculations.registry.tests.published_authority import PublishedGovernedFactSource

from ....core.descendant_relacion import DescendantRelacion
from ....core.errors.hierarchy import ProfileAnswerTypeError
from ...calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...calculations.registry.descendant_relacion_catalogue import (
    descendant_relacion_entitling_tokens,
    descendant_relacion_tokens,
)
from ...calculations.registry.governed_fact_boundary import load_governed_model
from ..descendant import DescendantInfo
from ..descendant_facts import (
    descendant_facts_from_list,
    descendant_list_from_facts,
    parse_descendiente_flag,
)
from ..descendant_maternity import art_81_1_maternity_relations
from ..family_fact_context import FamilyFactResolutionContext
from ..family_profile import RentaFamilyProfile
from ..meses_trabajo import parse_meses_trabajo
from .registry_thresholds import registry_thresholds

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

EXERCISE = filing_year_envelope().horizon

#: The Art. 58.1 / Art. 61 norma 2a ceilings, read from the registry rather than
#: retyped, so a revision that moves either cannot leave this module asserting
#: against a stale figure while the engine uses the new one.
_THRESHOLDS = registry_thresholds(EXERCISE)
_FACT_CONTEXT = FamilyFactResolutionContext(
    PublishedGovernedFactSource(), date(EXERCISE, 12, 31), date(EXERCISE, 12, 31)
)
_ART_81_1_MATERNITY_RELATIONS = art_81_1_maternity_relations(context=_FACT_CONTEXT)
#: Ley 31/2022 added the Art. 81.1 post-birth alta increment; the earliest AEAT Renta
#: manual edition that documents the route names its first exercise.
_ALTA_POSTERIOR_FIRST_EXERCISE = min(
    manual_editions_printing("renta", "alta en la Seguridad Social con posterioridad al nacimiento")
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _hijo_menor_3(meses: str) -> DescendantInfo:
    """Child born 2022-06-01 → age 2 at 2024-12-31, eligible menor-3."""
    return DescendantInfo(
        birth_date=date(EXERCISE - 2, 6, 1),
        meses_madre_trabajo=parse_meses_trabajo(meses, field="test"),
    )


def _hijo_no_menor_3() -> DescendantInfo:
    """Child born 2020-01-01 → age 4 at 2024-12-31, NOT menor-3 eligible."""
    return DescendantInfo(
        birth_date=date(EXERCISE - 4, 1, 1),
        meses_madre_trabajo=tuple(range(1, 13)),
    )


# ---------------------------------------------------------------------------
# Roundtrip: meses_madre_trabajo stored and reloaded from facts
# ---------------------------------------------------------------------------


class TestMesesTornoFacts:
    """Verify meses_madre_trabajo survives descendant_facts roundtrip."""

    def test_roundtrip_meses_stored_and_reloaded(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        """Fact serialisation: meses=6 → stored as '6' → reloaded as 6."""
        original = _hijo_menor_3("1-6")
        facts = dict(descendant_facts_from_list((original,), authority=governed_fact_scope))

        assert facts.get("renta_family.descendiente.0.meses_madre_trabajo") == "01;02;03;04;05;06"

        reloaded = descendant_list_from_facts(facts, authority=governed_fact_scope)
        assert len(reloaded) == 1
        assert reloaded[0].meses_madre_trabajo == (1, 2, 3, 4, 5, 6)

    def test_roundtrip_zero_meses_not_stored(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        """Fact serialisation: meses=0 is not stored (absent means 0)."""
        original = _hijo_menor_3("")
        facts = dict(descendant_facts_from_list((original,), authority=governed_fact_scope))

        assert "renta_family.descendiente.0.meses_madre_trabajo" not in facts

        reloaded = descendant_list_from_facts(facts, authority=governed_fact_scope)
        assert reloaded[0].meses_madre_trabajo == ()

    def test_roundtrip_preserves_other_fields(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        """Adding meses does not disturb other fields on roundtrip."""
        original = DescendantInfo(
            birth_date=date(EXERCISE - 2, 6, 1),
            custodia_compartida=True,
            meses_madre_trabajo=(1, 2, 3, 4, 5, 6, 7, 8, 9),
        )
        facts = dict(descendant_facts_from_list((original,), authority=governed_fact_scope))
        reloaded = descendant_list_from_facts(facts, authority=governed_fact_scope)
        assert reloaded[0] == load_governed_model(DescendantInfo, original.model_dump(), authority=governed_fact_scope)


# ---------------------------------------------------------------------------
# parse_descendiente_flag: MESES_TRABAJO= key acceptance
# ---------------------------------------------------------------------------


class TestParseDescendienteFlagMesesTrabajo:
    """parse_descendiente_flag must accept MESES_TRABAJO= and validate 0–12 range."""

    def test_meses_trabajo_parsed(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        cases = (
            ("twelve", f"NACIMIENTO={date(EXERCISE - 2, 6, 1).isoformat()},MESES_TRABAJO=1-12", tuple(range(1, 13))),
            ("six", f"NACIMIENTO={date(EXERCISE - 2, 6, 1).isoformat()},MESES_TRABAJO=1-6", (1, 2, 3, 4, 5, 6)),
            ("scattered", f"NACIMIENTO={date(EXERCISE - 2, 6, 1).isoformat()},MESES_TRABAJO=3;7;11", (3, 7, 11)),
            ("absent", f"NACIMIENTO={date(EXERCISE - 2, 6, 1).isoformat()}", ()),
        )
        for case_id, spec, expected in cases:
            d = parse_descendiente_flag(spec, authority=governed_fact_scope)
            assert d.meses_madre_trabajo == expected, case_id

    def test_meses_trabajo_malformed_raises(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        """Every malformed month spec refuses; none is silently dropped.

        A dropped month would change the Art. 81.2 proration basis, which is
        an intersection rather than a count, so a lost month changes WHICH
        months qualify and not merely how many.
        """
        for case_id, spec in (
            ("above-range", f"NACIMIENTO={date(EXERCISE - 2, 6, 1).isoformat()},MESES_TRABAJO=13"),
            ("zero-month", f"NACIMIENTO={date(EXERCISE - 2, 6, 1).isoformat()},MESES_TRABAJO=0"),
            ("inverted-range", f"NACIMIENTO={date(EXERCISE - 2, 6, 1).isoformat()},MESES_TRABAJO=8-5"),
            ("repeated", f"NACIMIENTO={date(EXERCISE - 2, 6, 1).isoformat()},MESES_TRABAJO=3;3"),
            ("not-a-number", f"NACIMIENTO={date(EXERCISE - 2, 6, 1).isoformat()},MESES_TRABAJO=abc"),
        ):
            try:
                with pytest.raises(ProfileAnswerTypeError):
                    parse_descendiente_flag(spec, authority=governed_fact_scope)
            except AssertionError as exc:
                raise AssertionError(f"malformed MESES_TRABAJO was accepted: {case_id}") from exc


# ---------------------------------------------------------------------------
# The Art. 81.1 post-birth alta-posterior completion month: the fact, its
# roundtrip, its coherence rule, and the year-gated method the engine consults.
# ---------------------------------------------------------------------------


class TestAltaPosteriorNacimientoMes:
    """``alta_posterior_nacimiento_mes``: the operator-supplied completion month."""

    def test_parsed_from_the_descendiente_flag(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        d = parse_descendiente_flag(
            f"NACIMIENTO={date(EXERCISE - 2, 6, 1).isoformat()},MESES_TRABAJO=5-12,ALTA_POSTERIOR_MES=5",
            authority=governed_fact_scope,
        )
        assert d.alta_posterior_nacimiento_mes == 5

    def test_absent_from_the_flag_stays_none(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        d = parse_descendiente_flag(
            f"NACIMIENTO={date(EXERCISE - 2, 6, 1).isoformat()},MESES_TRABAJO=5-12", authority=governed_fact_scope
        )
        assert d.alta_posterior_nacimiento_mes is None

    def test_flag_out_of_range_raises(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        for case_id, spec in (
            (
                "above-range",
                f"NACIMIENTO={date(EXERCISE - 2, 6, 1).isoformat()},MESES_TRABAJO=5-12,ALTA_POSTERIOR_MES=13",
            ),
            ("zero", f"NACIMIENTO={date(EXERCISE - 2, 6, 1).isoformat()},MESES_TRABAJO=5-12,ALTA_POSTERIOR_MES=0"),
        ):
            try:
                with pytest.raises(ProfileAnswerTypeError, match="ALTA_POSTERIOR_MES must be 1"):
                    parse_descendiente_flag(spec, authority=governed_fact_scope)
            except AssertionError as exc:
                raise AssertionError(f"out-of-range ALTA_POSTERIOR_MES was accepted: {case_id}") from exc

    def test_declared_with_zero_worked_months_is_refused(self) -> None:
        """The completion month is one of the worked months, not separate from them."""
        with pytest.raises(ValueError, match="meses_madre_trabajo is empty"):
            DescendantInfo(birth_date=date(EXERCISE - 1, 1, 1), alta_posterior_nacimiento_mes=5)

    def test_roundtrip_stored_and_reloaded(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        original = DescendantInfo(
            birth_date=date(EXERCISE - 1, 1, 1),
            meses_madre_trabajo=(5, 6, 7, 8, 9, 10, 11, 12),
            alta_posterior_nacimiento_mes=5,
        )
        facts = dict(descendant_facts_from_list((original,), authority=governed_fact_scope))

        assert facts.get("renta_family.descendiente.0.alta_posterior_nacimiento_mes") == "5"

        reloaded = descendant_list_from_facts(facts, authority=governed_fact_scope)
        assert reloaded[0].alta_posterior_nacimiento_mes == 5
        assert reloaded[0] == load_governed_model(DescendantInfo, original.model_dump(), authority=governed_fact_scope)

    def test_roundtrip_absent_stays_absent(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        original = DescendantInfo(birth_date=date(EXERCISE - 1, 1, 1), meses_madre_trabajo=(5, 6, 7, 8, 9, 10, 11, 12))
        facts = dict(descendant_facts_from_list((original,), authority=governed_fact_scope))

        assert "renta_family.descendiente.0.alta_posterior_nacimiento_mes" not in facts

        reloaded = descendant_list_from_facts(facts, authority=governed_fact_scope)
        assert reloaded[0].alta_posterior_nacimiento_mes is None

    def test_a_corrupted_stored_month_refuses_rather_than_reading_as_absent(
        self, governed_fact_scope: PinnedAuthorityOperation
    ) -> None:
        """Anti-tautology: a malformed stored value must not silently withhold the increment."""
        original = DescendantInfo(
            birth_date=date(EXERCISE - 1, 1, 1),
            meses_madre_trabajo=(5, 6, 7, 8, 9, 10, 11, 12),
            alta_posterior_nacimiento_mes=5,
        )
        facts = dict(descendant_facts_from_list((original,), authority=governed_fact_scope))
        facts["renta_family.descendiente.0.alta_posterior_nacimiento_mes"] = "13"

        with pytest.raises(ProfileAnswerTypeError, match="alta_posterior_nacimiento_mes must be a month 1-12"):
            descendant_list_from_facts(facts, authority=governed_fact_scope)


class TestMaternidadAltaPosteriorIncrementApplies:
    """The engine-side gate: a declared month plus the first-increment-exercise boundary."""

    def test_applies_from_the_first_increment_exercise_when_declared(self) -> None:
        child = DescendantInfo(
            birth_date=date(_ALTA_POSTERIOR_FIRST_EXERCISE, 1, 1),
            meses_madre_trabajo=(5, 6, 7, 8, 9, 10, 11, 12),
            alta_posterior_nacimiento_mes=5,
        )
        assert (
            child.maternidad_alta_posterior_increment_applies(_ALTA_POSTERIOR_FIRST_EXERCISE, context=_FACT_CONTEXT)
            is True
        )

    def test_does_not_apply_before_the_first_increment_exercise_even_when_declared(self) -> None:
        """Same descendant, one filing year earlier: the route does not exist yet."""
        child = DescendantInfo(
            birth_date=date(_ALTA_POSTERIOR_FIRST_EXERCISE - 3, 1, 1),
            meses_madre_trabajo=(5, 6, 7, 8, 9, 10, 11, 12),
            alta_posterior_nacimiento_mes=5,
        )
        earlier = _ALTA_POSTERIOR_FIRST_EXERCISE - 1
        assert child.maternidad_alta_posterior_increment_applies(earlier, context=_FACT_CONTEXT) is False

    def test_does_not_apply_when_nothing_is_declared(self) -> None:
        child = DescendantInfo(birth_date=date(EXERCISE - 1, 1, 1), meses_madre_trabajo=(5, 6, 7, 8, 9, 10, 11, 12))
        assert child.maternidad_alta_posterior_increment_applies(EXERCISE - 1, context=_FACT_CONTEXT) is False


# ---------------------------------------------------------------------------
# CLI helper functions
# ---------------------------------------------------------------------------


class TestCLIHelpers:
    """Unit tests for compute_deduccion_maternidad_0611 (domain arithmetic)."""

    def test_compute_oracle_examples(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        """Domain arithmetic matches the Art. 81 oracle examples."""
        from ..deduccion_maternidad import compute_deduccion_maternidad_0611

        cases = (
            ("two-hijos-full-year", [("0", 12), ("1", 12)], 2400),
            ("two-hijos-partial-and-full", [("0", 6), ("1", 12)], 1800),
            ("one-hijo-cap", [("laia", 12)], 1200),
            ("zero-months", [("0", 0)], 0),
        )
        for case_id, inputs, expected in cases:
            assert (
                compute_deduccion_maternidad_0611(inputs, filing_year=EXERCISE, authority=governed_fact_scope)
                == expected
            ), case_id

    def test_compute_anti_tautology_delta(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        """Incrementing meses from 6 to 12 must change result by exactly 600."""
        from ..deduccion_maternidad import compute_deduccion_maternidad_0611

        r6 = compute_deduccion_maternidad_0611([("0", 6)], filing_year=EXERCISE, authority=governed_fact_scope)
        r12 = compute_deduccion_maternidad_0611([("0", 12)], filing_year=EXERCISE, authority=governed_fact_scope)
        assert r12 - r6 == 600


class TestComputeDeduccionMaternidadAltaPosterior:
    """The Art. 81.1 post-birth alta increment, oracle-anchored on the bundled

    Manual Práctico de Renta 2023 worked example ("Alta en la Seguridad Social
    con posterioridad al nacimiento y 30 días cotizados en el mes de mayo"):
    doña M.D.O had mellizos in January 2023, was not registered with the
    Seguridad Social at the birth, and completed the 30-day minimum
    contribution period in May 2023. Each mellizo contributes 8 months
    (May-December) and receives the 150 euro completion-month increment:
    ``[(8 x 100) + (1 x 150)] = 950`` per mellizo, ``1.900`` for the two
    together. Her older child contributes 4 months (May-August, the month
    before his third birthday) and the same increment: ``[(4 x 100) + (1 x
    150)] = 550``. None of these figures is derivable from the formula under
    test without the increment: every one is the manual's own printed total.
    """

    def test_the_manual_worked_example_reproduces_verbatim(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        """Every printed figure from the manual's own worked example."""
        from ..deduccion_maternidad import compute_deduccion_maternidad_0611

        mellizos_total = compute_deduccion_maternidad_0611(
            [("mellizo_a", 8), ("mellizo_b", 8)],
            filing_year=EXERCISE - 1,
            alta_posterior_hijos=frozenset({"mellizo_a", "mellizo_b"}),
            authority=governed_fact_scope,
        )
        assert mellizos_total == 1900

        one_mellizo = compute_deduccion_maternidad_0611(
            [("mellizo_a", 8)],
            filing_year=EXERCISE - 1,
            alta_posterior_hijos=frozenset({"mellizo_a"}),
            authority=governed_fact_scope,
        )
        assert one_mellizo == 950

        hijo_mayor = compute_deduccion_maternidad_0611(
            [("hijo_mayor", 4)],
            filing_year=EXERCISE - 1,
            alta_posterior_hijos=frozenset({"hijo_mayor"}),
            authority=governed_fact_scope,
        )
        assert hijo_mayor == 550

    def test_the_increment_raises_the_per_hijo_cap_to_1350(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        """A hijo whose months alone would exceed 1.200 is capped at 1.350, not 1.200."""
        from ..deduccion_maternidad import compute_deduccion_maternidad_0611

        capped = compute_deduccion_maternidad_0611(
            [("0", 12)], filing_year=EXERCISE - 1, alta_posterior_hijos=frozenset({"0"}), authority=governed_fact_scope
        )
        assert capped == 1350

    def test_a_hijo_absent_from_alta_posterior_hijos_keeps_the_ordinary_cap(
        self, governed_fact_scope: PinnedAuthorityOperation
    ) -> None:
        """The increment adds to a named hijo only; an unnamed one is untouched."""
        from ..deduccion_maternidad import compute_deduccion_maternidad_0611

        mixed = compute_deduccion_maternidad_0611(
            [("alta", 8), ("ordinary", 8)],
            filing_year=EXERCISE - 1,
            alta_posterior_hijos=frozenset({"alta"}),
            authority=governed_fact_scope,
        )
        assert mixed == 950 + 800

    def test_filing_years_before_the_increment_take_no_increment(
        self, governed_fact_scope: PinnedAuthorityOperation
    ) -> None:
        """The route is year-gated: the SAME pair and hijo id, one year earlier, gets nothing extra.

        Proves the boundary runs both ways: the worked example's exercise grants the
        increment (asserted above) and the year before -- same inputs -- does not.
        """
        from ..deduccion_maternidad import compute_deduccion_maternidad_0611

        before_increment = compute_deduccion_maternidad_0611(
            [("mellizo_a", 8)],
            filing_year=_ALTA_POSTERIOR_FIRST_EXERCISE - 1,
            alta_posterior_hijos=frozenset({"mellizo_a"}),
            authority=governed_fact_scope,
        )
        assert before_increment == 800

    def test_exercise_before_the_increment_never_exceeds_the_ordinary_1200_cap(
        self, governed_fact_scope: PinnedAuthorityOperation
    ) -> None:
        """The raised 1.350 cap must not leak into a filing year before the increment."""
        from ..deduccion_maternidad import compute_deduccion_maternidad_0611

        before_increment_capped = compute_deduccion_maternidad_0611(
            [("0", 12)],
            filing_year=_ALTA_POSTERIOR_FIRST_EXERCISE - 1,
            alta_posterior_hijos=frozenset({"0"}),
            authority=governed_fact_scope,
        )
        assert before_increment_capped == 1200


# ---------------------------------------------------------------------------
# The engine's half of the hybrid: which descendant contributes its months.
# ---------------------------------------------------------------------------


class TestMaternidadEligibleMeses:
    """The month window Art. 81.1 draws from the birth date alone.

    Two boundaries the authority states and neither of which is a year-end age
    test: the month of birth counts in full, and the month the child turns three
    does not count. The second is why a child who turns three mid-year is not
    simply excluded from the period.
    """

    def test_a_child_under_three_all_year_has_every_month(self) -> None:
        assert len(_hijo_menor_3("")._maternidad_eligible_months(EXERCISE, context=_FACT_CONTEXT)) == 12

    def test_the_birth_month_counts_in_full(self) -> None:
        """Born in June 2024: June to December is seven months, not six."""
        child = DescendantInfo(birth_date=date(EXERCISE, 6, 15))

        assert len(child._maternidad_eligible_months(EXERCISE, context=_FACT_CONTEXT)) == 7

    def test_the_month_the_child_turns_three_does_not_count(self) -> None:
        """Born April 2021, turns three in April 2024: January to March only."""
        child = DescendantInfo(birth_date=date(EXERCISE - 3, 4, 15))

        assert len(child._maternidad_eligible_months(EXERCISE, context=_FACT_CONTEXT)) == 3

    def test_a_january_third_birthday_leaves_no_eligible_month(self) -> None:
        child = DescendantInfo(birth_date=date(EXERCISE - 3, 1, 20))

        assert len(child._maternidad_eligible_months(EXERCISE, context=_FACT_CONTEXT)) == 0

    def test_a_leap_day_birth_resolves_without_constructing_a_third_birthday(self) -> None:
        """29 February has no anniversary in a non-leap year; the window still resolves."""
        leap_birth_year = max(year for year in range(EXERCISE - 7, EXERCISE - 2) if calendar.isleap(year))
        child = DescendantInfo(birth_date=date(leap_birth_year, 2, 29))

        assert len(child._maternidad_eligible_months(leap_birth_year + 3, context=_FACT_CONTEXT)) == 1

    def test_a_period_before_the_birth_has_no_eligible_month(self) -> None:
        assert (
            len(
                DescendantInfo(birth_date=date(EXERCISE + 1, 3, 1))._maternidad_eligible_months(
                    EXERCISE, context=_FACT_CONTEXT
                )
            )
            == 0
        )


class TestArt811EntryWindowDivergesFromArt582:
    """The Art. 81.1 entry window is DATE-scoped where Art. 58.2 is PERIOD-scoped.

    Two windows that agree on every case tried are indistinguishable from one
    window, so these cases are chosen to make them disagree, and to disagree in
    BOTH directions for the same child. A late-year inscription is the shape
    that separates them: the entry period is granted whole by the period-scoped
    limb while its earlier months sit outside the date-scoped one, and the
    fourth calendar year is inside the date-scoped one after the period-scoped
    one has closed.
    """

    #: Inscribed 15 November 2021. Art. 58.2 grants periods 2021, 2022 and 2023.
    #: Art. 81.1 runs from November 2021 to October 2024 inclusive.
    with bundled_indexed_authority().operation():
        _ADOPTADO = DescendantInfo(
            birth_date=date(EXERCISE - 8, 3, 2),
            relacion=DescendantRelacion.from_registry("adoptado"),
            inscripcion_registro_civil_date=date(EXERCISE - 3, 11, 15),
            meses_madre_trabajo=tuple(range(1, 13)),
        )

    def test_the_entry_period_is_whole_for_art_58_2_and_partial_for_art_81_1(self) -> None:
        """First direction: the period limb is wider in the year of entry."""
        assert self._ADOPTADO.is_eligible_minimo_incremento_menor_tres(EXERCISE - 3, context=_FACT_CONTEXT) is True
        assert len(self._ADOPTADO._maternidad_entry_window_months(EXERCISE - 3, context=_FACT_CONTEXT)) == 2

    def test_the_fourth_year_is_inside_art_81_1_and_outside_art_58_2(self) -> None:
        """Second direction: the date limb outlives the period limb."""
        assert self._ADOPTADO.is_eligible_minimo_incremento_menor_tres(EXERCISE, context=_FACT_CONTEXT) is False
        assert len(self._ADOPTADO._maternidad_entry_window_months(EXERCISE, context=_FACT_CONTEXT)) == 10

    def test_the_window_is_age_independent(self) -> None:
        """ "Con independencia de la edad del menor": the child was five at inscription.

        The under-three limb contributes nothing for a five-year-old, so every
        eligible month in 2022 came from the entry window.
        """
        assert self._ADOPTADO._maternidad_edad_months(EXERCISE - 2, context=_FACT_CONTEXT) == frozenset()
        assert len(self._ADOPTADO._maternidad_entry_window_months(EXERCISE - 2, context=_FACT_CONTEXT)) == 12
        assert len(self._ADOPTADO._maternidad_eligible_months(EXERCISE - 2, context=_FACT_CONTEXT)) == 12

    def test_a_relacion_the_statute_excludes_opens_no_window(self) -> None:
        """A temporal acogimiento carer takes the tranches and not this limb."""
        temporal = DescendantInfo(
            birth_date=date(EXERCISE - 8, 3, 2),
            relacion=DescendantRelacion.from_registry("acogimiento_temporal"),
            meses_madre_trabajo=tuple(range(1, 13)),
        )

        assert len(temporal._maternidad_entry_window_months(EXERCISE, context=_FACT_CONTEXT)) == 0

    def test_an_entitling_relacion_with_no_recorded_date_opens_no_window(self) -> None:
        """The window has nothing to measure from, so it withholds rather than guesses."""
        undated = DescendantInfo(
            birth_date=date(EXERCISE - 8, 3, 2),
            relacion=DescendantRelacion.from_registry("adoptado"),
            meses_madre_trabajo=tuple(range(1, 13)),
        )

        assert len(undated._maternidad_entry_window_months(EXERCISE, context=_FACT_CONTEXT)) == 0

    def test_a_fostered_then_adopted_child_gets_one_window_not_two(self) -> None:
        """The cap: anchoring on the later event would grant six years, not three."""
        fostered_then_adopted = DescendantInfo(
            birth_date=date(EXERCISE - 8, 3, 2),
            relacion=DescendantRelacion.from_registry("adoptado"),
            acogimiento_resolucion_date=date(EXERCISE - 3, 11, 15),
            inscripcion_registro_civil_date=date(EXERCISE - 1, 6, 1),
            meses_madre_trabajo=tuple(range(1, 13)),
        )

        assert len(fostered_then_adopted._maternidad_entry_window_months(EXERCISE, context=_FACT_CONTEXT)) == 10
        assert len(fostered_then_adopted._maternidad_entry_window_months(EXERCISE + 1, context=_FACT_CONTEXT)) == 0

    def test_no_month_before_the_adoption_is_eligible(self) -> None:
        """An infant born in January and adopted in October yields three months, not twelve.

        The under-three limb runs from the BIRTH month for every relación, so
        unioning the limbs granted the mother January to September — months
        before the child was hers. This is the over-grant case, and it is worth
        two figures rather than one: the under-three limb alone is twelve here.
        """
        infant = DescendantInfo(
            birth_date=date(EXERCISE, 1, 10),
            relacion=DescendantRelacion.from_registry("adoptado"),
            inscripcion_registro_civil_date=date(EXERCISE, 10, 5),
            meses_madre_trabajo=tuple(range(1, 13)),
        )

        assert len(infant._maternidad_edad_months(EXERCISE, context=_FACT_CONTEXT)) == 12
        assert len(infant._maternidad_entry_window_months(EXERCISE, context=_FACT_CONTEXT)) == 3
        assert len(infant._maternidad_eligible_months(EXERCISE, context=_FACT_CONTEXT)) == 3
        assert infant.maternidad_contributing_meses(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) == 3

    def test_the_year_where_union_and_wider_limb_genuinely_differ(self) -> None:
        """The only shape that distinguishes the two candidate rules, and it favours the clip.

        Born April 2021, inscribed February 2024, so 2024 contains BOTH the entry
        month and the third-birthday month. The under-three limb is January to
        March, the entry limb February to December: their union is twelve and the
        wider limb is eleven. The single month that separates them is January —
        before the adoption — so the union is wrong exactly where it differs, and
        the answer is eleven.
        """
        child = DescendantInfo(
            birth_date=date(EXERCISE - 3, 4, 15),
            relacion=DescendantRelacion.from_registry("adoptado"),
            inscripcion_registro_civil_date=date(EXERCISE, 2, 10),
            meses_madre_trabajo=tuple(range(1, 13)),
        )

        assert len(child._maternidad_edad_months(EXERCISE, context=_FACT_CONTEXT)) == 3
        assert len(child._maternidad_entry_window_months(EXERCISE, context=_FACT_CONTEXT)) == 11
        assert len(child._maternidad_eligible_months(EXERCISE, context=_FACT_CONTEXT)) == 11
        assert child.maternidad_contributing_meses(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) == 11

    def test_a_descendant_with_no_entry_date_is_unclipped(self) -> None:
        """The clip must not touch an ordinary child, who has no entry event at all."""
        ordinary = DescendantInfo(birth_date=date(EXERCISE - 2, 6, 1), meses_madre_trabajo=tuple(range(1, 13)))

        assert len(ordinary._maternidad_eligible_months(EXERCISE, context=_FACT_CONTEXT)) == 12
        assert ordinary.maternidad_contributing_meses(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) == 12

    def test_the_entry_window_reaches_the_deduccion(self) -> None:
        """The consumer clause: a window nothing calls is indistinguishable from no window.

        This child is five, so the under-three limb grants nothing. Every month
        that survives here came from the entry window.
        """
        assert self._ADOPTADO._maternidad_edad_months(EXERCISE, context=_FACT_CONTEXT) == frozenset()
        assert len(self._ADOPTADO._maternidad_eligible_months(EXERCISE, context=_FACT_CONTEXT)) == 10
        assert (
            self._ADOPTADO.maternidad_contributing_meses(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) == 10
        )


class TestMaternidadContributingMeses:
    """The child-side condition Art. 81.1 delegates to the mínimo por descendientes.

    The eligibility cases run against the predicate the calculate path actually
    consults.
    """

    def test_an_eligible_child_contributes_its_declared_months(self) -> None:
        assert (
            _hijo_menor_3("1-9").maternidad_contributing_meses(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT)
            == 9
        )

    def test_a_child_over_three_contributes_nothing(self) -> None:
        """Art. 81.1 runs only "hasta que el menor alcance los tres años de edad"."""
        assert (
            _hijo_no_menor_3().maternidad_contributing_meses(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT)
            == 0
        )

    def test_a_non_cohabiting_child_contributes_nothing(self) -> None:
        """The mínimo por descendientes the deduction keys on needs the household limb."""
        child = DescendantInfo(
            birth_date=date(EXERCISE - 2, 6, 1),
            convive_con_contribuyente=False,
            meses_madre_trabajo=tuple(range(1, 13)),
        )

        assert child.maternidad_contributing_meses(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) == 0

    def test_an_eligible_child_with_no_declared_months_contributes_nothing(self) -> None:
        """The employment months stay the operator's: absent means none, never inferred."""
        assert (
            _hijo_menor_3("").maternidad_contributing_meses(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT)
            == 0
        )

    def test_a_child_over_the_rentas_ceiling_contributes_nothing(self) -> None:
        """The added half of the predicate: Art. 58.1 excludes on the descendant's own rentas.

        This case is unreachable through a bare age-and-cohabitation test, which is
        why the deduction keys on the mínimo predicate rather than a bespoke one.
        """
        child = DescendantInfo(
            birth_date=date(EXERCISE - 2, 6, 1),
            rentas_anuales_euros=_THRESHOLDS.rentas_anuales_limite + Decimal("1"),
            meses_madre_trabajo=tuple(range(1, 13)),
        )

        assert child.maternidad_contributing_meses(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) == 0

    def test_declared_months_are_capped_by_the_eligible_window(self) -> None:
        """A turning-three child whose mother worked all year contributes the window.

        Twelve declared months against a three-month window yields three.
        """
        child = DescendantInfo(birth_date=date(EXERCISE - 3, 4, 15), meses_madre_trabajo=tuple(range(1, 13)))

        assert child.maternidad_contributing_meses(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) == 3

    def test_the_cap_never_raises_a_declared_figure(self) -> None:
        """An operator who declared fewer months than the window keeps their figure."""
        child = DescendantInfo(birth_date=date(EXERCISE - 2, 6, 1), meses_madre_trabajo=(1, 2, 3, 4))

        assert child.maternidad_contributing_meses(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) == 4


class TestArt811PopulationGate:
    """Art. 81.1 draws its own line, and it is not the Art. 58.1 assimilated set.

    The authority states the exclusion in terms, and byte-identically in every
    manual vintage the registry serves: the deducción "no resulta aplicable … ni
    cuando se trate de acogimientos familiares simples, de urgencia o
    temporales". Art. 58.1 assimilates exactly that carer, so gating the
    deducción on entitlement to the mínimo granted twelve months the statute
    refuses.
    """

    @staticmethod
    def _under_three(relacion: DescendantRelacion) -> DescendantInfo:
        """A cohabiting child under three all year, differing only in relación."""
        return DescendantInfo(
            birth_date=date(EXERCISE - 1, 5, 1),
            relacion=relacion,
            meses_madre_trabajo=tuple(range(1, 13)),
        )

    def test_a_temporal_acogimiento_carer_contributes_nothing(self) -> None:
        """The over-grant this gate removes: twelve months where none are due."""
        carer = self._under_three(DescendantRelacion.from_registry("acogimiento_temporal"))

        assert carer.is_eligible_ordinary(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) is True
        assert carer.maternidad_contributing_meses(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) == 0

    def test_the_gate_is_not_implied_by_the_minimo_test(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        """Both conditions are load-bearing, which is why they are separate calls.

        The temporal carer above passes the Art. 58.1 test and fails this one.
        Were the two ever merged, that carer would collect again.
        """
        assert DescendantRelacion.from_registry("acogimiento_temporal") not in _ART_81_1_MATERNITY_RELATIONS
        assert DescendantRelacion.from_registry("acogimiento_temporal") not in descendant_relacion_entitling_tokens(
            authority=governed_fact_scope
        )
        assert DescendantRelacion.from_registry("tutela") in _ART_81_1_MATERNITY_RELATIONS
        assert DescendantRelacion.from_registry("tutela") not in descendant_relacion_entitling_tokens(
            authority=governed_fact_scope
        )

    def test_every_admitted_relacion_still_contributes(self) -> None:
        """The gate must exclude one member, not narrow the population generally.

        Tutela is admitted on a positive statement rather than by absence from
        the exclusion list: "en el supuesto de tutela, el tutor tendrá derecho al
        importe de la deducción que corresponda al tiempo que reste hasta que el
        tutelado alcance los tres años de edad".
        """
        for relacion in _ART_81_1_MATERNITY_RELATIONS:
            contributed = self._under_three(relacion).maternidad_contributing_meses(
                EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT
            )
            assert contributed == 12, relacion

    def test_no_relacion_outside_the_declared_set_contributes(self) -> None:
        """Anti-tautology over the axis: the excluded set is exactly the complement.

        Enumerating the enum rather than restating a list means a member added
        later defaults to contributing nothing until it is deliberately admitted,
        which is the under-granting direction.
        """
        for relacion in descendant_relacion_tokens(
            effective_date=_FACT_CONTEXT.filing_period,
            authority=_FACT_CONTEXT.authority,
        ):
            if relacion in _ART_81_1_MATERNITY_RELATIONS:
                continue
            contributed = self._under_three(relacion).maternidad_contributing_meses(
                EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT
            )
            assert contributed == 0, relacion


class TestMesesMaternidadPorDescendienteHasAProductionConsumer:
    """The sparse pairing shape is a domain contract.

    Application reachability of this pairing is owned by the focused application
    test. The domain assertion below keeps the sparse shape explicit: withheld
    descendants are absent rather than represented by zero.
    """

    def test_a_withheld_descendant_is_absent_from_the_pairing_not_zero(self) -> None:
        """The pairing is SPARSE, which the resolver's withheld set depends on.

        Consumers keying on the returned mapping must treat an absent index as
        withheld rather than expecting a zero entry; asserting the shape here
        keeps that contract explicit.
        """
        profile = RentaFamilyProfile(descendientes=(_hijo_no_menor_3(), _hijo_menor_3("1-6")))

        pairs = profile.meses_maternidad_por_descendiente(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT)

        assert dict(pairs).get("0") is None
        assert dict(pairs)["1"] == 6


class TestMesesMaternidadPorDescendiente:
    """The profile-level pairing the calculate path feeds to the deducción."""

    def test_pairs_carry_the_descendant_index_as_the_hijo_id(self) -> None:
        profile = RentaFamilyProfile(descendientes=(_hijo_menor_3("1-12"), _hijo_menor_3("1-6")))

        assert profile.meses_maternidad_por_descendiente(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) == (
            ("0", 12),
            ("1", 6),
        )

    def test_ineligible_descendants_are_omitted_but_do_not_shift_the_indices(self) -> None:
        """A withheld child must not renumber the ones after it.

        The index is the identifier every other descendiente surface addresses a
        child by, so a compacted list would report months against the wrong
        record in any diagnostic that names one.
        """
        profile = RentaFamilyProfile(descendientes=(_hijo_no_menor_3(), _hijo_menor_3("1-6")))

        assert profile.meses_maternidad_por_descendiente(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) == (
            ("1", 6),
        )

    def test_a_profile_with_no_contributing_descendants_pairs_nothing(self) -> None:
        profile = RentaFamilyProfile(descendientes=(_hijo_no_menor_3(),))

        assert profile.meses_maternidad_por_descendiente(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) == ()

    def test_declared_anualidades_suppress_a_dependency_assimilated_descendant(self) -> None:
        """The anualidades carve-out reaches the deducción, not only the mínimo.

        A non-cohabiting but economically dependent descendant is assimilated
        only while the filer declares no anualidades. Reading that flag off the
        profile is what keeps the two answers identical; a pairing that ignored
        it would grant months for a child the mínimo itself withholds.
        """
        dependiente = DescendantInfo(
            birth_date=date(EXERCISE - 2, 6, 1),
            convive_con_contribuyente=False,
            dependencia_economica=True,
            meses_madre_trabajo=tuple(range(1, 13)),
        )

        assimilated = RentaFamilyProfile(descendientes=(dependiente,))
        suppressed = RentaFamilyProfile(
            descendientes=(dependiente,),
            anualidades_alimentos_euros=Decimal("1200"),
        )

        assert assimilated.meses_maternidad_por_descendiente(
            EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT
        ) == (("0", 12),)
        assert (
            suppressed.meses_maternidad_por_descendiente(EXERCISE, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) == ()
        )
