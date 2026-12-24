"""Repeated reads of identical saved registry bytes validate once and refuse the same tampering."""

from __future__ import annotations

import gc
import json
from collections.abc import Iterator

import pytest
from pydantic import TypeAdapter, ValidationError
from pydantic_core import SchemaSerializer

from ....core.identity.documents import TAX_ID_FORMAT_CONTEXT
from ...calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...calculations.registry.facts.atoms import TAGGED_FACT_ATOM_CONTEXT
from ...calculations.registry.facts.resolution import GovernedFactQuery, ResolvedGovernedFact
from ...calculations.registry.governed_fact_boundary import authority_context
from ...calculations.registry.governed_fact_scope import GovernedFactSource
from ...calculations.registry.schema_references import TemporalSupportEnvelope
from .. import calculation_revision_rendering as rendering
from ..calculation_revision_rendering import CalculationRenderingSnapshot

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture(autouse=True)
def _fresh_memo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        rendering, "VERIFIED_REGISTRY", rendering.VerifiedRegistryMemo(max_payload_bytes=32 * 1024 * 1024)
    )
    monkeypatch.setattr(rendering, "REGISTRY_SERIALIZER", rendering.RegistrySerializerMemo())


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as pinned:
        yield pinned


def _saved(operation: PinnedAuthorityOperation) -> str:
    return CalculationRenderingSnapshot.capture(
        operation.snapshot("303", filing_year=2026, period="1T"),
        authority_generation=operation.pin().logical_generation,
    ).model_dump_json()


def _count_compilers(monkeypatch: pytest.MonkeyPatch) -> list[SchemaSerializer]:
    original = rendering.compile_registry_serializer
    compiled: list[SchemaSerializer] = []

    def compile_public_schema() -> SchemaSerializer:
        serializer = original()
        compiled.append(serializer)
        return serializer

    monkeypatch.setattr(rendering, "compile_registry_serializer", compile_public_schema)
    monkeypatch.setattr(rendering, "REGISTRY_SERIALIZER", rendering.RegistrySerializerMemo())
    return compiled


def _read(saved: str, authority: GovernedFactSource, **extra: object) -> CalculationRenderingSnapshot:
    return CalculationRenderingSnapshot.model_validate_json(saved, context=authority_context(authority, extra=extra))


def test_a_repeated_read_reuses_the_validated_snapshot_and_its_digests(
    operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = _saved(operation)
    compiled = _count_compilers(monkeypatch)

    first = _read(saved, operation)
    second = _read(saved, operation)

    assert first == second
    assert second.registry_snapshot is first.registry_snapshot
    # Only the cold read compiled the public schema to recompute the rendering digest.
    assert len(compiled) == 1
    assert second.model_dump_json() == saved


@pytest.mark.parametrize("tamper", ("concealed-field", "registry-digest", "rendering-digest", "directory"))
def test_a_warm_memo_refuses_the_same_tampering_as_a_cold_read(
    operation: PinnedAuthorityOperation, tamper: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = _saved(operation)
    payload = json.loads(saved)
    if tamper == "concealed-field":
        payload["registry_snapshot"]["revision"]["localization_key"] += ".tampered"
    elif tamper == "registry-digest":
        payload["registry_digest"] = "0" * 64
    elif tamper == "rendering-digest":
        payload["rendering_digest"] = "0" * 64
    else:
        payload["revision_directory_ids"] = sorted((*payload["revision_directory_ids"], "1900"))
    tampered = json.dumps(payload)
    with pytest.raises(ValidationError) as cold:
        _read(tampered, operation)
    monkeypatch.setattr(
        rendering, "VERIFIED_REGISTRY", rendering.VerifiedRegistryMemo(max_payload_bytes=32 * 1024 * 1024)
    )

    assert _read(saved, operation) == _read(saved, operation)
    with pytest.raises(ValidationError) as warm:
        _read(tampered, operation)

    assert str(warm.value) == str(cold.value)


class _DistinctOwner:
    """A separate governed-fact owner that resolves through the same pinned authority."""

    def __init__(self, operation: PinnedAuthorityOperation) -> None:
        self._operation = operation

    def resolve_governed_fact(self, query: GovernedFactQuery) -> ResolvedGovernedFact:
        return self._operation.resolve_governed_fact(query)

    def supported_filing_years(self) -> TemporalSupportEnvelope:
        return self._operation.supported_filing_years()


def test_another_governed_fact_owner_validates_the_same_bytes_again(operation: PinnedAuthorityOperation) -> None:
    saved = _saved(operation)
    first = _read(saved, operation)

    owner = _DistinctOwner(operation)
    again = _read(saved, owner)
    repeated = _read(saved, owner)

    assert again == first
    assert again.registry_snapshot is not first.registry_snapshot
    assert repeated.registry_snapshot is again.registry_snapshot


def test_a_released_owner_leaves_nothing_a_later_owner_can_reuse(operation: PinnedAuthorityOperation) -> None:
    saved = _saved(operation)
    owner = _DistinctOwner(operation)
    released = _read(saved, owner).registry_snapshot
    del owner
    gc.collect()

    successor = _DistinctOwner(operation)
    fresh = _read(saved, successor).registry_snapshot

    assert fresh is not released
    assert fresh == released


@pytest.mark.parametrize("key", (TAX_ID_FORMAT_CONTEXT, TAGGED_FACT_ATOM_CONTEXT))
def test_a_read_with_caller_validation_context_is_validated_in_full(
    operation: PinnedAuthorityOperation, key: str
) -> None:
    saved = _saved(operation)
    first = _read(saved, operation)
    value: object = True if key == TAGGED_FACT_ATOM_CONTEXT else None

    again = _read(saved, operation, **{key: value})

    assert again == first
    assert again.registry_snapshot is not first.registry_snapshot


def test_a_full_memo_keeps_its_entries_instead_of_evicting_them(
    operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_saved = _saved(operation)
    second_saved = CalculationRenderingSnapshot.capture(
        operation.snapshot("303", filing_year=2026, period="2T"),
        authority_generation=operation.pin().logical_generation,
    ).model_dump_json()
    budget = len(TypeAdapter(object).dump_json(json.loads(first_saved)["registry_snapshot"]))
    monkeypatch.setattr(rendering, "VERIFIED_REGISTRY", rendering.VerifiedRegistryMemo(max_payload_bytes=budget))

    # A catalogue read walks its revisions in the same order every time.
    passes = [
        (_read(first_saved, operation).registry_snapshot, _read(second_saved, operation).registry_snapshot)
        for _ in range(2)
    ]

    assert passes[1][0] is passes[0][0]
    assert passes[1][1] is not passes[0][1]
    assert passes[1][1] == passes[0][1]
