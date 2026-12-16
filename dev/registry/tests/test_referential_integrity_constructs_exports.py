"""Referential-integrity tests for construct, export-field and revision references."""

from __future__ import annotations

from datetime import date

import pytest

from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.period import Period
from cadrumo.domain.calculations.export_field_kind import CasillaFieldKind
from cadrumo.domain.calculations.registry.authority import ValidatedRegistryAuthority
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.reference_checks import check_all_id_references
from cadrumo.domain.calculations.registry.schema import FormulaDefinition, ModeloRevision
from cadrumo.domain.calculations.registry.schema_base import CasillaDataType
from cadrumo.domain.calculations.registry.schema_catalogues import RegistryCatalogues
from cadrumo.domain.calculations.registry.schema_deadlines import DeadlineWindowDefinition, ModeloScheduleDefinition
from cadrumo.domain.calculations.registry.schema_exports import (
    ExportFieldDefinition,
    ExportLayoutDefinition,
    ExportRecordDefinition,
)
from cadrumo.domain.calculations.registry.schema_formula import FormulaExpression
from cadrumo.domain.calculations.registry.schema_input_kind import InputKind
from cadrumo.domain.calculations.registry.schema_revision_members import (
    ApplicationLinkDefinition,
    ConstructDefinition,
    DependencyClassificationDefinition,
)

from ..compiler.validator import RegistryValidator
from .profile_schema_support import load_user_profile_schema
from .referential_integrity_support import (
    FIXTURE_EDITION_YEAR,
    NUMERIC_CASILLA_01,
    PARITY_SOURCE_ID,
    REFERENCE_LEGAL_ID,
    REFERENCE_SOURCE_ID,
    build_minimal_snapshot,
    build_snapshot_with_missing_legal,
    catalogues_with_executable_parity_source,
    minimal_application_link,
    minimal_casilla,
    minimal_catalogues,
    minimal_modelo,
    minimal_revision,
    minimal_source_ref,
    modelo_validation_failures,
    snapshot_for_revision,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.hex_domain,
    pytest.mark.usefixtures("governed_fact_scope"),
    pytest.mark.usefixtures("isolated_provider_registration"),
]

_NONEXISTENT_CASILLA: CasillaId = validated_casilla_id("nonexistent-casilla", surface="_NONEXISTENT_CASILLA")
_MISSING_LEGAL_ID = "ley-35-2006:art-9999"
_LAYOUT_SOURCE_ID = "aeat-layout-source-test"


def _catalogues_with_layout_source() -> RegistryCatalogues:
    layout_source = minimal_source_ref().model_copy(
        update={
            "id": _LAYOUT_SOURCE_ID,
            "evidence_tier": "layout_authority",
            "kind": "record_design",
            "corpus_path": "registry/aeat/sources/aeat-layout-source-test.pdf",
        },
    )
    catalogues = minimal_catalogues()
    return catalogues.model_copy(
        update={"legal": catalogues.legal, "sources": {**catalogues.sources, _LAYOUT_SOURCE_ID: layout_source}}
    )


def _assert_missing_legal_ref_rejected(
    revision: ModeloRevision, expected_match: str, authority: ValidatedRegistryAuthority
) -> None:
    snapshot = build_snapshot_with_missing_legal(revision, _MISSING_LEGAL_ID)
    with pytest.raises(RegistryValidationError, match=expected_match):
        check_all_id_references(snapshot, authority=authority)


def test_modelo_validation_rejects_modelo_sourced_only_by_executable_parity(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    modelo = minimal_modelo(minimal_revision()).model_copy(update={"source_refs": (PARITY_SOURCE_ID,)})

    with pytest.raises(
        RegistryValidationError,
        match=r"modelo: 130 requires one of official_source_guidance, layout_authority source evidence",
    ):
        RegistryValidator(
            catalogues_with_executable_parity_source(), user_profile_schema=load_user_profile_schema()
        ).validate_modelo(modelo, authority=governed_fact_scope)


def test_modelo_validation_rejects_revision_sourced_only_by_executable_parity(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    revision = minimal_revision().model_copy(update={"source_refs": (PARITY_SOURCE_ID,)})

    with pytest.raises(
        RegistryValidationError,
        match=(
            r"modelo 130 revision test-revision: revision "
            r"requires one of official_source_guidance, layout_authority source evidence"
        ),
    ):
        RegistryValidator(
            catalogues_with_executable_parity_source(), user_profile_schema=load_user_profile_schema()
        ).validate_modelo(minimal_modelo(revision), authority=governed_fact_scope)


def test_snapshot_integrity_rejects_dangling_legal_refs_on_revision_surfaces(
    registry_authority: ValidatedRegistryAuthority,
) -> None:
    """Missing LegalRefId values are rejected across revision-level surfaces."""
    link = ApplicationLinkDefinition(
        id="al.test2",
        surface="workflow",
        consumer="test",
        requires_snapshot=True,
        legal_refs=(REFERENCE_LEGAL_ID, _MISSING_LEGAL_ID),
        source_refs=(REFERENCE_SOURCE_ID,),
    )
    window = DeadlineWindowDefinition(
        id="dw.test",
        filing_year=FIXTURE_EDITION_YEAR,
        period=Period.from_year_and_code(FIXTURE_EDITION_YEAR, "0A"),
        period_kind="annual",
        opens_on=date(FIXTURE_EDITION_YEAR, 1, 1),
        closes_on=date(FIXTURE_EDITION_YEAR, 6, 30),
        legal_refs=(REFERENCE_LEGAL_ID, _MISSING_LEGAL_ID),
        source_refs=(REFERENCE_SOURCE_ID,),
    )
    layout = ExportLayoutDefinition(
        id="el.test",
        source_refs=(REFERENCE_SOURCE_ID,),
        legal_refs=(REFERENCE_LEGAL_ID, _MISSING_LEGAL_ID),
    )
    cases = (
        (minimal_revision(application_links=(minimal_application_link("filing"), link)), r"application_link al.test2"),
        (minimal_revision(deadline_windows=(window,)), r"deadline_window dw.test"),
        (minimal_revision(export_layouts=(layout,)), r"export_layout el.test"),
        (
            minimal_revision().model_copy(update={"legal_refs": (REFERENCE_LEGAL_ID, _MISSING_LEGAL_ID)}),
            r"revision",
        ),
    )
    for revision, surface_match in cases:
        _assert_missing_legal_ref_rejected(revision, rf"{surface_match}.legal_refs", authority=registry_authority)


def test_dangling_construct_casilla_ref() -> None:
    """construct.casilla_ids pointing at nonexistent CasillaId raises."""
    construct = ConstructDefinition(
        id="ct.test",
        localization_keys=("test.schema.construct.ct-test.title",),
        casilla_ids=(_NONEXISTENT_CASILLA,),
        legal_refs=(REFERENCE_LEGAL_ID,),
        source_refs=(REFERENCE_SOURCE_ID,),
    )
    revision = minimal_revision(constructs=(construct,))
    with pytest.raises(RegistryValidationError, match=r"construct ct.test.casilla_ids"):
        build_minimal_snapshot(revision)


def test_snapshot_integrity_checks_construct_filing_schedule_ref(
    registry_authority: ValidatedRegistryAuthority,
) -> None:
    """construct.filing_schedules must point at declared filing schedules."""

    schedule = ModeloScheduleDefinition(
        id="schedule.test",
        period_kind="annual",
        periods=("0A",),
        legal_refs=(REFERENCE_LEGAL_ID,),
        source_refs=(REFERENCE_SOURCE_ID,),
    )
    construct = ConstructDefinition(
        id="ct.filing-schedule",
        localization_keys=("test.schema.construct.ct-filing-schedule.title",),
        filing_schedules=("schedule.test",),
        legal_refs=(REFERENCE_LEGAL_ID,),
        source_refs=(REFERENCE_SOURCE_ID,),
    )
    revision = minimal_revision().model_copy(
        update={"filing_schedules": (schedule,), "constructs": (construct,)},
    )
    snapshot = snapshot_for_revision(minimal_modelo(revision), minimal_catalogues(), revision)
    patched_revision = revision.model_copy(update={"filing_schedules": ()})
    snapshot = snapshot.model_copy(update={"revision": patched_revision})

    with pytest.raises(RegistryValidationError, match=r"construct ct\.filing-schedule\.filing_schedules"):
        check_all_id_references(snapshot, authority=registry_authority)


def test_dangling_dependency_classification_target_construct() -> None:
    """dependency_classification.target_constructs pointing at nonexistent ConstructId raises."""
    classification = DependencyClassificationDefinition(
        id="dc.test",
        source_modelo="100",
        treatment="factual_evidence",
        target_constructs=("nonexistent-construct",),
        legal_refs=(REFERENCE_LEGAL_ID,),
        source_refs=(REFERENCE_SOURCE_ID,),
    )
    revision = minimal_revision(dependency_classifications=(classification,))
    with pytest.raises(RegistryValidationError, match=r"dependency_classification dc.test.target_constructs"):
        build_minimal_snapshot(revision)


def test_dangling_export_field_casilla_ref() -> None:
    """export_field.casilla_id pointing at nonexistent CasillaId raises."""
    casilla = minimal_casilla(NUMERIC_CASILLA_01)
    field = ExportFieldDefinition(
        id="el.test.field-01",
        kind=CasillaFieldKind.CASILLA,
        casilla_id=_NONEXISTENT_CASILLA,
        data_type=CasillaDataType.MONEY,
        required=True,
        padding="left_zero",
        justification="right",
        signed=False,
        legal_refs=(REFERENCE_LEGAL_ID,),
        source_refs=(REFERENCE_SOURCE_ID,),
    )
    record = ExportRecordDefinition(
        id="rec.test",
        record_type="1",
        order=0,
        encoding="ascii",
        line_ending="crlf",
        fields=(field,),
    )
    layout = ExportLayoutDefinition(
        id="el.test",
        source_refs=(REFERENCE_SOURCE_ID,),
        legal_refs=(REFERENCE_LEGAL_ID,),
        records=(record,),
    )
    revision = minimal_revision(casillas=(casilla,), export_layouts=(layout,))
    # Match the two things the diagnostic must carry to be actionable -- which
    # field, and which id could not be resolved -- not the attribute's spelling.
    # The check reports the resolved endpoint (`endpoint_casilla_id`, the accessor
    # that yields `casilla_id` or a projection ref's casilla), so pinning the
    # declared attribute name reds on a rewording while a diagnostic that lost the
    # field id would still pass.
    with pytest.raises(RegistryValidationError, match=r"el\.test\.field-01.*nonexistent-casilla"):
        build_minimal_snapshot(revision)


def test_dangling_export_record_row_field_casilla_ref() -> None:
    """export_record.row_field_casilla_ids values must reference canonical casilla ids."""
    record = ExportRecordDefinition(
        id="rec.test",
        record_type="1",
        order=0,
        encoding="ascii",
        line_ending="crlf",
        row_field_casilla_ids={"importe": _NONEXISTENT_CASILLA},
    )
    layout = ExportLayoutDefinition(
        id="el.test",
        source_refs=(REFERENCE_SOURCE_ID,),
        legal_refs=(REFERENCE_LEGAL_ID,),
        records=(record,),
    )
    revision = minimal_revision(export_layouts=(layout,))

    with pytest.raises(RegistryValidationError, match=r"row_field_casilla_ids\.importe"):
        build_minimal_snapshot(revision)


def test_export_record_row_field_casilla_refs_must_resolve_in_registry_validation(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    """Registry validation rejects export-record row-field mappings to unknown casillas."""
    record = ExportRecordDefinition(
        id="rec.test",
        record_type="1",
        order=0,
        encoding="ascii",
        line_ending="crlf",
        row_field_casilla_ids={"importe": _NONEXISTENT_CASILLA},
    )
    layout = ExportLayoutDefinition(
        id="el.test",
        source_refs=(REFERENCE_SOURCE_ID,),
        legal_refs=(REFERENCE_LEGAL_ID,),
        records=(record,),
    )
    revision = minimal_revision(export_layouts=(layout,))

    failures = modelo_validation_failures(minimal_modelo(revision), authority=governed_fact_scope)

    assert any(
        "export record 'rec.test' row_field_casilla_ids.importe references unknown casilla 'nonexistent-casilla'"
        in failure
        for failure in failures
    ), f"row_field_casilla_ids values must be checked against declared casillas; got: {failures}"


def test_dangling_revision_orden_aplicabilidad_refs() -> None:
    """revision.orden_aplicabilidad must be represented in the snapshot legal map."""
    revision = minimal_revision().model_copy(update={"orden_aplicabilidad": (_MISSING_LEGAL_ID,)})

    with pytest.raises(RegistryValidationError, match=r"orden_aplicabilidad entry .* does not resolve"):
        build_minimal_snapshot(revision)


def test_dangling_modelo_source_refs(registry_authority: ValidatedRegistryAuthority) -> None:
    """modelo.source_refs referencing a SourceRefId absent from snapshot.sources raises."""
    _extra = "aeat-dr-extra-v1"
    revision = minimal_revision()
    extra_source = minimal_source_ref().model_copy(update={"id": _extra})
    catalogues = minimal_catalogues()
    augmented_catalogues = catalogues.model_copy(
        update={"legal": catalogues.legal, "sources": {**catalogues.sources, _extra: extra_source}}
    )
    modelo = minimal_modelo(revision).model_copy(update={"source_refs": (REFERENCE_SOURCE_ID, _extra)})
    snapshot = snapshot_for_revision(modelo, augmented_catalogues, revision)
    patched_sources = {k: v for k, v in snapshot.sources.items() if k != _extra}
    snapshot = snapshot.model_copy(update={"sources": patched_sources})
    with pytest.raises(RegistryValidationError, match=r"modelo.source_refs"):
        check_all_id_references(snapshot, authority=registry_authority)


def test_informative_modelo_with_formula_fails_validation(governed_fact_scope: ValidatedRegistryAuthority) -> None:
    """An informative modelo that declares a formula raises RegistryValidationError."""
    formula = FormulaDefinition(
        id="test.formula",
        target_casilla_id=NUMERIC_CASILLA_01,
        expression=FormulaExpression(casilla_id=NUMERIC_CASILLA_01),
        legal_refs=(REFERENCE_LEGAL_ID,),
        source_refs=(REFERENCE_SOURCE_ID,),
    )
    computed_casilla = minimal_casilla(NUMERIC_CASILLA_01).model_copy(
        update={"input_kind": InputKind.COMPUTED, "formula": "test.formula"},
    )
    revision = minimal_revision(
        casillas=(computed_casilla,),
        formulas=(formula,),
    )
    catalogues = minimal_catalogues()
    informative_modelo = minimal_modelo(revision).model_copy(update={"calculation_class": "informative"})
    validator = RegistryValidator(catalogues, user_profile_schema=load_user_profile_schema())
    with pytest.raises(RegistryValidationError, match="informative modelo must not declare calculation formulas"):
        validator.validate_modelo(informative_modelo, authority=governed_fact_scope)
