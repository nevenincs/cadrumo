"""Tests for DescendantInfo, derived properties, and Art. 58 mínimo oracle.

Oracle values come from the AEAT Modelo 100 2024 official parameters:
  - primer hijo:             €2,400  (renta-2024-minimo-descendientes-primer-hijo-FILING_YEAR)
  - segundo hijo:            €2,700  (renta-2024-minimo-descendientes-segundo-hijo-FILING_YEAR)
  - tercer hijo:             €4,000  (renta-2024-minimo-descendientes-tercer-hijo-FILING_YEAR)
  - cuarto y siguientes:     €4,500  (renta-2024-minimo-descendientes-cuarto-y-siguientes-FILING_YEAR)
  - menor de 3 años:         €2,800  (renta-2024-minimo-descendientes-menor-tres-anos-FILING_YEAR)

The registry parameters are the authoritative source; oracle test expected
values are derived from those registry-declared amounts, NOT from the formula
under test.

The spec's €2,800 for the bajo-3-años supplement differs from the registry
€2,800 — the registry is authoritative; this test suite uses €2,800.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from cadrumo.core.descendant_relacion import DescendantRelacion
from cadrumo.core.errors.hierarchy import ProfileAnswerTypeError
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.tests.fact_scope import outside_governed_fact_validation
from cadrumo.domain.calculations.registry.tests.published_authority import PublishedGovernedFactSource

from ...calculations.registry.governed_fact_boundary import load_governed_model
from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ..descendant import DescendantInfo, create_descendant_info
from ..descendant_facts import (
    descendant_facts_from_list,
    descendant_list_from_facts,
    parse_descendiente_flag,
)
from ..errors import ProfileValidationError
from ..family_fact_context import FamilyFactResolutionContext
from ..family_profile import RentaFamilyProfile
from .family_counts import descendientes_eligible_minimum, descendientes_menores_3_year_end
from .registry_thresholds import (
    registry_birth_order_amounts,
    registry_fallecimiento_amount,
    registry_menor_tres_supplement,
    registry_thresholds,
)
from .under_three import is_eligible_menor_tres

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


FILING_YEAR = filing_year_envelope().horizon
_BIRTH = date(FILING_YEAR - 4, 3, 15)
_BIRTH_FLAG = f"NACIMIENTO={_BIRTH.isoformat()}"
_FACT_CONTEXT = FamilyFactResolutionContext(
    PublishedGovernedFactSource(),
    date(FILING_YEAR, 12, 31),
    date(FILING_YEAR, 12, 31),
)

# Art. 58 figures for the exercised filing year, read from the registry rather
# than restated: a literal here would decouple these cases from the parameters
# the engine actually resolves (`aeat-registry-authority-flow`).
_MINIMO_1, _MINIMO_2, _MINIMO_3, _MINIMO_4PLUS = registry_birth_order_amounts(FILING_YEAR)
_MENOR_TRES = registry_menor_tres_supplement(FILING_YEAR)
_FALLECIMIENTO = registry_fallecimiento_amount(FILING_YEAR)


def _art58_oracle_cases() -> tuple[tuple[str, tuple[DescendantInfo, ...], Decimal], ...]:
    return (
        (
            "one-descendant-born-prior-year-jan-15",
            (DescendantInfo(birth_date=date(FILING_YEAR - 1, 1, 15)),),
            Decimal("5200"),
        ),
        (
            "two-descendants-both-born-before-the-exercise",
            (
                DescendantInfo(birth_date=date(FILING_YEAR - 6, 5, 1)),
                DescendantInfo(birth_date=date(FILING_YEAR - 4, 8, 10)),
            ),
            _MINIMO_1 + _MINIMO_2,
        ),
        (
            "ines-shape-adopted-in-exercise-05-12",
            (
                DescendantInfo(
                    birth_date=date(FILING_YEAR - 2, 3, 1),
                    relacion=DescendantRelacion.from_registry("adoptado"),
                    inscripcion_registro_civil_date=date(FILING_YEAR, 5, 12),
                ),
            ),
            Decimal("5200"),
        ),
        (
            "late-year-birth-full-annual-amount",
            (DescendantInfo(birth_date=date(FILING_YEAR, 7, 1)),),
            _MINIMO_1 + _MENOR_TRES,
        ),
        (
            "birth-order-ranks-by-birth-date",
            (
                DescendantInfo(birth_date=date(FILING_YEAR - 4, 1, 1)),
                DescendantInfo(birth_date=date(FILING_YEAR - 14, 1, 1)),
            ),
            _MINIMO_1 + _MINIMO_2,
        ),
        (
            "four-descendants-uses-cuarto-y-siguientes",
            tuple(
                DescendantInfo(birth_date=date(y, 1, 1))
                for y in (FILING_YEAR - 19, FILING_YEAR - 16, FILING_YEAR - 13, FILING_YEAR - 10)
            ),
            _MINIMO_1 + _MINIMO_2 + _MINIMO_3 + _MINIMO_4PLUS,
        ),
        (
            "fifth-descendant-repeats-cuarto-y-siguientes",
            tuple(
                DescendantInfo(birth_date=date(y, 1, 1))
                for y in (FILING_YEAR - 19, FILING_YEAR - 16, FILING_YEAR - 13, FILING_YEAR - 10, FILING_YEAR - 8)
            ),
            _MINIMO_1 + _MINIMO_2 + _MINIMO_3 + _MINIMO_4PLUS + _MINIMO_4PLUS,
        ),
        ("no-eligible-descendant-is-zero", (), Decimal("0")),
        (
            "custodia-compartida-halves-descendant-contribution",
            (DescendantInfo(birth_date=date(FILING_YEAR - 9, 1, 1), custodia_compartida=True),),
            _MINIMO_1 * Decimal("0.5"),
        ),
        (
            "custodia-compartida-after-menor-tres-stacking",
            (DescendantInfo(birth_date=date(FILING_YEAR - 1, 1, 15), custodia_compartida=True),),
            (_MINIMO_1 + _MENOR_TRES) * Decimal("0.5"),
        ),
    )


_THRESHOLDS = registry_thresholds(FILING_YEAR)


def _minimo_descendientes_estatal(profile: RentaFamilyProfile) -> Decimal:
    return profile.minimo_descendientes_estatal(
        FILING_YEAR,
        birth_order_amounts=[_MINIMO_1, _MINIMO_2, _MINIMO_3, _MINIMO_4PLUS],
        menor_tres_supplement=_MENOR_TRES,
        fallecimiento_amount=_FALLECIMIENTO,
        thresholds=_THRESHOLDS,
        context=_FACT_CONTEXT,
    )


# ---------------------------------------------------------------------------
# DescendantInfo model validation
# ---------------------------------------------------------------------------


class TestDescendantInfoValidation:
    def test_requires_birth_date(self) -> None:
        # NEGATIVE TEST: deliberately validate without required birth_date.
        with pytest.raises(ValidationError):
            DescendantInfo.model_validate({})

    def test_birth_date_from_iso_string(self) -> None:
        d = DescendantInfo.model_validate({"birth_date": _BIRTH.isoformat()})
        assert d.birth_date == date(FILING_YEAR - 4, 3, 15)

    def test_inscripcion_date_must_be_gte_birth_date(self) -> None:
        with pytest.raises(ValidationError, match="inscripcion_registro_civil_date"):
            DescendantInfo(
                birth_date=date(FILING_YEAR - 4, 6, 1),
                relacion=DescendantRelacion.from_registry("adoptado"),
                inscripcion_registro_civil_date=date(FILING_YEAR - 4, 5, 31),
            )

    def test_acogimiento_date_must_be_gte_birth_date(self) -> None:
        with pytest.raises(ValidationError, match="acogimiento_resolucion_date"):
            DescendantInfo(
                birth_date=date(FILING_YEAR - 4, 6, 1),
                relacion=DescendantRelacion.from_registry("acogimiento_preadoptivo_o_permanente"),
                acogimiento_resolucion_date=date(FILING_YEAR - 4, 5, 31),
            )

    def test_inscripcion_date_equal_to_birth_date_is_accepted(self) -> None:
        d = DescendantInfo(
            birth_date=date(FILING_YEAR - 4, 6, 1),
            relacion=DescendantRelacion.from_registry("adoptado"),
            inscripcion_registro_civil_date=date(FILING_YEAR - 4, 6, 1),
        )
        assert d.inscripcion_registro_civil_date == date(FILING_YEAR - 4, 6, 1)

    def test_entry_dates_in_future_are_rejected(self) -> None:
        with pytest.raises(ValidationError, match="future"):
            DescendantInfo(
                birth_date=date(FILING_YEAR - 24, 1, 1),
                relacion=DescendantRelacion.from_registry("adoptado"),
                inscripcion_registro_civil_date=date(FILING_YEAR + 75, 1, 1),
            )
        with pytest.raises(ValidationError, match="future"):
            DescendantInfo(
                birth_date=date(FILING_YEAR - 24, 1, 1),
                relacion=DescendantRelacion.from_registry("acogimiento_preadoptivo_o_permanente"),
                acogimiento_resolucion_date=date(FILING_YEAR + 75, 1, 1),
            )

    def test_discapacidad_grado_accepts_0_33_65(self) -> None:
        for grade in (0, 33, 65):
            d = DescendantInfo(birth_date=date(FILING_YEAR - 14, 1, 1), discapacidad_grado=grade)
            assert d.discapacidad_grado == grade

    def test_discapacidad_grado_rejects_invalid_value(self, operation: PinnedAuthorityOperation) -> None:
        # NEGATIVE TEST: deliberately invalid grado.
        with outside_governed_fact_validation(), pytest.raises(ValueError, match="governed catalogue accepts"):
            load_governed_model(
                DescendantInfo,
                {"birth_date": date(FILING_YEAR - 14, 1, 1), "discapacidad_grado": 50},
                authority=operation,
            )

    def test_nif_must_be_9_characters(self, operation: PinnedAuthorityOperation) -> None:
        with (
            outside_governed_fact_validation(),
            pytest.raises((ValidationError, ValueError, ProfileValidationError), match="9 characters"),
        ):
            create_descendant_info(
                authority=operation,
                birth_date=date(FILING_YEAR - 14, 1, 1),
                nif="12345",
            )

    def test_blank_nif_is_rejected(self) -> None:
        with pytest.raises((ValidationError, ValueError)):
            DescendantInfo(birth_date=date(FILING_YEAR - 14, 1, 1), nif="  ")

    def test_nif_is_normalised_to_uppercase(self) -> None:
        d = DescendantInfo(birth_date=date(FILING_YEAR - 14, 1, 1), nif="taxidabcd")
        assert d.nif == "TAXIDABCD"

    def test_frozen_model_rejects_mutation(self) -> None:
        d = DescendantInfo(birth_date=date(FILING_YEAR - 14, 1, 1))
        with pytest.raises(ValidationError, match="frozen"):
            d.__setattr__("birth_date", date(FILING_YEAR - 13, 1, 1))


# ---------------------------------------------------------------------------
# DescendantInfo derived methods
# ---------------------------------------------------------------------------


_SUPPORTED_YEARS = PublishedGovernedFactSource().supported_filing_years().years


class TestDescendantInfoAgeCalculation:
    @pytest.mark.parametrize("filing_year", _SUPPORTED_YEARS)
    def test_age_at_year_end_is_1_for_a_january_birth_the_year_before(self, filing_year: int) -> None:
        d = DescendantInfo(birth_date=date(filing_year - 1, 1, 15))
        assert d.age_at_year_end(filing_year) == 1

    def test_age_at_year_end_birthday_on_dec_31(self) -> None:
        d = DescendantInfo(birth_date=date(FILING_YEAR - 2, 12, 31))
        assert d.age_at_year_end(FILING_YEAR) == 2

    @pytest.mark.parametrize("filing_year", _SUPPORTED_YEARS)
    def test_age_at_year_end_is_0_for_a_birth_during_the_year(self, filing_year: int) -> None:
        d = DescendantInfo(birth_date=date(filing_year, 6, 15))
        assert d.age_at_year_end(filing_year) == 0

    def test_is_eligible_ordinary_age_boundary(self) -> None:
        cases = ((date(FILING_YEAR - 24, 1, 1), True), (date(FILING_YEAR - 25, 1, 1), False))
        for birth_date, expected in cases:
            d = DescendantInfo(birth_date=birth_date)
            assert d.is_eligible_ordinary(FILING_YEAR, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) is expected, (
                birth_date
            )

    def test_is_eligible_ordinary_over_25_with_discapacidad_is_true(self) -> None:
        d = DescendantInfo(birth_date=date(1990, 1, 1), discapacidad_grado=33)
        assert d.is_eligible_ordinary(FILING_YEAR, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) is True

    def test_is_eligible_ordinary_non_cohabiting_is_false(self) -> None:
        d = DescendantInfo(birth_date=date(FILING_YEAR - 4, 1, 1), convive_con_contribuyente=False)
        assert d.is_eligible_ordinary(FILING_YEAR, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) is False

    def test_is_eligible_menor_tres_age_1_is_true(self) -> None:
        d = DescendantInfo(birth_date=date(FILING_YEAR - 1, 1, 15))
        assert is_eligible_menor_tres(d, FILING_YEAR, context=_FACT_CONTEXT) is True

    def test_is_eligible_menor_tres_age_3_is_false(self) -> None:
        d = DescendantInfo(birth_date=date(FILING_YEAR - 3, 12, 31))
        assert is_eligible_menor_tres(d, FILING_YEAR, context=_FACT_CONTEXT) is False


# ---------------------------------------------------------------------------
# RentaFamilyProfile derived properties
# ---------------------------------------------------------------------------


class TestRentaFamilyProfileDerivedProperties:
    def test_descendientes_count_empty(self) -> None:
        p = RentaFamilyProfile()
        assert p.descendientes_count == 0

    def test_descendientes_count_matches_tuple_length(self) -> None:
        p = RentaFamilyProfile(
            descendientes=(
                DescendantInfo(birth_date=date(FILING_YEAR - 6, 6, 1)),
                DescendantInfo(birth_date=date(FILING_YEAR - 3, 3, 15)),
            ),
        )
        assert p.descendientes_count == 2

    def test_descendientes_menores_3_count(self) -> None:
        p = RentaFamilyProfile(
            descendientes=(
                DescendantInfo(birth_date=date(FILING_YEAR - 1, 1, 15)),  # age 1 at year-end 2024
                DescendantInfo(birth_date=date(FILING_YEAR - 5, 6, 1)),  # age 5 at year-end 2024
            ),
        )
        assert descendientes_menores_3_year_end(p, FILING_YEAR, context=_FACT_CONTEXT) == 1

    def test_descendientes_eligible_minimum_count(self) -> None:
        p = RentaFamilyProfile(
            descendientes=(
                DescendantInfo(birth_date=date(FILING_YEAR - 24, 1, 1)),  # age 24, eligible
                DescendantInfo(birth_date=date(FILING_YEAR - 25, 1, 1)),  # age 25, not eligible
                DescendantInfo(birth_date=date(1990, 1, 1), discapacidad_grado=33),  # disabled, eligible
            ),
        )
        assert descendientes_eligible_minimum(p, FILING_YEAR, thresholds=_THRESHOLDS, context=_FACT_CONTEXT) == 2


# ---------------------------------------------------------------------------
# Oracle tests — Art. 58/61 mínimo por descendientes engine (registry-authoritative)
#
# The Art. 58.4 grounding is resolved:
# no within-year birth/adoption temporal prorrateo exists in the LIRPF for
# descendientes (Art. 58 has only the two numbered subsections above; Art. 61's
# temporal rules cover only a mid-year death (norma 4a, unrelated to entry
# timing) and ascendientes' half-period residency (norma 5a, scoped away from
# descendientes)). These oracle cases therefore assert the FULL annual
# birth-order amount regardless of the descendant's entry date within the
# year, exercised via RentaFamilyProfile.minimo_descendientes_estatal — the
# production method the registry binding calls, not a re-derived local helper.
# ---------------------------------------------------------------------------


class TestArt58MinimoDescendientesEstatalOracleCases:
    def test_oracle_cases(self) -> None:
        failures: list[str] = []
        for case_id, descendientes, expected in _art58_oracle_cases():
            profile = RentaFamilyProfile(descendientes=descendientes)
            total = _minimo_descendientes_estatal(profile)
            if total != expected:
                failures.append(f"{case_id}: expected {expected}, got {total}")

        assert not failures, "\n".join(failures)

    def test_empty_birth_order_amounts_is_rejected(self) -> None:
        p = RentaFamilyProfile(descendientes=(DescendantInfo(birth_date=date(FILING_YEAR - 9, 1, 1)),))
        with pytest.raises(ProfileValidationError, match="birth_order_amounts"):
            p.minimo_descendientes_estatal(
                FILING_YEAR,
                birth_order_amounts=[],
                menor_tres_supplement=_MENOR_TRES,
                fallecimiento_amount=_FALLECIMIENTO,
                thresholds=_THRESHOLDS,
                context=_FACT_CONTEXT,
            )


# ---------------------------------------------------------------------------
# Roundtrip test for DescendantInfo serialisation via facts
# ---------------------------------------------------------------------------


class TestDescendantFactsRoundtrip:
    def test_two_descendientes_roundtrip_via_facts(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        """Save 2 DescendantInfo → flat facts → reload → assert equality."""
        d1 = DescendantInfo(
            birth_date=date(FILING_YEAR - 4, 3, 15),
            discapacidad_grado=33,
            nif="TAXIDABCD",
        )
        d2 = DescendantInfo(
            birth_date=date(FILING_YEAR - 2, 11, 5),
            relacion=DescendantRelacion.from_registry("adoptado"),
            inscripcion_registro_civil_date=date(FILING_YEAR - 1, 4, 1),
            convive_con_contribuyente=True,
        )
        original = (d1, d2)
        facts = descendant_facts_from_list(original, authority=governed_fact_scope)
        fact_dict = dict(facts)
        reloaded = descendant_list_from_facts(fact_dict, authority=governed_fact_scope)
        assert reloaded == tuple(
            load_governed_model(DescendantInfo, d.model_dump(), authority=governed_fact_scope) for d in original
        )

    def test_anti_tautology_missing_birth_date_drops_entry(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        """Anti-tautology: removing birth_date from facts → entry is silently dropped on reload.

        The contract is: an entry without birth_date cannot be reconstructed;
        the reload skips it. This proves the roundtrip does not silently accept
        corrupted data and reconstruct a wrong DescendantInfo.
        """
        d = DescendantInfo(birth_date=date(FILING_YEAR - 4, 6, 1))
        facts = dict(descendant_facts_from_list((d,), authority=governed_fact_scope))
        facts.pop("renta_family.descendiente.0.birth_date")
        reloaded = descendant_list_from_facts(facts, authority=governed_fact_scope)
        assert len(reloaded) == 0

    def test_count_fact_is_stored(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        d = DescendantInfo(birth_date=date(FILING_YEAR - 6, 1, 1))
        facts = dict(descendant_facts_from_list((d,), authority=governed_fact_scope))
        assert facts["renta_family.descendientes_count"] == "1"


# ---------------------------------------------------------------------------
# parse_descendiente_flag
# ---------------------------------------------------------------------------


class TestParseDescendienteFlag:
    def test_nacimiento_only(self, operation: PinnedAuthorityOperation) -> None:
        with outside_governed_fact_validation():
            d = parse_descendiente_flag(f"{_BIRTH_FLAG}", authority=operation)
        assert d.birth_date == date(FILING_YEAR - 4, 3, 15)
        assert d.relacion == DescendantRelacion.from_registry("descendiente")
        assert d.inscripcion_registro_civil_date is None
        assert d.acogimiento_resolucion_date is None
        assert d.convive_con_contribuyente is True
        assert d.discapacidad_grado is None

    def test_full_flag(self) -> None:
        d = parse_descendiente_flag(
            f"{_BIRTH_FLAG},RELACION=adoptado,INSCRIPCION={date(FILING_YEAR, 5, 12).isoformat()},"
            f"ACOGIMIENTO={date(FILING_YEAR - 2, 1, 10).isoformat()},DISCAPACIDAD=33,CONVIVENCIA=false,NIF=12.345.678-z",
            authority=PublishedGovernedFactSource(),
        )
        assert d.birth_date == date(FILING_YEAR - 4, 3, 15)
        assert d.relacion == DescendantRelacion.from_registry("adoptado")
        assert d.inscripcion_registro_civil_date == date(FILING_YEAR, 5, 12)
        assert d.acogimiento_resolucion_date == date(FILING_YEAR - 2, 1, 10)
        assert d.discapacidad_grado == 33
        assert d.convive_con_contribuyente is False
        assert d.nif == "12345678Z"

    @pytest.mark.parametrize("nif", ["TAXIDABCD", "12345678A", "12.345.678-A"])
    def test_a_nif_the_identity_authority_refuses_is_refused_by_key_without_echoing_it(self, nif: str) -> None:
        with pytest.raises(ProfileAnswerTypeError, match="NIF is not a valid") as raised:
            parse_descendiente_flag(f"{_BIRTH_FLAG},NIF={nif}", authority=PublishedGovernedFactSource())
        assert raised.value.context == {"key": "NIF"}
        assert nif not in str(raised.value)

    def test_missing_nacimiento_raises_value_error(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        with pytest.raises(ProfileAnswerTypeError, match="NACIMIENTO"):
            parse_descendiente_flag(
                f"INSCRIPCION={date(FILING_YEAR, 5, 12).isoformat()}", authority=governed_fact_scope
            )

    def test_invalid_discapacidad_raises_value_error(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        with pytest.raises(ProfileAnswerTypeError, match="DISCAPACIDAD"):
            parse_descendiente_flag(
                f"NACIMIENTO={date(FILING_YEAR - 4, 1, 1).isoformat()},DISCAPACIDAD=50", authority=governed_fact_scope
            )

    def test_case_insensitive_keys(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        d = parse_descendiente_flag(_BIRTH_FLAG.lower(), authority=governed_fact_scope)
        assert d.birth_date == date(FILING_YEAR - 4, 3, 15)

    @pytest.mark.parametrize(
        ("spelling", "expected"),
        (
            pytest.param("sí", True, id="si-accented"),
            pytest.param("si", True, id="si-bare"),
            pytest.param("s", True, id="s-abbreviated"),
            pytest.param("verdadero", True, id="verdadero"),
            pytest.param("no", False, id="no"),
            pytest.param("n", False, id="n-abbreviated"),
            pytest.param("falso", False, id="falso"),
        ),
    )
    def test_convivencia_reads_the_spanish_a_taxpayer_actually_writes(
        self, spelling: str, expected: bool, governed_fact_scope: PinnedAuthorityOperation
    ) -> None:
        """Every spelling the canonical vocabulary accepts reads the same way here."""
        d = parse_descendiente_flag(f"{_BIRTH_FLAG},CONVIVENCIA={spelling}", authority=governed_fact_scope)

        assert d.convive_con_contribuyente is expected

    @pytest.mark.parametrize("key", ("CONVIVENCIA", "CUSTODIA"))
    def test_an_unreadable_yes_no_refuses_rather_than_claiming(
        self, key: str, governed_fact_scope: PinnedAuthorityOperation
    ) -> None:
        """A word the vocabulary cannot read must not resolve to a deduction.

        Both fields used to answer silently, and both answered in the
        direction that claims: ``CONVIVENCIA`` resolved an unreadable word to
        ``True`` (Art. 58 cohabitation, which qualifies the descendant at
        all), while ``CUSTODIA`` resolved it to ``False`` (the full mínimo
        rather than the Art. 61 half). Opposite booleans, same direction.
        """
        with pytest.raises(ProfileAnswerTypeError, match=key):
            parse_descendiente_flag(f"{_BIRTH_FLAG},{key}=quizas", authority=governed_fact_scope)

    @pytest.mark.parametrize(
        "flag",
        (
            "NACIMIENTO=soon",
            f"{_BIRTH_FLAG},INSCRIPCION={date(FILING_YEAR, 5, 15).strftime('%d/%m/%Y')}",
            f"{_BIRTH_FLAG},ACOGIMIENTO=later",
            f"{_BIRTH_FLAG},FALLECIMIENTO={FILING_YEAR}-13-40",
            f"{_BIRTH_FLAG},DISCAPACIDAD=high",
            f"{_BIRTH_FLAG},ALTA_POSTERIOR_MES=may",
            f"{_BIRTH_FLAG},GASTOS_GUARDERIA=--5",
        ),
    )
    def test_an_unreadable_date_or_number_is_an_answer_error(
        self, flag: str, governed_fact_scope: PinnedAuthorityOperation
    ) -> None:
        """A mistyped value is the operator's to fix, never an internal failure.

        Reproduction: ``config profile descendiente add --descendiente
        NACIMIENTO=soon`` exited 6 with an internal error. The date and
        whole-number keys were read with the bare parsers, whose ``ValueError``
        the CLI boundary cannot tell from a defect.
        """
        with pytest.raises(ProfileAnswerTypeError):
            parse_descendiente_flag(flag, authority=governed_fact_scope)

    def test_the_yes_no_refusal_lists_the_spellings_it_accepts(
        self, governed_fact_scope: PinnedAuthorityOperation
    ) -> None:
        """The refusal has to teach the vocabulary, not just reject the word."""
        with pytest.raises(ProfileAnswerTypeError) as caught:
            parse_descendiente_flag(f"{_BIRTH_FLAG},CONVIVENCIA=quizas", authority=governed_fact_scope)

        message = str(caught.value)
        assert "sí" in message and "no" in message, "must name the Spanish spellings"
        assert "quizas" in message, "must echo what the operator wrote"

    def test_an_absent_yes_no_still_takes_its_documented_default(
        self, governed_fact_scope: PinnedAuthorityOperation
    ) -> None:
        """Refusing an unreadable VALUE must not start refusing an absent one.

        The two defaults are the flag's published contract and point opposite
        ways, so a guard that collapsed absence into the refusal would break
        every short-form invocation.
        """
        d = parse_descendiente_flag(f"{_BIRTH_FLAG}", authority=governed_fact_scope)

        assert d.convive_con_contribuyente is True
        assert d.custodia_compartida is False
