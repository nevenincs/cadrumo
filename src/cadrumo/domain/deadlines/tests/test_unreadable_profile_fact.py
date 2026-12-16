"""A stored fact the taxpayer reading refuses is named by its profile path, never quoted.

The reading used to fail with the validator's own error, whose message quotes
the stored value: a profile holding a NIF with a wrong check letter or a label
where a closed-vocabulary token belongs made every read that projects the
taxpayer fail without saying which field to correct.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.governed_fact_scope import validating_governed_facts
from ...user_profile.errors import ProfileFactReadingKind, ProfileFactUnreadableError
from ..profiles import taxpayer_profile_from_mapping

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

# Synthetic identifiers: 12345678 mod 23 selects Z, so A is a wrong check letter.
_VALID_NIF = "12345678Z"
_WRONG_CHECK_LETTER_NIF = "12345678A"

_NATURAL_PERSON = {
    "taxpayer_type.entity_type": "natural_person",
    "iva.regime": "GENERAL",
    "iva.m303_regime_composition": "general",
    "iva.cash_accounting_regime_enrolled": "false",
    "iva.voluntary_sii_enrolled": "false",
    "iva.redeme_enrolled": "false",
    "iva.sii_enrolled": "false",
    "iva.hydrocarbon_deposit_advance_payment_deduction_entitled": "false",
    "tax_residence.jurisdiction_scope": "common_regime",
    "tax_residence.autonomous_community": "madrid",
}


@pytest.fixture(autouse=True)
def _authority_scope(operation: PinnedAuthorityOperation) -> Iterator[PinnedAuthorityOperation]:
    with validating_governed_facts(operation):
        yield operation


def _refusal(values: dict[str, str], *, operation: PinnedAuthorityOperation) -> ProfileFactUnreadableError:
    with pytest.raises(ProfileFactUnreadableError) as raised:
        taxpayer_profile_from_mapping(values, tax_id_default=_VALID_NIF, authority=operation)
    return raised.value


def test_a_wrong_nif_check_letter_names_the_tax_id_field_without_quoting_it(
    _authority_scope: PinnedAuthorityOperation,
) -> None:
    error = _refusal({**_NATURAL_PERSON, "identity.tax_id": _WRONG_CHECK_LETTER_NIF}, operation=_authority_scope)

    assert [(item.path, item.kind) for item in error.refusals] == [("identity.tax_id", ProfileFactReadingKind.TAX_ID)]
    assert error.context is not None
    assert error.context["path"] == "identity.tax_id"
    assert _WRONG_CHECK_LETTER_NIF not in repr(error.context)
    assert _WRONG_CHECK_LETTER_NIF not in str(error)
    assert error.__cause__ is None
    assert error.__suppress_context__


def test_a_label_where_a_category_token_belongs_names_the_categories_field(
    _authority_scope: PinnedAuthorityOperation,
) -> None:
    error = _refusal(
        {**_NATURAL_PERSON, "taxpayer_type.irpf_income_categories": "Actividad económica"}, operation=_authority_scope
    )

    assert [(item.path, item.kind) for item in error.refusals] == [
        ("taxpayer_type.irpf_income_categories", ProfileFactReadingKind.VALUE)
    ]
    assert "Actividad" not in repr(error.context)


def test_valid_facts_still_read(_authority_scope: PinnedAuthorityOperation) -> None:
    profile = taxpayer_profile_from_mapping(
        {
            **_NATURAL_PERSON,
            "identity.tax_id": _VALID_NIF,
            "taxpayer_type.irpf_income_categories": "actividad_economica",
        },
        tax_id_default=_VALID_NIF,
        authority=_authority_scope,
    )

    assert profile.tax_id == _VALID_NIF
    assert {str(category) for category in profile.irpf_income_categories} == {"actividad_economica"}
