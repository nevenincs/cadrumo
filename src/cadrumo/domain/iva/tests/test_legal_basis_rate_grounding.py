"""Cross-substrate legal-basis rate-grounding verification.

This test module is the canonical gate that every rate value used by
the IVA / IRPF substrate and modelo registry matches its BOE legal
authority.

For each rate, the chain of references is checked end-to-end:

1. The BOE corpus excerpt contains the operative percentage string
   (e.g., "21 por ciento" in LIVA art 90).
2. The registry parameter / IVA_RATE_TABLE entry stores the matching
   numeric value (Decimal "0.21" = 21 %).
3. The substrate's typed enum (IvaRate / IvaRateKind) maps to the
   substrate-resolved percentage.
4. The pydantic-typed Python wrapper
   (:func:`iva_rate_percentage`) returns the same value.

If any link in the chain drifts, this module fires a focused
failure rather than letting the discrepancy hide behind pure
unit-test isolation.

The test names use the LIVA / LIRPF article number directly so the
audit trail from BOE → substrate → ledger → modelo is grep-able.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date
from datetime import date as _esp_date
from decimal import Decimal
from typing import cast

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource
from cadrumo.domain.calculations.registry.tests.authored_editions import (
    authored_revisions_where,
    filing_year_envelope,
    revision_selected_for,
)
from cadrumo.domain.calculations.registry.tests.published_authority import (
    published_legal_references,
)
from cadrumo.domain.invoices.enums import resolve_iva_rate_token
from cadrumo.domain.iva.schema import IvaRateKind

from ....core.authority_grade import RegistryAuthorityGrade
from ....core.resources.bundled_data import bundled_path
from ....core.toml import load_toml
from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.eu_member_state_catalogue import require_eu_member_state
from ...calculations.registry.schema_base import ThresholdComparison
from ...calculations.registry.schema_references import TemporalProjectionDirection, reachable_authority_grade
from ...calculations.registry.temporal import revision_temporal_resolution
from ...invoices.enums import iva_rate_kind, iva_rate_percentage
from ..lookup import lookup_rate
from ..prorrata_especial_parameters import ProrrataEspecialMandatoryParameters

_ON_DATE = date(filing_year_envelope().horizon, 6, 15)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture(scope="module", autouse=True)
def _registry_authority_scope() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as operation:
        yield operation


#: An explicit resolved margin. These tests exercise the PREDICATE and the
#: advisory wording, not the law; whether 10 inclusive is what art. 103.Dos.2
#: states is answered against the registry by the modelo 303 parameter gate.
_ESPECIAL_PARAMS = ProrrataEspecialMandatoryParameters(
    margin_percentage=Decimal("10"),
    comparison=ThresholdComparison.INCLUSIVE,
    modelo_id="303",
    revision_id="2025",
    resolved_on=_esp_date(2025, 12, 31),
)


# Canonical date for rate lookups during these legal-binding checks.
# 2025 is the current ejercicio at the time of writing, with stable
# rates after the temporary 2022-2024 RATE_5 window closed.
_BINDING_DATE = date(2025, 6, 15)


def _strip_html(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.replace("\xa0", " "))).strip()


def _read_corpus_excerpt(name: str) -> str:
    path = bundled_path("corpus", "normatives", "html") / name
    return path.read_text(encoding="utf-8")


def _legal_entry(toml_relative: str, article_id: str) -> dict[str, str | list[str]]:
    path = bundled_path("registry", "aeat", "legal") / toml_relative
    with path.open("rb") as handle:
        data = load_toml(handle)
    return cast(dict[str, str | list[str]], data["legal"][article_id])


# ---------------------------------------------------------------------------
# LIVA art 90 — general 21 %
# ---------------------------------------------------------------------------


def test_liva_art_90_corpus_excerpt_quotes_21_per_cent_general_rate() -> None:
    body = _strip_html(_read_corpus_excerpt("ley-37-1992-art-90.html"))
    assert "Tipo impositivo general" in body
    assert "21 por ciento" in body


def test_liva_art_90_substrate_general_rate_resolves_to_21_per_cent_for_es() -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        rate = lookup_rate(
            require_eu_member_state("ES", authority=_authority_operation_for_test),
            IvaRateKind("general"),
            _BINDING_DATE,
            operation=_authority_operation_for_test,
        )
        assert rate.pct == Decimal("21")


def test_iva_rate_21_helper_resolves_to_substrate_general_rate(operation: GovernedFactSource) -> None:
    """resolve_iva_rate_token("RATE_21", date.today()) wrapper must return the substrate's GENERAL
    rate divided by 100, anchored to LIVA art 90."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        expected = lookup_rate(
            require_eu_member_state("ES", authority=_authority_operation_for_test),
            IvaRateKind("general"),
            _BINDING_DATE,
            operation=_authority_operation_for_test,
        ).pct / Decimal("100")
        assert (
            iva_rate_percentage(
                resolve_iva_rate_token("RATE_21", date.today(), authority=operation),
                on_date=_BINDING_DATE,
                authority=operation,
            )
            == expected
        )


def test_liva_art_90_legal_entry_carries_required_text() -> None:
    entry = _legal_entry("iva-rates.toml", "ley-37-1992:art-90")
    required_text = entry["required_text"]
    assert any("Tipo impositivo general" in t for t in required_text)
    assert any("21 por ciento" in t for t in required_text)


# ---------------------------------------------------------------------------
# LIVA art 91 Uno — reduced 10 %
# ---------------------------------------------------------------------------


def test_liva_art_91_corpus_excerpt_quotes_10_and_4_per_cent_reduced_rates() -> None:
    body = _strip_html(_read_corpus_excerpt("ley-37-1992-art-91.html"))
    assert "Tipos impositivos reducidos" in body
    assert "10 por ciento" in body
    assert "4 por ciento" in body


def test_liva_art_91_substrate_reduced_rate_resolves_to_10_per_cent_for_es() -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        rate = lookup_rate(
            require_eu_member_state("ES", authority=_authority_operation_for_test),
            IvaRateKind("reduced"),
            _BINDING_DATE,
            operation=_authority_operation_for_test,
        )
        assert rate.pct == Decimal("10")


def test_iva_rate_10_helper_resolves_to_substrate_reduced_rate(operation: GovernedFactSource) -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        expected = lookup_rate(
            require_eu_member_state("ES", authority=_authority_operation_for_test),
            IvaRateKind("reduced"),
            _BINDING_DATE,
            operation=_authority_operation_for_test,
        ).pct / Decimal("100")
        assert (
            iva_rate_percentage(
                resolve_iva_rate_token("RATE_10", date.today(), authority=operation),
                on_date=_BINDING_DATE,
                authority=operation,
            )
            == expected
        )


# ---------------------------------------------------------------------------
# LIVA art 91 Dos — super-reduced 4 %
# ---------------------------------------------------------------------------


def test_liva_art_91_substrate_super_reduced_rate_resolves_to_4_per_cent_for_es() -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        rate = lookup_rate(
            require_eu_member_state("ES", authority=_authority_operation_for_test),
            IvaRateKind("super_reduced"),
            _BINDING_DATE,
            operation=_authority_operation_for_test,
        )
        assert rate.pct == Decimal("4")


def test_iva_rate_4_helper_resolves_to_substrate_super_reduced_rate(operation: GovernedFactSource) -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        expected = lookup_rate(
            require_eu_member_state("ES", authority=_authority_operation_for_test),
            IvaRateKind("super_reduced"),
            _BINDING_DATE,
            operation=_authority_operation_for_test,
        ).pct / Decimal("100")
        assert (
            iva_rate_percentage(
                resolve_iva_rate_token("RATE_4", date.today(), authority=operation),
                on_date=_BINDING_DATE,
                authority=operation,
            )
            == expected
        )


def test_liva_art_91_legal_entry_carries_both_reduced_and_super_reduced_quotes() -> None:
    entry = _legal_entry("iva-rates.toml", "ley-37-1992:art-91")
    required_text = entry["required_text"]
    assert any("10 por ciento" in t for t in required_text)
    assert any("4 por ciento" in t for t in required_text)


# ---------------------------------------------------------------------------
# LIVA art 161 — recargo de equivalencia (5.2 / 1.4 / 0.5 / 1.75)
# ---------------------------------------------------------------------------


def test_liva_art_161_corpus_excerpt_quotes_all_four_recargo_rates() -> None:
    body = _strip_html(_read_corpus_excerpt("ley-37-1992-art-161.html"))
    assert "Tipos" in body
    for needle in ("5,2 por ciento", "1,4 por ciento", "0,50 por ciento", "1,75 por ciento"):
        assert needle in body


# ---------------------------------------------------------------------------
# LIVA art 103.Dos.2.º — mandatory prorrata especial margin (20 % → 10 %)
# ---------------------------------------------------------------------------


def test_liva_art_103_legal_entry_quotes_the_current_ten_per_cent_inclusive_margin() -> None:
    """The catalogue entry must carry the operative sentence verbatim, "o más" included.

    The registry's corpus verification proves the sentence is present in the
    bundled consolidated Ley 37/1992, so this assertion binds the catalogue to
    the BOE wording rather than to a paraphrase.
    """
    required_text = _legal_entry("iva.toml", "ley-37-1992:art-103")["required_text"]
    assert any("exceda en un 10 por ciento o más" in t for t in required_text)


def test_liva_art_103_corpus_records_the_amendment_of_apartado_dos() -> None:
    """The bundled consolidated text dates the current redaction, so the year split is grounded, not assumed.

    The amendment note names Ley 28/2014 art. 1.26 as the modifier of apartado
    Dos number 2 — the very subapartado the mandatory-especial predicate reads —
    which is the evidence that a filing year before the amendment is governed by
    a different text.
    """
    required_text = _legal_entry("iva.toml", "ley-37-1992:art-103")["required_text"]
    assert any("art. 1.26 de la Ley 28/2014" in t for t in required_text)
    assert any("apartado 2.2º" in t for t in required_text)


def test_liva_art_103_margin_is_registry_data_not_a_python_constant() -> None:
    """The predicate must REPORT the margin it was handed, never decide one.

    This test replaces one that asserted the two BOE figures against Python
    constants. That question -- is 10-inclusive what art. 103.Dos.2 states? --
    now belongs to the registry declaration and is answered there. The repealed
    20-per-cent redaction is not declared: the bundled consolidated corpus
    carries only the text in force, so an ejercicio before the first declared
    value is answered by the nearest one, as a projection.

    What remains this file's business is that the predicate is a pure reporter,
    which is checked by handing it a margin and comparison of the test's own
    choosing -- deliberately NOT the shipped ones -- and requiring it back.
    """
    from ..prorrata import especial_mandatory_rule
    from ..prorrata_especial_parameters import ProrrataEspecialMandatoryParameters

    arbitrary = ProrrataEspecialMandatoryParameters(
        margin_percentage=Decimal("37"),
        comparison=ThresholdComparison.EXCLUSIVE,
        modelo_id="303",
        revision_id="2025",
        resolved_on=_esp_date(2025, 12, 31),
    )
    rule = especial_mandatory_rule(2025, parameters=arbitrary)
    assert rule.margin_percentage == Decimal("37")
    assert rule.multiple == Decimal("1.37")
    assert rule.inclusive is False


def test_liva_art_103_ejercicio_before_the_first_declared_margin_projects_the_floor_redaction() -> None:
    """An ejercicio before the first declared margin is calculated from the floor edition, never refused.

    The year below the support floor still falls under the Ley 28/2014 redaction,
    so the floor edition's margin is the one the BOE sentence states. The year is
    carried from that edition backwards, which names the edition and stops below
    filing grade.
    """
    from ..prorrata_especial_parameters import (
        PRORRATA_ESPECIAL_MANDATORY_PARAMETER_ID,
        resolve_prorrata_especial_mandatory_parameters,
    )

    declaring = authored_revisions_where(
        "303",
        lambda candidate: any(p.id == PRORRATA_ESPECIAL_MANDATORY_PARAMETER_ID for p in candidate.parameters),
    )
    first_declared = min(
        value.valid_from.year
        for candidate in declaring
        for parameter in candidate.parameters
        if parameter.id == PRORRATA_ESPECIAL_MANDATORY_PARAMETER_ID
        for value in parameter.values
    )
    envelope = filing_year_envelope()
    ejercicio = first_declared - 1
    assert ejercicio < envelope.floor

    period = "4T"
    revision = revision_selected_for("303", ejercicio, period)
    resolution = revision_temporal_resolution(revision, filing_year=ejercicio, period=period, support=envelope)
    assert resolution.projection_direction is TemporalProjectionDirection.BACKWARD
    assert resolution.authored_filing_year == envelope.floor
    assert (
        reachable_authority_grade(revision.effective_authority_grade, resolution.projection_direction)
        is not RegistryAuthorityGrade.FILING
    )

    statute = _strip_html(_read_corpus_excerpt("ley-37-1992.html"))
    wording = re.search(
        r"exceda en un (\d+) por ciento( o más)? del que resultaría por aplicación de la regla de prorrata especial",
        statute,
    )
    assert wording is not None

    resolved = resolve_prorrata_especial_mandatory_parameters(revision, modelo_id="303", ejercicio=ejercicio)
    assert resolved.revision_id == revision.id
    assert resolved.resolved_on == date(ejercicio, 12, 31)
    assert resolved.margin_percentage == Decimal(wording.group(1))
    assert resolved.inclusive is (wording.group(2) is not None)


# ---------------------------------------------------------------------------
# LIRPF art 85 — imputación rates (1.1 / 2 / lookback 10)
# ---------------------------------------------------------------------------


def test_lirpf_art_85_corpus_excerpt_quotes_imputation_rates() -> None:
    body = _strip_html(_read_corpus_excerpt("ley-35-2006-art-85.html"))
    assert "Imputación de rentas inmobiliarias" in body
    assert "2 por ciento" in body
    assert "1,1 por ciento" in body
    assert "diez períodos impositivos anteriores" in body


# ---------------------------------------------------------------------------
# Cross-substrate IvaRate / IvaRateKind alignment
# ---------------------------------------------------------------------------


def test_iva_rate_slot_to_iva_rate_kind_mapping_is_total_and_consistent(operation: GovernedFactSource) -> None:
    """Every IvaRate slot (except NOT_SUBJECT, which is out of scope of
    IVA) must map to a IvaRateKind tier. The mapping is the bridge
    between the invoice-domain rate slots and the substrate's rate
    tiers, anchored to LIVA arts 90-91."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        assert {
            rate: iva_rate_kind(rate, on_date=_ON_DATE, authority=operation)
            for rate in (
                resolve_iva_rate_token("RATE_0", date.today(), authority=operation),
                resolve_iva_rate_token("RATE_4", date.today(), authority=operation),
                resolve_iva_rate_token("RATE_10", date.today(), authority=operation),
                resolve_iva_rate_token("RATE_21", date.today(), authority=operation),
                resolve_iva_rate_token("EXEMPT", date.today(), authority=operation),
                resolve_iva_rate_token("NOT_SUBJECT", date.today(), authority=operation),
            )
        } == {
            resolve_iva_rate_token("RATE_0", date.today(), authority=operation): IvaRateKind("zero"),
            resolve_iva_rate_token("RATE_4", date.today(), authority=operation): IvaRateKind("super_reduced"),
            resolve_iva_rate_token("RATE_10", date.today(), authority=operation): IvaRateKind("reduced"),
            resolve_iva_rate_token("RATE_21", date.today(), authority=operation): IvaRateKind("general"),
            resolve_iva_rate_token("EXEMPT", date.today(), authority=operation): IvaRateKind("exempt"),
            resolve_iva_rate_token("NOT_SUBJECT", date.today(), authority=operation): None,
        }

        for rate, kind in (
            (resolve_iva_rate_token("RATE_4", date.today(), authority=operation), IvaRateKind("super_reduced")),
            (resolve_iva_rate_token("RATE_10", date.today(), authority=operation), IvaRateKind("reduced")),
            (resolve_iva_rate_token("RATE_21", date.today(), authority=operation), IvaRateKind("general")),
        ):
            assert (
                lookup_rate(
                    require_eu_member_state("ES", authority=_authority_operation_for_test),
                    kind,
                    _BINDING_DATE,
                    operation=_authority_operation_for_test,
                )
                is not None
            )
            assert iva_rate_percentage(rate, on_date=_BINDING_DATE, authority=operation) is not None


def test_iva_rate_zero_resolves_to_zero_percent_inside_its_statutory_window(operation: GovernedFactSource) -> None:
    """RATE_0 maps to the ZERO tier, and its percentage is the slot's own zero.

    The number comes from the SLOT, never from a tier lookup: `iva_rate_percentage`
    reads `RATE_0`'s own zero and consults the registry only to CONFIRM a 0 % tipo
    was legally usable that day. Keeping those apart is what stops a declared rate
    being silently replaced by whatever its tier happens to mean -- the defect that
    made a 2 % foodstuffs line compute the super-reducido 4 %.

    So the date must sit INSIDE the statutory window. It previously used the
    module's 2025 `_BINDING_DATE`, which asserted that a 0 % declared in 2025 still
    resolves -- and from 2025-01-01 no general domestic 0 % tipo is in force (the
    basic-foods list returned to 4 % super-reducido). That is a refusal the design
    intends, not a regression: declaring 0 % outside a 0 % window is a claim about
    the law, and `iva_rate_percentage` is the guard that refuses it.
    """
    in_window = date(2024, 8, 20)  # RDL 4/2024 art. 1.Dos.1: 0 % from 07-01 to 09-30
    assert iva_rate_kind(
        resolve_iva_rate_token("RATE_0", date.today(), authority=operation), on_date=_ON_DATE, authority=operation
    ) == IvaRateKind("zero")
    assert iva_rate_percentage(
        resolve_iva_rate_token("RATE_0", date.today(), authority=operation), on_date=in_window, authority=operation
    ) == Decimal("0")


def test_iva_rate_zero_resolves_outside_the_food_window_because_zero_rating_outlives_it(
    operation: GovernedFactSource,
) -> None:
    """0 % resolves on any date: the registry's zero coverage is partial by design.

    This assertion previously held the OPPOSITE -- that a 0 % outside the RD-ley
    4/2024 food window must refuse -- on the stated premise that the only
    permanent domestic 0 % is LIVA art. 91.Cuatro (donativos to Ley 49/2002
    entities) and that it is "unreachable today".

    That premise is false, and not narrowly. An EXPORT to a third country is
    zero-rated under LIVA art. 21, permanently, and it is reachable through a
    dedicated category the tree already ships and exercises:
    ``IvaCategory.EXPORT_THIRD_COUNTRY_ZERO_RATED``. Three invoice-decomposition
    tests build exactly that invoice, and the refusal broke all three -- an
    export invoice became unrecordable at any date outside one 2024 quarter,
    while the CLI still offered the slot. Intra-community supplies (art. 25) sit
    in the same position.

    The root cause is that the authored rate schedule models only the food
    window on the flat ``kind = "zero"`` axis: the art. 91.Cuatro tipo is left
    unregistered because a flat record cannot be bounded to donativos. Export and
    intra-EU zero-rating are likewise not expressible there. So the absence of a
    zero record means "this registry cannot say", and testing in-force against a
    knowingly partial authority manufactures refusals for lawful supplies.

    Anti-vacuity is preserved by the sibling above, which pins the resolved VALUE
    inside the window, and by the dated in-force checks on every other tier --
    where registry coverage IS complete and the guard stays sound.
    """
    for on_date in (date(2024, 3, 15), _BINDING_DATE):
        assert iva_rate_percentage(
            resolve_iva_rate_token("RATE_0", date.today(), authority=operation), on_date=on_date, authority=operation
        ) == Decimal("0")


def test_iva_rate_exempt_and_not_subject_resolve_to_none(operation: GovernedFactSource) -> None:
    """EXEMPT has a classification tier but no numeric percentage;
    NOT_SUBJECT has neither a rate tier nor a numeric percentage."""
    assert iva_rate_kind(
        resolve_iva_rate_token("EXEMPT", date.today(), authority=operation), on_date=_ON_DATE, authority=operation
    ) == IvaRateKind("exempt")
    assert (
        iva_rate_kind(
            resolve_iva_rate_token("NOT_SUBJECT", date.today(), authority=operation),
            on_date=_ON_DATE,
            authority=operation,
        )
        is None
    )
    assert (
        iva_rate_percentage(
            resolve_iva_rate_token("EXEMPT", date.today(), authority=operation),
            on_date=_BINDING_DATE,
            authority=operation,
        )
        is None
    )
    assert (
        iva_rate_percentage(
            resolve_iva_rate_token("NOT_SUBJECT", date.today(), authority=operation),
            on_date=_BINDING_DATE,
            authority=operation,
        )
        is None
    )


# ---------------------------------------------------------------------------
# Registry tree loader picks up all rate articles
# ---------------------------------------------------------------------------


def test_registry_tree_loader_recognises_all_rate_articles() -> None:
    """The registry tree must surface every LIVA / LIRPF rate article
    that backs the IVA + IRPF rate substrate. If any article is missing
    from the catalogue, downstream modelo bindings can't reference it
    and validation fails — this test catches the regression upstream."""
    legal = published_legal_references(
        ("ley-37-1992:art-90", "ley-37-1992:art-91", "ley-37-1992:art-161", "ley-35-2006:art-85"),
    )
    assert "ley-37-1992:art-90" in legal
    assert "ley-37-1992:art-91" in legal
    assert "ley-37-1992:art-161" in legal
    assert "ley-35-2006:art-85" in legal
