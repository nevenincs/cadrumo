"""Unit tests for the contribuyente tax-residence profile models.

Covers strict-frozen guarantees, schema-version handling, residence-
change ledger validation, and accented / foral-alias parsing in
:func:`cadrumo.domain.contribuyente.parse_tax_region`.
"""

from __future__ import annotations

from datetime import date
from typing import Any, cast

import pytest
from pydantic import TypeAdapter, ValidationError

from ....core.errors.hierarchy import InternalInvariantError, ProfileAnswerTypeError
from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.errors import RegistryValidationError
from ...calculations.registry.governed_fact_boundary import validate_governed_model
from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ...calculations.registry.tests.fact_scope import outside_governed_fact_validation
from ..ccaa import CCAA, ccaa_from_iso_code, ccaa_from_label, ccaa_member, validate_ccaa
from ..errors import ForalRegimeError
from ..tax_residence import (
    ResidenceChange,
    TaxResidenceProfile,
    create_residence_change,
    create_tax_residence_profile,
    load_tax_residence_profile_json,
    parse_tax_region,
    validate_tax_residence_profile,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

EXERCISE = filing_year_envelope().horizon


def test_tax_residence_profile_is_strict_frozen(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        madrid = ccaa_member("MADRID", authority=operation)
        cataluna = ccaa_member("CATALUNA", authority=operation)
        residence = create_tax_residence_profile(authority=operation, ccaa=madrid)
        assert validate_tax_residence_profile(residence, authority=operation) is residence
        with pytest.raises(ValidationError, match=r"frozen"):
            residence.__setattr__("ccaa", cataluna)
        with pytest.raises(ValidationError, match=r"Extra inputs are not permitted"):
            TaxResidenceProfile.model_validate({"ccaa": madrid, "extra": "nope"})


def test_tax_residence_profile_round_trips_json_schema_version(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        cataluna = ccaa_member("CATALUNA", authority=operation)
        residence = create_tax_residence_profile(
            authority=operation,
            ccaa=cataluna,
            tax_residence_since=date(EXERCISE + 1, 1, 1),
        )
        reparsed = load_tax_residence_profile_json(residence.model_dump_json(), authority=operation)
    assert reparsed == residence
    assert reparsed.schema_version == "1"


def test_tax_residence_profile_rejects_unknown_schema_version() -> None:
    with outside_governed_fact_validation(), pytest.raises(ValidationError, match="schema_version"):
        TaxResidenceProfile.model_validate({"schema_version": "2", "ccaa": "madrid"})


def test_residence_change_validates_closed_ccaa(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        andalucia = ccaa_member("ANDALUCIA", authority=operation)
        change = create_residence_change(
            authority=operation,
            from_ccaa=None,
            to_ccaa="Andalucía",
            effective_from=date(EXERCISE + 1, 1, 1),
            reason="move",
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
        assert validate_ccaa(token, authority=operation) is token
        assert validate_governed_model(token, authority=operation) is token
        with pytest.raises(ValidationError):
            adapter.validate_python("   ")
        with pytest.raises(RegistryValidationError):
            validate_ccaa("atlantis", authority=operation)
        with pytest.raises(InternalInvariantError, match="explicit GovernedFactSource"):
            validate_ccaa(token, authority=cast(Any, None))


def test_parse_tax_region_accepts_accented_display_names(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        assert parse_tax_region("Aragón", authority=operation) == ccaa_member("ARAGON", authority=operation)
        assert parse_tax_region("Cataluña", authority=operation) == ccaa_member("CATALUNA", authority=operation)
        assert parse_tax_region("Castilla y León", authority=operation) == ccaa_member(
            "CASTILLA_Y_LEON", authority=operation
        )


def test_parse_tax_region_refuses_accented_foral_alias(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation(), pytest.raises(ForalRegimeError, match=r"País Vasco"):
        parse_tax_region("País Vasco", authority=operation)


def test_ccaa_from_iso_code_maps_all_common_regime_codes(operation: PinnedAuthorityOperation) -> None:
    """CCAA ISO resolution maps every 3-letter code using explicit authority."""
    with outside_governed_fact_validation():
        mapping = {
            "AND": ccaa_member("ANDALUCIA", authority=operation),
            "ARA": ccaa_member("ARAGON", authority=operation),
            "AST": ccaa_member("ASTURIAS", authority=operation),
            "BAL": ccaa_member("BALEARES", authority=operation),
            "CAN": ccaa_member("CANARIAS", authority=operation),
            "CAB": ccaa_member("CANTABRIA", authority=operation),
            "CLM": ccaa_member("CASTILLA_LA_MANCHA", authority=operation),
            "CYL": ccaa_member("CASTILLA_Y_LEON", authority=operation),
            "CAT": ccaa_member("CATALUNA", authority=operation),
            "VAL": ccaa_member("COMUNIDAD_VALENCIANA", authority=operation),
            "EXT": ccaa_member("EXTREMADURA", authority=operation),
            "GAL": ccaa_member("GALICIA", authority=operation),
            "LAR": ccaa_member("LA_RIOJA", authority=operation),
            "MAD": ccaa_member("MADRID", authority=operation),
            "MUR": ccaa_member("MURCIA", authority=operation),
        }
        for code, expected in mapping.items():
            assert ccaa_from_iso_code(code, authority=operation) == expected


def test_ccaa_from_iso_code_is_case_insensitive(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        expected = ccaa_member("ANDALUCIA", authority=operation)
        assert ccaa_from_iso_code("and", authority=operation) == expected
        assert ccaa_from_iso_code("And", authority=operation) == expected


def test_ccaa_from_iso_code_raises_key_error_for_unknown_code(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation(), pytest.raises(KeyError, match="XXX"):
        ccaa_from_iso_code("XXX", authority=operation)


def test_ccaa_from_label_accepts_canonical_value(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        assert ccaa_from_label("andalucia", authority=operation) == ccaa_member("ANDALUCIA", authority=operation)
        assert ccaa_from_label("madrid", authority=operation) == ccaa_member("MADRID", authority=operation)
        assert ccaa_from_label("castilla_la_mancha", authority=operation) == ccaa_member(
            "CASTILLA_LA_MANCHA", authority=operation
        )


def test_ccaa_from_label_accepts_iso_code(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        expected = ccaa_member("ANDALUCIA", authority=operation)
        assert ccaa_from_label("AND", authority=operation) == expected
        assert ccaa_from_label("and", authority=operation) == expected


def test_ccaa_from_label_normalises_hyphens(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        assert ccaa_from_label("castilla-la-mancha", authority=operation) == ccaa_member(
            "CASTILLA_LA_MANCHA", authority=operation
        )
        assert ccaa_from_label("comunidad-valenciana", authority=operation) == ccaa_member(
            "COMUNIDAD_VALENCIANA", authority=operation
        )


def test_ccaa_from_label_refuses_an_undeclared_label(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation(), pytest.raises(ProfileAnswerTypeError, match="is not declared"):
        ccaa_from_label("atlantis", authority=operation)


def test_ccaa_from_label_refuses_an_excluded_foral_territory(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation(), pytest.raises(ProfileAnswerTypeError, match="excluded foral territory"):
        ccaa_from_label("pais_vasco", authority=operation)
