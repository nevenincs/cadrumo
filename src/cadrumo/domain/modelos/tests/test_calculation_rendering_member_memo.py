"""Saved registry snapshots sharing members validate each distinct member once and refuse what a whole read refuses."""

from __future__ import annotations

import gc
import hashlib
import json
from collections import Counter
from collections.abc import Iterator
from typing import Any

import pytest
from pydantic import ValidationError
from pydantic_core import SchemaValidator

from ....core.hashing import content_hash_hex
from ...calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...calculations.registry.governed_fact_boundary import authority_context
from ...calculations.registry.governed_fact_scope import GovernedFactSource
from ...calculations.registry.schema import MODELO_REVISION_IDS_CONTEXT, RegistrySnapshot
from ...calculations.registry.schema_references import TemporalSupportEnvelope
from ...calculations.registry.tests.authored_editions import newest_authored_edition
from .. import calculation_revision_rendering as rendering
from ..calculation_revision_rendering import CalculationRenderingSnapshot

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_PERIODS = ("1T", "2T", "3T", "4T")


@pytest.fixture(autouse=True)
def _fresh_memo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        rendering, "VERIFIED_REGISTRY", rendering.VerifiedRegistryMemo(max_payload_bytes=32 * 1024 * 1024)
    )
    monkeypatch.setattr(rendering, "REGISTRY_SERIALIZER", rendering.RegistrySerializerMemo())


@pytest.fixture(scope="module")
def operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as pinned:
        yield pinned


@pytest.fixture(scope="module")
def saved(operation: PinnedAuthorityOperation) -> dict[str, str]:
    """The saved rendering of each quarter of one modelo revision, as a revision embeds it."""
    return {
        period: CalculationRenderingSnapshot.capture(
            operation.snapshot("303", filing_year=newest_authored_edition("303"), period=period),
            authority_generation=operation.pin().logical_generation,
        ).model_dump_json()
        for period in _PERIODS
    }


class _CountedValidator:
    """A real field validator that counts the members it validates."""

    def __init__(self, validator: SchemaValidator, name: str, counts: Counter[str]) -> None:
        self._validator = validator
        self._name = name
        self._counts = counts

    def validate_json(self, data: bytes, **options: Any) -> Any:
        self._counts[self._name] += 1
        return self._validator.validate_json(data, **options)

    def get_default_value(self, **options: Any) -> Any:
        return self._validator.get_default_value(**options)


class _CountedFields:
    def __init__(self, counts: Counter[str]) -> None:
        self._fields = rendering._SnapshotFieldValidators()
        self._counts = counts

    def validator(self, name: str) -> _CountedValidator | None:
        validator = self._fields.validator(name)
        return None if validator is None else _CountedValidator(validator, name, self._counts)


def _counted_members(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    counts: Counter[str] = Counter()
    monkeypatch.setattr(rendering, "_SNAPSHOT_FIELDS", _CountedFields(counts))
    return counts


def _read(saved: str, authority: GovernedFactSource) -> CalculationRenderingSnapshot:
    return CalculationRenderingSnapshot.model_validate_json(saved, context=authority_context(authority))


def _whole(saved: str, authority: GovernedFactSource) -> RegistrySnapshot:
    """The snapshot of a saved rendering validated whole, as a read without a memo validates it."""
    document = json.loads(saved)
    context = {
        **authority_context(authority),
        MODELO_REVISION_IDS_CONTEXT: frozenset(document["revision_directory_ids"]),
    }
    return RegistrySnapshot.model_validate_json(json.dumps(document["registry_snapshot"]), context=context)


def _tampered(saved: str, edit: Any) -> str:
    document = json.loads(saved)
    edit(document["registry_snapshot"])
    return json.dumps(document)


def _refusal(saved: str, authority: GovernedFactSource) -> str:
    with pytest.raises(ValidationError) as refused:
        _read(saved, authority)
    return str(refused.value)


def test_snapshots_of_one_revision_validate_each_shared_member_once(
    operation: PinnedAuthorityOperation, saved: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    counts = _counted_members(monkeypatch)
    members = [json.loads(saved[period])["registry_snapshot"] for period in _PERIODS]
    distinct = Counter({name: len({json.dumps(member[name]) for member in members}) for name in members[0]})

    read = [_read(saved[period], operation).registry_snapshot for period in _PERIODS]

    assert counts == distinct
    assert distinct["legal"] == 1
    assert distinct["period"] == len(_PERIODS)
    for name in members[0]:
        for one, other in ((a, b) for a in range(len(read)) for b in range(len(read))):
            if members[one][name] == members[other][name]:
                assert getattr(read[one], name) is getattr(read[other], name)
    assert len({id(snapshot) for snapshot in read}) == len(_PERIODS)


def test_an_assembled_snapshot_is_the_snapshot_a_whole_read_validates(
    operation: PinnedAuthorityOperation, saved: dict[str, str]
) -> None:
    for period in _PERIODS:
        assembled = _read(saved[period], operation).registry_snapshot
        whole = _whole(saved[period], operation)

        assert assembled == whole
        assert assembled.model_fields_set == whole.model_fields_set
        assert {name: type(getattr(assembled, name)) for name in RegistrySnapshot.model_fields} == {
            name: type(getattr(whole, name)) for name in RegistrySnapshot.model_fields
        }
        assert assembled.model_dump_json() == whole.model_dump_json()


def _altered_shared_hash(snapshot: dict[str, Any]) -> None:
    source = next(iter(snapshot["sources"].values()))
    source["sha256"] = "0" * 64 if source.get("sha256") != "0" * 64 else "1" * 64


@pytest.mark.parametrize("alteration", ("unchanged", "shared-member", "varying-member"))
def test_composed_digests_hash_the_bytes_the_whole_dumps_encode_to(
    operation: PinnedAuthorityOperation, saved: dict[str, str], alteration: str
) -> None:
    for period in _PERIODS:
        _read(saved[period], operation)
    for period in _PERIODS:
        document = json.loads(saved[period])
        value = document["registry_snapshot"]
        if alteration == "shared-member":
            _altered_shared_hash(value)
        elif alteration == "varying-member":
            authored = value.get("authored_filing_year")
            value["authored_filing_year"] = (
                authored if isinstance(authored, int) else newest_authored_edition("303")
            ) - 1
        context: dict[object, object] = {
            **authority_context(operation),
            MODELO_REVISION_IDS_CONTEXT: frozenset(document["revision_directory_ids"]),
        }
        snapshot = rendering.VERIFIED_REGISTRY.validated(value, context=context, authority=operation)
        labels = tuple(rendering.SavedRenderingLabel(**label) for label in document["labels"])
        directory_ids = tuple(document["revision_directory_ids"])
        expected_registry = content_hash_hex(snapshot.model_dump(mode="json"))
        expected_rendering = content_hash_hex(rendering._rendering_payload(snapshot, labels, directory_ids))

        assert rendering._registry_digest(snapshot) == expected_registry
        assert rendering._rendering_digest(snapshot, labels, directory_ids) == expected_rendering
        if alteration == "unchanged":
            assert (expected_registry, expected_rendering) == (
                document["registry_digest"],
                document["rendering_digest"],
            )


def _concealed_field(snapshot: dict[str, Any]) -> None:
    snapshot["revision"]["localization_key"] += ".tampered"


def _invalid_member(snapshot: dict[str, Any]) -> None:
    snapshot["modelo"]["id"] = 303


def _mismatched_filing_year(snapshot: dict[str, Any]) -> None:
    snapshot["filing_year"] += 1


def _varying_member(snapshot: dict[str, Any]) -> None:
    snapshot["period"] = "9T"


@pytest.mark.parametrize(
    "tamper",
    (_concealed_field, _altered_shared_hash, _invalid_member, _mismatched_filing_year, _varying_member),
)
def test_a_body_tampered_among_verified_ones_is_refused_as_a_cold_read_refuses_it(
    operation: PinnedAuthorityOperation, saved: dict[str, str], monkeypatch: pytest.MonkeyPatch, tamper: Any
) -> None:
    tampered = _tampered(saved["3T"], tamper)
    cold = _refusal(tampered, operation)
    monkeypatch.setattr(
        rendering, "VERIFIED_REGISTRY", rendering.VerifiedRegistryMemo(max_payload_bytes=32 * 1024 * 1024)
    )
    for period in ("1T", "2T", "4T"):
        _read(saved[period], operation)

    assert _refusal(tampered, operation) == cold
    assert _read(saved["3T"], operation) == _read(saved["3T"], operation)


def test_an_already_decoded_member_in_other_formatting_is_the_member_encoded_again(
    operation: PinnedAuthorityOperation, saved: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A snapshot reached already decoded is keyed by its members encoded again, as the whole-snapshot key was."""
    first = _read(saved["1T"], operation)
    counts = _counted_members(monkeypatch)
    reformatted = json.dumps(json.loads(saved["1T"]), indent=2)

    again = _read(reformatted, operation)

    assert again == first
    assert again.registry_snapshot is first.registry_snapshot
    assert sum(counts.values()) == 0


def _body(saved: str) -> str:
    """The stored body of a saved rendering, written compact."""
    document = json.loads(saved)
    body = {name: document[name] for name in ("revision_directory_ids", "registry_snapshot", "labels")}
    return json.dumps(body, separators=(",", ":"), ensure_ascii=False)


def _member_json(value: object, *, reformatted: bool) -> str:
    return json.dumps(value, indent=1) if reformatted else json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _cut(body: str, reformat: frozenset[str] = frozenset()) -> tuple[str, rendering.SavedRegistryMembers]:
    """``body`` with its snapshot stored as ``null`` and that snapshot's members, ``reformat`` written indented."""
    document = json.loads(body)
    members = {
        name: _member_json(value, reformatted=name in reformat) for name, value in document["registry_snapshot"].items()
    }
    document["registry_snapshot"] = None
    text = "{" + ",".join(f"{json.dumps(name)}:{member}" for name, member in members.items()) + "}"
    return json.dumps(document), rendering.SavedRegistryMembers(text=text, members=members, digests={})


def _read_cut(
    body: str, authority: GovernedFactSource, reformat: frozenset[str] = frozenset()
) -> rendering.SavedRenderingBody:
    substitute, members = _cut(body, reformat)
    context = authority_context(authority, extra={rendering.SAVED_REGISTRY_MEMBERS_CONTEXT: members})
    return rendering.SavedRenderingBody.model_validate_json(substitute, context=context)


def _body_outcome(read: Any, digest: str) -> object:
    """The errors a body read refuses with, else whether the body it validates holds ``digest``."""
    try:
        body = read()
    except ValidationError as refused:
        return [{key: error[key] for key in ("type", "loc", "msg")} for error in refused.errors()]
    return body.holds_rendering_digest(digest)


def test_a_cut_body_is_the_body_a_whole_read_validates(
    operation: PinnedAuthorityOperation, saved: dict[str, str]
) -> None:
    for period in _PERIODS:
        body = _body(saved[period])
        cut = _read_cut(body, operation)
        whole = rendering.SavedRenderingBody.model_validate_json(body)

        assert cut == whole
        assert cut.registry_snapshot.model_dump_json() == _whole(saved[period], operation).model_dump_json()


def test_a_stored_member_in_other_formatting_is_validated_afresh(
    operation: PinnedAuthorityOperation, saved: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    body = _body(saved["1T"])
    first = _read_cut(body, operation)
    counts = _counted_members(monkeypatch)

    same = _read_cut(body, operation)
    reformatted = _read_cut(body, operation, frozenset({"legal"}))

    assert counts == Counter({"legal": 1})
    assert same.registry_snapshot is first.registry_snapshot
    assert reformatted == first
    assert reformatted.registry_snapshot.legal is not first.registry_snapshot.legal


def test_a_held_member_is_located_only_by_its_exact_characters_under_its_owner(
    operation: PinnedAuthorityOperation, saved: dict[str, str]
) -> None:
    body = _body(saved["1T"])
    _read_cut(body, operation)
    _substitute, members = _cut(body)
    legal = members.members["legal"]
    text = '{"legal":' + legal + "}"
    altered = '{"legal":' + legal[:-2] + " " + legal[-2:] + "}"

    found = rendering.VERIFIED_REGISTRY.located_member(operation, "legal", text, len('{"legal":'))

    assert found == (len(text) - 1, hashlib.sha256(legal.encode()).hexdigest())
    assert rendering.VERIFIED_REGISTRY.located_member(operation, "legal", altered, len('{"legal":')) is None
    assert rendering.VERIFIED_REGISTRY.located_member(_DistinctOwner(operation), "legal", text, 9) is None


@pytest.mark.parametrize(
    "tamper",
    (_concealed_field, _altered_shared_hash, _invalid_member, _mismatched_filing_year, _varying_member),
)
def test_a_cut_body_tampered_among_held_members_fails_as_a_cold_read_fails(
    operation: PinnedAuthorityOperation, saved: dict[str, str], tamper: Any
) -> None:
    """Refused with the same errors, or validated to a body that does not hold the digest it is stored under."""
    tampered = _body(_tampered(saved["3T"], tamper))
    digest = json.loads(saved["3T"])["rendering_digest"]
    cold = _body_outcome(lambda: rendering.SavedRenderingBody.model_validate_json(tampered), digest)
    for period in ("1T", "2T", "4T"):
        _read_cut(_body(saved[period]), operation)

    assert cold is not True
    assert _body_outcome(lambda: _read_cut(tampered, operation), digest) == cold
    assert _read_cut(_body(saved["3T"]), operation).holds_rendering_digest(digest)


def test_a_memo_without_room_validates_every_member_and_holds_none(
    operation: PinnedAuthorityOperation, saved: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rendering, "VERIFIED_REGISTRY", rendering.VerifiedRegistryMemo(max_payload_bytes=0))
    counts = _counted_members(monkeypatch)

    first, second = _read(saved["1T"], operation), _read(saved["2T"], operation)

    assert counts["modelo"] == 2
    assert second.registry_snapshot.modelo is not first.registry_snapshot.modelo
    assert second.registry_snapshot == _whole(saved["2T"], operation)


def test_shared_members_count_once_against_the_bound(
    operation: PinnedAuthorityOperation, saved: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    members = [json.loads(saved[period])["registry_snapshot"] for period in _PERIODS]
    distinct = {
        (name, json.dumps(member[name])): len(
            json.dumps(member[name], separators=(",", ":"), ensure_ascii=False).encode()
        )
        for member in members
        for name in member
    }
    budget = sum(distinct.values())
    monkeypatch.setattr(rendering, "VERIFIED_REGISTRY", rendering.VerifiedRegistryMemo(max_payload_bytes=budget))

    first = [_read(saved[period], operation).registry_snapshot for period in _PERIODS]
    again = [_read(saved[period], operation).registry_snapshot for period in _PERIODS]

    # Every quarter fits whole only because the members the quarters share are counted once.
    assert budget < sum(distinct[name, json.dumps(member[name])] for member in members for name in member)
    assert all(held is read for held, read in zip(again, first, strict=True))


class _DistinctOwner:
    """A separate governed-fact owner that resolves through the same pinned authority."""

    def __init__(self, operation: PinnedAuthorityOperation) -> None:
        self._operation = operation

    def resolve_governed_fact(self, query: Any) -> Any:
        return self._operation.resolve_governed_fact(query)

    def supported_filing_years(self) -> TemporalSupportEnvelope:
        return self._operation.supported_filing_years()


def test_members_validated_under_another_owner_are_validated_again(
    operation: PinnedAuthorityOperation, saved: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _read(saved["1T"], operation)
    owner = _DistinctOwner(operation)
    counts = _counted_members(monkeypatch)

    again = _read(saved["2T"], owner)
    del owner
    gc.collect()
    successor = _DistinctOwner(operation)
    fresh = _read(saved["2T"], successor)

    assert counts["modelo"] == 2
    assert again.registry_snapshot.modelo is not first.registry_snapshot.modelo
    assert fresh.registry_snapshot.modelo is not again.registry_snapshot.modelo
    assert fresh == again


def test_a_held_snapshot_and_its_members_are_admitted_to_the_walk_under_their_owner_alone(
    operation: PinnedAuthorityOperation, saved: dict[str, str]
) -> None:
    from ...calculations.registry.governed_fact_boundary import PUBLIC_WALKS

    body = _read_cut(_body(saved["1T"]), operation)
    snapshot = body.registry_snapshot

    assert PUBLIC_WALKS.admitted(snapshot, operation) is not None
    assert PUBLIC_WALKS.admitted(snapshot.legal, operation) is not None
    assert PUBLIC_WALKS.admitted(snapshot, _DistinctOwner(operation)) is None
    assert PUBLIC_WALKS.admitted(body, operation) is None
