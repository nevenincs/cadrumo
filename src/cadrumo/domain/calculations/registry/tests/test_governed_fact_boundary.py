"""Unit tests for the explicit-authority create/load/validate/serialize/cache base."""

from __future__ import annotations

import gc
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Annotated, Self

import pytest
from pydantic import BaseModel, GetCoreSchemaHandler
from pydantic_core import CoreSchema, PydanticSerializationError, core_schema

from .....core.errors.hierarchy import CoreValidationError, InternalInvariantError
from .....core.hashing import content_hash_hex
from .....core.models import STRICT_FROZEN_CONFIG
from .....core.revision_review import RevisionReviewStatus
from ..authority import PinnedAuthorityOperation
from ..authority_artifact import AuthorityComponentQuery, GovernedFactComponentQuery
from ..facts.payloads import GovernedFactFamily, MappingFactEntry, MappingFactPayload
from ..facts.resolution import (
    MappingFactQuery,
    ResolvedMappingFact,
    reading_dated_facts_below_support,
)
from ..facts.schema import GovernedFact, GovernedFactCatalogue
from ..facts.variants import FactOwnership, GovernedFactVariant
from ..governed_fact_boundary import (
    AUTHORITY_CONTEXT_KEY,
    GovernedProjectionCache,
    GovernedValidationMemo,
    answer_for_authority_edition,
    authority_cache_key,
    authority_context,
    authority_from_context,
    cache_for_authority,
    create_governed_dataclass,
    create_governed_model,
    dump_governed_model,
    dump_governed_model_json,
    fill_governed_defaults,
    load_governed_model,
    load_governed_model_json,
    require_authority_from_context,
    require_explicit_authority,
    validate_governed_model,
)
from ..governed_fact_scope import CandidateFactAuthority, GovernedFactSource
from ..schema_base import DateAxis
from .authority_fakes import FIXTURE_SNAPSHOT_GLOBALS, FakeAuthorityComponentReader
from .fact_scope import outside_governed_fact_validation

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def _mapping_entries(values: dict[str, str]) -> MappingFactPayload:
    return MappingFactPayload(entries=tuple(MappingFactEntry(key=k, value=v) for k, v in values.items()))


def _resolve_mapping(
    authority: GovernedFactSource,
    fact_id: str,
    *,
    effective_date: date | None = None,
) -> dict[str, str]:
    target_date = (
        date(FIXTURE_SNAPSHOT_GLOBALS.supported_filing_years.floor + 100, 1, 1)
        if effective_date is None
        else effective_date
    )
    resolved = authority.resolve_governed_fact(
        MappingFactQuery(
            fact_id=fact_id,
            date_axis=DateAxis.FILING_PERIOD,
            effective_date=target_date,
        )
    )
    assert isinstance(resolved, ResolvedMappingFact)
    return {str(entry.key): str(entry.value) for entry in resolved.payload.entries}


def _make_fact(
    fact_id: str,
    values: dict[str, str],
    *,
    valid_from: date | None = None,
    valid_to: date | None = None,
) -> GovernedFact:
    return GovernedFact(
        fact_id=fact_id,
        family=GovernedFactFamily.MAPPING,
        variants=(
            GovernedFactVariant(
                variant_id="v1",
                date_axis=DateAxis.FILING_PERIOD,
                valid_from=valid_from,
                valid_to=valid_to,
                payload=_mapping_entries(values),
                review_status=RevisionReviewStatus.PENDING_REVIEW,
                ownership=FactOwnership.AUTHORED,
                legal_refs=("fixture-law",),
            ),
        ),
    )


def _make_candidate_authority(facts: dict[str, GovernedFact] | None = None) -> CandidateFactAuthority:
    catalogue = GovernedFactCatalogue(facts=facts or {})
    return CandidateFactAuthority(catalogue=catalogue, support=FIXTURE_SNAPSHOT_GLOBALS.supported_filing_years)


def _make_pinned_operation(
    facts: dict[str, GovernedFact],
    *,
    generation_label: str = "gen-1",
) -> PinnedAuthorityOperation:
    components: dict[AuthorityComponentQuery, object] = {
        GovernedFactComponentQuery(fact_id): fact for fact_id, fact in facts.items()
    }
    reader = FakeAuthorityComponentReader(
        components=components,
        logical_generation=content_hash_hex({"gen": generation_label}),
        reader_incarnation=content_hash_hex({"inc": generation_label}),
    )
    return PinnedAuthorityOperation(reader=reader, generation=reader.pin())


class _SampleCodedEnum(StrEnum):
    ALPHA = "alpha"
    BETA = "beta"

    @classmethod
    def _serialize_with_context(cls, member: _SampleCodedEnum, info: core_schema.SerializationInfo) -> str:
        authority = require_authority_from_context(info.context, subject="_SampleCodedEnum")
        mapping = _resolve_mapping(authority, "sample-codes")
        return mapping[member.value]

    @classmethod
    def __get_pydantic_core_schema__(cls, _source_type: object, _handler: GetCoreSchemaHandler) -> CoreSchema:
        return core_schema.no_info_after_validator_function(
            cls,
            core_schema.str_schema(),
            serialization=core_schema.plain_serializer_function_ser_schema(
                cls._serialize_with_context,
                info_arg=True,
                return_schema=core_schema.str_schema(),
            ),
        )


class _ChildModel(BaseModel):
    model_config = STRICT_FROZEN_CONFIG

    label: str

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        allowed = _resolve_mapping(authority, "allowed-tokens")
        normalized = self.label.strip().upper()
        if normalized not in allowed:
            raise CoreValidationError(f"unknown label {normalized!r}")
        if normalized != self.label:
            return self.model_copy(update={"label": normalized})
        return self


@dataclass(frozen=True, slots=True)
class _ChildDataclass:
    code: str
    default_tag: str

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        allowed = _resolve_mapping(authority, "allowed-tokens")
        if self.code not in allowed:
            raise CoreValidationError(f"unknown dataclass code {self.code!r}")
        return self


class _ParentModel(BaseModel):
    model_config = STRICT_FROZEN_CONFIG

    regime: str
    child: _ChildModel
    children: tuple[_ChildModel, ...] = ()
    by_key: dict[str, _ChildModel] = {}
    coded: _SampleCodedEnum = _SampleCodedEnum.ALPHA

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        regimes = _resolve_mapping(authority, "regimes")
        if self.regime not in regimes:
            raise CoreValidationError(f"unknown regime {self.regime!r}")
        return self


class _RuledEnum(StrEnum):
    OK = "OK"
    NOPE = "NOPE"

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        if self.value not in _resolve_mapping(authority, "allowed-tokens"):
            raise CoreValidationError(f"unknown enum token {self.value!r}")
        return self


type _ChildRows = tuple[_ChildModel, ...]


class _WrappedParentModel(BaseModel):
    """Governed values reached only through annotation wrappers, beside fields that hold none."""

    model_config = STRICT_FROZEN_CONFIG

    note: Annotated[str, "free text"] | None = None
    tokens: tuple[_SampleCodedEnum, ...] = ()
    labels: Mapping[str, tuple[str, ...]] = {}
    optional_child: Annotated[_ChildModel, "child"] | None = None
    aliased_children: _ChildRows = ()
    keyed_children: Mapping[str, _ChildModel] = {}
    ruled: _RuledEnum | None = None


def _sample_authority() -> CandidateFactAuthority:
    return _make_candidate_authority(
        facts={
            "allowed-tokens": _make_fact("allowed-tokens", {"OK": "1", "ALT": "2"}),
            "regimes": _make_fact("regimes", {"GENERAL": "G", "SPECIAL": "S"}),
            "sample-codes": _make_fact("sample-codes", {"alpha": "A1", "beta": "B2"}),
        }
    )


def test_create_load_validate_work_outside_ambient_scope() -> None:
    authority = _sample_authority()

    def _defaults(source: GovernedFactSource) -> dict[str, object]:
        regimes = _resolve_mapping(source, "regimes")
        assert "GENERAL" in regimes
        return {"regime": "GENERAL"}

    with outside_governed_fact_validation():
        created = create_governed_model(
            _ParentModel,
            authority=authority,
            defaults=_defaults,
            child=_ChildModel(label=" ok "),
            children=(_ChildModel(label="alt"),),
            by_key={"first": _ChildModel(label=" ok")},
        )
        assert created.regime == "GENERAL"
        assert created.child.label == "OK"
        assert created.children[0].label == "ALT"
        assert created.by_key["first"].label == "OK"

        # Already canonical instance is returned without reallocation.
        revalidated = validate_governed_model(created, authority=authority)
        assert revalidated is created

        loaded = load_governed_model(
            _ParentModel,
            {"child": {"label": "ok"}},
            authority=authority,
            defaults=_defaults,
        )
        assert loaded.regime == "GENERAL"
        assert loaded.child.label == "OK"

        loaded_json = load_governed_model_json(
            _ParentModel,
            '{"child": {"label": " alt "}}',
            authority=authority,
            defaults=_defaults,
        )
        assert loaded_json.regime == "GENERAL"
        assert loaded_json.child.label == "ALT"


@pytest.mark.parametrize(
    "fields",
    [
        {"optional_child": _ChildModel(label="NOPE")},
        {"aliased_children": (_ChildModel(label="OK"), _ChildModel(label="NOPE"))},
        {"keyed_children": {"first": _ChildModel(label="NOPE")}},
        {"ruled": _RuledEnum.NOPE},
    ],
    ids=["annotated-optional-model", "aliased-tuple-of-models", "mapping-of-models", "enum-with-rules"],
)
def test_the_walk_reaches_governed_values_behind_annotation_wrappers(fields: dict[str, object]) -> None:
    authority = _sample_authority()
    free: dict[str, object] = {"note": "anything", "tokens": (_SampleCodedEnum.BETA,), "labels": {"a": ("b",)}}

    with outside_governed_fact_validation():
        assert validate_governed_model(_WrappedParentModel.model_validate(free), authority=authority) is not None
        with pytest.raises(CoreValidationError, match="unknown"):
            validate_governed_model(_WrappedParentModel.model_validate({**free, **fields}), authority=authority)


def test_create_and_validate_refuse_invalid_governed_fact_and_missing_authority() -> None:
    authority = _sample_authority()

    with outside_governed_fact_validation():
        with pytest.raises(CoreValidationError, match="unknown label"):
            create_governed_model(
                _ParentModel,
                authority=authority,
                regime="GENERAL",
                child=_ChildModel(label="NOPE"),
            )

        with pytest.raises(InternalInvariantError):
            require_explicit_authority(None, subject="test-caller")


def test_create_governed_dataclass_fills_defaults_and_validates() -> None:
    authority = _sample_authority()

    with outside_governed_fact_validation():
        record = create_governed_dataclass(
            _ChildDataclass,
            authority=authority,
            defaults=lambda _src: {"default_tag": "from-authority"},
            code="OK",
        )
        assert record == _ChildDataclass(code="OK", default_tag="from-authority")

        explicit = create_governed_dataclass(
            _ChildDataclass,
            authority=authority,
            defaults=lambda _src: {"default_tag": "ignored"},
            code="ALT",
            default_tag="caller-tag",
        )
        assert explicit.default_tag == "caller-tag"

        with pytest.raises(CoreValidationError, match="unknown dataclass code"):
            create_governed_dataclass(
                _ChildDataclass,
                authority=authority,
                defaults=lambda _src: {"default_tag": "from-authority"},
                code="MISSING",
            )


def test_fill_governed_defaults_does_not_mutate_caller_mapping() -> None:
    authority = _sample_authority()
    original = {"a": 1}
    merged = fill_governed_defaults(original, authority=authority, defaults=lambda _src: {"a": 99, "b": 2})
    assert original == {"a": 1}
    assert merged == {"a": 1, "b": 2}


def test_explicit_authority_context_and_coded_enum_serialization() -> None:
    authority = _sample_authority()
    ctx = authority_context(authority, extra={"custom": True})
    assert ctx[AUTHORITY_CONTEXT_KEY] is authority
    assert ctx["custom"] is True
    assert authority_from_context(ctx) is authority
    assert authority_from_context(authority) is authority
    assert authority_from_context(None) is None
    assert authority_from_context({"other": 1}) is None

    with pytest.raises(InternalInvariantError):
        require_authority_from_context(None, subject="test-ctx")

    with outside_governed_fact_validation():
        model = create_governed_model(
            _ParentModel,
            authority=authority,
            regime="GENERAL",
            child=_ChildModel(label="OK"),
            coded=_SampleCodedEnum.BETA,
        )
        dumped = dump_governed_model(model, authority=authority, mode="json")
        assert dumped["coded"] == "B2"

        dumped_json = dump_governed_model_json(model, authority=authority)
        assert '"coded":"B2"' in dumped_json

        # Without explicit serialization context, serialization fails closed.
        with pytest.raises(PydanticSerializationError) as exc_info:
            model.model_dump(mode="json")
        assert isinstance(exc_info.value.__cause__, InternalInvariantError)


def test_projection_cache_partitions_by_generation_and_weak_instance() -> None:
    facts = {"allowed-tokens": _make_fact("allowed-tokens", {"OK": "1"})}
    op_a1 = _make_pinned_operation(facts, generation_label="gen-a")
    op_a2 = _make_pinned_operation(facts, generation_label="gen-a")
    op_b = _make_pinned_operation(facts, generation_label="gen-b")

    assert authority_cache_key(op_a1) == authority_cache_key(op_a2)
    assert authority_cache_key(op_a1) != authority_cache_key(op_b)

    calls = 0

    @cache_for_authority(maxsize=8)
    def project(authority: GovernedFactSource, key: str) -> str:
        nonlocal calls
        calls += 1
        mapping = _resolve_mapping(authority, "allowed-tokens")
        return f"{key}:{mapping['OK']}"

    with outside_governed_fact_validation():
        assert project(op_a1, "x") == "x:1"
        assert project(op_a2, "x") == "x:1"
        assert calls == 1

        # Below-support scope is a distinct cache partition.
        with reading_dated_facts_below_support():
            assert project(op_a1, "x") == "x:1"
        assert calls == 2

        assert project(op_b, "x") == "x:1"
        assert calls == 3

        # Two CandidateFactAuthority objects with same unpublished digest do not alias.
        cand1 = _make_candidate_authority(facts)
        cand2 = _make_candidate_authority(facts)
        assert project(cand1, "x") == "x:1"
        assert project(cand2, "x") == "x:1"
        assert calls == 5

        # Weak ownership does not keep dead candidates alive.
        cache: GovernedProjectionCache[str, str] = GovernedProjectionCache(maxsize=4)
        ephemeral = _make_candidate_authority(facts)
        assert cache.get_or_compute(ephemeral, "k", lambda: "v") == "v"
        del ephemeral
        gc.collect()


def test_projection_cache_never_caches_refusals() -> None:
    authority = _sample_authority()
    cache: GovernedProjectionCache[str, str] = GovernedProjectionCache(maxsize=4)
    attempts = 0

    def flaky() -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise CoreValidationError("transient refusal")
        return "recovered"

    with pytest.raises(CoreValidationError):
        cache.get_or_compute(authority, "k", flaky)
    assert cache.get_or_compute(authority, "k", flaky) == "recovered"
    assert attempts == 2


def test_validation_memo_and_answer_for_authority_edition() -> None:
    sample_year = FIXTURE_SNAPSHOT_GLOBALS.supported_filing_years.floor + 100
    fact = GovernedFact(
        fact_id="rate-fact",
        family=GovernedFactFamily.MAPPING,
        variants=(
            GovernedFactVariant(
                variant_id="h1",
                date_axis=DateAxis.FILING_PERIOD,
                valid_from=date(sample_year, 1, 1),
                valid_to=date(sample_year, 6, 30),
                payload=_mapping_entries({"rate": "10"}),
                review_status=RevisionReviewStatus.PENDING_REVIEW,
                ownership=FactOwnership.AUTHORED,
                legal_refs=("fixture-law",),
            ),
            GovernedFactVariant(
                variant_id="h2",
                date_axis=DateAxis.FILING_PERIOD,
                valid_from=date(sample_year, 7, 1),
                valid_to=date(sample_year, 12, 31),
                payload=_mapping_entries({"rate": "21"}),
                review_status=RevisionReviewStatus.PENDING_REVIEW,
                ownership=FactOwnership.AUTHORED,
                legal_refs=("fixture-law",),
            ),
        ),
    )
    op = _make_pinned_operation({"rate-fact": fact}, generation_label="memo-gen")

    memo = GovernedValidationMemo(op)
    calls = 0

    def read_rate(effective_date: date | None, *, authority: GovernedFactSource | None = None) -> str:
        nonlocal calls
        calls += 1
        src = op if authority is None else authority
        return _resolve_mapping(src, "rate-fact", effective_date=effective_date)["rate"]

    with outside_governed_fact_validation():
        assert memo.answer_once_per_edition(("rate-fact",), read_rate, date(sample_year, 2, 1)) == "10"
        assert memo.answer_once_per_edition(("rate-fact",), read_rate, date(sample_year, 5, 15)) == "10"
        assert calls == 1

        assert memo.answer_once_per_edition(("rate-fact",), read_rate, date(sample_year, 8, 1)) == "21"
        assert memo.answer_once_per_edition(("rate-fact",), read_rate, date(sample_year, 11, 20)) == "21"
        assert calls == 2

        memo.clear()
        assert memo.answer_once(read_rate, date(sample_year, 2, 1)) == "10"
        assert memo.answer_once(read_rate, date(sample_year, 2, 1)) == "10"
        assert calls == 3

        assert (
            answer_for_authority_edition(
                ("rate-fact",),
                read_rate,
                effective_date=date(sample_year, 3, 1),
                authority=op,
            )
            == "10"
        )
