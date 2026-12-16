"""Prove the ``applicability`` schema family.

Covers the whole chain a fragment family needs: SCHEMA_FAMILY enrolment,
real fragmented-directory loading, the inline-manifest refusal every section
field gets for free from the loader's shape-derived classification,
hydration into the runtime :class:`ModeloApplicabilityRule`, and the
accumulate-never-raise section validator.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from cadrumo.core.modelo import Modelo
from cadrumo.domain.calculations.registry.applicability import hydrate_applicability_rule, modelo_requires_iva_regime
from cadrumo.domain.calculations.registry.applicability_models import ModeloApplicabilityRule
from cadrumo.domain.calculations.registry.authority import ValidatedRegistryAuthority, bundled_indexed_authority
from cadrumo.domain.calculations.registry.errors import RegistryLoadError, RegistryValidationError
from cadrumo.domain.calculations.registry.schema import ModeloRevision
from cadrumo.domain.calculations.registry.schema_base import schema_family_fields
from cadrumo.domain.calculations.registry.schema_revision_members import ApplicabilityRuleDefinition
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.contribuyente.entity_type import EntityType
from cadrumo.domain.contribuyente.renta_codes import FiscalResidency
from cadrumo.domain.deadlines.models import IrpfEstimationRegime, IrpfIncomeCategory, IVARegime

from ..compiler.loader import load_modelo_directory
from ..compiler.validate_applicability_section import validate_applicability_section
from ..conformance.schema_family_support import schema_family_enrollment_failures
from .referential_integrity_support import REFERENCE_LEGAL_ID, minimal_legal_ref, minimal_revision

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("governed_fact_scope")]

_MANIFEST_TEXT = (
    "[modelo]\n"
    'id = "999"\n'
    'tax_domain = "iva"\n'
    'cadence = "annual"\n'
    'jurisdiction = "ES-AEAT"\n'
    f'legal_refs = ["{REFERENCE_LEGAL_ID}"]\n'
    'source_refs = ["aeat-manual"]\n'
)
_EDITION_YEAR = filing_year_envelope().horizon
_EDITION = str(_EDITION_YEAR)
_REVISION_MANIFEST_TEXT = (
    f'[revisions."{_EDITION}"]\n'
    f"valid_from = {_EDITION_YEAR}-01-01\n"
    f'period_selector = {{ years = [{_EDITION_YEAR}], periods = ["0A"] }}\n'
    f'legal_refs = ["{REFERENCE_LEGAL_ID}"]\n'
    'source_refs = ["aeat-manual"]\n'
)
_FRAGMENT_TEXT = f"""
[[revisions."{_EDITION}".applicability]]
id = "m999-seed"
applicable_entity_types = ["natural_person"]
applicable_fiscal_residencies = ["resident_irpf"]
applicable_reason = "applies"
not_applicable_reason = "does not apply"
cuota_bearing = true
legal_refs = ["{REFERENCE_LEGAL_ID}"]
""".lstrip()


def test_iva_regime_coverage_is_derived_from_the_applicability_owner() -> None:
    """No core constant repeats the IVA-regime applicability classification."""
    with bundled_indexed_authority().operation() as operation:
        assert modelo_requires_iva_regime("303", operation=operation) is True
    with bundled_indexed_authority().operation() as operation:
        assert modelo_requires_iva_regime("390", operation=operation) is True
    with bundled_indexed_authority().operation() as operation:
        assert modelo_requires_iva_regime("999", operation=operation) is False


def _write_directory_modelo(root: Path, *, inline_in_manifest: bool = False) -> Path:
    target = root / "999"
    (target).mkdir(parents=True)
    (target / "manifest.toml").write_text(_MANIFEST_TEXT, encoding="utf-8", newline="\n")
    revision_dir = target / "revisions" / _EDITION
    revision_dir.mkdir(parents=True)
    if inline_in_manifest:
        (revision_dir / "revision.toml").write_text(
            _REVISION_MANIFEST_TEXT + _FRAGMENT_TEXT, encoding="utf-8", newline="\n"
        )
    else:
        (revision_dir / "revision.toml").write_text(_REVISION_MANIFEST_TEXT, encoding="utf-8", newline="\n")
        fragment_dir = revision_dir / "applicability"
        fragment_dir.mkdir()
        (fragment_dir / "0001-applicability.toml").write_text(_FRAGMENT_TEXT, encoding="utf-8", newline="\n")
    return target


def test_applicability_is_enrolled_as_a_schema_family() -> None:
    """The new field must be marked SCHEMA_FAMILY and enrolment must be complete."""
    assert "applicability" in schema_family_fields(ModeloRevision)
    assert schema_family_enrollment_failures(ModeloRevision) == ()


def test_a_fragmented_directory_modelo_loads_the_applicability_rule(tmp_path: Path) -> None:
    """A real fragment file under ``applicability/`` populates the revision family.

    Proves the loader's shape-derived section classification (never manually
    listed) actually reaches a brand-new family, not just that the pydantic
    model parses in isolation.
    """
    target = _write_directory_modelo(tmp_path)
    definition = load_modelo_directory(target)
    revision = definition.revisions[_EDITION]

    assert len(revision.applicability) == 1
    rule = revision.applicability[0]
    assert isinstance(rule, ApplicabilityRuleDefinition)
    assert rule.id == "m999-seed"
    assert rule.applicable_entity_types == ("natural_person",)
    assert rule.legal_refs == (REFERENCE_LEGAL_ID,)


def test_an_inline_applicability_table_in_the_manifest_is_a_hard_load_error(tmp_path: Path) -> None:
    """A revision.toml declaring ``applicability`` inline must be refused.

    The fragmented-layout invariant is derived from the schema shape, so this
    is the anti-tautology proof that the new family did not silently stay
    exempt from a refusal every OTHER section field already gets.
    """
    target = _write_directory_modelo(tmp_path, inline_in_manifest=True)
    with pytest.raises(RegistryLoadError, match="applicability"):
        load_modelo_directory(target)


def test_hydrate_applicability_rule_round_trips_every_axis(governed_fact_scope: ValidatedRegistryAuthority) -> None:
    """A validated fragment hydrates into the exact runtime rule it describes."""
    fragment = ApplicabilityRuleDefinition(
        id="m999-seed",
        applicable_entity_types=("natural_person", "legal_entity"),
        required_income_categories=("actividad_economica",),
        required_estimation_regimes=("directa_normal",),
        applicable_fiscal_residencies=("resident_irpf",),
        applicable_iva_regimes=("GENERAL",),
        required_payer_fact="pays_withheld_income",
        applicable_reason="applies",
        not_applicable_reason="does not apply",
        cuota_bearing=True,
        legal_refs=(REFERENCE_LEGAL_ID,),
    )

    hydrated = hydrate_applicability_rule(Modelo("100"), fragment, authority=governed_fact_scope)

    from cadrumo.domain.calculations.registry.applicability_payer_facts import PayerFact

    assert hydrated == ModeloApplicabilityRule(
        modelo=Modelo("100"),
        applicable_entity_types=frozenset(
            {EntityType.from_registry("natural_person"), EntityType.from_registry("legal_entity")}
        ),
        required_income_categories=frozenset({IrpfIncomeCategory.from_registry("actividad_economica")}),
        required_estimation_regimes=frozenset({IrpfEstimationRegime.from_registry("directa_normal")}),
        applicable_fiscal_residencies=frozenset({FiscalResidency.from_registry("resident_irpf")}),
        applicable_iva_regimes=frozenset({IVARegime("GENERAL")}),
        required_payer_fact=PayerFact.PAYS_WITHHELD_INCOME,
        applicable_reason="applies",
        not_applicable_reason="does not apply",
        cuota_bearing=True,
        legal_refs=(REFERENCE_LEGAL_ID,),
    )


def test_hydrate_applicability_rule_names_the_unknown_token(governed_fact_scope: ValidatedRegistryAuthority) -> None:
    """An unrecognised token raises a RegistryValidationError naming it, not a raw KeyError/ValueError."""
    fragment = ApplicabilityRuleDefinition(
        id="m999-bad",
        applicable_entity_types=("not_a_real_entity_type",),
        applicable_reason="applies",
        not_applicable_reason="does not apply",
        legal_refs=(REFERENCE_LEGAL_ID,),
    )

    with pytest.raises(RegistryValidationError, match="not_a_real_entity_type"):
        hydrate_applicability_rule(Modelo("100"), fragment, authority=governed_fact_scope)


def test_validate_applicability_section_accumulates_without_raising(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    """The validator collects both an unresolved legal ref and a bad token in one pass."""
    revision = minimal_revision().model_copy(
        update={
            "applicability": (
                ApplicabilityRuleDefinition(
                    id="m999-a",
                    applicable_entity_types=("natural_person",),
                    applicable_reason="applies",
                    not_applicable_reason="does not apply",
                    legal_refs=("ley-does-not-exist:art-1",),
                ),
                ApplicabilityRuleDefinition(
                    id="m999-b",
                    applicable_entity_types=("bogus_entity_type",),
                    applicable_reason="applies",
                    not_applicable_reason="does not apply",
                    legal_refs=(REFERENCE_LEGAL_ID,),
                ),
            ),
        },
    )
    legal_refs = {REFERENCE_LEGAL_ID: minimal_legal_ref()}

    failures = validate_applicability_section(
        prefix="modelo 100 revision 2025",
        modelo="100",
        revision=revision,
        legal_refs=legal_refs,
        authority=governed_fact_scope,
    )

    assert any("ley-does-not-exist:art-1" in failure for failure in failures)
    assert any("bogus_entity_type" in failure for failure in failures)
    assert any("2 applicability rules" in failure for failure in failures)
