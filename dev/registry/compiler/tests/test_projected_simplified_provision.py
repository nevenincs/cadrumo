"""The statutory annual provision on the canonical calculation-only projection."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import TypedDict

import pytest
from pydantic import TypeAdapter
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.application.filing.runtime import build_runtime_schema_provider
from cadrumo.application.modelo.calculate_input import resolve_binding_overrides
from cadrumo.core.aggregation import BindingSourceKind
from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.core.casilla_id import validated_casilla_id
from cadrumo.core.period import Period
from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, ValidatedRegistryAuthority
from cadrumo.domain.calculations.registry.authority_artifact import (
    AuthorityComponentKind,
    AuthorityComponentQuery,
    ExportLayoutComponentQuery,
    GovernedFactComponentQuery,
    ModeloDirectoryComponentQuery,
    ModeloRevisionComponentQuery,
    ReferenceComponentQuery,
    SnapshotGlobalsComponentQuery,
)
from cadrumo.domain.calculations.registry.authority_component_codec import (
    decode_authority_component,
    encode_authority_component,
)
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.formula_runtime import RegistryCalculationResult, calculate_registry_snapshot
from cadrumo.domain.calculations.registry.formula_runtime_ops import RegistryUnresolvedOutcomeReason
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo.domain.calculations.registry.schema import RegistrySnapshot
from cadrumo.domain.calculations.registry.schema_formula import ProjectedCalculationDelta
from cadrumo.domain.calculations.registry.schema_references import PeriodSelector
from cadrumo.domain.calculations.registry.snapshot import build_validated_snapshot
from cadrumo.domain.calculations.registry.snapshot_globals import SnapshotGlobalCatalogues
from cadrumo.domain.calculations.registry.snapshot_proof import SnapshotCrossCheckProof, snapshot_proof_key
from cadrumo.domain.calculations.registry.snapshot_references import collect_snapshot_ref_ids
from cadrumo.domain.calculations.registry.temporal import ModeloRevisionDirectory
from cadrumo.domain.calculations.registry.tests.authority_fakes import FakeAuthorityComponentReader
from cadrumo.domain.calculations.registry.tests.registry_scenarios_support import (
    simplified_direct_estimation_cap_scenario,
)
from cadrumo.domain.modelos.calculation_revision import derive_calculation_revision_id
from cadrumo.domain.modelos.calculation_revision_rendering import CalculationRenderingSnapshot

from .. import calculation_projection_deltas as compiler
from ..authority import compiled_bundled_authority

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_CALCULATION = RegistryAuthorityGrade.CALCULATION
_PROVISION = validated_casilla_id("0222")
_INCOME = validated_casilla_id("0171")
_PURCHASES = validated_casilla_id("0181")
_DECLARATION_TABLES = TypeAdapter(tuple[dict[str, object], ...])


class _CalculationRequest(TypedDict):
    filing_year: int
    period: str
    grade: RegistryAuthorityGrade


@pytest.fixture(scope="module")
def authority() -> ValidatedRegistryAuthority:
    return compiled_bundled_authority()


@pytest.fixture(scope="module")
def delta(authority: ValidatedRegistryAuthority) -> ProjectedCalculationDelta:
    (result,) = (delta for delta in authority.catalogues.calculation_deltas if delta.modelo_id == "100")
    return result


@pytest.fixture
def operation(authority: ValidatedRegistryAuthority, delta: ProjectedCalculationDelta) -> PinnedAuthorityOperation:
    """Round-trip the pinned globals component and use real base records for point reads."""
    modelo = authority.modelo(delta.modelo_id)
    revision = modelo.revisions[delta.base_revision_id]
    directory = ModeloRevisionDirectory.from_modelo(modelo, support=authority.supported_filing_years())
    query = SnapshotGlobalsComponentQuery()
    globals_payload = encode_authority_component(query, SnapshotGlobalCatalogues.from_catalogues(authority.catalogues))
    components: dict[AuthorityComponentQuery, object] = {
        ModeloDirectoryComponentQuery(modelo.id): directory,
        ModeloRevisionComponentQuery(modelo.id, revision.id): revision.model_copy(update={"export_layouts": ()}),
        query: decode_authority_component(
            query, globals_payload, dependencies=tuple(authority.catalogues.facts.facts.values())
        ),
    }
    for layout in revision.export_layouts:
        components[ExportLayoutComponentQuery(modelo.id, revision.id, layout.id)] = layout
    legal_ids, source_ids = collect_snapshot_ref_ids(modelo, revision)
    components.update(
        (ReferenceComponentQuery(key, AuthorityComponentKind.LEGAL_REFERENCE), authority.catalogues.legal[key])
        for key in legal_ids
    )
    components.update(
        (ReferenceComponentQuery(key, AuthorityComponentKind.SOURCE_REFERENCE), authority.catalogues.sources[key])
        for key in source_ids
    )
    components.update(
        (GovernedFactComponentQuery(key), value) for key, value in authority.catalogues.facts.facts.items()
    )
    reader = FakeAuthorityComponentReader(components)
    return PinnedAuthorityOperation(reader, reader.pin())


def _calculate(
    authority: ValidatedRegistryAuthority,
    snapshot: RegistrySnapshot,
    delta: ProjectedCalculationDelta,
    income: int,
    activity_evidence: str | None,
    *,
    purchases: int = 0,
    profile_override: tuple[str, int] | None = None,
) -> RegistryCalculationResult:
    period = snapshot.filing_period
    assert period is not None
    inputs = simplified_direct_estimation_cap_scenario()
    enum_bindings = dict(inputs.enum_binding_values)
    if activity_evidence is not None:
        numbers, statements = resolve_binding_overrides(
            {delta.evidence_binding_id: activity_evidence}, snapshot.revision
        )
        assert not numbers
        enum_bindings.update(statements)
    binding_values = dict(inputs.binding_values)
    if profile_override is not None:
        binding_id, value = profile_override
        binding_values[binding_id] = Decimal(value)
    supplied = binding_values.keys() | enum_bindings.keys() | inputs.date_binding_values.keys()
    with validating_governed_facts(authority):
        return calculate_registry_snapshot(
            snapshot,
            operation=pinned_operation_for_tests(),
            inputs={_INCOME: Decimal(income), _PURCHASES: Decimal(purchases)},
            date_context={"filing_period": period.end_date},
            enum_binding_values=enum_bindings,
            binding_values=binding_values,
            relation_values=inputs.relation_values,
            date_binding_values=inputs.date_binding_values,
            unresolved_binding_ids=tuple(
                binding.id
                for binding in snapshot.revision.bindings
                if binding.source is BindingSourceKind.PROFILE and binding.id not in supplied
            ),
        )


@pytest.mark.parametrize(
    ("statement", "income", "expected"),
    (
        ("single-activity-general", 10_000, 1_000),
        ("single-activity-general", 100_000, 3_000),
        ("single-activity-ceuta-art-68-4", 10_000, 1_500),
        ("single-activity-ceuta-art-68-4", 100_000, 3_000),
        ("single-activity-ceuta-art-68-4", 0, 0),
    ),
)
def test_positive_single_activity_and_taxpayer_year_cap(
    authority: ValidatedRegistryAuthority,
    delta: ProjectedCalculationDelta,
    operation: PinnedAuthorityOperation,
    statement: str,
    income: int,
    expected: int,
) -> None:
    snapshot = operation.reading_snapshot(
        delta.modelo_id, filing_year=delta.first_tax_year, period=delta.period.lower()
    )
    result = _calculate(authority, snapshot, delta, income, statement)
    assert result.values[_PROVISION] == expected
    trace = next(entry for entry in result.entries if entry.target_casilla_id == _PROVISION)
    assert {item.legal.id for item in delta.evidence} <= set(trace.legal_refs)
    assert set(trace.source_refs) == {item.source.id for item in delta.evidence}
    assert delta.evidence_binding_id in trace.operand_refs


@pytest.mark.parametrize("statement", [None, "mixed", "ceuta-without-art-68-4-evidence", "melilla"])
def test_missing_or_unsupported_territorial_evidence_stays_typed_and_unresolved(
    authority: ValidatedRegistryAuthority,
    delta: ProjectedCalculationDelta,
    operation: PinnedAuthorityOperation,
    statement: str | None,
) -> None:
    snapshot = operation.reading_snapshot(delta.modelo_id, filing_year=delta.first_tax_year, period=delta.period)
    result = _calculate(authority, snapshot, delta, 10_000, statement)
    assert _PROVISION not in result.values
    assert "0223" not in result.values
    outcome = next(item for item in result.unresolved_outcomes if item.casilla_id == _PROVISION)
    assert outcome.reason is RegistryUnresolvedOutcomeReason.M100_PROVISION_ACTIVITY_EVIDENCE_UNRESOLVED
    assert outcome.context["operator_box"] == delta.evidence_casilla_id


@pytest.mark.parametrize(
    "profile_override",
    [
        ("renta-profile-has-economic-activity", 0),
        ("renta-profile-estimacion-directa", 0),
        ("renta-modelo-100-estimacion-directa-es-normal", 1),
    ],
)
@pytest.mark.parametrize("statement", ["single-activity-general", "single-activity-ceuta-art-68-4"])
def test_positive_base_cannot_grant_provision_when_profile_is_ineligible(
    authority: ValidatedRegistryAuthority,
    delta: ProjectedCalculationDelta,
    operation: PinnedAuthorityOperation,
    profile_override: tuple[str, int],
    statement: str,
) -> None:
    snapshot = operation.reading_snapshot(delta.modelo_id, filing_year=delta.first_tax_year, period=delta.period)
    result = _calculate(authority, snapshot, delta, 10_000, statement, profile_override=profile_override)
    assert result.values["0180"] - result.values["0218"] == 10_000
    assert result.values[_PROVISION] == 0
    assert not any(item.casilla_id == _PROVISION for item in result.unresolved_outcomes)


def test_single_activity_loss_yields_zero_but_ambiguous_loss_stays_unresolved(
    authority: ValidatedRegistryAuthority, delta: ProjectedCalculationDelta, operation: PinnedAuthorityOperation
) -> None:
    snapshot = operation.reading_snapshot(delta.modelo_id, filing_year=delta.first_tax_year, period=delta.period)
    known = _calculate(authority, snapshot, delta, 1_000, "single-activity-general", purchases=2_000)
    ambiguous = _calculate(authority, snapshot, delta, 1_000, "mixed", purchases=2_000)
    assert known.values["0180"] - known.values["0218"] == -1_000
    assert known.values[_PROVISION] == 0
    assert _PROVISION not in ambiguous.values
    assert any(
        item.casilla_id == _PROVISION
        and item.reason is RegistryUnresolvedOutcomeReason.M100_PROVISION_ACTIVITY_EVIDENCE_UNRESOLVED
        for item in ambiguous.unresolved_outcomes
    )


def test_proof_and_fallback_admit_the_same_projection_and_leave_base_and_later_editions_invariant(
    authority: ValidatedRegistryAuthority, delta: ProjectedCalculationDelta, operation: PinnedAuthorityOperation
) -> None:
    modelo = authority.modelo(delta.modelo_id)
    baseline = authority.catalogues.model_copy(update={"calculation_deltas": ()})
    request: _CalculationRequest = {"filing_year": delta.first_tax_year, "period": delta.period, "grade": _CALCULATION}
    projected = authority.snapshot(modelo.id, **request)
    base = modelo.revisions[delta.base_revision_id]
    proof = SnapshotCrossCheckProof(snapshot_proof_key(base, modelo_id=modelo.id, **request), base.id)
    with validating_governed_facts(authority):
        proven = build_validated_snapshot(modelo, authority.catalogues, proof=proof, **request, authority=authority)
        without_delta = build_validated_snapshot(modelo, baseline, **request, authority=authority)
        for year in (projected.edition_filing_year, delta.last_tax_year + 1):
            ordinary = authority.snapshot(modelo.id, filing_year=year, period=delta.period, grade=_CALCULATION)
            assert ordinary == build_validated_snapshot(
                modelo, baseline, filing_year=year, period=delta.period, grade=_CALCULATION, authority=authority
            )
            assert _calculate(authority, ordinary, delta, 10_000, None).values[_PROVISION] == 500
    assert proven == projected
    assert projected.calculation_projection_digest is not None
    indexed = operation.snapshot(modelo.id, revision_id=base.id, **request)
    assert indexed.revision == projected.revision
    assert indexed.calculation_projection_digest == projected.calculation_projection_digest
    assert without_delta.snapshot_ref == projected.snapshot_ref
    assert without_delta.revision.form_layouts == projected.revision.form_layouts
    assert without_delta.revision.export_layouts == projected.revision.export_layouts
    assert without_delta.revision.parameters == projected.revision.parameters
    assert without_delta.revision.formulas != projected.revision.formulas
    assert projected.effective_authority_grade is _CALCULATION


def test_projection_cannot_enter_any_filing_snapshot_path(
    authority: ValidatedRegistryAuthority, delta: ProjectedCalculationDelta, operation: PinnedAuthorityOperation
) -> None:
    for provider in (authority, operation):
        for revision_id in (None, delta.base_revision_id):
            with pytest.raises(RegistryValidationError) as refused:
                provider.snapshot(
                    delta.modelo_id, filing_year=delta.first_tax_year, period=delta.period, revision_id=revision_id
                )
            assert refused.value.translated_message == "errors.snapshot.filing_year_projected"
    with pytest.raises(RegistryValidationError) as refused:
        build_runtime_schema_provider(
            filing_year=delta.first_tax_year,
            period=Period.from_year_and_code(delta.first_tax_year, delta.period),
            modelos=(delta.modelo_id,),
            operation=operation,
        )
    assert refused.value.translated_message == "errors.snapshot.filing_year_projected"


@pytest.mark.parametrize("boundary", ["legal", "source", "source-period"])
def test_full_period_evidence_containment_cannot_be_bypassed_by_a_snapshot_proof(
    authority: ValidatedRegistryAuthority, delta: ProjectedCalculationDelta, boundary: str
) -> None:
    target_period = Period.from_year_and_code(delta.first_tax_year, delta.period)
    first, *rest = delta.evidence
    within_year = target_period.end_date - timedelta(days=1)
    if boundary == "legal":
        narrowed = first.model_copy(
            update={"legal": first.legal.model_copy(update={"governs_periods_to": within_year})}
        )
    else:
        source_fields = (
            {"applies_to": within_year}
            if boundary == "source"
            else {"period_selector": PeriodSelector(years=(delta.first_tax_year,), periods=("4T",))}
        )
        narrowed = first.model_copy(update={"source": first.source.model_copy(update=source_fields)})
    altered = authority.catalogues.model_copy(
        update={"calculation_deltas": (delta.model_copy(update={"evidence": (narrowed, *rest)}),)}
    )
    modelo = authority.modelo(delta.modelo_id)
    base = modelo.revisions[delta.base_revision_id]
    proof = SnapshotCrossCheckProof(
        snapshot_proof_key(
            base, modelo_id=modelo.id, filing_year=delta.first_tax_year, period=delta.period, grade=_CALCULATION
        ),
        base.id,
    )
    for admitted_proof in (None, proof):
        with validating_governed_facts(authority), pytest.raises(RegistryValidationError, match="source window"):
            build_validated_snapshot(
                modelo,
                altered,
                filing_year=delta.first_tax_year,
                period=delta.period,
                grade=_CALCULATION,
                proof=admitted_proof,
                authority=authority,
            )


def test_entry_into_force_does_not_change_the_governed_tax_period(
    authority: ValidatedRegistryAuthority, delta: ProjectedCalculationDelta
) -> None:
    effective = max(item.legal.effective_from for item in delta.evidence)
    before = authority.snapshot(
        delta.modelo_id,
        filing_year=delta.first_tax_year,
        period=delta.period,
        grade=_CALCULATION,
        on=effective - timedelta(days=1),
    )
    after = authority.snapshot(
        delta.modelo_id,
        filing_year=delta.first_tax_year,
        period=delta.period,
        grade=_CALCULATION,
        on=effective,
    )
    assert before.snapshot_ref == after.snapshot_ref
    assert before.calculation_projection_digest is None
    assert after.calculation_projection_digest is not None


def test_same_result_with_different_evidence_has_different_persisted_calculation_identity(
    authority: ValidatedRegistryAuthority, delta: ProjectedCalculationDelta, operation: PinnedAuthorityOperation
) -> None:
    held = operation.reading_snapshot(delta.modelo_id, filing_year=delta.first_tax_year, period=delta.period)
    first, *rest = delta.evidence
    renewed = first.model_copy(update={"source": first.source.model_copy(update={"sha256": "b" * 64})})
    revised_delta = delta.model_copy(update={"evidence": (renewed, *rest)})
    new_catalogues = authority.catalogues.model_copy(update={"calculation_deltas": (revised_delta,)})
    with validating_governed_facts(authority):
        current = build_validated_snapshot(
            authority.modelo(delta.modelo_id),
            new_catalogues,
            filing_year=delta.first_tax_year,
            period=delta.period,
            grade=_CALCULATION,
            authority=authority,
        )
    assert held == operation.reading_snapshot(delta.modelo_id, filing_year=delta.first_tax_year, period=delta.period)
    assert held.snapshot_ref == current.snapshot_ref
    assert held.calculation_projection_digest != current.calculation_projection_digest
    statement = "single-activity-general"
    values = _calculate(authority, held, delta, 100_000, statement).values
    assert values == _calculate(authority, current, delta, 100_000, statement).values

    def calculation_id(snapshot: RegistrySnapshot) -> str:
        # Isolate the registry digest from any change to the enclosing generation pin.
        rendering = CalculationRenderingSnapshot.capture(
            snapshot, authority_generation=operation.generation.logical_generation
        )
        with validating_governed_facts(authority):
            restored = CalculationRenderingSnapshot.model_validate_json(rendering.model_dump_json())
        assert restored.registry_snapshot.calculation_projection_digest == snapshot.calculation_projection_digest
        assert restored.registry_digest == rendering.registry_digest
        return derive_calculation_revision_id(
            work_unit_id="synthetic-planning-work",
            input_values_by_casilla_id={_INCOME: "100000"},
            binding_overrides={delta.evidence_binding_id: statement},
            casilla_values=values,
            source_provenance=(),
            filing_instance_evidence=None,
            rendering_snapshot=rendering,
        )

    assert calculation_id(held) != calculation_id(current)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"rate_increase": 6}, "does not support its value"),
        ({"ceuta_base_rate": 11}, "does not support its value"),
        ({"annual_cap": 3500}, "does not support its value"),
        ({"formula_id": "missing-formula"}, "one existing formula"),
    ],
)
def test_compiler_refuses_deltas_whose_targets_or_law_do_not_match(
    authority: ValidatedRegistryAuthority,
    delta: ProjectedCalculationDelta,
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, object],
    message: str,
) -> None:
    root = bundled_path("registry", "aeat")
    raw = compiler.load_modelo_manifest(root / "modelos" / delta.modelo_id)
    (declaration,) = _DECLARATION_TABLES.validate_python(raw["simplified_provision_projection_deltas"])
    monkeypatch.setattr(
        compiler,
        "load_modelo_manifest",
        lambda _: {
            "simplified_provision_projection_deltas": ({**declaration, **changes},),
        },
    )
    with pytest.raises(RegistryValidationError, match=message):
        compiler.compile_calculation_deltas(
            root, bundled_path(), (authority.modelo(delta.modelo_id),), authority.catalogues
        )


def test_compiler_refuses_overlap_and_requires_retirement_for_a_new_authored_edition(
    authority: ValidatedRegistryAuthority, delta: ProjectedCalculationDelta, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = bundled_path("registry", "aeat")
    modelo = authority.modelo(delta.modelo_id)
    raw = compiler.load_modelo_manifest(root / "modelos" / modelo.id)
    (declaration,) = _DECLARATION_TABLES.validate_python(raw["simplified_provision_projection_deltas"])
    with monkeypatch.context() as patch:
        patch.setattr(
            compiler,
            "load_modelo_manifest",
            lambda _: {
                "simplified_provision_projection_deltas": (declaration, {**declaration, "id": "competing-law"}),
            },
        )
        with pytest.raises(RegistryValidationError, match="overlapping projected calculation deltas"):
            compiler.compile_calculation_deltas(root, bundled_path(), (modelo,), authority.catalogues)
    governed = Period.from_year_and_code(delta.first_tax_year, delta.period)
    new_id = str(delta.first_tax_year)
    edition = modelo.revisions[delta.base_revision_id].model_copy(
        update={
            "id": new_id,
            "period_selector": PeriodSelector(years=(delta.first_tax_year,), periods=(delta.period,)),
            "valid_from": governed.start_date,
            "valid_to": governed.end_date,
        }
    )
    changed = modelo.model_copy(update={"revisions": {**modelo.revisions, new_id: edition}})
    with pytest.raises(RegistryValidationError, match="requires retirement"):
        compiler.compile_calculation_deltas(root, bundled_path(), (changed,), authority.catalogues)
