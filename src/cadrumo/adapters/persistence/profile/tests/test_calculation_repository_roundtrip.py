"""Strict roundtrip across the encrypted CalculationRevisionCatalogueRepository.

Persists :class:`CalculationRevisionCatalogue` under
``cadrumo.domain.modelos.calculation_revisions`` at
``SensitivityClass.FINANCIAL``.

The calculation-revision catalogue is the FINANCIAL-class encrypted
boundary that carries formula provenance. ``CalculationRevision.observations``
defaults to ``()``; a save-drops-field regression on that typed envelope
is invisible unless a roundtrip fixture populates it with real
:class:`CasillaObservation` entries carrying ``legal_refs`` / ``source_refs``.

The fixture below populates EVERY defaultable field with a non-default
value: a non-default lifecycle state (``VERIFICADO_COMPLETO`` with the
required audit triple), populated ``input_values_by_casilla_id`` / ``binding_overrides``
/ ``casilla_values``, populated ``source_transaction_ids``, and a populated
``observations`` tuple. The anti-tautology proof mutates the on-disk
encrypted JSON to drop the ``observations`` field and asserts the boundary
surfaces the regression rather than silently re-defaulting to ``()``.
"""

from __future__ import annotations

import json as _json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from cadrumo.domain.modelos.tests.work_unit_catalogue_support import build_work_unit_catalogue

from .....application.calculations.tests.filing_evidence import regimen_simplificado_filing_evidence
from .....core.casilla_id import CasillaId, validated_casilla_id
from .....core.classification.policies import SensitivityClass
from .....core.period import Period
from .....core.secure_object_write import ABSENT_SECURE_OBJECT_REVISION_ID
from .....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from .....domain.calculations.registry.bindings import CasillaObservation
from .....domain.calculations.registry.formula_runtime import RegistryCalculationUnresolvedOutcome
from .....domain.calculations.registry.formula_runtime_ops import RegistryUnresolvedOutcomeReason
from .....domain.calculations.registry.governed_fact_scope import validating_governed_facts
from .....domain.calculations.registry.m303_orden_resolution import resolve_m303_regimen_simplificado_snapshot
from .....domain.calculations.registry.m303_schema_vocabulary import (
    m303_regime_composition_simplified_scope,
)
from .....domain.calculations.registry.tests.distinct_generation import distinct_generation_operation
from .....domain.filing_evidence import FilingEvidenceReference
from .....domain.iva.regimen_simplificado_rows import (
    M303RegimenSimplificadoScopeDecision,
    RegimenSimplificadoFilingRows,
)
from .....domain.modelos.calculation_repository import CalculationRevisionPersistenceError
from .....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionCatalogue,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from .....domain.modelos.calculation_revision_m303_evidence import M303Exonerado390FilingEvidence
from .....domain.modelos.calculation_revision_m303_handoff import FilingInstanceEvidence, M303FilingInstanceEvidence
from .....domain.modelos.calculation_revision_rendering import CalculationRenderingSnapshot
from .....domain.modelos.calculation_revision_sources import CalculationSourceIssue
from .....domain.modelos.source_disagreement import (
    DisagreementDecimalValue,
    SourceDisagreementEntry,
    SourceDisagreementFact,
    SourceDisagreementRole,
)
from .....domain.modelos.work_unit import WorkUnit, WorkUnitCatalogue
from ...storage.secure_object_namespaces import MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE
from ...storage.sql.secure_object_records import SecureObjectRecord
from ...storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from ..modelos_calculation import CalculationRevisionCatalogueRepository
from ..modelos_work_units import WorkUnitCatalogueRepository
from .m303_parent_coordinate_support import parent_work_unit_id, registry_snapshot_ref, work_unit_period
from .published_authority_support import published_authority_operation

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter, pytest.mark.usefixtures("authority_operation")]

_BUCKET_ID = "df5dd25a-ff53-4086-9cc4-a13e61538a09"  # was 'modelo-runtime'
_CORRUPT_ENVELOPE_WRITTEN_AT = datetime(2026, 5, 28, 10, 45, 0, tzinfo=UTC)
_FUTURE_ENVELOPE_WRITTEN_AT = datetime(2026, 5, 28, 10, 50, 0, tzinfo=UTC)
_IVA_BASE_IMPONIBLE_CASILLA: CasillaId = validated_casilla_id(
    "iva.base-imponible",
    surface="_IVA_BASE_IMPONIBLE_CASILLA",
)
_CASILLA_01: CasillaId = validated_casilla_id("casilla-01", surface="_CASILLA_01")
_CASILLA_12: CasillaId = validated_casilla_id("casilla-12", surface="_CASILLA_12")
_DECL_PERIODO_CASILLA: CasillaId = validated_casilla_id("decl.periodo", surface="_DECL_PERIODO_CASILLA")
_DECL_PERIODO_CODE = "1T"


def _hex(seed: str) -> str:
    """Return a stable 64-char hex blob for typed-id fixture values."""

    base = seed * 64
    return base[:64]


def _parent_work_unit() -> WorkUnit:
    return WorkUnit(
        work_unit_id=parent_work_unit_id(_BUCKET_ID),
        bucket_id=_BUCKET_ID,
        modelo=registry_snapshot_ref().modelo,
        filing_year=registry_snapshot_ref().modelo_year,
        period=work_unit_period(),
        revision_id=registry_snapshot_ref().revision_id,
        name="303-2026-1T",
        created_at=datetime(2024, 7, 1, 9, 0, 0, tzinfo=UTC),
        updated_at=datetime(2024, 7, 1, 12, 0, 0, tzinfo=UTC),
    )


def _seed_parent_work_unit(profile: TestRuntimeProfile) -> None:
    # ``TestRuntimeProfile.repository`` is the secure-object seam shared by
    # the sibling work-unit and calculation repositories. Keep this helper
    # test-only: production joins through the repository on every save/load.
    WorkUnitCatalogueRepository(objects=profile.repository).save(
        build_work_unit_catalogue((_parent_work_unit(),)),
    )


def _filing_instance_evidence() -> FilingInstanceEvidence:
    period = Period.from_year_and_code(2026, "1T")
    with bundled_indexed_authority().operation() as operation:
        scope = M303RegimenSimplificadoScopeDecision(
            scope=m303_regime_composition_simplified_scope("general", authority=operation),
        )
        snapshot = resolve_m303_regimen_simplificado_snapshot(
            registry_snapshot=operation.snapshot("303", filing_year=2026, period="1T"),
            scope_decision=scope,
            authority=operation,
        )
        return FilingInstanceEvidence(
            m303=M303FilingInstanceEvidence(
                period=period,
                joint_return_elected=True,
                annual_volume_nonzero=False,
                insolvency=None,
                exonerado_390=M303Exonerado390FilingEvidence(
                    applicable=False,
                    applicability_reference=FilingEvidenceReference(reference="test:persistence:exonerado-390"),
                    endpoints=(),
                    activity_rows=(),
                    operaciones_terceros_declarables=None,
                    operaciones_terceros_reference=None,
                ),
                regimen_simplificado=regimen_simplificado_filing_evidence(
                    period=period,
                    scope_decision=scope,
                    rows=RegimenSimplificadoFilingRows(ejercicio=2026, activities=()),
                    regimen_snapshot=snapshot,
                    dana_eligibility=None,
                    operation=operation,
                ),
            ),
        )


def _populated_catalogue(
    *,
    rendering_snapshot: CalculationRenderingSnapshot | None = None,
    source_issues: tuple[CalculationSourceIssue, ...] = (),
) -> CalculationRevisionCatalogue:
    """Build a catalogue whose every defaultable field is non-default.

    The single revision is in ``VERIFICADO_COMPLETO`` state (not the
    default ``BORRADOR``), carries populated inputs / overrides /
    casilla values / source transactions, and a populated
    ``observations`` tuple with two :class:`CasillaObservation`
    entries carrying real ``legal_refs`` / ``source_refs`` provenance.
    """

    work_unit_id = parent_work_unit_id(_BUCKET_ID)
    created_at = datetime(2024, 7, 1, 9, 0, 0, tzinfo=UTC)
    verified_at = created_at + timedelta(hours=3)

    # ``decl.periodo`` is a ``period_code`` casilla: its AEAT token rides the
    # string-valued ``input_values_by_casilla_id`` channel, never the strictly
    # Decimal ``casilla_values``. A non-decimal-shaped entry is the only fixture
    # value that would surface a boundary regression coercing this map's values
    # through a numeric parser.
    input_values_by_casilla_id = {
        _IVA_BASE_IMPONIBLE_CASILLA: "1000.00",
        _DECL_PERIODO_CASILLA: _DECL_PERIODO_CODE,
    }
    binding_overrides = {"modelo-303-compensacion-pendiente-anteriores": "50.00"}
    casilla_values = {_CASILLA_01: Decimal("1000.00"), _CASILLA_12: Decimal("210.00")}
    source_transaction_ids = (_hex("d"), _hex("e"))
    filing_instance_evidence = _filing_instance_evidence()

    revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit_id,
        input_values_by_casilla_id=input_values_by_casilla_id,
        binding_overrides=binding_overrides,
        casilla_values=casilla_values,
        source_transaction_ids=source_transaction_ids,
        filing_instance_evidence=filing_instance_evidence,
        source_issues=source_issues,
        source_provenance=(),
        rendering_snapshot=rendering_snapshot,
    )

    observations = (
        CasillaObservation(
            casilla_id=_CASILLA_01,
            value=Decimal("1000.00"),
            formula_id=None,
            operand_refs=(),
            operand_casilla_refs=(),
            operand_values=(),
            legal_refs=("ley-37-1992:art-78",),
            source_refs=("aeat-modelo-303-instrucciones-2024",),
        ),
        CasillaObservation(
            casilla_id=_CASILLA_12,
            value=Decimal("210.00"),
            formula_id="iva-cuota-devengada-general",
            operand_refs=(_CASILLA_01,),
            operand_casilla_refs=(_CASILLA_01,),
            operand_values=(Decimal("1000.00"),),
            legal_refs=("ley-37-1992:art-90",),
            source_refs=("aeat-modelo-303-instrucciones-2024",),
        ),
    )

    unresolved_outcomes = (
        RegistryCalculationUnresolvedOutcome(
            casilla_id=_CASILLA_12,
            reason=RegistryUnresolvedOutcomeReason.M210_CONVENIO_RATE_MISSING,
            formula_id="iva-cuota-devengada-general",
            op="irnr_resolve_tipo_gravamen",
            operand_refs=(_CASILLA_01,),
            operand_casilla_refs=(_CASILLA_01,),
            operand_values=(Decimal("1000.00"),),
            legal_refs=("ley-37-1992:art-90",),
            source_refs=("aeat-modelo-303-instrucciones-2024",),
            context={"tipo_renta": "interest", "country": "ZW"},
        ),
    )

    revision = CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id=work_unit_id,
        registry_snapshot_ref=registry_snapshot_ref(),
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        input_values_by_casilla_id=input_values_by_casilla_id,
        binding_overrides=binding_overrides,
        source_transaction_ids=source_transaction_ids,
        casilla_values=casilla_values,
        filing_instance_evidence=filing_instance_evidence,
        observations=observations,
        unresolved_outcomes=unresolved_outcomes,
        rendering_snapshot=rendering_snapshot,
        created_at=created_at,
        updated_at=verified_at,
        verified_at=verified_at,
        verified_by="aeat.cli.modelo.verify",
        source_issues=source_issues,
        source_provenance=(),
    )
    return CalculationRevisionCatalogue(revisions={revision_id: revision})


def test_calculation_revision_catalogue_survives_encrypted_storage_roundtrip(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """A fully-populated calculation revision round-trips through encrypted SQL."""

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _seed_parent_work_unit(profile)
        repo = CalculationRevisionCatalogueRepository(bucket_id=_BUCKET_ID)
        original = _populated_catalogue()
        repo.save(original, operation=operation)
        loaded = CalculationRevisionCatalogueRepository(bucket_id=_BUCKET_ID).load(operation=operation)

    assert loaded == original
    assert len(loaded.revisions) == 1
    (revision,) = loaded.values()
    assert revision.state is CalculationRevisionState.VERIFICADO_COMPLETO
    assert revision.created_at == datetime(2024, 7, 1, 9, 0, 0, tzinfo=UTC)
    assert revision.updated_at == datetime(2024, 7, 1, 12, 0, 0, tzinfo=UTC)
    assert revision.verified_at == revision.updated_at
    assert revision.created_at.utcoffset() == UTC.utcoffset(revision.created_at)
    assert revision.updated_at.utcoffset() == UTC.utcoffset(revision.updated_at)
    assert revision.verified_at is not None
    assert revision.verified_at.utcoffset() == UTC.utcoffset(revision.verified_at)
    assert revision.filing_instance_evidence == _filing_instance_evidence()
    assert revision.filing_instance_evidence is not None
    assert revision.filing_instance_evidence.m303.regimen_simplificado.regimen_snapshot.orden.activity_refs
    # The non-decimal ``period_code`` entry must survive verbatim: the string
    # replay channel is where every text-family casilla persists.
    assert revision.input_values_by_casilla_id[_DECL_PERIODO_CASILLA] == _DECL_PERIODO_CODE
    # The typed observations envelope must survive the boundary
    # with its full formula provenance intact.
    assert len(revision.observations) == 2
    computed = next(o for o in revision.observations if o.formula_id is not None)
    assert computed.formula_id == "iva-cuota-devengada-general"
    assert computed.operand_refs == (_CASILLA_01,)
    assert computed.operand_casilla_refs == (_CASILLA_01,)
    assert computed.legal_refs == ("ley-37-1992:art-90",)
    assert computed.source_refs == ("aeat-modelo-303-instrucciones-2024",)
    # The typed unresolved-outcome envelope must survive the boundary with its
    # reason, grounding, and captured context intact.
    assert len(revision.unresolved_outcomes) == 1
    (outcome,) = revision.unresolved_outcomes
    assert outcome.reason is RegistryUnresolvedOutcomeReason.M210_CONVENIO_RATE_MISSING
    assert outcome.legal_refs == ("ley-37-1992:art-90",)
    assert outcome.context == {"tipo_renta": "interest", "country": "ZW"}
    assert profile.paths.database_file.is_file()


_DIVERGENT_BINDING = "modelo-303-compensacion-pendiente-anteriores"
# Distinct, unmistakable amounts and an evidence reference, so their plaintext
# bytes can be searched for in the stored database file.
_BACKEND_AMOUNT = "48613.207"
_CALLER_AMOUNT = "51729.403"
_EVIDENCE_REF = "tier-evidence-fingerprint-7f3c91"


def _tier_divergence_issue() -> CalculationSourceIssue:
    """A blocking tier divergence whose fact carries both tiers' values and provenance."""
    fact = SourceDisagreementFact.of(
        modelo=registry_snapshot_ref().modelo,
        filing_year=registry_snapshot_ref().modelo_year,
        period=_DECL_PERIODO_CODE,
        work_unit_id=parent_work_unit_id(_BUCKET_ID),
        registry_revision_id=registry_snapshot_ref().revision_id,
        inputs_digest=_hex("a"),
        key=_DIVERGENT_BINDING,
        value_channel="decimal",
        reached_casillas=(_CASILLA_12,),
        sources=(
            SourceDisagreementEntry(
                role=SourceDisagreementRole.BACKEND,
                source_family="previous_filing",
                resolver_id="calculate_backend_bindings",
                source_ref=f"previous_filing:binding:{_DIVERGENT_BINDING}",
                value=DisagreementDecimalValue.of(Decimal(_BACKEND_AMOUNT)),
                evidence_ref=_EVIDENCE_REF,
            ),
            SourceDisagreementEntry(
                role=SourceDisagreementRole.CALLER,
                source_family="operator_input",
                resolver_id="calculate_caller_bindings",
                value=DisagreementDecimalValue.of(Decimal(_CALLER_AMOUNT)),
            ),
        ),
        selected_role=SourceDisagreementRole.CALLER,
    )
    return CalculationSourceIssue(
        reason="precedence_tier_divergence",
        binding_source=None,
        casilla_id=_CASILLA_12,
        message="A higher source tier replaced a different value.",
        resolver_id="calculate_caller_bindings",
        disagreement=fact,
    )


def test_a_persisted_tier_divergence_survives_encrypted_storage_with_every_tier_value(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """The divergence and its typed fact read back equal, and no value is stored in plaintext."""
    issue = _tier_divergence_issue()
    original = _populated_catalogue(source_issues=(issue,))

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _seed_parent_work_unit(profile)
        CalculationRevisionCatalogueRepository(bucket_id=_BUCKET_ID).save(original, operation=operation)
        loaded = CalculationRevisionCatalogueRepository(bucket_id=_BUCKET_ID).load(operation=operation)
        record = profile.repository.load(
            MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.namespace,
            MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.require_default_object_key(),
            expected_class=SensitivityClass.FINANCIAL,
            max_supported_version=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.schema_version,
        )
        stored_files = [path for path in profile.paths.database_file.parent.rglob("*") if path.is_file()]
        stored_bytes = b"".join(path.read_bytes() for path in stored_files)

    assert loaded == original
    (revision,) = loaded.values()
    (persisted,) = revision.source_issues
    assert persisted == issue
    assert persisted.disagreement is not None
    assert issue.disagreement is not None
    assert persisted.disagreement.finding_key == issue.disagreement.finding_key
    assert [(entry.role, entry.value) for entry in persisted.disagreement.sources] == [
        (SourceDisagreementRole.BACKEND, DisagreementDecimalValue(amount=_BACKEND_AMOUNT)),
        (SourceDisagreementRole.CALLER, DisagreementDecimalValue(amount=_CALLER_AMOUNT)),
    ]
    assert persisted.disagreement.sources[0].evidence_ref == _EVIDENCE_REF
    # The decrypted payload does hold every value, so their absence from the
    # stored files is the encryption's doing, not an omission.
    assert record is not None
    assert all(plaintext.encode() in record.payload for plaintext in (_BACKEND_AMOUNT, _CALLER_AMOUNT, _EVIDENCE_REF))
    assert stored_files
    for plaintext in (_BACKEND_AMOUNT, _CALLER_AMOUNT, _EVIDENCE_REF):
        assert plaintext.encode() not in stored_bytes


@pytest.mark.parametrize("revisioned", (False, True))
def test_saved_rendering_snapshot_survives_encrypted_calculation_readback(
    tmp_path: Path, revisioned: bool, operation: PinnedAuthorityOperation
) -> None:
    operation = published_authority_operation()
    snapshot = operation.snapshot("303", filing_year=2026, period="1T")
    rendering = CalculationRenderingSnapshot.capture(snapshot, authority_generation=operation.pin().logical_generation)
    original = _populated_catalogue(rendering_snapshot=rendering)

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _seed_parent_work_unit(profile)
        repo = CalculationRevisionCatalogueRepository(bucket_id=_BUCKET_ID)
        repo.save(original, operation=operation)
        reader = CalculationRevisionCatalogueRepository(bucket_id=_BUCKET_ID)
        loaded = reader.load_revisioned(operation=operation)[0] if revisioned else reader.load(operation=operation)
        assert loaded == original
        (revision,) = loaded.values()

    assert revision.rendering_snapshot == rendering
    assert revision.rendering_snapshot is not None
    assert revision.rendering_snapshot.registry_snapshot.revision.predecessor == snapshot.revision.predecessor
    assert revision.rendering_snapshot.registry_snapshot.revision.localization_key == snapshot.revision.localization_key


def _rewrite_stored_catalogue(profile: TestRuntimeProfile, rewrite: Any) -> None:
    """Re-encrypt the stored catalogue row after ``rewrite`` changed its decoded JSON in place."""
    definition = MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE
    record = profile.repository.load(
        definition.namespace,
        definition.require_default_object_key(),
        expected_class=definition.sensitivity,
        max_supported_version=definition.schema_version,
    )
    assert record is not None
    stored = _json.loads(record.payload)
    rewrite(stored)
    profile.repository.save(
        namespace=definition.namespace,
        object_key=definition.require_default_object_key(),
        classification=definition.sensitivity,
        schema_version=definition.schema_version,
        written_at=record.written_at,
        payload=_json.dumps(stored).encode(),
    )


def _embed_rendering(stored: dict[str, Any], rendering: CalculationRenderingSnapshot) -> None:
    """Put a revision's stored reference back into the embedded form every earlier writer produced."""
    revision = next(iter(stored["payload"]["revisions"].values()))
    assert revision["rendering_snapshot"]["form"] == "rendering_digest_reference"
    revision["rendering_snapshot"] = rendering.model_dump(mode="json")


def _names_the_stored_revision(context: Mapping[str, object] | None, reason: str) -> bool:
    """Whether a refusal gives ``reason`` and names the one stored revision and its work unit."""
    return (
        context is not None
        and set(context) == {"reason", "work_unit_id", "calculation_revision_id"}
        and context["reason"] == reason
        and context["work_unit_id"] == parent_work_unit_id(_BUCKET_ID)
        and isinstance(context["calculation_revision_id"], str)
        and len(context["calculation_revision_id"]) == 64
    )


def _tamper_saved_rendering(saved: dict[str, Any], tamper: str) -> None:
    if tamper == "concealed-field":
        saved["registry_snapshot"]["revision"]["localization_key"] += ".tampered"
    elif tamper == "authority-generation":
        saved["authority_generation"] = "not-a-generation"
    else:
        saved[tamper.replace("-", "_")] = "0" * 64


@pytest.mark.parametrize("tamper", ("concealed-field", "registry-digest", "rendering-digest", "authority-generation"))
def test_a_warm_read_refuses_altered_embedded_rendering_bytes(tmp_path: Path, tamper: str) -> None:
    operation = published_authority_operation()
    snapshot = operation.snapshot("303", filing_year=2026, period="1T")
    rendering = CalculationRenderingSnapshot.capture(snapshot, authority_generation=operation.pin().logical_generation)
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _seed_parent_work_unit(profile)
        repo = CalculationRevisionCatalogueRepository(objects=profile.repository)
        repo.save(_populated_catalogue(rendering_snapshot=rendering), operation=operation)
        _rewrite_stored_catalogue(profile, lambda stored: _embed_rendering(stored, rendering))
        with validating_governed_facts(operation):
            warm, _revision_id = repo.load_revisioned(operation=operation)
            assert repo.load_revisioned(operation=operation)[0] == warm
        assert next(iter(warm.values())).rendering_snapshot == rendering

        def tamper_embedded(stored: dict[str, Any]) -> None:
            _tamper_saved_rendering(next(iter(stored["payload"]["revisions"].values()))["rendering_snapshot"], tamper)

        _rewrite_stored_catalogue(profile, tamper_embedded)
        with validating_governed_facts(operation), pytest.raises(CalculationRevisionPersistenceError) as refused:
            _read_every_revision(repo.load_revisioned(operation=operation)[0])

    assert _names_the_stored_revision(refused.value.context, "invalid_payload")


@pytest.mark.parametrize(
    ("tamper", "reason"),
    (
        ("registry-digest", "invalid_payload"),
        ("rendering-digest", "rendering_snapshot_missing"),
        ("authority-generation", "invalid_payload"),
    ),
)
def test_a_warm_read_refuses_an_altered_rendering_reference(tmp_path: Path, tamper: str, reason: str) -> None:
    operation = published_authority_operation()
    snapshot = operation.snapshot("303", filing_year=2026, period="1T")
    rendering = CalculationRenderingSnapshot.capture(snapshot, authority_generation=operation.pin().logical_generation)
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _seed_parent_work_unit(profile)
        repo = CalculationRevisionCatalogueRepository(objects=profile.repository)
        repo.save(_populated_catalogue(rendering_snapshot=rendering), operation=operation)
        with validating_governed_facts(operation):
            warm, _revision_id = repo.load_revisioned(operation=operation)
            assert repo.load_revisioned(operation=operation)[0] == warm

        def tamper_reference(stored: dict[str, Any]) -> None:
            saved = next(iter(stored["payload"]["revisions"].values()))["rendering_snapshot"]
            assert saved["form"] == "rendering_digest_reference"
            assert "registry_snapshot" not in saved
            _tamper_saved_rendering(saved, tamper)

        _rewrite_stored_catalogue(profile, tamper_reference)
        with validating_governed_facts(operation), pytest.raises(CalculationRevisionPersistenceError) as refused:
            _read_every_revision(repo.load_revisioned(operation=operation)[0])

    assert _names_the_stored_revision(refused.value.context, reason)


def test_a_read_warmed_under_one_operation_is_validated_again_only_under_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    operation = published_authority_operation()
    distinct = distinct_generation_operation(operation)
    snapshot = operation.snapshot("303", filing_year=2026, period="1T")
    rendering = CalculationRenderingSnapshot.capture(snapshot, authority_generation=operation.pin().logical_generation)
    original = _populated_catalogue(rendering_snapshot=rendering)
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _seed_parent_work_unit(profile)
        repo = CalculationRevisionCatalogueRepository(objects=profile.repository)
        repo.save(original, operation=operation)
        validated = _count_validations(monkeypatch)

        warmed, _revision_id = repo.load_revisioned(operation=operation)
        reused, _revision_id = repo.load_revisioned(operation=operation)
        assert len(validated) == 1, "the same operation instance reuses the validation it warmed"

        other, _revision_id = repo.load_revisioned(operation=distinct)
        assert len(validated) == 2, "another operation validates the stored bytes again"

        repo.load_revisioned(operation=distinct)
        assert len(validated) == 2, "the operation that revalidated is reused in turn"
        assert warmed == reused == other == original


def test_guarded_reads_join_each_fresh_parent_catalogue_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    operation = published_authority_operation()
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _seed_parent_work_unit(profile)
        repo = CalculationRevisionCatalogueRepository(objects=profile.repository)
        original = _populated_catalogue()
        repo.save(original, operation=operation)
        parent_reads: list[WorkUnitCatalogue] = []
        original_load = WorkUnitCatalogueRepository.load

        def load_parent(repository: WorkUnitCatalogueRepository) -> WorkUnitCatalogue:
            loaded = original_load(repository)
            parent_reads.append(loaded)
            return loaded

        monkeypatch.setattr(WorkUnitCatalogueRepository, "load", load_parent)
        first, first_revision_id = repo.load_revisioned(operation=operation)
        second, second_revision_id = repo.load_revisioned(operation=operation)

        assert first == second == original
        assert first_revision_id == second_revision_id
        assert len(parent_reads) == 2
        WorkUnitCatalogueRepository(objects=profile.repository).save(build_work_unit_catalogue(()))
        with pytest.raises(CalculationRevisionPersistenceError) as raised:
            _read_every_revision(repo.load_revisioned(operation=operation)[0])
        assert _names_the_stored_revision(raised.value.context, "missing_parent_work_unit")
        assert len(parent_reads) == 3


def test_absent_guarded_read_does_not_load_unneeded_parent_authorities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    operation = published_authority_operation()
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:

        def unexpected_parent_read(_repository: WorkUnitCatalogueRepository) -> WorkUnitCatalogue:
            pytest.fail("an absent calculation catalogue needs no parent authority")

        monkeypatch.setattr(WorkUnitCatalogueRepository, "load", unexpected_parent_read)
        loaded, revision_id = CalculationRevisionCatalogueRepository(objects=profile.repository).load_revisioned(
            operation=operation
        )

    assert len(loaded) == 0
    assert revision_id == ABSENT_SECURE_OBJECT_REVISION_ID


def test_guarded_read_observes_another_repository_replacing_the_catalogue(tmp_path: Path) -> None:
    operation = published_authority_operation()
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _seed_parent_work_unit(profile)
        repo = CalculationRevisionCatalogueRepository(objects=profile.repository)
        original = _populated_catalogue()
        repo.save(original, operation=operation)
        first, first_revision_id = repo.load_revisioned(operation=operation)
        CalculationRevisionCatalogueRepository(objects=profile.repository).save(
            CalculationRevisionCatalogue(), operation=operation
        )
        second, second_revision_id = repo.load_revisioned(operation=operation)

    assert first == original
    assert len(second) == 0
    assert first_revision_id != second_revision_id


def _count_validations(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    """Record each decode of stored catalogue bytes while still performing it.

    A load decodes the envelope around the revisions, and each revision is
    decoded alone the first time it is read.
    """
    validated: list[bytes] = []
    original = CalculationRevisionCatalogueRepository._validated_catalogue

    def validate(
        repository: CalculationRevisionCatalogueRepository,
        payload: bytes,
        **options: Any,
    ) -> CalculationRevisionCatalogue:
        validated.append(payload)
        return original(repository, payload, **options)

    monkeypatch.setattr(CalculationRevisionCatalogueRepository, "_validated_catalogue", validate)
    return validated


def test_an_unchanged_row_is_decoded_once_per_session_for_every_action_that_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each action of one command composes its own repository; one decode serves them all."""
    operation = published_authority_operation()
    snapshot = operation.snapshot("303", filing_year=2026, period="1T")
    rendering = CalculationRenderingSnapshot.capture(snapshot, authority_generation=operation.pin().logical_generation)
    original = _populated_catalogue(rendering_snapshot=rendering)
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _seed_parent_work_unit(profile)
        CalculationRevisionCatalogueRepository(objects=profile.repository).save(original, operation=operation)
        repo = CalculationRevisionCatalogueRepository(objects=profile.repository)
        validated = _count_validations(monkeypatch)
        with validating_governed_facts(operation):
            first, first_revision_id = repo.load_revisioned(operation=operation)
            second, second_revision_id = repo.load_revisioned(operation=operation)
            fresh, fresh_revision_id = CalculationRevisionCatalogueRepository(
                objects=profile.repository
            ).load_revisioned(operation=operation)
            assert len(validated) == 1
            assert first == second == fresh == original

    assert first_revision_id == second_revision_id == fresh_revision_id


def test_a_write_between_two_actions_is_read_by_the_later_action(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row saved after one action read it is decoded afresh by the next action's repository."""
    operation = published_authority_operation()
    original = _populated_catalogue()
    replacement = _populated_catalogue(source_issues=(_tier_divergence_issue(),))
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _seed_parent_work_unit(profile)
        CalculationRevisionCatalogueRepository(objects=profile.repository).save(original, operation=operation)
        validated = _count_validations(monkeypatch)
        submitted, submitted_revision_id = CalculationRevisionCatalogueRepository(
            objects=profile.repository
        ).load_revisioned(operation=operation)
        CalculationRevisionCatalogueRepository(objects=profile.repository).save(replacement, operation=operation)
        seen, seen_revision_id = CalculationRevisionCatalogueRepository(objects=profile.repository).load_revisioned(
            operation=operation
        )

    assert submitted == original
    assert seen == replacement
    assert seen_revision_id != submitted_revision_id
    # Each action decodes the envelope of the row it reads and, when compared, its one revision.
    assert len(validated) == 4


def test_a_closed_session_never_serves_its_decoded_catalogue_to_the_next_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    operation = published_authority_operation()
    original = _populated_catalogue()
    validated = _count_validations(monkeypatch)
    for opened in ("first", "second"):
        with isolated_runtime_profile(tmp_path=tmp_path / opened, bucket_id=_BUCKET_ID) as profile:
            _seed_parent_work_unit(profile)
            CalculationRevisionCatalogueRepository(objects=profile.repository).save(original, operation=operation)
            loaded, _revision_id = CalculationRevisionCatalogueRepository(objects=profile.repository).load_revisioned(
                operation=operation
            )
            assert loaded == original

    # Each session decodes the envelope and the one revision it compares, the second holding nothing of the first.
    assert len(validated) == 4


def test_a_saved_row_or_another_madrid_day_decodes_the_stored_bytes_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from .. import modelos_calculation

    operation = published_authority_operation()
    original = _populated_catalogue()
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _seed_parent_work_unit(profile)
        repo = CalculationRevisionCatalogueRepository(objects=profile.repository)
        repo.save(original, operation=operation)
        validated = _count_validations(monkeypatch)
        _warm, warm_revision_id = repo.load_revisioned(operation=operation)

        replacement = _populated_catalogue(source_issues=(_tier_divergence_issue(),))
        CalculationRevisionCatalogueRepository(objects=profile.repository).save(replacement, operation=operation)
        replaced, replaced_revision_id = repo.load_revisioned(operation=operation)
        assert len(validated) == 2
        assert replaced == replacement
        assert replaced_revision_id != warm_revision_id

        # The comparison decoded the replaced row's one revision.
        assert len(validated) == 3

        later = modelos_calculation.today_madrid() + timedelta(days=1)
        monkeypatch.setattr(modelos_calculation, "today_madrid", lambda: later)
        assert repo.load_revisioned(operation=operation)[0] == replacement
        # Another day decodes the envelope and, as it is compared, the revision again.
        assert len(validated) == 5
        assert repo.load_revisioned(operation=operation)[0] == replacement
        assert len(validated) == 5


@pytest.mark.parametrize("revisioned", (False, True))
@pytest.mark.parametrize("payload", (b"\xff", b'{"private-taxpayer-marker":', b"{}"))
def test_invalid_catalogue_bytes_have_the_same_redacted_refusal(
    tmp_path: Path, revisioned: bool, payload: bytes
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        profile.repository.save(
            namespace=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.namespace,
            object_key=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.require_default_object_key(),
            classification=SensitivityClass.FINANCIAL,
            schema_version=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.schema_version,
            written_at=_CORRUPT_ENVELOPE_WRITTEN_AT,
            payload=payload,
        )
        reader = CalculationRevisionCatalogueRepository(objects=profile.repository)
        with (
            bundled_indexed_authority().operation() as operation,
            pytest.raises(CalculationRevisionPersistenceError) as raised,
        ):
            reader.load_revisioned(operation=operation) if revisioned else reader.load(operation=operation)

    assert raised.value.context == {"reason": "invalid_payload"}
    assert raised.value.translated_message == "errors.fail.fail_modelo_calculation_revision_persistence"
    assert "private-taxpayer-marker" not in str(raised.value)
    assert raised.value.__context__ is None


def test_changed_filing_evidence_persists_as_a_distinct_revision_without_replacing_the_original(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """Editing filing evidence creates a new durable identity and preserves the old row."""

    original_catalogue = _populated_catalogue()
    original = next(iter(original_catalogue.values()))
    assert original.filing_instance_evidence is not None
    changed_evidence = FilingInstanceEvidence(
        m303=original.filing_instance_evidence.m303.model_copy(
            update={"joint_return_elected": not original.filing_instance_evidence.m303.joint_return_elected},
        ),
    )
    changed_revision_id = derive_calculation_revision_id(
        work_unit_id=original.work_unit_id,
        input_values_by_casilla_id=original.input_values_by_casilla_id,
        binding_overrides=original.binding_overrides,
        casilla_values=original.casilla_values,
        source_transaction_ids=original.source_transaction_ids,
        filing_instance_evidence=changed_evidence,
        source_provenance=(),
    )
    changed = original.model_copy(
        update={
            "calculation_revision_id": changed_revision_id,
            "filing_instance_evidence": changed_evidence,
        },
    )
    two_revisions = CalculationRevisionCatalogue(
        revisions={
            original.calculation_revision_id: original,
            changed.calculation_revision_id: changed,
        },
    )

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _seed_parent_work_unit(profile)
        repo = CalculationRevisionCatalogueRepository(bucket_id=_BUCKET_ID)
        repo.save(original_catalogue, operation=operation)
        repo.save(two_revisions, operation=operation)
        loaded = repo.load(operation=operation)

    assert changed.calculation_revision_id != original.calculation_revision_id
    persisted_original = loaded.get(original.calculation_revision_id)
    assert persisted_original is not None
    assert persisted_original == original
    assert loaded.get(changed.calculation_revision_id) == changed
    assert persisted_original.filing_instance_evidence != changed_evidence


def _persisted_revision_envelope(
    profile: TestRuntimeProfile,
) -> tuple[SecureObjectRecord, dict[str, Any], dict[str, Any]]:
    """Save the populated catalogue and return its stored record, JSON envelope and one revision."""
    _seed_parent_work_unit(profile)
    with bundled_indexed_authority().operation() as operation:
        CalculationRevisionCatalogueRepository(bucket_id=_BUCKET_ID).save(_populated_catalogue(), operation=operation)
    record = profile.repository.load(
        MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.namespace,
        MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.require_default_object_key(),
        expected_class=SensitivityClass.FINANCIAL,
        max_supported_version=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.schema_version,
    )
    assert record is not None
    envelope = _json.loads(record.payload.decode("utf-8"))
    ((_revision_id, persisted_revision),) = envelope["payload"]["revisions"].items()
    return record, envelope, persisted_revision


def _write_envelope(profile: TestRuntimeProfile, record: SecureObjectRecord, envelope: dict[str, Any]) -> None:
    """Write a hand-edited JSON envelope back over the stored catalogue, keeping its outer metadata."""
    profile.repository.save(
        namespace=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.namespace,
        object_key=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.require_default_object_key(),
        classification=record.classification,
        schema_version=record.schema_version,
        written_at=record.written_at,
        payload=_json.dumps(envelope).encode("utf-8"),
    )


def _load_catalogue(*, revisioned: bool) -> None:
    """Load the stored catalogue and read every revision it holds."""
    reader = CalculationRevisionCatalogueRepository(bucket_id=_BUCKET_ID)
    with bundled_indexed_authority().operation() as operation:
        _read_every_revision(
            reader.load_revisioned(operation=operation)[0] if revisioned else reader.load(operation=operation)
        )


def _read_every_revision(catalogue: CalculationRevisionCatalogue) -> tuple[CalculationRevision, ...]:
    """Read every revision of ``catalogue``; a stored revision that does not validate refuses when it is read."""
    return tuple(catalogue.revisions.values())


def test_calculation_revision_catalogue_dropped_observations_surfaces_at_load(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """Anti-tautology proof: dropping ``observations`` on disk must surface.

    Persists a revision carrying two :class:`CasillaObservation`
    entries, then surgically deletes the ``observations`` key from the
    encrypted JSON envelope. ``observations`` defaults to ``()`` on the
    model, so a naive load would silently re-default and return a
    catalogue that compares unequal to the original. The proof asserts
    the regression surfaces either as a ValidationError or as strict
    inequality on the loaded catalogue.

    If this test passes silently with the field dropped, the
    calculation-revision boundary is tautological and every roundtrip
    in the suite is suspect.
    """

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        record, envelope, persisted_revision = _persisted_revision_envelope(profile)
        # Drop the typed provenance envelope from the on-disk
        # payload. A save-drops-field regression looks exactly
        # like this: the key is simply absent on reload.
        assert "observations" in persisted_revision, "fixture must persist observations for the proof to be meaningful"
        del persisted_revision["observations"]
        _write_envelope(profile, record, envelope)

        with pytest.raises(CalculationRevisionPersistenceError):
            _read_every_revision(CalculationRevisionCatalogueRepository(bucket_id=_BUCKET_ID).load(operation=operation))


def test_calculation_revision_catalogue_dropped_filing_evidence_refuses_at_load(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """Dropping immutable M303 evidence must be observable at the encrypted boundary."""

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        record, envelope, persisted_revision = _persisted_revision_envelope(profile)
        assert persisted_revision["filing_instance_evidence"] is not None
        del persisted_revision["filing_instance_evidence"]
        _write_envelope(profile, record, envelope)

        with pytest.raises(CalculationRevisionPersistenceError):
            _read_every_revision(CalculationRevisionCatalogueRepository(bucket_id=_BUCKET_ID).load(operation=operation))


def test_calculation_revision_catalogue_dropped_registry_snapshot_ref_refuses_at_load(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """A persisted revision without its canonical registry coordinate is refused."""

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        record, envelope, persisted_revision = _persisted_revision_envelope(profile)
        assert persisted_revision["registry_snapshot_ref"] == registry_snapshot_ref().model_dump(mode="json")
        del persisted_revision["registry_snapshot_ref"]
        _write_envelope(profile, record, envelope)

        with pytest.raises(CalculationRevisionPersistenceError):
            _read_every_revision(CalculationRevisionCatalogueRepository(bucket_id=_BUCKET_ID).load(operation=operation))


@pytest.mark.parametrize("revisioned", (False, True))
def test_calculation_revision_catalogue_mismatched_parent_registry_snapshot_ref_refuses_at_load(
    tmp_path: Path,
    revisioned: bool,
) -> None:
    """A revision coordinate that disagrees with its parent WorkUnit is refused."""

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        record, envelope, persisted_revision = _persisted_revision_envelope(profile)
        mismatched_ref = registry_snapshot_ref().model_copy(update={"revision_id": "wrong-parent-revision"})
        persisted_revision["registry_snapshot_ref"] = mismatched_ref.model_dump(mode="json")
        _write_envelope(profile, record, envelope)

        with pytest.raises(CalculationRevisionPersistenceError) as raised:
            _load_catalogue(revisioned=revisioned)

    assert _names_the_stored_revision(raised.value.context, "parent_registry_coordinate_mismatch")


@pytest.mark.parametrize("revisioned", (False, True))
def test_calculation_revision_catalogue_wrong_inner_classification_is_localized(
    tmp_path: Path,
    revisioned: bool,
) -> None:
    """A corrupted envelope classification raises a translated persistence error."""

    from ...storage.envelope.contract import Envelope

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        envelope = Envelope[CalculationRevisionCatalogue](
            schema_version=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.schema_version,
            written_at=_CORRUPT_ENVELOPE_WRITTEN_AT,
            classification=SensitivityClass.AUDIT,
            payload=CalculationRevisionCatalogue(),
        )
        profile.repository.save(
            namespace=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.namespace,
            object_key=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.require_default_object_key(),
            classification=SensitivityClass.FINANCIAL,
            schema_version=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.schema_version,
            written_at=envelope.written_at,
            payload=envelope.model_dump_json().encode("utf-8"),
        )

        with pytest.raises(CalculationRevisionPersistenceError) as raised:
            _load_catalogue(revisioned=revisioned)

    assert raised.value.translated_message == "errors.fail.fail_modelo_calculation_revision_persistence"
    assert raised.value.context == {
        "reason": "classification_mismatch",
        "expected_classification": "financial",
        "actual_classification": "audit",
    }


@pytest.mark.parametrize("revisioned", (False, True))
def test_calculation_revision_catalogue_unsupported_storage_version_is_localized(
    tmp_path: Path,
    revisioned: bool,
) -> None:
    """A future inner envelope schema version raises a translated persistence error."""

    from ...storage.envelope.contract import Envelope

    stored_schema_version = MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.schema_version + 1
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        envelope = Envelope[CalculationRevisionCatalogue](
            schema_version=stored_schema_version,
            written_at=_FUTURE_ENVELOPE_WRITTEN_AT,
            classification=SensitivityClass.FINANCIAL,
            payload=CalculationRevisionCatalogue(),
        )
        profile.repository.save(
            namespace=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.namespace,
            object_key=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.require_default_object_key(),
            classification=SensitivityClass.FINANCIAL,
            schema_version=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.schema_version,
            written_at=envelope.written_at,
            payload=envelope.model_dump_json().encode("utf-8"),
        )

        with pytest.raises(CalculationRevisionPersistenceError) as raised:
            _load_catalogue(revisioned=revisioned)

    assert raised.value.translated_message == "errors.fail.fail_modelo_calculation_revision_persistence"
    assert raised.value.context == {
        "reason": "unsupported_envelope_version",
        "stored_schema_version": stored_schema_version,
        "max_supported_version": MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.schema_version,
    }


def test_pre_s58_evidence_less_catalogue_is_rejected_at_encrypted_load(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """The V2 cutover admits no evidence-less legacy calculation catalogue."""

    from ...storage.envelope.contract import Envelope

    original = next(iter(_populated_catalogue().values()))
    legacy_revision_id = derive_calculation_revision_id(
        work_unit_id=original.work_unit_id,
        input_values_by_casilla_id=original.input_values_by_casilla_id,
        binding_overrides=original.binding_overrides,
        casilla_values=original.casilla_values,
        source_transaction_ids=original.source_transaction_ids,
        filing_instance_evidence=None,
        source_provenance=(),
    )
    legacy_revision = original.model_copy(
        update={
            "calculation_revision_id": legacy_revision_id,
            "filing_instance_evidence": None,
        },
    )
    legacy_catalogue = CalculationRevisionCatalogue(revisions={legacy_revision_id: legacy_revision})

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        envelope = Envelope[CalculationRevisionCatalogue](
            schema_version=1,
            written_at=_FUTURE_ENVELOPE_WRITTEN_AT,
            classification=SensitivityClass.FINANCIAL,
            payload=legacy_catalogue,
        )
        profile.repository.save(
            namespace=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.namespace,
            object_key=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.require_default_object_key(),
            classification=SensitivityClass.FINANCIAL,
            schema_version=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.schema_version,
            written_at=envelope.written_at,
            payload=envelope.model_dump_json().encode("utf-8"),
        )

        with pytest.raises(CalculationRevisionPersistenceError) as raised:
            CalculationRevisionCatalogueRepository(bucket_id=_BUCKET_ID).load(operation=operation)

    assert _names_the_stored_revision(raised.value.context, "invalid_payload")


@pytest.mark.parametrize(
    "field",
    ("created_at", "updated_at", "verified_at"),
)
@pytest.mark.parametrize(
    "persisted_instant",
    ("2024-07-01T09:00:00", "2024-07-01T10:00:00+01:00"),
    ids=("naive", "offset"),
)
def test_calculation_revision_refuses_ambiguous_lifecycle_instants_at_encrypted_load(
    tmp_path: Path, field: str, persisted_instant: str, operation: PinnedAuthorityOperation
) -> None:
    """Ambiguous lifecycle instants must not rehydrate out of durable storage.

    The model refuses naive and non-UTC instants at construction, but the
    persistence boundary is where a stored value re-enters the process, and
    chronological consumers mix these instants across revisions. Rewrites one
    lifecycle field in the encrypted envelope and asserts the read path refuses
    rather than returning a value whose wall-clock meaning depends on the
    machine that reads it.
    """

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _seed_parent_work_unit(profile)
        repo = CalculationRevisionCatalogueRepository(bucket_id=_BUCKET_ID)
        repo.save(_populated_catalogue(), operation=operation)

        record = profile.repository.load(
            MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.namespace,
            MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.require_default_object_key(),
            expected_class=SensitivityClass.FINANCIAL,
            max_supported_version=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.schema_version,
        )
        assert record is not None
        envelope = _json.loads(record.payload.decode("utf-8"))
        ((_revision_id, persisted_revision),) = envelope["payload"]["revisions"].items()
        assert persisted_revision.get(field), f"fixture must persist {field} for this proof to be meaningful"
        persisted_revision[field] = persisted_instant
        _write_envelope(profile, record, envelope)

        with pytest.raises(CalculationRevisionPersistenceError):
            _read_every_revision(CalculationRevisionCatalogueRepository(bucket_id=_BUCKET_ID).load(operation=operation))
