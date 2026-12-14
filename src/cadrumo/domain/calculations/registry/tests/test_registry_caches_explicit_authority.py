"""Explicit-authority unit tests for enrolled registry caches and form-code helpers."""

from __future__ import annotations

import sys
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date
from types import CodeType, FrameType

import pytest

from .....core.errors.hierarchy import InternalInvariantError
from .....core.hashing import content_hash_hex
from .....core.modelo import Modelo
from .....core.revision_review import RevisionReviewStatus
from ..applicability import (
    _hydrate_declared_applicability_rule,
    _scoped_declared_applicability_rule,
    taxpayer_model_required_facts,
)
from ..authority import PinnedAuthorityOperation
from ..authority_artifact import AuthorityComponentQuery, GovernedFactComponentQuery, SnapshotGlobalsComponentQuery
from ..entity_type import resolve_entity_vocabulary
from ..eu_member_state_catalogue import resolve_eu_member_state_catalogue
from ..eu_member_state_goods_only import resolve_goods_only_identification
from ..facts.payloads import GovernedFactFamily, MappingFactEntry, MappingFactPayload
from ..facts.resolution import MappingFactQuery
from ..facts.schema import GovernedFact, GovernedFactCatalogue
from ..facts.variants import FactOwnership, GovernedFactVariant
from ..form_codes import (
    differs_from_role_for,
    exceeds_form_bound_for,
    form_for_role,
    holds_role_for,
    require_form_fit_for,
    require_form_width_for,
    resolve_form_codes,
)
from ..governed_fact_boundary import answer_for_authority_edition
from ..governed_fact_editions import answer_per_edition
from ..governed_fact_scope import CandidateFactAuthority, GovernedFactSource
from ..irpf_regimes import resolve_irpf_regime_vocabulary
from ..iva_category_catalogue import resolve_iva_category_catalogue
from ..iva_rate_kind_catalogue import resolve_iva_rate_kind_catalogue
from ..iva_schema_vocabulary_source import resolve_scoped_schema_projections
from ..schema_base import DateAxis
from .authored_editions import filing_year_envelope
from .authority_fakes import FIXTURE_SNAPSHOT_GLOBALS, FakeAuthorityComponentReader
from .fact_scope import outside_governed_fact_validation

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_ON_DATE = date(filing_year_envelope().horizon, 6, 30)


def _mapping_fact(fact_id: str, values: dict[str, str]) -> GovernedFact:
    return GovernedFact(
        fact_id=fact_id,
        family=GovernedFactFamily.MAPPING,
        variants=(
            GovernedFactVariant(
                variant_id=f"{fact_id}.v1",
                date_axis=DateAxis.FILING_PERIOD,
                payload=MappingFactPayload(
                    entries=tuple(MappingFactEntry(key=k, value=v) for k, v in values.items()),
                ),
                review_status=RevisionReviewStatus.PENDING_REVIEW,
                ownership=FactOwnership.AUTHORED,
                legal_refs=("fixture-law",),
            ),
        ),
    )


def test_all_enrolled_vocabulary_caches_execute_outside_ambient_scope(operation: PinnedAuthorityOperation) -> None:
    sibling = PinnedAuthorityOperation(operation.reader, operation.generation)
    with outside_governed_fact_validation():
        entity_a = resolve_entity_vocabulary(effective_date=_ON_DATE, authority=operation)
        entity_b = resolve_entity_vocabulary(effective_date=_ON_DATE, authority=sibling)
        assert entity_a is entity_b

        ms_a = resolve_eu_member_state_catalogue(effective_date=_ON_DATE, authority=operation)
        ms_b = resolve_eu_member_state_catalogue(effective_date=_ON_DATE, authority=sibling)
        assert ms_a is ms_b

        goods_a = resolve_goods_only_identification(effective_date=_ON_DATE, authority=operation)
        goods_b = resolve_goods_only_identification(effective_date=_ON_DATE, authority=sibling)
        assert goods_a is goods_b

        irpf_a = resolve_irpf_regime_vocabulary(effective_date=_ON_DATE, authority=operation)
        irpf_b = resolve_irpf_regime_vocabulary(effective_date=_ON_DATE, authority=sibling)
        assert irpf_a is irpf_b

        iva_cat_a = resolve_iva_category_catalogue(effective_date=_ON_DATE, authority=operation)
        iva_cat_b = resolve_iva_category_catalogue(effective_date=_ON_DATE, authority=sibling)
        assert iva_cat_a is iva_cat_b

        rate_a = resolve_iva_rate_kind_catalogue(effective_date=_ON_DATE, authority=operation)
        rate_b = resolve_iva_rate_kind_catalogue(effective_date=_ON_DATE, authority=sibling)
        assert rate_a is rate_b

        schema_a = resolve_scoped_schema_projections(effective_date=_ON_DATE, authority=operation)
        schema_b = resolve_scoped_schema_projections(effective_date=_ON_DATE, authority=sibling)
        assert schema_a is schema_b

        assert taxpayer_model_required_facts("legal_entity", authority=operation)


@contextmanager
def _counting_calls(code: CodeType) -> Generator[list[int]]:
    count = [0]
    previous = sys.getprofile()

    def observe(frame: FrameType, event: str, arg: object) -> None:
        del arg
        if event == "call" and frame.f_code is code:
            count[0] += 1

    sys.setprofile(observe)
    try:
        yield count
    finally:
        sys.setprofile(previous)


def test_scoped_declared_applicability_rule_partitions_by_generation_outside_ambient_scope() -> None:
    components: dict[AuthorityComponentQuery, object] = {
        SnapshotGlobalsComponentQuery(): FIXTURE_SNAPSHOT_GLOBALS,
    }
    reader_a = FakeAuthorityComponentReader(
        components=components,
        logical_generation=content_hash_hex({"gen": "app-a"}),
        reader_incarnation=content_hash_hex({"inc": "app-a"}),
    )
    reader_a_sibling = FakeAuthorityComponentReader(
        components=components,
        logical_generation=content_hash_hex({"gen": "app-a"}),
        reader_incarnation=content_hash_hex({"inc": "app-a-2"}),
    )
    reader_b = FakeAuthorityComponentReader(
        components=components,
        logical_generation=content_hash_hex({"gen": "app-b"}),
        reader_incarnation=content_hash_hex({"inc": "app-b"}),
    )
    op_a = PinnedAuthorityOperation(reader_a, reader_a.pin())
    op_a_sibling = PinnedAuthorityOperation(reader_a_sibling, reader_a_sibling.pin())
    op_b = PinnedAuthorityOperation(reader_b, reader_b.pin())

    with outside_governed_fact_validation():
        with _counting_calls(_hydrate_declared_applicability_rule.__code__) as calls:
            assert _scoped_declared_applicability_rule(op_a, Modelo("100")) is None
            assert calls[0] == 1
            assert _scoped_declared_applicability_rule(op_a_sibling, Modelo("100")) is None
            assert calls[0] == 1
            assert _scoped_declared_applicability_rule(op_b, Modelo("100")) is None
            assert calls[0] == 2

        candidate = CandidateFactAuthority(
            catalogue=GovernedFactCatalogue(facts={}),
            support=FIXTURE_SNAPSHOT_GLOBALS.supported_filing_years,
        )
        with pytest.raises(InternalInvariantError, match="pinned authority operation"):
            _scoped_declared_applicability_rule(candidate, Modelo("100"))


def test_answer_per_edition_and_answer_for_authority_edition_execute_outside_ambient_scope() -> None:
    fact = _mapping_fact("sample-fact", {"k": "v"})
    reader = FakeAuthorityComponentReader(
        components={
            GovernedFactComponentQuery("sample-fact"): fact,
            SnapshotGlobalsComponentQuery(): FIXTURE_SNAPSHOT_GLOBALS,
        },
        logical_generation=content_hash_hex({"gen": "editions-1"}),
        reader_incarnation=content_hash_hex({"inc": "editions-1"}),
    )
    op = PinnedAuthorityOperation(reader, reader.pin())
    calls = 0

    def project(*, effective_date: date | None, authority: GovernedFactSource) -> str:
        nonlocal calls
        calls += 1
        assert effective_date is not None
        resolved = authority.resolve_governed_fact(
            MappingFactQuery(
                fact_id="sample-fact",
                date_axis=DateAxis.FILING_PERIOD,
                effective_date=effective_date,
            )
        )
        return str(resolved.fact_id)

    with outside_governed_fact_validation():
        assert answer_per_edition(("sample-fact",), project, effective_date=_ON_DATE, authority=op) == "sample-fact"
        assert (
            answer_for_authority_edition(("sample-fact",), project, effective_date=_ON_DATE, authority=op)
            == "sample-fact"
        )
        assert calls == 1


def test_form_codes_explicit_helpers_work_outside_ambient_scope(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        codes = resolve_form_codes("form-row-codes", authority=operation)
        bound = codes.integer("m100.ascendant_cohabiting_descendants_max")
        assert not exceeds_form_bound_for(bound, "m100.ascendant_cohabiting_descendants_max", authority=operation)
        assert exceeds_form_bound_for(bound + 1, "m100.ascendant_cohabiting_descendants_max", authority=operation)

        width = codes.integer("m210.tipo_renta_digits")
        assert require_form_width_for("1" * width, "m210.tipo_renta_digits", authority=operation) == "1" * width

        fit = codes.integer("withholding.subclave_max")
        assert require_form_fit_for("1" * fit, "withholding.subclave_max", authority=operation) == "1" * fit

        iva_form = form_for_role("iva.periodic", authority=operation)
        renta_form = form_for_role("renta.annual", authority=operation)
        assert holds_role_for(iva_form, "iva.periodic", authority=operation) is True
        assert differs_from_role_for(renta_form, "iva.periodic", authority=operation) is True
