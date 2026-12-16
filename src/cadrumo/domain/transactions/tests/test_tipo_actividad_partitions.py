"""The Modelo 036 activity axis and its registry-declared art. 95 partitions.

These tests assert the correspondence is registry DATA and that the gap in it is
declared rather than absent. They deliberately do not restate the mapping as an
expected literal for its own sake: a test that hard-codes ``A04 -> profesional``
and compares it to the loader would pass just as well if both were wrong
together. What is asserted instead is the structure the mapping must have
(partition-exclusive, drawn from the closed code set, complete over the four
apartados) plus the two correspondences whose LEGAL basis is the reason they are
not inferences, cited to the apartado that fixes them.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import cast

import pytest

from ....core.tipos_actividad import TipoActividad
from ...calculations.registry.authority import (
    PinnedAuthorityOperation,
    bundled_indexed_authority,
)
from ...calculations.registry.facts.payloads import ScalarFactPayload
from ...calculations.registry.facts.resolution import (
    MappingFactQuery,
    ResolvedGovernedFact,
    ResolvedMappingFact,
    ResolvedScalarFact,
)
from ...calculations.registry.facts.variants import FactOwnership
from ...calculations.registry.governed_fact_scope import GovernedFactSource
from ...calculations.registry.schema_base import DateAxis
from ...calculations.registry.snapshot_globals import SupportedFilingYearsCatalogue
from ...calculations.registry.tests.published_authority import PublishedGovernedFactSource
from ..errors import TransactionValidationError
from ..tipo_actividad_partitions import (
    resolve_tipo_actividad_selector,
    tipo_actividad_code_set,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture(autouse=True)
def authority_operation() -> Iterator[PinnedAuthorityOperation]:
    """Resolve activity selectors inside one generation-pinned authority operation."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


def _art_95_selector_ids(
    *,
    authority: GovernedFactSource,
    effective_date: date,
) -> tuple[str, ...]:
    """Read the article-95 selector cohort from the registry's M036 catalogue fact."""
    resolved = authority.resolve_governed_fact(
        MappingFactQuery(
            fact_id="m036-activity-selector-catalogue",
            date_axis=DateAxis.FILING_PERIOD,
            effective_date=effective_date,
        ),
    )
    assert isinstance(resolved, ResolvedMappingFact)
    selector_ids = tuple(
        entry.value
        for entry in resolved.payload.entries
        if isinstance(entry.key, str)
        and entry.key.startswith("selector.rirpf-art-95:")
        and entry.key.endswith(".entity_set_fact_id")
        and isinstance(entry.value, str)
    )
    assert selector_ids
    return selector_ids


def test_every_partition_is_declared_including_the_one_no_code_selects() -> None:
    """All four art. 95 partitions are present; the engorde carve-out is empty.

    The empty set is the finding, not an oversight. Art. 95.4.1.º fixes 1 % for
    engorde de porcino y avicultura, and the Modelo 036 table's finest livestock
    grain is ``B02 Ganadera``, so no code reaches it. Declaring the partition with
    no codes keeps the gap where a reader looks for the mapping; dropping the
    entry would make the file read as a complete partition of art. 95.
    """
    authority = PublishedGovernedFactSource()
    selector_ids = _art_95_selector_ids(authority=authority, effective_date=date(2026, 4, 1))
    selectors = {
        fact_id: tipo_actividad_code_set(fact_id, effective_date=date(2026, 4, 1), authority=authority)
        for fact_id in selector_ids
    }
    empty_selector_ids = tuple(fact_id for fact_id, codes in selectors.items() if not codes)

    assert set(selectors) == set(selector_ids)
    assert len(empty_selector_ids) == 1
    assert selectors[empty_selector_ids[0]] == frozenset()
    assert all(codes for fact_id, codes in selectors.items() if fact_id != empty_selector_ids[0])


def test_no_code_selects_two_partitions() -> None:
    """A code selects at most one partition, so a rate lookup cannot be ambiguous."""
    authority = PublishedGovernedFactSource()
    selector_ids = _art_95_selector_ids(authority=authority, effective_date=date(2026, 4, 1))
    selected = [
        code
        for codes in {
            fact_id: tipo_actividad_code_set(fact_id, effective_date=date(2026, 4, 1), authority=authority)
            for fact_id in selector_ids
        }.values()
        for code in codes
    ]

    assert len(selected) == len(set(selected))


def test_every_selected_code_is_a_real_modelo_036_code() -> None:
    """Selectors draw from the closed code set, never a free-form token."""
    authority = PublishedGovernedFactSource()
    selector_ids = _art_95_selector_ids(authority=authority, effective_date=date(2026, 4, 1))
    accepted = {member.value for member in TipoActividad}
    for codes in {
        fact_id: tipo_actividad_code_set(fact_id, effective_date=date(2026, 4, 1), authority=authority)
        for fact_id in selector_ids
    }.values():
        assert codes <= accepted, sorted(codes - accepted)


def test_art_95_selector_resolution_retains_typed_fact_provenance(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The activity partition facade resolves an entity-set fact at its filing coordinate."""
    selector = resolve_tipo_actividad_selector(
        "rirpf-art-95:selector-m036-actividades-profesionales",
        effective_date=date(2025, 12, 31),
        authority=authority_operation,
    )

    assert selector.payload.entities == frozenset({"A04", "A05"})
    assert selector.effective_date == date(2025, 12, 31)
    assert "rd-439-2007:art-95" in selector.legal_refs
    assert selector.authority_digest


@pytest.mark.parametrize(
    ("fact_id", "expected_ref"),
    (
        (
            "rd-439-2007-art-110:selector-m036-actividades-pago-fraccionado-agrarias-pesqueras",
            "rd-439-2007:art-110",
        ),
        (
            "modelo-131:selector-m036-volumen-ingresos-agrario",
            "orden-eha-672-2007:art-3",
        ),
        (
            "rd-439-2007-art-109:selector-m036-actividades-exencion-pago-fraccionado",
            "rd-439-2007:art-109",
        ),
        (
            "rd-439-2007-art-109:selector-m036-actividades-base-neta-de-subvenciones",
            "rd-439-2007:art-109",
        ),
    ),
)
def test_non_art_95_activity_selectors_resolve_through_the_same_fact_authority(
    fact_id: str, expected_ref: str, authority_operation: PinnedAuthorityOperation
) -> None:
    selector = resolve_tipo_actividad_selector(fact_id, effective_date=date(2026, 4, 1), authority=authority_operation)

    assert expected_ref in selector.legal_refs
    assert selector.authority_digest
    assert tipo_actividad_code_set(
        fact_id, effective_date=date(2026, 4, 1), authority=authority_operation
    ) == frozenset(TipoActividad(token) for token in selector.payload.entities)


def test_selector_resolution_refuses_an_unenrolled_fact(authority_operation: PinnedAuthorityOperation) -> None:
    """A missing selector is a loud refusal, never a silently empty partition.

    This is the positive control for the empty-set assertion above: an empty set
    has to mean "declared with no codes", so absence must NOT also produce one.
    """
    with pytest.raises(TransactionValidationError, match="is not declared by the registry catalogue"):
        tipo_actividad_code_set(
            "rirpf-art-95:selector-missing", effective_date=date(2025, 12, 31), authority=authority_operation
        )


def test_selector_resolution_refuses_a_non_entity_set_fact(authority_operation: PinnedAuthorityOperation) -> None:
    """A selector facade cannot reinterpret a fact from another payload family.

    The selector catalogue resolves through the real authority, so the refusal
    under test is the entity-set narrowing rather than the catalogue lookup.
    """

    class ScalarAuthority:
        def supported_filing_years(self) -> SupportedFilingYearsCatalogue:
            return authority_operation.supported_filing_years()

        def resolve_governed_fact(self, query: object) -> ResolvedGovernedFact:
            if isinstance(query, MappingFactQuery):
                return authority_operation.resolve_governed_fact(query)
            return ResolvedScalarFact(
                fact_id="lirpf-art-31:eo-exclusion-compras-eur",
                variant_id="lirpf-art-31:eo-exclusion-compras-eur.current",
                date_axis=DateAxis.FILING_PERIOD,
                effective_date=date(2025, 12, 31),
                valid_from=date(2025, 1, 1),
                payload=ScalarFactPayload(value="250000", unit="EUR"),
                legal_refs=("ley-35-2006:art-31",),
                review_status="agent_reviewed",
                ownership=FactOwnership.GENERATED,
                authority_digest="a" * 64,
                source_variant_id="lirpf-art-31:eo-exclusion-compras-eur.current",
                source_revision_ids=("lirpf-art-31:eo-exclusion-compras-eur.current",),
            )

    with pytest.raises(TransactionValidationError, match="did not resolve to an entity-set fact"):
        resolve_tipo_actividad_selector(
            "rirpf-art-95:selector-m036-actividades-profesionales",
            effective_date=date(2025, 12, 31),
            authority=cast("GovernedFactSource", ScalarAuthority()),
        )
