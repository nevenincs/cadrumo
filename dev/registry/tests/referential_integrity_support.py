"""Shared support for split calculation-registry tests."""

from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal
from typing import Literal

import pytest
from pydantic import ValidationError as ValidationError

from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.classification.policies import SensitivityClass
from cadrumo.core.config import Settings
from cadrumo.core.tax_domain import TaxDomain
from cadrumo.core.toml import freeze_toml
from cadrumo.domain.calculations.registry.authority import ValidatedRegistryAuthority
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.facts.schema import GovernedFactCatalogue
from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource
from cadrumo.domain.calculations.registry.reference_checks import check_all_id_references
from cadrumo.domain.calculations.registry.schema import (
    BindingDefinition,
    FormulaDefinition,
    ModeloDefinition,
    ModeloRevision,
    RegistrySnapshot,
)
from cadrumo.domain.calculations.registry.schema_base import EvidenceTier
from cadrumo.domain.calculations.registry.schema_catalogues import RegistryCatalogues
from cadrumo.domain.calculations.registry.schema_deadlines import DeadlineWindowDefinition
from cadrumo.domain.calculations.registry.schema_exports import (
    ExportFieldDefinition,
    ExportLayoutDefinition,
    ExportRecordDefinition,
)
from cadrumo.domain.calculations.registry.schema_extraction import (
    ExtractionProfileDefinition,
    ExtractionTargetDefinition,
)
from cadrumo.domain.calculations.registry.schema_formula import FormulaExpression, ParameterDefinition
from cadrumo.domain.calculations.registry.schema_input_kind import InputKind
from cadrumo.domain.calculations.registry.schema_live_verification import LiveCrossReferenceDecision
from cadrumo.domain.calculations.registry.schema_references import LegalReference, SourceReference
from cadrumo.domain.calculations.registry.schema_revision_members import (
    ApplicationLinkDefinition,
    ConstructDefinition,
    DependencyClassificationDefinition,
)
from cadrumo.domain.calculations.registry.schema_surfaces import (
    CalculationCompletenessCasilla,
    CalculationCompletenessManifest,
    CasillaDefinition,
)
from cadrumo.domain.calculations.registry.schema_verification import (
    VerificationExpectationDefinition,
    WorkbookParityReference,
)
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.calculations.registry.tests.published_authority import published_supported_filing_years
from cadrumo.domain.calculations.registry.tests.snapshot_support import (
    build_snapshot_for_validated_modelo,
    fixture_authority,
)

from ..compiler.authority import compiled_bundled_authority
from ..compiler.validator import RegistryValidator
from .profile_schema_support import load_user_profile_schema

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

__all__ = [
    "EXTRA_LEGAL_ID",
    "EXTRA_SOURCE_ID",
    "FIXTURE_EDITION_YEAR",
    "NUMERIC_CASILLA_01",
    "NUMERIC_CASILLA_02",
    "PARITY_SOURCE_ID",
    "PRIOR_REVISION_ID",
    "REFERENCE_LEGAL_ID",
    "REFERENCE_SOURCE_ID",
    "SEGMENTED_ECPN_CASILLA",
    "SEGMENTED_LIQUIDACION_CASILLA",
    "SEGMENTED_TARGET_CASILLA",
    "ExportFieldDefinition",
    "ExportRecordDefinition",
    "ExtractionTargetDefinition",
    "FormulaExpression",
    "RegistryValidationError",
    "ValidatedRegistryAuthority",
    "ValidationError",
    "assert_extra_catalogue_ids_resolve",
    "build_minimal_snapshot",
    "build_snapshot_with_missing_legal",
    "build_snapshot_with_missing_source",
    "catalogues_with_executable_parity_source",
    "check_all_id_references",
    "completeness_manifest",
    "freeze_toml",
    "logging",
    "minimal_application_link",
    "minimal_casilla",
    "minimal_catalogues",
    "minimal_legal_ref",
    "minimal_modelo",
    "minimal_revision",
    "minimal_source_ref",
    "minimal_workbook_ref",
    "modelo_validation_failures",
    "segmented_casilla",
    "single_segment_casilla",
    "snapshot_for_revision",
    "supported_filing_year",
]

PRIOR_REVISION_ID = "test-prior-revision"

FIXTURE_EDITION_YEAR = filing_year_envelope().floor + 2
"""The exercise the fixture revision opens in: two above the floor, so a supported predecessor sits below it."""

PRIOR_EDITION_YEAR = FIXTURE_EDITION_YEAR - 1
"""The exercise of the closed edition ``_prior_edition`` derives."""
EXTRA_LEGAL_ID = "ley-35-2006:art-9998"
EXTRA_SOURCE_ID = "aeat-extra-source"
PARITY_SOURCE_ID = "aeat-open-parity-source"
NUMERIC_CASILLA_01: CasillaId = validated_casilla_id("01", surface="NUMERIC_CASILLA_01")
NUMERIC_CASILLA_02: CasillaId = validated_casilla_id("02", surface="NUMERIC_CASILLA_02")
SEGMENTED_LIQUIDACION_CASILLA: CasillaId = validated_casilla_id(
    "DP200014:00562", surface="SEGMENTED_LIQUIDACION_CASILLA"
)
SEGMENTED_ECPN_CASILLA: CasillaId = validated_casilla_id("DP200032:00562", surface="SEGMENTED_ECPN_CASILLA")
SEGMENTED_TARGET_CASILLA: CasillaId = validated_casilla_id("DP200014:00999", surface="SEGMENTED_TARGET_CASILLA")


def _snapshot_for_revision(
    modelo: ModeloDefinition,
    catalogues: RegistryCatalogues,
    revision: ModeloRevision,
) -> RegistrySnapshot:
    """Build a minimal snapshot for a given revision without running integrity checks."""

    filing_year = supported_filing_year(revision, catalogues)
    assert filing_year is not None, f"revision {revision.id!r} lies wholly below the supported floor"
    period = revision.period_selector.periods_for_year(filing_year)[0]
    # APPLICABILITY grade, not the FILING default. These fixtures exist to
    # exercise REFERENTIAL integrity -- dangling ids, bound casillas with no
    # binding definition -- and carry no export layout, so a filing-grade
    # snapshot refuses on the missing filing capability before any reference is
    # ever checked. The integrity checks themselves are grade-independent.
    return build_snapshot_for_validated_modelo(
        modelo,
        catalogues,
        filing_year=filing_year,
        period=period,
        authority=fixture_authority(modelo, catalogues),
        revision_id=revision.id,
        grade=RegistryAuthorityGrade.APPLICABILITY,
    )


def supported_filing_year(revision: ModeloRevision, catalogues: RegistryCatalogues) -> int | None:
    """Return the revision's first filing year the registry supports, or ``None``.

    A revision whose whole span lies below the supported floor is a stored
    historical baseline: it can be hydrated but never selected for a snapshot.
    """
    selector = revision.period_selector
    first_year = selector.years[0] if selector.years else selector.year_from
    assert first_year is not None
    support = catalogues.supported_filing_years
    if support is None or first_year >= support.floor:
        return first_year
    if selector.years:
        return next((year for year in selector.years if year >= support.floor), None)
    if selector.year_to is not None and selector.year_to < support.floor:
        return None
    return support.floor


_REFERENCE_LEGAL_ID = "ley-35-2006:art-1"

_REFERENCE_SOURCE_ID = "aeat-dr-130-2019-v12"
_REFERENCE_WORKBOOK_SOURCE_ID = "aeat-dr-130-2019-v12-layout"
_DEFAULT_MINIMAL_CASILLA_ID: CasillaId = validated_casilla_id("01", surface="_DEFAULT_MINIMAL_CASILLA_ID")
_SINGLE_SEGMENT_CASILLA_ID: CasillaId = validated_casilla_id("00592", surface="_SINGLE_SEGMENT_CASILLA_ID")


def _minimal_legal_ref() -> LegalReference:
    return LegalReference(
        id=_REFERENCE_LEGAL_ID,
        evidence_tier=EvidenceTier.LEGAL_AUTHORITY,
        authority="boe",
        kind="ley",
        corpus_ref="boe/lirpf#art-1",
        document_id="BOE-A-2006-20764",
        permalink="https://www.boe.es/buscar/act.php?id=BOE-A-2006-20764",
        effective_from=date(FIXTURE_EDITION_YEAR - 18, 11, 30),
        review_status="operator_reviewed",
        reviewed_at=date(filing_year_envelope().horizon, 7, 1),
        reviewed_by="codex test fixture",
        required_text=("art-1",),
    )


def _minimal_source_ref() -> SourceReference:
    return SourceReference(
        id=_REFERENCE_SOURCE_ID,
        evidence_tier="official_source_guidance",
        authority="aeat",
        kind="instructions",
        corpus_path="registry/aeat/sources/aeat-dr-130-2019-v12.pdf",
        sha256="a" * 64,
        bytes=1024,
        retrieved_at=date(FIXTURE_EDITION_YEAR, 1, 1),
        source_url=f"{Settings.external_constants().aeat.domains.legacy_www}/",
        review_status="pending_review",
    )


def _minimal_workbook_source_ref() -> SourceReference:
    return _minimal_source_ref().model_copy(
        update={
            "id": _REFERENCE_WORKBOOK_SOURCE_ID,
            "evidence_tier": "layout_authority",
            "kind": "record_design",
            "corpus_path": "registry/aeat/sources/aeat-dr-130-2019-v12.xls",
        },
    )


def _minimal_source_refs() -> dict[str, SourceReference]:
    return {
        _REFERENCE_SOURCE_ID: _minimal_source_ref(),
        _REFERENCE_WORKBOOK_SOURCE_ID: _minimal_workbook_source_ref(),
    }


# The facts every registered cross-domain snapshot check reads for any modelo,
# so a minimal snapshot is checked under its own authority exactly as the
# compiled registry declares them.
_CROSS_DOMAIN_CHECK_FACT_IDS = ("modelo-role-routing", "m130-retenciones-output-routing")


def _cross_domain_check_catalogues() -> RegistryCatalogues:
    """Those facts, with the legal and source references they cite, from the compiled registry."""
    compiled = compiled_bundled_authority().catalogues
    facts = {fact_id: compiled.facts.facts[fact_id] for fact_id in _CROSS_DOMAIN_CHECK_FACT_IDS}
    cited = _cited_reference_ids([fact.model_dump(mode="json") for fact in facts.values()])
    return RegistryCatalogues(
        legal={ref: compiled.legal[ref] for ref in cited["legal_refs"]},
        sources={ref: compiled.sources[ref] for ref in cited["source_refs"]},
        facts=GovernedFactCatalogue(facts=facts),
    )


def _cited_reference_ids(payload: object) -> dict[str, set[str]]:
    cited: dict[str, set[str]] = {"legal_refs": set(), "source_refs": set()}
    pending = [payload]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            for key, value in item.items():
                if key in cited and isinstance(value, list):
                    cited[key].update(str(ref) for ref in value)
                else:
                    pending.append(value)
        elif isinstance(item, list):
            pending.extend(item)
    return cited


def _minimal_catalogues() -> RegistryCatalogues:
    checks = _cross_domain_check_catalogues()
    return RegistryCatalogues(
        legal={**checks.legal, _REFERENCE_LEGAL_ID: _minimal_legal_ref()},
        sources={**checks.sources, **_minimal_source_refs()},
        facts=checks.facts,
        # The published registry-wide declaration, so fixtures follow its span.
        supported_filing_years=published_supported_filing_years(),
    )


def _minimal_casilla(casilla_id: CasillaId = _DEFAULT_MINIMAL_CASILLA_ID) -> CasillaDefinition:
    return CasillaDefinition(
        id=casilla_id,
        number=casilla_id,
        localization_keys=("test.schema.casilla.label",),
        section=("test",),
        input_kind=InputKind.MANUAL,
        legal_refs=(_REFERENCE_LEGAL_ID,),
        source_refs=(_REFERENCE_SOURCE_ID,),
    )


def _minimal_workbook_ref(source_ref: str = _REFERENCE_WORKBOOK_SOURCE_ID) -> WorkbookParityReference:
    from cadrumo.domain.calculations.registry.schema_verification import WorkbookParityReference

    return WorkbookParityReference(
        id="wp.test",
        workbook_source=source_ref,
        fixture_id="test",
        formula_coverage="static_layout",
        runner_required=False,
        tolerance=Decimal("0"),
        legal_refs=(_REFERENCE_LEGAL_ID,),
        source_refs=(source_ref,),
    )


def _minimal_application_link(
    surface: Literal[
        "calculation",
        "filing",
        "review",
        "approval",
        "reconciliation",
        "export",
        "deadline",
        "portal",
        "extractor",
        "workflow",
        "communication",
        "payer_delivery",
    ] = "filing",
) -> ApplicationLinkDefinition:
    return ApplicationLinkDefinition(
        id="al.test",
        surface=surface,
        consumer="test",
        requires_snapshot=True,
        legal_refs=(_REFERENCE_LEGAL_ID,),
        source_refs=(_REFERENCE_SOURCE_ID,),
    )


def _minimal_revision(
    *,
    casillas: tuple[CasillaDefinition, ...] = (),
    extra_workbook_ref: WorkbookParityReference | None = None,
    application_links: tuple[ApplicationLinkDefinition, ...] | None = None,
    formulas: tuple[FormulaDefinition, ...] = (),
    parameters: tuple[ParameterDefinition, ...] = (),
    bindings: tuple[BindingDefinition, ...] = (),
    extraction_profiles: tuple[ExtractionProfileDefinition, ...] = (),
    live_cross_references: tuple[LiveCrossReferenceDecision, ...] = (),
    verification_expectations: tuple[VerificationExpectationDefinition, ...] = (),
    constructs: tuple[ConstructDefinition, ...] = (),
    dependency_classifications: tuple[DependencyClassificationDefinition, ...] = (),
    export_layouts: tuple[ExportLayoutDefinition, ...] = (),
    deadline_windows: tuple[DeadlineWindowDefinition, ...] = (),
) -> ModeloRevision:
    from cadrumo.domain.calculations.registry.schema_references import PeriodSelector

    workbook_ref = extra_workbook_ref or _minimal_workbook_ref()
    casillas = casillas or (_minimal_casilla(),)
    app_links = application_links if application_links is not None else (_minimal_application_link("filing"),)
    return ModeloRevision(
        id="test-revision",
        # These fixtures exercise REFERENTIAL integrity -- dangling casilla refs,
        # bound casillas with no binding. Without a review stamp the revision
        # defaults to pending_review, and a filing-grade snapshot refuses on that
        # first, so the assertions the tests exist for never run.
        review_status="agent_reviewed",
        reviewed_by="codex test fixture",
        reviewed_at=date(filing_year_envelope().horizon, 7, 1),
        # Same reasoning one rung further: an undeclared authority_grade is itself
        # a refusal now, and it lands before the referential assertions too. These
        # fixtures are built to carry casilla and binding REFERENCES, not to
        # compute amounts or back a filing, so applicability is the rung they are
        # intended to support rather than a reading of what they contain.
        authority_grade="applicability",
        localization_key="test.schema.revision.test-revision.label",
        valid_from=date(FIXTURE_EDITION_YEAR, 1, 1),
        period_selector=PeriodSelector(year_from=FIXTURE_EDITION_YEAR, periods=("0A",)),
        legal_refs=(_REFERENCE_LEGAL_ID,),
        source_refs=(_REFERENCE_SOURCE_ID,),
        orden_aplicabilidad=(_REFERENCE_LEGAL_ID,),
        casillas=casillas,
        workbook_parity_refs=(workbook_ref,),
        application_links=app_links,
        formulas=formulas,
        parameters=parameters,
        bindings=bindings,
        extraction_profiles=extraction_profiles,
        live_cross_references=live_cross_references,
        verification_expectations=verification_expectations,
        constructs=constructs,
        dependency_classifications=dependency_classifications,
        export_layouts=export_layouts,
        deadline_windows=deadline_windows,
    )


def _prior_edition(revision: ModeloRevision) -> ModeloRevision:
    """Return a closed edition before ``revision``, for fixtures that name a continuity endpoint."""
    from cadrumo.domain.calculations.registry.schema_references import PeriodSelector

    return revision.model_copy(
        update={
            "id": PRIOR_REVISION_ID,
            "localization_key": f"test.schema.revision.{PRIOR_REVISION_ID}.label",
            "valid_from": date(PRIOR_EDITION_YEAR, 1, 1),
            "valid_to": date(PRIOR_EDITION_YEAR, 12, 31),
            "period_selector": PeriodSelector(
                year_from=PRIOR_EDITION_YEAR, year_to=PRIOR_EDITION_YEAR, periods=("0A",)
            ),
            "casilla_continuidad_evolutions": (),
        },
    )


def _minimal_modelo(revision: ModeloRevision) -> ModeloDefinition:
    revisions = {"test-revision": revision}
    # An edition that records a continuity evolution names its predecessor, so
    # the modelo declares that predecessor as well.
    if revision.casilla_continuidad_evolutions:
        revisions = {PRIOR_REVISION_ID: _prior_edition(revision), **revisions}
    return ModeloDefinition(
        id="130",
        title_localization_key="test.schema.modelo.130.title",
        official_name_localization_key="test.schema.modelo.130.official_name",
        tax_domain=TaxDomain("iva"),
        cadence="annual",
        jurisdiction="ES-AEAT",
        output_sensitivity=SensitivityClass.FINANCIAL,
        legal_refs=(_REFERENCE_LEGAL_ID,),
        source_refs=(_REFERENCE_SOURCE_ID,),
        revisions=revisions,
    )


def _build_minimal_snapshot(revision: ModeloRevision) -> RegistrySnapshot:
    catalogues = _minimal_catalogues()
    modelo = _minimal_modelo(revision)
    return _snapshot_for_revision(modelo, catalogues, revision)


def _build_snapshot_with_missing_legal(revision: ModeloRevision, missing_legal_id: str) -> RegistrySnapshot:
    """Build a snapshot whose `legal` map omits a ref that the revision content references.

    This is the only way to surface a `_check_all_id_references` failure for legal_refs
    fields: the ref must be in the revision content but absent from the snapshot.legal map.
    We patch the snapshot object using model_copy after normal construction.
    """
    # First build a snapshot where the bad ID is in the catalogue so construction succeeds.
    extra_legal = _minimal_legal_ref().model_copy(update={"id": missing_legal_id})
    catalogues = _minimal_catalogues()
    augmented_catalogues = catalogues.model_copy(update={"legal": {**catalogues.legal, missing_legal_id: extra_legal}})
    modelo = _minimal_modelo(revision)
    snapshot = _snapshot_for_revision(modelo, augmented_catalogues, revision)
    # Now remove the ref from the snapshot's legal map to simulate the gap.
    patched_legal = {k: v for k, v in snapshot.legal.items() if k != missing_legal_id}
    return snapshot.model_copy(update={"legal": patched_legal})


def _build_snapshot_with_missing_source(revision: ModeloRevision, missing_source_id: str) -> RegistrySnapshot:
    """Build a snapshot whose `sources` map omits a ref that the revision content references."""
    extra_source = _minimal_source_ref().model_copy(update={"id": missing_source_id})
    catalogues = _minimal_catalogues()
    augmented_catalogues = catalogues.model_copy(
        update={"sources": {**catalogues.sources, missing_source_id: extra_source}}
    )
    modelo = _minimal_modelo(revision)
    snapshot = _snapshot_for_revision(modelo, augmented_catalogues, revision)
    patched_sources = {k: v for k, v in snapshot.sources.items() if k != missing_source_id}
    return snapshot.model_copy(update={"sources": patched_sources})


def _segmented_casilla(
    casilla_id: CasillaId,
    number: str,
    segmento: str | None,
) -> CasillaDefinition:
    """A minimal manual casilla with an explicit number and segmento."""
    return CasillaDefinition(
        id=casilla_id,
        number=number,
        segmento=segmento,
        localization_keys=("test.schema.casilla.label",),
        section=("test",),
        input_kind=InputKind.MANUAL,
        legal_refs=(_REFERENCE_LEGAL_ID,),
        source_refs=(_REFERENCE_SOURCE_ID,),
    )


def _single_segment_casilla() -> CasillaDefinition:
    """A real single-segment casilla, the shape every existing modelo authors."""
    return CasillaDefinition(
        id=_SINGLE_SEGMENT_CASILLA_ID,
        number="00592",
        localization_keys=("test.schema.casilla.label",),
        section=("liquidacion",),
        data_type="money",
        legal_refs=("ley-58-2003:art-29",),
        source_refs=("aeat-manual-modelo",),
    )


def _completeness_manifest(
    casillas: tuple[CalculationCompletenessCasilla, ...],
) -> CalculationCompletenessManifest:
    """A minimal calculation-completeness manifest grounded on the dummy catalogues."""
    return CalculationCompletenessManifest(
        source_ref=_REFERENCE_SOURCE_ID,
        casillas=casillas,
        legal_refs=(_REFERENCE_LEGAL_ID,),
        source_refs=(_REFERENCE_SOURCE_ID,),
    )


REFERENCE_LEGAL_ID = _REFERENCE_LEGAL_ID
REFERENCE_SOURCE_ID = _REFERENCE_SOURCE_ID
build_minimal_snapshot = _build_minimal_snapshot
build_snapshot_with_missing_legal = _build_snapshot_with_missing_legal
build_snapshot_with_missing_source = _build_snapshot_with_missing_source
completeness_manifest = _completeness_manifest
minimal_application_link = _minimal_application_link
minimal_casilla = _minimal_casilla
minimal_catalogues = _minimal_catalogues
minimal_legal_ref = _minimal_legal_ref
minimal_modelo = _minimal_modelo
minimal_revision = _minimal_revision
minimal_source_ref = _minimal_source_ref
minimal_workbook_ref = _minimal_workbook_ref
segmented_casilla = _segmented_casilla
single_segment_casilla = _single_segment_casilla
snapshot_for_revision = _snapshot_for_revision


def modelo_validation_failures(modelo: ModeloDefinition, *, authority: GovernedFactSource) -> list[str]:
    try:
        RegistryValidator(minimal_catalogues(), user_profile_schema=load_user_profile_schema()).validate_modelo(
            modelo, authority=authority
        )
    except RegistryValidationError as exc:
        return str(exc).splitlines()
    return []


def catalogues_with_executable_parity_source() -> RegistryCatalogues:
    parity_source = minimal_source_ref().model_copy(
        update={
            "id": PARITY_SOURCE_ID,
            "evidence_tier": "executable_parity_evidence",
        },
    )
    catalogues = minimal_catalogues()
    return catalogues.model_copy(
        update={"legal": catalogues.legal, "sources": {**catalogues.sources, PARITY_SOURCE_ID: parity_source}}
    )


def assert_extra_catalogue_ids_resolve(revision: ModeloRevision) -> None:
    """A snapshot over catalogues that add one legal and one source id resolves every id the revision cites."""
    catalogues = minimal_catalogues()
    catalogues = catalogues.model_copy(
        update={
            "legal": {
                **catalogues.legal,
                EXTRA_LEGAL_ID: minimal_legal_ref().model_copy(update={"id": EXTRA_LEGAL_ID}),
            },
            "sources": {
                **catalogues.sources,
                EXTRA_SOURCE_ID: minimal_source_ref().model_copy(update={"id": EXTRA_SOURCE_ID}),
            },
        }
    )

    modelo = minimal_modelo(revision)
    snapshot = snapshot_for_revision(modelo, catalogues, revision)

    assert EXTRA_LEGAL_ID in snapshot.legal
    assert EXTRA_SOURCE_ID in snapshot.sources
    check_all_id_references(snapshot, authority=fixture_authority(modelo, catalogues))
