"""Conditional completeness across the taxpayer-type axis.

This property was proven through the non-interactive ``config profile create``
surface until that path was retired. The validation itself is unchanged and
still live; only the place it could be observed went away, so the coverage
moved here rather than being dropped with the CLI path.

The sibling completeness modules exercise the natural-person and legal-entity
axes for the IRNR and IVA blocks. Nothing exercised the attribution entity, so
a regression demanding a spouse fact from an entity that cannot have one would
have gone unnoticed.
"""

from __future__ import annotations

from datetime import date

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope

from ..keys_validation import validate_profile_values

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_SPOUSE_PREFIX = "renta_spouse."
_ACTIVITY_START_DATE = "censo.activity_start_date"
_COMUNIDAD_DE_BIENES = {
    "identity.tax_id": "E00015016",
    "identity.legal_name": "Comunidad de Bienes",
    "tax_residence.jurisdiction_scope": "common_regime",
    "taxpayer_type.entity_type": "attribution_entity",
}


def test_attribution_entity_is_never_asked_for_spouse_facts() -> None:
    """An attribution entity has no spouse and must not be asked to invent one."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        result = validate_profile_values(
            {
                "identity.tax_id": "E00015016",
                "identity.legal_name": "Comunidad de Bienes",
                "tax_residence.jurisdiction_scope": "common_regime",
                "taxpayer_type.entity_type": "attribution_entity",
                "activities.description": "arrendamiento",
            },
            operation=_authority_operation_for_test,
        )

        assert [path for path in result.missing_required if path.startswith(_SPOUSE_PREFIX)] == []


def test_a_joint_declaration_does_demand_a_spouse_fact() -> None:
    """Anti-tautology partner: the filter above can match, so its emptiness means something.

    Without this, the assertion above would pass against any prefix that never
    appears -- which is exactly the defect it had when first written, filtering
    on ``spouse.`` while the schema names these paths ``renta_spouse.``.
    """
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        result = validate_profile_values(
            {
                "identity.tax_id": "12345678Z",
                "tax_residence.jurisdiction_scope": "common_regime",
                "taxpayer_type.entity_type": "natural_person",
                "taxpayer_type.irpf_income_categories": "actividad_economica",
                "renta_filing.declaration_type": "2",
            },
            operation=_authority_operation_for_test,
        )

        assert [path for path in result.missing_required if path.startswith(_SPOUSE_PREFIX)] != []


def _missing_required(values: dict[str, str]) -> tuple[str, ...]:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        return validate_profile_values(values, operation=_authority_operation_for_test).missing_required


def test_attribution_entity_carrying_on_an_activity_owes_its_alta_date() -> None:
    """A comunidad de bienes with a censo activity is incomplete until its alta date is stated."""
    missing = _missing_required({**_COMUNIDAD_DE_BIENES, "activities.description": "arrendamiento"})

    assert _ACTIVITY_START_DATE in missing


def test_attribution_entity_activity_on_an_indexed_row_owes_its_alta_date() -> None:
    """An activity declared on a numbered row carries on an activity just as the implicit row does."""
    missing = _missing_required({**_COMUNIDAD_DE_BIENES, "activities.1.description": "arrendamiento"})

    assert _ACTIVITY_START_DATE in missing


def test_attribution_entity_stating_its_alta_date_is_not_asked_for_it() -> None:
    """Stating the alta date settles the requirement the activity raised."""
    missing = _missing_required(
        {
            **_COMUNIDAD_DE_BIENES,
            "activities.description": "arrendamiento",
            _ACTIVITY_START_DATE: date(filing_year_envelope().floor, 1, 1).isoformat(),
        }
    )

    assert _ACTIVITY_START_DATE not in missing


def test_attribution_entity_without_an_activity_owes_no_alta_date() -> None:
    """An entity that declares no activity has no alta date to state."""
    missing = _missing_required({**_COMUNIDAD_DE_BIENES, "activities.description": "  "})

    assert _ACTIVITY_START_DATE not in missing
