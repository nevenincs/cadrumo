"""The export's identity rule names each profile fact it lacks, and admits exactly what it names none for."""

from __future__ import annotations

import pytest

from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.modelos.verification_report import (
    ModeloVerificationFinding,
    ModeloVerificationFindingKind,
    ModeloVerificationFindingSeverity,
)
from ..export_content_findings import EXPORT_IDENTITY_MISSING_KEY
from ..finding_message_text import finding_message_text
from ..profile_export_binding import export_identity_missing_paths, identity_from_profile_facts

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_NIF = {"identity.tax_id": "12345678Z"}
_PERSON = {**_NIF, "taxpayer_type.entity_type": "natural_person"}
_COMPANY = {**_NIF, "taxpayer_type.entity_type": "legal_entity"}


@pytest.mark.parametrize(
    ("facts", "missing"),
    [
        pytest.param(_PERSON, ("identity.surnames", "identity.name"), id="person-without-a-name"),
        pytest.param({**_PERSON, "identity.surnames": "Ejemplo"}, (), id="person-with-surnames"),
        pytest.param({**_PERSON, "identity.name": "Prueba"}, (), id="person-with-a-given-name"),
        pytest.param(
            {"taxpayer_type.entity_type": "natural_person"},
            ("identity.tax_id", "identity.surnames", "identity.name"),
            id="person-without-anything",
        ),
        pytest.param(
            {**_PERSON, "identity.tax_id": "  ", "identity.name": "Prueba"}, ("identity.tax_id",), id="blank-nif"
        ),
        pytest.param(_COMPANY, ("identity.legal_name",), id="entity-without-a-name"),
        pytest.param({**_COMPANY, "identity.legal_name": "Ejemplo SL"}, (), id="entity-with-a-name"),
        # Which name is owed depends on the entity type, so an unstated type is asked for, not a name.
        pytest.param(_NIF, ("taxpayer_type.entity_type",), id="type-unstated"),
        pytest.param({}, ("identity.tax_id", "taxpayer_type.entity_type"), id="nothing-stated"),
        pytest.param({**_NIF, "identity.legal_name": "Ejemplo SL"}, (), id="type-unstated-with-a-name"),
    ],
)
def test_the_rule_names_what_the_export_refuses_for_and_nothing_it_admits(
    operation: PinnedAuthorityOperation, facts: dict[str, str], missing: tuple[str, ...]
) -> None:
    schema = operation.profile_schema()

    assert export_identity_missing_paths(facts, schema=schema, authority=operation) == missing
    # The export admits the identity exactly when the rule names no fact.
    assert (identity_from_profile_facts(facts, schema=schema, authority=operation) is None) == bool(missing)


@pytest.mark.parametrize(
    ("language", "named"),
    [
        (OutputLanguage.ES, "Apellidos, Nombre"),
        (OutputLanguage.EN, "Surnames, Given name"),
    ],
)
def test_the_finding_names_each_missing_fact_by_its_profile_label(language: OutputLanguage, named: str) -> None:
    finding = ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.BLOCKING_RULE,
        severity=ModeloVerificationFindingSeverity.BLOCKING,
        message_locale_key=EXPORT_IDENTITY_MISSING_KEY,
        message_facts={"modelo": "303", "profile_fields": "identity.surnames,identity.name"},
        legal_refs=("orden-eha-3786-2008:art-1",),
    )

    text = finding_message_text(finding, language)

    assert named in text
    assert "303" in text
    assert "identity." not in text
