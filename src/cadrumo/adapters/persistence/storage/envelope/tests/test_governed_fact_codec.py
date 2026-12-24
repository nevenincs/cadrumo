"""Unit tests for explicit-authority JSON and envelope persistence codecs."""

from __future__ import annotations

from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Self

import pytest
from pydantic import BaseModel, GetCoreSchemaHandler
from pydantic_core import CoreSchema, core_schema

from ......core.classification.policies import SensitivityClass
from ......core.errors.hierarchy import CoreValidationError, InternalInvariantError
from ......core.models import STRICT_FROZEN_CONFIG
from ......core.revision_review import RevisionReviewStatus
from ......domain.calculations.registry.facts.payloads import GovernedFactFamily, MappingFactEntry, MappingFactPayload
from ......domain.calculations.registry.facts.resolution import MappingFactQuery, ResolvedMappingFact
from ......domain.calculations.registry.facts.schema import GovernedFact, GovernedFactCatalogue
from ......domain.calculations.registry.facts.variants import FactOwnership, GovernedFactVariant
from ......domain.calculations.registry.governed_fact_boundary import authority_from_context
from ......domain.calculations.registry.governed_fact_scope import CandidateFactAuthority, GovernedFactSource
from ......domain.calculations.registry.schema_base import DateAxis
from ......domain.calculations.registry.tests.authority_fakes import FIXTURE_SNAPSHOT_GLOBALS
from ......domain.calculations.registry.tests.fact_scope import outside_governed_fact_validation
from ...errors import ClassificationError, EnvelopeVersionError
from ..governed_fact_codec import (
    decode_governed_envelope_payload,
    decode_governed_json,
    encode_governed_envelope_payload,
    encode_governed_json,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]


def _resolve_mapping(authority: GovernedFactSource, fact_id: str) -> dict[str, str]:
    target_date = date(FIXTURE_SNAPSHOT_GLOBALS.supported_filing_years.floor + 100, 1, 1)
    resolved = authority.resolve_governed_fact(
        MappingFactQuery(fact_id=fact_id, date_axis=DateAxis.FILING_PERIOD, effective_date=target_date)
    )
    assert isinstance(resolved, ResolvedMappingFact)
    return {str(entry.key): str(entry.value) for entry in resolved.payload.entries}


def _authority() -> CandidateFactAuthority:
    fact = GovernedFact(
        fact_id="codec-tokens",
        family=GovernedFactFamily.MAPPING,
        variants=(
            GovernedFactVariant(
                variant_id="v1",
                date_axis=DateAxis.FILING_PERIOD,
                payload=MappingFactPayload(
                    entries=(
                        MappingFactEntry(key="primary", value="P1"),
                        MappingFactEntry(key="secondary", value="S2"),
                    )
                ),
                review_status=RevisionReviewStatus.PENDING_REVIEW,
                ownership=FactOwnership.AUTHORED,
                legal_refs=("fixture-law",),
            ),
        ),
    )
    return CandidateFactAuthority(
        catalogue=GovernedFactCatalogue(facts={"codec-tokens": fact}),
        support=FIXTURE_SNAPSHOT_GLOBALS.supported_filing_years,
    )


class _WireCode(StrEnum):
    PRIMARY = "primary"
    SECONDARY = "secondary"

    @classmethod
    def _serialize(cls, member: _WireCode, info: core_schema.SerializationInfo) -> str:
        authority = authority_from_context(info.context)
        if authority is None:
            raise InternalInvariantError("_WireCode requires an explicit GovernedFactSource in Pydantic context")
        mapping = _resolve_mapping(authority, "codec-tokens")
        return mapping[member.value]

    @classmethod
    def __get_pydantic_core_schema__(cls, _source_type: object, _handler: GetCoreSchemaHandler) -> CoreSchema:
        return core_schema.no_info_after_validator_function(
            cls,
            core_schema.str_schema(),
            serialization=core_schema.plain_serializer_function_ser_schema(
                cls._serialize,
                info_arg=True,
                return_schema=core_schema.str_schema(),
            ),
        )


class _PersistedDocument(BaseModel):
    model_config = STRICT_FROZEN_CONFIG

    label: str
    code: _WireCode = _WireCode.PRIMARY

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        mapping = _resolve_mapping(authority, "codec-tokens")
        normalized = self.label.strip().lower()
        if normalized not in mapping:
            raise CoreValidationError(f"unknown codec label {normalized!r}")
        if normalized != self.label:
            return self.model_copy(update={"label": normalized})
        return self


def test_bare_json_codec_round_trips_and_validates_with_explicit_authority() -> None:
    authority = _authority()

    with outside_governed_fact_validation():
        raw = encode_governed_json(
            _PersistedDocument(label=" PRIMARY ", code=_WireCode.SECONDARY),
            authority=authority,
            validate_before_encode=True,
        )
        assert b'"label":"primary"' in raw
        assert b'"code":"S2"' in raw

        decoded = decode_governed_json(
            _PersistedDocument,
            b'{"label":" SECONDARY ","code":"secondary"}',
            authority=authority,
        )
        assert decoded.label == "secondary"
        assert decoded.code is _WireCode.SECONDARY

        with pytest.raises(CoreValidationError, match="unknown codec label"):
            decode_governed_json(_PersistedDocument, b'{"label":"invalid"}', authority=authority)


def test_envelope_codec_enforces_metadata_gates_and_validates_payload() -> None:
    authority = _authority()
    sample_year = FIXTURE_SNAPSHOT_GLOBALS.supported_filing_years.floor + 100
    ts = datetime(sample_year, 6, 1, 12, 0, tzinfo=UTC)

    with outside_governed_fact_validation():
        payload = encode_governed_envelope_payload(
            _PersistedDocument(label=" PRIMARY ", code=_WireCode.PRIMARY),
            classification=SensitivityClass.IDENTITY,
            schema_version=2,
            written_at=ts,
            authority=authority,
            validate_before_encode=True,
        )
        assert b'"code":"P1"' in payload

        # Replace wire code with semantic token for structural decode (actual RegistryCodedEnum
        # enrollment in Stage 2 will decode both wire codes and semantic tokens).
        decodable_payload = payload.replace(b'"code":"P1"', b'"code":"primary"')
        decoded = decode_governed_envelope_payload(
            decodable_payload,
            namespace="cadrumo.test.codec",
            object_key="doc-1",
            expected_classification=SensitivityClass.IDENTITY,
            expected_schema_version=2,
            model_type=_PersistedDocument,
            authority=authority,
        )
        assert decoded.label == "primary"

        with pytest.raises(ClassificationError):
            decode_governed_envelope_payload(
                decodable_payload,
                namespace="cadrumo.test.codec",
                object_key="doc-1",
                expected_classification=SensitivityClass.SECRET,
                expected_schema_version=2,
                model_type=_PersistedDocument,
                authority=authority,
            )

        with pytest.raises(EnvelopeVersionError):
            decode_governed_envelope_payload(
                decodable_payload,
                namespace="cadrumo.test.codec",
                object_key="doc-1",
                expected_classification=SensitivityClass.IDENTITY,
                expected_schema_version=3,
                model_type=_PersistedDocument,
                authority=authority,
            )


def test_envelope_codec_runs_a_supplied_governed_validation_once_in_place_of_its_own() -> None:
    authority = _authority()
    sample_year = FIXTURE_SNAPSHOT_GLOBALS.supported_filing_years.floor + 100
    validated: list[_PersistedDocument] = []

    def governed(document: _PersistedDocument, source: GovernedFactSource) -> _PersistedDocument:
        validated.append(document)
        return document.validate_governed_facts(source)

    with outside_governed_fact_validation():
        payload = encode_governed_envelope_payload(
            _PersistedDocument(label=" SECONDARY "),
            classification=SensitivityClass.IDENTITY,
            schema_version=2,
            written_at=datetime(sample_year, 6, 1, 12, 0, tzinfo=UTC),
            authority=authority,
        ).replace(b'"code":"P1"', b'"code":"primary"')
        decoded = decode_governed_envelope_payload(
            payload,
            namespace="cadrumo.test.codec",
            object_key="doc-1",
            expected_classification=SensitivityClass.IDENTITY,
            expected_schema_version=2,
            model_type=_PersistedDocument,
            authority=authority,
            governed_validation=governed,
        )
        assert decoded.label == "secondary"
        assert [document.label for document in validated] == [" SECONDARY "]

        with pytest.raises(ClassificationError):
            decode_governed_envelope_payload(
                payload,
                namespace="cadrumo.test.codec",
                object_key="doc-1",
                expected_classification=SensitivityClass.SECRET,
                expected_schema_version=2,
                model_type=_PersistedDocument,
                authority=authority,
                governed_validation=governed,
            )
        assert len(validated) == 1

        with pytest.raises(CoreValidationError, match="unknown codec label"):
            decode_governed_envelope_payload(
                payload.replace(b" SECONDARY ", b"invalid"),
                namespace="cadrumo.test.codec",
                object_key="doc-1",
                expected_classification=SensitivityClass.IDENTITY,
                expected_schema_version=2,
                model_type=_PersistedDocument,
                authority=authority,
                governed_validation=governed,
            )
