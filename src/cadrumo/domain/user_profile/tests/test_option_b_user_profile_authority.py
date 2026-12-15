"""Option B explicit-authority contracts for user-profile domain models and codecs."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from ....core.errors.hierarchy import ProfileAnswerTypeError
from ....core.hashing import content_hash_hex
from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.authority_artifact import (
    AuthorityGenerationPin,
    ProfileCreateContext,
    ProfileDecodeContext,
)
from ...calculations.registry.ccaa_catalogue import default_ccaa
from ...calculations.registry.errors import RegistryValidationError
from ...calculations.registry.governed_fact_boundary import (
    dump_governed_model,
    dump_governed_model_json,
    load_governed_model_json,
)
from ...calculations.registry.tests.fact_scope import outside_governed_fact_validation
from ...contribuyente.renta_codes import RentaDeclaracionType
from ..setup_answers import (
    SetupAnswers,
    create_setup_answers,
    load_setup_answers,
    load_setup_answers_json,
    setup_answers_defaults,
    validate_setup_answers,
)
from ..values import (
    ProfileSetupState,
    UserProfileFact,
    UserProfileRecord,
    UserProfileSnapshot,
    create_user_profile_record,
    decode_user_profile_record,
    decode_user_profile_snapshot,
    profile_context_extra,
)
from .snapshot_factory import create_user_profile_snapshot

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_PROFILE_UUID = "99999999-9999-4999-8999-999999999999"


def _contexts(operation: PinnedAuthorityOperation) -> tuple[ProfileCreateContext, ProfileDecodeContext]:
    pin = AuthorityGenerationPin(
        content_hash_hex({"generation": "option-b-user-profile-domain"}),
        content_hash_hex({"reader": "option-b-user-profile-domain"}),
    )
    schema = operation.profile_schema()
    return (
        ProfileCreateContext(schema=schema, generation=pin),
        ProfileDecodeContext(schema=schema, generation=pin),
    )


def test_setup_answers_structural_construction_and_dump_need_no_ambient_scope(
    operation: PinnedAuthorityOperation,
) -> None:
    """Structural creation and serialization of SetupAnswers make zero ambient scope reads."""
    with outside_governed_fact_validation():
        structural = SetupAnswers(tax_id="12345678Z")
        assert structural.tax_residence_ccaa == ""
        raw_dumped = structural.model_dump()
        assert raw_dumped["tax_residence_ccaa"] == ""

        blank = SetupAnswers(tax_id="12345678Z", taxation_type=RentaDeclaracionType.INDIVIDUAL)
        assert blank.tax_residence_ccaa == ""
        assert blank.taxation_type == RentaDeclaracionType.INDIVIDUAL
        dumped = dump_governed_model(blank, authority=operation)
        dumped_json = dump_governed_model_json(blank, authority=operation)
        assert dumped["tax_residence_ccaa"] == ""
        assert json.loads(dumped_json)["taxation_type"] == RentaDeclaracionType.INDIVIDUAL.code_for(operation)


def test_setup_answers_explicit_authority_create_load_and_validate_outside_scope(
    operation: PinnedAuthorityOperation,
) -> None:
    """Factory, loader, and validator helpers accept explicit authority outside ambient scope."""
    with outside_governed_fact_validation():
        with pytest.raises(ValidationError):
            SetupAnswers.model_validate({"tax_id": "12345678Z", "entity_type": "natural_person"})

        defaults = setup_answers_defaults(operation)
        assert defaults["tax_residence_ccaa"] == default_ccaa(authority=operation)

        created = create_setup_answers(
            authority=operation,
            tax_id="12345678Z",
            entity_type="natural_person",
            iva_regime="GENERAL",
            situacion_familiar="soltero",
            taxation_type=RentaDeclaracionType.INDIVIDUAL.code_for(operation),
        )
        assert created.tax_residence_ccaa == default_ccaa(authority=operation)
        assert created.entity_type != ""
        assert created.iva_regime != ""

        loaded = load_setup_answers(
            {
                "tax_id": "12345678Z",
                "entity_type": "natural_person",
                "tax_residence_ccaa": "madrid",
                "situacion_familiar": "soltero",
            },
            authority=operation,
        )
        assert str(loaded.tax_residence_ccaa) == "madrid"

        payload_json = dump_governed_model_json(created, authority=operation)
        reloaded = load_setup_answers_json(payload_json, authority=operation)
        assert reloaded == created

        structural_blank = SetupAnswers(tax_id="12345678Z")
        normalized = validate_setup_answers(structural_blank, authority=operation)
        assert normalized.tax_residence_ccaa == default_ccaa(authority=operation)


def test_setup_answers_rejects_unknown_governed_tokens_via_explicit_authority(
    operation: PinnedAuthorityOperation,
) -> None:
    """Explicit authority validation rejects invalid entity/tax tokens without ambient scope."""
    with outside_governed_fact_validation():
        with pytest.raises((ValidationError, RegistryValidationError, ProfileAnswerTypeError)):
            load_setup_answers(
                {"tax_id": "12345678Z", "entity_type": "definitely_not_an_entity_type"},
                authority=operation,
            )

        with pytest.raises((ValidationError, RegistryValidationError, ProfileAnswerTypeError)):
            load_setup_answers(
                {
                    "tax_id": "12345678Z",
                    "entity_type": "natural_person",
                    "situacion_familiar": "casado",
                    "taxation_type": RentaDeclaracionType.JOINT.code_for(operation),
                },
                authority=operation,
            )


def test_user_profile_record_and_snapshot_codecs_need_only_the_decode_context(
    operation: PinnedAuthorityOperation,
) -> None:
    """A populated record and snapshot encode to the same bytes with or without an authority.

    The profile record is decoded against its pinned schema alone, so the plain strict dump the
    record store writes must be byte-identical to the governed dump, and either decodes back.
    """
    create_ctx, decode_ctx = _contexts(operation)
    with outside_governed_fact_validation():
        record = create_user_profile_record(
            setup_state=ProfileSetupState.COMPLETE,
            profile_id=_PROFILE_UUID,
            facts=(
                UserProfileFact(path="identity.tax_id", value="12345678Z"),
                UserProfileFact(path="identity.name", value="Ana"),
                UserProfileFact(path="identity.surnames", value="Prueba Ejemplo"),
            ),
            context=create_ctx,
        )
        assert len(record.facts) == 3

        plain_json = record.model_dump_json()
        assert dump_governed_model_json(record, authority=operation) == plain_json
        assert decode_user_profile_record(plain_json.encode("utf-8"), context=decode_ctx) == record

        codec_decoded = load_governed_model_json(
            UserProfileRecord,
            plain_json,
            authority=operation,
            extra_context=profile_context_extra(decode_ctx),
        )
        assert codec_decoded == record

        snapshot = create_user_profile_snapshot(record, context=create_ctx)
        snapshot_json = snapshot.model_dump_json()
        assert dump_governed_model_json(snapshot, authority=operation) == snapshot_json
        assert decode_user_profile_snapshot(snapshot_json, context=decode_ctx) == snapshot

        codec_snapshot = load_governed_model_json(
            UserProfileSnapshot,
            snapshot_json,
            authority=operation,
            extra_context=profile_context_extra(decode_ctx),
        )
        assert codec_snapshot == snapshot
