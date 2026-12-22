"""Unit tests for the contribuyente tax-residence profile models.

Covers strict-frozen guarantees, schema-version handling, residence-
change ledger validation, and accented / foral-alias parsing in
:func:`cadrumo.domain.contribuyente.parse_tax_region`.
"""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import TypeAdapter, ValidationError

from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.ccaa_catalogue import resolve_ccaa_catalogue
from ...calculations.registry.errors import RegistryValidationError
from ...calculations.registry.governed_fact_boundary import (
    load_governed_model,
    load_governed_model_json,
    validate_governed_model,
)
from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ...calculations.registry.tests.fact_scope import outside_governed_fact_validation
from ..ccaa import CCAA, require_ccaa
from ..errors import ForalRegimeError
from ..tax_residence import ResidenceChange, TaxResidenceProfile, parse_tax_region

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

EXERCISE = filing_year_envelope().horizon


def test_tax_residence_profile_is_strict_frozen(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        madrid = CCAA.from_registry(
            str(resolve_ccaa_catalogue(effective_date=None, authority=operation).require_member_name("MADRID"))
        )
        cataluna = CCAA.from_registry(
            str(resolve_ccaa_catalogue(effective_date=None, authority=operation).require_member_name("CATALUNA"))
        )
        residence = load_governed_model(
            TaxResidenceProfile,
            {
                "ccaa": madrid,
            },
            authority=operation,
        )
        assert validate_governed_model(residence, authority=operation) is residence
        with pytest.raises(ValidationError, match=r"frozen"):
            residence.__setattr__("ccaa", cataluna)
        with pytest.raises(ValidationError, match=r"Extra inputs are not permitted"):
            TaxResidenceProfile.model_validate({"ccaa": madrid, "extra": "nope"})


def test_tax_residence_profile_round_trips_json_schema_version(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        cataluna = CCAA.from_registry(
            str(resolve_ccaa_catalogue(effective_date=None, authority=operation).require_member_name("CATALUNA"))
        )
        residence = load_governed_model(
            TaxResidenceProfile,
            {
                "ccaa": cataluna,
                "tax_residence_since": date(EXERCISE + 1, 1, 1),
            },
            authority=operation,
        )
        reparsed = load_governed_model_json(TaxResidenceProfile, residence.model_dump_json(), authority=operation)
    assert reparsed == residence
    assert reparsed.schema_version == "1"


def test_tax_residence_profile_rejects_unknown_schema_version() -> None:
    with outside_governed_fact_validation(), pytest.raises(ValidationError, match="schema_version"):
        TaxResidenceProfile.model_validate({"schema_version": "2", "ccaa": "madrid"})


def test_residence_change_validates_closed_ccaa(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        andalucia = CCAA.from_registry(
            str(resolve_ccaa_catalogue(effective_date=None, authority=operation).require_member_name("ANDALUCIA"))
        )
        change = load_governed_model(
            ResidenceChange,
            {
                "from_ccaa": None,
                "to_ccaa": "Andalucía",
                "effective_from": date(EXERCISE + 1, 1, 1),
                "reason": "move",
            },
            authority=operation,
        )
        assert change.to_ccaa == andalucia
        assert validate_governed_model(change, authority=operation) is change
        assert ResidenceChange.model_validate_json(change.model_dump_json()) == change


def test_ccaa_validates_structurally_without_scope_and_governs_with_authority(
    operation: PinnedAuthorityOperation,
) -> None:
    adapter = TypeAdapter(CCAA)
    with outside_governed_fact_validation():
        token = adapter.validate_python("madrid")
        assert str(token) == "madrid"
        assert require_ccaa(token, authority=operation) is token
        assert validate_governed_model(token, authority=operation) is token
        with pytest.raises(ValidationError):
            adapter.validate_python("   ")
        with pytest.raises(RegistryValidationError):
            require_ccaa("atlantis", authority=operation)


def test_parse_tax_region_accepts_accented_display_names(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        assert parse_tax_region("Aragón", authority=operation) == CCAA.from_registry(
            str(resolve_ccaa_catalogue(effective_date=None, authority=operation).require_member_name("ARAGON"))
        )
        assert parse_tax_region("Cataluña", authority=operation) == CCAA.from_registry(
            str(resolve_ccaa_catalogue(effective_date=None, authority=operation).require_member_name("CATALUNA"))
        )
        assert parse_tax_region("Castilla y León", authority=operation) == CCAA.from_registry(
            str(resolve_ccaa_catalogue(effective_date=None, authority=operation).require_member_name("CASTILLA_Y_LEON"))
        )


def test_parse_tax_region_refuses_accented_foral_alias(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation(), pytest.raises(ForalRegimeError, match=r"País Vasco"):
        parse_tax_region("País Vasco", authority=operation)
