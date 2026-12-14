"""The relación axis and the two Art. 58.2 entry-event anchors.

LIRPF draws the descendant line twice and the two lines do not coincide:
Art. 58.1 assimilates "tutela y acogimiento" for the tranche amounts, while
Art. 58.2 grants the under-three increase, age-independently, only "en los
supuestos de adopción o acogimiento, tanto preadoptivo como permanente". The
gap between those two sentences is a real household — a temporal acogimiento
carer — and every test here exists because that household is silently
mis-served by any model that cannot name it.

The assertions are STRUCTURAL rather than numeric: which statutory limb fires
for which relación, and which date anchors the window. No euro figure is
computed or expected, so nothing here re-derives a registry formula against
itself. The monetary side is grounded separately against the bundled AEAT
worked example, whose child is adopted — which evidences the adopción route
only, and is precisely why the acogimiento and tutela routes need their own
structural coverage.
"""

from __future__ import annotations

from datetime import date
from functools import cache

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.fact_scope import outside_governed_fact_validation
from cadrumo.domain.calculations.registry.tests.published_authority import PublishedGovernedFactSource

from ....core.descendant_relacion import DescendantRelacion
from ....core.errors.hierarchy import ProfileAnswerTypeError
from ...calculations.registry.descendant_relacion_catalogue import (
    descendant_relacion_entitling_tokens,
    descendant_relacion_tokens,
)
from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ..descendant import DescendantInfo, create_descendant_info
from ..descendant_facts import (
    descendant_facts_from_list,
    descendant_list_from_facts,
    parse_descendiente_flag,
)
from ..descendant_maternity import art_81_1_maternity_relations
from ..errors import ProfileValidationError
from ..family_fact_context import FamilyFactResolutionContext

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


#: A filing year comfortably after every entry event used below.
_YEAR = filing_year_envelope().horizon

#: Born long before the filing year, so the ordinary under-three limb is dead
#: and only the age-independent entry-event limb can grant the increase. Every
#: entitlement assertion below is therefore about the limb under test.
_OLD_BIRTH = date(_YEAR - 14, 1, 1)


@cache
def _family_context(filing_year: int) -> FamilyFactResolutionContext:
    coordinate = date(filing_year, 12, 31)
    return FamilyFactResolutionContext(
        authority=PublishedGovernedFactSource(),
        filing_period=coordinate,
        devengo_date=coordinate,
    )


_FACT_CONTEXT = _family_context(_YEAR)


def _older_child(
    relacion: DescendantRelacion,
    *,
    inscripcion_registro_civil_date: date | None = None,
    acogimiento_resolucion_date: date | None = None,
) -> DescendantInfo:
    return DescendantInfo(
        birth_date=_OLD_BIRTH,
        relacion=relacion,
        inscripcion_registro_civil_date=inscripcion_registro_civil_date,
        acogimiento_resolucion_date=acogimiento_resolucion_date,
    )


# ── the boundary the axis exists to draw ────────────────────────────────────


def test_temporal_acogimiento_takes_the_tranche_and_not_the_increase() -> None:
    """The household that has no honest value without this member.

    Art. 58.1 assimilates acogimiento generally, so a temporal carer is a
    descendant for the tranche amounts. Art. 58.2 qualifies its acogimiento as
    "tanto preadoptivo como permanente", so the same carer is excluded from the
    increase. With a single collapsed acogimiento member this carer would have
    had to select the entitling one and would have taken an increase the
    statute withholds -- an over-grant produced by the axis meant to correct an
    under-grant.
    """
    carer = _older_child(DescendantRelacion.from_registry("acogimiento_temporal"))

    assert carer.meets_non_income_conditions(_YEAR, context=_FACT_CONTEXT) is True
    assert carer.is_eligible_minimo_incremento_menor_tres(_YEAR, context=_FACT_CONTEXT) is False


def test_tutela_takes_the_tranche_and_not_the_increase() -> None:
    """Art. 58.1 names tutela; Art. 58.2 omits it. One word of scope difference."""
    guardian = _older_child(DescendantRelacion.from_registry("tutela"))

    assert guardian.meets_non_income_conditions(_YEAR, context=_FACT_CONTEXT) is True
    assert guardian.is_eligible_minimo_incremento_menor_tres(_YEAR, context=_FACT_CONTEXT) is False


@pytest.mark.parametrize(
    "relacion",
    sorted(
        descendant_relacion_entitling_tokens(
            effective_date=_FACT_CONTEXT.filing_period,
            authority=_FACT_CONTEXT.authority,
        )
    ),
)
def test_every_entitling_relacion_opens_the_window_with_its_own_anchor(
    relacion: DescendantRelacion,
) -> None:
    """Both members the statute names take the increase, each from its own date."""
    anchor = date(_YEAR, 3, 1)
    child = (
        _older_child(relacion, inscripcion_registro_civil_date=anchor)
        if relacion == DescendantRelacion.from_registry("adoptado")
        else _older_child(relacion, acogimiento_resolucion_date=anchor)
    )

    assert child.is_eligible_minimo_incremento_menor_tres(_YEAR, context=_FACT_CONTEXT) is True


def test_the_increase_is_age_independent_for_an_entitling_relacion() -> None:
    """Art. 58.2: "con independencia de la edad del menor".

    A child adopted at fourteen qualifies. The engine's age-only predicate
    granted this household nothing for three years running, which is the defect
    the entry-event limb closes.
    """
    teenager = DescendantInfo(
        birth_date=date(_YEAR - 14, 1, 1),
        relacion=DescendantRelacion.from_registry("adoptado"),
        inscripcion_registro_civil_date=date(_YEAR, 6, 1),
    )

    assert teenager.age_at_year_end(_YEAR) == 14
    assert teenager.is_eligible_minimo_incremento_menor_tres(_YEAR, context=_FACT_CONTEXT) is True


# ── the window is a CAP, not a restart ──────────────────────────────────────


def test_a_fostered_then_adopted_child_gets_three_periods_in_total_not_six() -> None:
    """The authority's own worked example, and the reason both dates are kept.

    Where circumstances change -- an adoption following a fostering -- the
    increase continues for the REMAINING periods up to a maximum of three. A
    model anchoring on whichever event it happened to hold would restart the
    count on the adoption and grant six periods where the law allows three,
    which under-declares.
    """
    # The window facts start where the registry declares them; the fostering
    # year is the first year they resolve for.
    with bundled_indexed_authority().operation() as operation:
        fact = operation.governed_fact("madrid-birth-adoption-following-periods")
        first_year = max(
            operation.supported_filing_years().floor,
            min(variant.valid_from.year for variant in fact.variants if variant.valid_from is not None),
        )
    fostering = date(first_year, 5, 1)
    child = DescendantInfo(
        birth_date=_OLD_BIRTH,
        relacion=DescendantRelacion.from_registry("adoptado"),
        acogimiento_resolucion_date=fostering,
        inscripcion_registro_civil_date=date(first_year + 2, 6, 1),
    )

    assert child.art_58_2_entry_date(authority=_FACT_CONTEXT.authority) == fostering
    granted = [
        year
        for year in range(first_year, first_year + 4)
        if child.is_eligible_minimo_incremento_menor_tres(year, context=_family_context(year))
    ]
    assert granted == [first_year, first_year + 1, first_year + 2]


def test_the_madrid_window_anchors_on_the_adoption_while_art_58_2_anchors_earlier() -> None:
    """Three consumers, two anchors for one child -- why one general date fails.

    The autonomic nacimiento/adopción deducción keys on nacimiento and adopción
    only, so it counts from the inscription. Art. 58.2 counts from the first
    entitling event, which for this child is the earlier fostering. A single
    entry-event field would have to serve both and would silently apply one
    statute's window to the other's deducción.
    """
    child = DescendantInfo(
        birth_date=_OLD_BIRTH,
        relacion=DescendantRelacion.from_registry("adoptado"),
        acogimiento_resolucion_date=date(_YEAR - 5, 5, 1),
        inscripcion_registro_civil_date=date(_YEAR - 2, 6, 1),
    )

    assert child.entry_year() == (_YEAR - 2)
    assert child.art_58_2_entry_date(authority=_FACT_CONTEXT.authority) == date(_YEAR - 5, 5, 1)


# ── coherence: refuse the excluded case, allow the incomplete one ────────────


@pytest.mark.parametrize(
    ("relacion", "field"),
    [
        (DescendantRelacion.from_registry("tutela"), "inscripcion_registro_civil_date"),
        (DescendantRelacion.from_registry("tutela"), "acogimiento_resolucion_date"),
        (DescendantRelacion.from_registry("acogimiento_temporal"), "inscripcion_registro_civil_date"),
        (DescendantRelacion.from_registry("acogimiento_temporal"), "acogimiento_resolucion_date"),
        (DescendantRelacion.from_registry("descendiente"), "inscripcion_registro_civil_date"),
        (DescendantRelacion.from_registry("descendiente"), "acogimiento_resolucion_date"),
        (DescendantRelacion.from_registry("acogimiento_preadoptivo_o_permanente"), "inscripcion_registro_civil_date"),
    ],
)
def test_an_entry_date_under_an_excluded_relacion_refuses(
    relacion: DescendantRelacion,
    field: str,
) -> None:
    """Silent tolerance is how the excluded case becomes reachable.

    These records have exactly one date field the operator could reach for, so
    tolerating a value there would leave an entitling anchor sitting on a
    record the statute excludes -- and any consumer reading the date without
    re-checking the relación would grant the increase.
    """
    anchor = date(_YEAR - 4, 1, 1)
    with outside_governed_fact_validation(), pytest.raises(ProfileValidationError):
        if field == "inscripcion_registro_civil_date":
            create_descendant_info(
                authority=_FACT_CONTEXT.authority,
                birth_date=_OLD_BIRTH,
                relacion=relacion,
                inscripcion_registro_civil_date=anchor,
            )
        else:
            create_descendant_info(
                authority=_FACT_CONTEXT.authority,
                birth_date=_OLD_BIRTH,
                relacion=relacion,
                acogimiento_resolucion_date=anchor,
            )


def test_an_unstated_relacion_with_an_inscription_reads_as_adoptado() -> None:
    """Same information, no guess.

    Nothing but an adoption carries a Registro Civil inscription for this
    purpose, so a record supplying one has already stated its relación. This is
    a reading rather than an inference about a case the operator left open --
    which is why the acogimiento date, compatible with two members the statute
    treats oppositely, gets no equivalent.
    """
    with outside_governed_fact_validation():
        child = create_descendant_info(
            authority=_FACT_CONTEXT.authority,
            birth_date=_OLD_BIRTH,
            inscripcion_registro_civil_date=date(_YEAR, 2, 1),
        )

    assert child.relacion == DescendantRelacion.from_registry("adoptado")
    assert child.is_eligible_minimo_incremento_menor_tres(_YEAR, context=_FACT_CONTEXT) is True


def test_an_unstated_relacion_defaults_to_the_ordinary_descendant() -> None:
    """Absence of the fact means an ordinary descendant, the overwhelming case."""
    with outside_governed_fact_validation():
        child = create_descendant_info(authority=_FACT_CONTEXT.authority, birth_date=_OLD_BIRTH)
    assert child.relacion == DescendantRelacion.from_registry("descendiente")


# ── the entry doors carry the axis ──────────────────────────────────────────


def test_the_flag_parser_reads_every_relacion_member() -> None:
    """No member is reachable only through the model.

    A member the CLI cannot express is a member the operator does not have, and
    the temporal carer would be back to choosing an entitling relación.
    """
    with outside_governed_fact_validation():
        for member in descendant_relacion_tokens(
            effective_date=_FACT_CONTEXT.filing_period,
            authority=_FACT_CONTEXT.authority,
        ):
            parsed = parse_descendiente_flag(
                f"NACIMIENTO=2010-01-01,RELACION={member.value}",
                authority=_FACT_CONTEXT.authority,
            )
            assert parsed.relacion == member


def test_the_flag_parser_refuses_a_relacion_outside_the_closed_set() -> None:
    """An unreadable token refuses rather than resolving to the ordinary default.

    The default is not a neutral fallback here: resolving a corrupted
    ``acogimiento_temporal`` onto it would strip the record of the one
    distinction keeping the Art. 58.2 increase away from that carer.
    """
    with outside_governed_fact_validation(), pytest.raises(ProfileAnswerTypeError):
        parse_descendiente_flag(
            f"NACIMIENTO={date(_YEAR - 14, 1, 1).isoformat()},RELACION=acogimiento",
            authority=_FACT_CONTEXT.authority,
        )


def test_the_flag_parser_carries_both_entry_dates_for_a_fostered_then_adopted_child() -> None:
    """The cap shape has to be expressible non-interactively, not only in the wizard."""
    with outside_governed_fact_validation():
        parsed = parse_descendiente_flag(
            f"NACIMIENTO={_OLD_BIRTH.isoformat()},RELACION=adoptado,"
            f"ACOGIMIENTO={date(_YEAR - 5, 5, 1).isoformat()},INSCRIPCION={date(_YEAR - 2, 6, 1).isoformat()}",
            authority=_FACT_CONTEXT.authority,
        )

    assert parsed.art_58_2_entry_date(authority=_FACT_CONTEXT.authority) == date(_YEAR - 5, 5, 1)


# ── persistence boundary ────────────────────────────────────────────────────


def _maximal_descendants() -> tuple[DescendantInfo, ...]:
    """One record per relación, every defaultable field set to a NON-default value.

    A save-drops-field regression is invisible when the fixture uses the
    default, so nothing here is left at one: the ordinary record carries an
    explicit relación that happens to equal the default and is checked by
    equality, and the two entitling records carry every date their relación
    permits.
    """

    def _member(
        *,
        birth_date: date,
        relacion: DescendantRelacion,
        acogimiento_resolucion_date: date | None = None,
        inscripcion_registro_civil_date: date | None = None,
    ) -> DescendantInfo:
        # The eight shared fields carry the non-default values this fixture is
        # about; only the per-relación axes vary between members.
        return DescendantInfo(
            birth_date=birth_date,
            relacion=relacion,
            acogimiento_resolucion_date=acogimiento_resolucion_date,
            inscripcion_registro_civil_date=inscripcion_registro_civil_date,
            discapacidad_grado=33,
            convive_con_contribuyente=False,
            custodia_compartida=True,
            presenta_declaracion_propia=True,
            prorrata_minimo=True,
            meses_madre_trabajo=(1, 2, 3, 4, 5, 6, 7),
            gastos_guarderia_euros=1200,
            nif="00000000T",
        )

    return (
        _member(birth_date=date(_YEAR - 13, 2, 3), relacion=DescendantRelacion.from_registry("descendiente")),
        _member(
            birth_date=date(_YEAR - 12, 3, 4),
            relacion=DescendantRelacion.from_registry("adoptado"),
            acogimiento_resolucion_date=date(_YEAR - 6, 4, 5),
            inscripcion_registro_civil_date=date(_YEAR - 4, 5, 6),
        ),
        _member(
            birth_date=date(_YEAR - 11, 4, 5),
            relacion=DescendantRelacion.from_registry("acogimiento_preadoptivo_o_permanente"),
            acogimiento_resolucion_date=date(_YEAR - 5, 6, 7),
        ),
        _member(birth_date=date(_YEAR - 10, 5, 6), relacion=DescendantRelacion.from_registry("acogimiento_temporal")),
        _member(birth_date=date(_YEAR - 9, 6, 7), relacion=DescendantRelacion.from_registry("tutela")),
    )


def test_every_relacion_survives_the_fact_boundary_with_strict_equality() -> None:
    """Save to flat facts, reload, and assert the records are identical.

    Strict equality over the whole tuple rather than a field spot-check: a
    partial comparison is how a dropped field survives a roundtrip test.
    """
    original = _maximal_descendants()

    with outside_governed_fact_validation():
        reloaded = descendant_list_from_facts(
            dict(descendant_facts_from_list(original, authority=_FACT_CONTEXT.authority)),
            authority=_FACT_CONTEXT.authority,
        )

    assert reloaded == original


def test_deleting_the_stored_relacion_changes_the_reloaded_record() -> None:
    """Anti-tautology proof: the roundtrip above is actually carrying the field.

    If this passed while the boundary was broken, every roundtrip assertion in
    this module would be meaningless. Deleting the stored token must be
    OBSERVABLE -- and observable in the safe direction: the temporal carer's
    record degrades to an ordinary descendant, which withholds nothing it was
    entitled to, rather than silently becoming an entitling one.
    """
    with outside_governed_fact_validation():
        temporal = create_descendant_info(
            authority=_FACT_CONTEXT.authority,
            birth_date=_OLD_BIRTH,
            relacion=DescendantRelacion.from_registry("acogimiento_temporal"),
        )
        facts = dict(descendant_facts_from_list((temporal,), authority=_FACT_CONTEXT.authority))
        assert facts.pop("renta_family.descendiente.0.relacion") == "acogimiento_temporal"

        (reloaded,) = descendant_list_from_facts(facts, authority=_FACT_CONTEXT.authority)

    assert reloaded != temporal
    assert reloaded.relacion == DescendantRelacion.from_registry("descendiente")
    assert reloaded.is_eligible_minimo_incremento_menor_tres(_YEAR, context=_FACT_CONTEXT) is False


def test_corrupting_the_stored_relacion_refuses_rather_than_coercing() -> None:
    """A present-but-unreadable token is refused, not resolved to the default."""
    with outside_governed_fact_validation():
        child = create_descendant_info(
            authority=_FACT_CONTEXT.authority,
            birth_date=_OLD_BIRTH,
            relacion=DescendantRelacion.from_registry("tutela"),
        )
        facts = dict(descendant_facts_from_list((child,), authority=_FACT_CONTEXT.authority))
        facts["renta_family.descendiente.0.relacion"] = "acogimiento"

        with pytest.raises(ProfileAnswerTypeError):
            descendant_list_from_facts(facts, authority=_FACT_CONTEXT.authority)


def test_a_stored_entry_date_under_an_excluded_relacion_refuses_on_reload() -> None:
    """The excluded case cannot be smuggled in by editing the fact index.

    The coherence rule is enforced by the canonical record itself, so it holds
    on every read path rather than only at the doors that happen to check.
    """
    with outside_governed_fact_validation():
        child = create_descendant_info(
            authority=_FACT_CONTEXT.authority,
            birth_date=_OLD_BIRTH,
            relacion=DescendantRelacion.from_registry("acogimiento_temporal"),
        )
        facts = dict(descendant_facts_from_list((child,), authority=_FACT_CONTEXT.authority))
        facts["renta_family.descendiente.0.acogimiento_resolucion"] = date(_YEAR - 4, 1, 1).isoformat()

        with pytest.raises(ProfileValidationError):
            descendant_list_from_facts(facts, authority=_FACT_CONTEXT.authority)


class TestGuardaYCustodiaJudicial:
    """The third Art. 58.1 category, which three statutes treat three ways.

    A minor whose guarda y custodia the filer holds by resolución judicial is
    assimilated for the tranches, excluded from the entry-event window, and
    excluded BY NAME from the deducción por maternidad. It is a distinct legal
    BASIS, which is why it is a member here, and not a generational degree,
    which is why nieto is not.
    """

    @staticmethod
    def _child(*, acogimiento_resolucion_date: date | None = None) -> DescendantInfo:
        return DescendantInfo(
            birth_date=_OLD_BIRTH,
            relacion=DescendantRelacion.from_registry("guarda_y_custodia_judicial"),
            acogimiento_resolucion_date=acogimiento_resolucion_date,
        )

    def test_art_58_1_assimilates_it_so_the_tranches_apply(self) -> None:
        """Positively assimilated, as a third category beside tutela and acogimiento.

        "o, fuera de los casos anteriores, a quienes tengan atribuida por
        resolución judicial su guarda y custodia". The ordinary predicate does
        not read relación at all, so this asserts the axis did not accidentally
        acquire a gate that would exclude the new member from the mínimo.
        """
        from .registry_thresholds import registry_thresholds

        assert (
            self._child().is_eligible_ordinary(
                _YEAR,
                thresholds=registry_thresholds(_YEAR),
                context=_FACT_CONTEXT,
            )
            is True
        )

    def test_it_never_opens_the_art_58_2_entry_event_window(self) -> None:
        """Absent from "adopción o acogimiento, tanto preadoptivo como permanente"."""
        assert DescendantRelacion.from_registry(
            "guarda_y_custodia_judicial"
        ) not in descendant_relacion_entitling_tokens(
            effective_date=_FACT_CONTEXT.filing_period,
            authority=_FACT_CONTEXT.authority,
        )

    def test_it_cannot_carry_an_entry_event_date(self) -> None:
        """The record refuses the anchor, so the window is unreachable by any door.

        Membership in the entitling set is the permission set for the date, so
        this is the behavioural half of the assertion above rather than a
        restatement of it.
        """
        with outside_governed_fact_validation(), pytest.raises(ProfileValidationError):
            create_descendant_info(
                authority=_FACT_CONTEXT.authority,
                birth_date=_OLD_BIRTH,
                relacion=DescendantRelacion.from_registry("guarda_y_custodia_judicial"),
                acogimiento_resolucion_date=date(_YEAR - 4, 1, 1),
            )

    def test_it_is_excluded_from_the_art_81_1_maternidad_population(self) -> None:
        """Excluded by NAME, not merely by absence from the admitted set.

        "la deducción no resulta aplicable ... ni en los casos de menores
        respecto de los que se tenga la guarda y custodia por resolución
        judicial". The whole-enum enumeration in the maternidad module already
        proves a non-member contributes zero months; this pins WHY this member
        is a non-member, so a later reader does not admit it on the assumption
        that its omission was an oversight.
        """
        assert DescendantRelacion.from_registry("guarda_y_custodia_judicial") not in art_81_1_maternity_relations(
            context=_FACT_CONTEXT
        )

    def test_the_entry_surface_ships_with_the_member(self) -> None:
        """A member no operator can select is not a modelled case."""
        with outside_governed_fact_validation():
            parsed = parse_descendiente_flag(
                f"NACIMIENTO={_OLD_BIRTH.isoformat()},RELACION=guarda_y_custodia_judicial",
                authority=_FACT_CONTEXT.authority,
            )

        assert parsed.relacion == DescendantRelacion.from_registry("guarda_y_custodia_judicial")

    def test_it_survives_the_fact_roundtrip(self) -> None:
        """The relación is persisted and reloaded rather than defaulting back.

        The default is the ORDINARY descendant, which is Art. 81.1-admitted, so
        a member that silently defaulted on reload would restore the very
        over-grant this member removes.
        """
        original = (self._child(),)
        with outside_governed_fact_validation():
            reloaded = descendant_list_from_facts(
                dict(descendant_facts_from_list(original, authority=_FACT_CONTEXT.authority)),
                authority=_FACT_CONTEXT.authority,
            )

        assert reloaded == original
        assert reloaded[0].relacion == DescendantRelacion.from_registry("guarda_y_custodia_judicial")


def test_no_grandchild_member_exists_on_the_relacion_axis() -> None:
    """Guards the decision NOT to encode generational degree on this axis.

    Hijo, nieto and bisnieto are one relationship type differing by degree of
    descent, not three legal bases. Adding a nieto member would bolt a second,
    differently-shaped axis onto this one — the fragmentation this axis exists
    to remove. The Art. 81.1 grandchild exclusion is therefore a known
    representability gap, handled by an advisory rather than by a member, and
    this test exists so that gap is closed deliberately rather than by someone
    reaching for the nearest-looking fix.
    """
    degree_tokens = ("nieto", "bisnieto", "grandchild")
    offenders = [
        relation.name
        for relation in descendant_relacion_tokens(
            effective_date=_FACT_CONTEXT.filing_period,
            authority=_FACT_CONTEXT.authority,
        )
        if any(token in relation.value for token in degree_tokens)
    ]

    assert offenders == [], f"generational degree encoded on the relación axis: {offenders}"
