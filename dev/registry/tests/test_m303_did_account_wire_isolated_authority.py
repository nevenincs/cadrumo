"""Isolated M303 DID account-wire proof against the official 2026 design."""

from __future__ import annotations

from datetime import UTC, datetime
from datetime import date as _prov_date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

import pytest

from cadrumo.application.aggregation.m303_arrivals import M303ProrrataTransitionArrival, M303SupplierRegimeArrival
from cadrumo.application.calculations.m303_regimen_simplificado import calculate_m303_regimen_simplificado_result
from cadrumo.application.filing.export import export_draft, render_filing_envelope, render_filing_layout
from cadrumo.application.filing.export_envelope import FilingEnvelopeRenderRequest
from cadrumo.application.filing.export_producer import filing_producer_values
from cadrumo.application.filing.producer_snapshot import (
    FilingElectionFacts,
    FilingProducerSnapshot,
    FilingProducerSnapshotError,
    M303FilingFacts,
    PresenterIdentity,
    TaxpayerIdentityFacts,
    build_filing_producer_snapshot,
)
from cadrumo.application.filing.runtime import RegistrySchemaAccessor, collection_from_snapshot, subview_from_snapshot
from cadrumo.core.filing_projection_ref import (
    M303RegimenSimplificadoActivityField,
    M303RegimenSimplificadoActivityProjectionRef,
    M303RegimenSimplificadoCohort,
    M303RegimenSimplificadoFact,
)
from cadrumo.core.modelo import Modelo
from cadrumo.core.payment_election import PaymentElection
from cadrumo.core.period import Period
from cadrumo.core.prior_domiciliation_election import PriorDomiciliationElection
from cadrumo.core.refund_election import RefundElection
from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.core.result_disposition import ResultDisposition
from cadrumo.domain.bienes_inversion.register import BienesInversionIvaRegister, RegistroRegularizacionResult
from cadrumo.domain.bienes_inversion.regularizacion_parameters import (
    BienesInversionParameterProvenance,
    BienesInversionRegularizacionParameters,
)
from cadrumo.domain.calculations.export_field_kind import CasillaFieldKind
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo.domain.calculations.registry.m303_orden_resolution import resolve_m303_regimen_simplificado_snapshot
from cadrumo.domain.calculations.registry.m303_schema_vocabulary import (
    m303_regime_composition_simplified_scope,
)
from cadrumo.domain.calculations.registry.schema import RegistrySnapshot
from cadrumo.domain.calculations.registry.schema_base import CasillaDataType, ThresholdComparison
from cadrumo.domain.calculations.registry.schema_exports import (
    ExportFieldDefinition,
    ExportLayoutDefinition,
    ExportRecordDefinition,
    FilingEnvelopeDefinition,
    FilingEnvelopePrefixFieldDeclaration,
    FilingEnvelopePrefixRole,
)
from cadrumo.domain.calculations.registry.schema_references import RegistrySnapshotRef
from cadrumo.domain.calculations.registry.tests.authored_editions import open_ended_revision
from cadrumo.domain.calculations.registry.tests.snapshot_support import build_snapshot
from cadrumo.domain.deadlines.models import (
    ChargeAccount,
    IVARegime,
    M303RegimeComposition,
    M303TaxTerritory,
    RefundAccount,
    TaxpayerProfile,
)
from cadrumo.domain.filing.errors import FilingExportValidationError
from cadrumo.domain.filing.schema import ModeloDraft
from cadrumo.domain.filing.software_identity import AeatProductSoftwareEvidence, AeatProductSoftwareIdentity
from cadrumo.domain.filing_evidence import FilingEvidenceReference
from cadrumo.domain.iva.regimen_simplificado_rows import (
    ActividadNoAgricolaSimplificado,
    EntradaModuloSimplificado,
    HechoActividadSimplificado,
    M303RegimenSimplificadoScopeDecision,
    RegimenSimplificadoFilingRows,
)
from cadrumo.domain.modelos.calculation_revision_m303_evidence import M303Exonerado390FilingEvidence
from cadrumo.domain.modelos.calculation_revision_m303_handoff import M303RegimenSimplificadoFilingEvidence
from cadrumo.domain.prorrata_register.register import ProrrataRegister
from cadrumo.domain.submission.models import ModeloDraftStatus
from dev.registry.compiler.authority import compiled_bundled_authority
from dev.registry.compiler.loader import load_modelo_directory
from dev.registry.compiler.record_design import extract_record_design

# The open-ended Modelo 303 design edition this proof is pinned to, and the exercise it opens.
_OPEN_ENDED = open_ended_revision("303")
_YEAR = _OPEN_ENDED.valid_from.year

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("governed_fact_scope")]


#: Provenance stamped onto directly-constructed projections in this module. A
#: result must name the registry declaration its figures came from; these tests
#: build results by hand rather than by projection, so they state it explicitly.
_PROVENANCE = BienesInversionParameterProvenance(
    modelo_id="303",
    revision_id=str(_OPEN_ENDED.id),
    parameter_ids=(
        "m303-bien-inversion-ventana-anos-mueble",
        "m303-bien-inversion-ventana-anos-inmueble",
        "m303-bien-inversion-divisor-mueble",
        "m303-bien-inversion-divisor-inmueble",
        "m303-bien-inversion-regularizacion-umbral-puntos",
    ),
    resolved_on=_prov_date(_YEAR, 6, 1),
)


#: The resolved bundle the regularisation result above was produced under. The
#: oracle compares the result's carried provenance against this, so the two must
#: name the same declaration.
_PARAMS = BienesInversionRegularizacionParameters(
    ventana_anos_mueble=4,
    ventana_anos_inmueble=9,
    divisor_mueble=Decimal("5"),
    divisor_inmueble=Decimal("10"),
    umbral_puntos=Decimal("10"),
    umbral_comparison=ThresholdComparison.EXCLUSIVE,
    provenance=_PROVENANCE,
)


def _params_for(year: int) -> BienesInversionRegularizacionParameters:
    """The bundle, resolved for ``year``.

    The projection refuses a bundle resolved for a different filing year, so a
    fixture cannot pin one year and be applied to another.
    """
    return _PARAMS.model_copy(
        update={"provenance": _PARAMS.provenance.model_copy(update={"resolved_on": _prov_date(year, 12, 31)})}
    )


_SOURCE_REF = f"aeat-dr-303-{_YEAR}"
_SOURCE_SHA256 = "0be8b156da2250c6b11f6253e0165221ed2e549ec4c65a562021bec6b9b8489b"
_REVISION_ID = str(_OPEN_ENDED.id)
_TAXPAYER_TAX_ID = "12345678Z"
_REFUND_IBAN = "GB82WEST12345698765432"
_CHARGE_IBAN = "ES9121000418450200051332"
_REFUND_ACCOUNT = RefundAccount(
    iban=_REFUND_IBAN,
    swift_bic="DEUTDEFF",
    bank_name="Refund Bank",
    bank_address="Refund Street 1",
    bank_city="Berlin",
    bank_country_code="DE",
)
_CHARGE_ACCOUNT = ChargeAccount(iban=_CHARGE_IBAN)
_LEGAL_REFS = (
    '"ley-37-1992:art-88", "ley-37-1992:art-90", "ley-37-1992:art-91", '
    '"ley-37-1992:art-92", "rd-1624-1992:art-71", "orden-eha-3786-2008:art-1"'
)

#: ``ordinal`` is the PRINTED label the official design carries, preserved
#: verbatim as text rather than parsed into an arithmetic value.
_OFFICIAL_DID_ROWS = (
    ("1", 1, 2, "An", 'Constante "<T"'),
    ("2", 3, 3, "Num", 'Constante "303"'),
    ("3", 6, 5, "An", 'Constante "DID00"'),
    ("4", 11, 1, "An", 'Constante ">"'),
    ("5", 12, 11, "An", "Nota 3"),
    ("6", 23, 34, "An", "Nota 3"),
    ("7", 57, 70, "An", None),
    ("8", 127, 35, "An", None),
    ("9", 162, 30, "An", None),
    ("10", 192, 2, "An", None),
    ("11", 194, 1, "Num", '"0", "1", "2", "3" Nota 2, Nota 3'),
    ("12", 195, 617, "An", None),
    ("13", 812, 12, "An", 'Constante "</T303DID00>"'),
)

_DP30300_PREFIX_LENGTHS = (2, 3, 1, 4, 2, 5, 5, 70, 4, 4, 9, 213, 6)


def _required_iae_epigrafe(value: str | None) -> str:
    if value is None:
        raise AssertionError("non-agricultural activity must declare an IAE epigrafe")
    return value


def _test_snapshot(*, modelo, revision) -> RegistrySnapshot:
    """Materialize a test-owned synthetic revision against the real source catalogue.

    Only :func:`_load_isolated_did_layout` uses this: its ``export_layouts``
    fragment is hand-authored and IS the thing under test, and the canonical
    ``build_snapshot`` unconditionally overwrites ``export_layouts`` via
    ``derive_export_layouts_from_bindings``, which would destroy it. A real
    bundled revision has no such conflict and goes through ``build_snapshot``
    directly (see ``_m303_2026_snapshot``).
    """
    authority = compiled_bundled_authority()
    catalogues = authority.catalogues
    return RegistrySnapshot(
        modelo=modelo,
        revision=revision,
        filing_period=Period.from_year_and_code(_YEAR, "1T"),
        filing_year=_YEAR,
        period="1T",
        legal=catalogues.legal,
        sources=catalogues.sources,
        extraction_profiles={},
        live_cross_references={},
        workbook_parity_refs={},
        verification_expectations={},
        application_links={},
        deadline_windows={},
        filing_schedules={},
        constructs={},
        dependency_classifications={},
        convenio=catalogues.convenio,
        supplementary_ordenes=catalogues.supplementary_ordenes,
    )


def _field_toml(
    *,
    field_id: str,
    offset: int,
    length: int,
    kind: str,
    data_type: str,
    required: bool,
    padding: str,
    justification: str,
    payload: str = "",
) -> str:
    return f'''\
[[revisions."{_REVISION_ID}".export_layouts.records.fields]]
id = "{field_id}"
offset = {offset}
length = {length}
kind = "{kind}"
{payload}data_type = "{data_type}"
required = {str(required).lower()}
padding = "{padding}"
justification = "{justification}"
signed = false
legal_refs = [{_LEGAL_REFS}]
source_refs = ["{_SOURCE_REF}"]
'''


def _did_layout_toml() -> str:
    return f'''\
[[revisions."{_REVISION_ID}".export_layouts]]
id = "test-owned-m303-did-{_YEAR}"
format = "fixed_width"
legal_refs = [{_LEGAL_REFS}]
source_refs = ["{_SOURCE_REF}"]

[[revisions."{_REVISION_ID}".export_layouts.records]]
id = "test-owned-m303-page-did"
record_type = "domiciliacion"
order = 1
encoding = "iso-8859-1"
line_ending = "none"
required = true

{
        _field_toml(
            field_id="did-open",
            offset=1,
            length=2,
            kind="literal",
            payload='literal = "<T"\n',
            data_type="text",
            required=True,
            padding="none",
            justification="none",
        )
    }
{
        _field_toml(
            field_id="did-modelo",
            offset=3,
            length=3,
            kind="literal",
            payload='literal = "303"\n',
            data_type="text",
            required=True,
            padding="none",
            justification="none",
        )
    }
{
        _field_toml(
            field_id="did-page",
            offset=6,
            length=5,
            kind="literal",
            payload='literal = "DID00"\n',
            data_type="text",
            required=True,
            padding="none",
            justification="none",
        )
    }
{
        _field_toml(
            field_id="did-tag-close",
            offset=11,
            length=1,
            kind="literal",
            payload='literal = ">"\n',
            data_type="text",
            required=True,
            padding="none",
            justification="none",
        )
    }
{
        _field_toml(
            field_id="did-swift-bic",
            offset=12,
            length=11,
            kind="header",
            payload='producer_key = "selected_account.swift_bic"\n',
            data_type="text",
            required=False,
            padding="right_space",
            justification="left",
        )
    }
{
        _field_toml(
            field_id="did-iban",
            offset=23,
            length=34,
            kind="header",
            payload='producer_key = "selected_account.iban"\n',
            data_type="text",
            required=True,
            padding="right_space",
            justification="left",
        )
    }
{
        _field_toml(
            field_id="did-bank-name",
            offset=57,
            length=70,
            kind="header",
            payload='producer_key = "selected_account.bank_name"\n',
            data_type="text",
            required=False,
            padding="right_space",
            justification="left",
        )
    }
{
        _field_toml(
            field_id="did-bank-address",
            offset=127,
            length=35,
            kind="header",
            payload='producer_key = "selected_account.bank_address"\n',
            data_type="text",
            required=False,
            padding="right_space",
            justification="left",
        )
    }
{
        _field_toml(
            field_id="did-bank-city",
            offset=162,
            length=30,
            kind="header",
            payload='producer_key = "selected_account.bank_city"\n',
            data_type="text",
            required=False,
            padding="right_space",
            justification="left",
        )
    }
{
        _field_toml(
            field_id="did-bank-country",
            offset=192,
            length=2,
            kind="header",
            payload='producer_key = "selected_account.bank_country_code"\n',
            data_type="text",
            required=False,
            padding="right_space",
            justification="left",
        )
    }
{
        _field_toml(
            field_id="did-sepa",
            offset=194,
            length=1,
            kind="computed",
            payload='computed_key = "sepa_marca"\n',
            data_type="text",
            required=False,
            padding="left_zero",
            justification="right",
        )
    }
{
        _field_toml(
            field_id="did-reserved",
            offset=195,
            length=617,
            kind="filler",
            data_type="text",
            required=False,
            padding="right_space",
            justification="left",
        )
    }
{
        _field_toml(
            field_id="did-close",
            offset=812,
            length=12,
            kind="literal",
            payload='literal = "</T303DID00>"\n',
            data_type="text",
            required=True,
            padding="none",
            justification="none",
        )
    }
'''


def _load_isolated_did_layout(tmp_path: Path) -> tuple[RegistrySnapshot, ExportLayoutDefinition]:
    source = compiled_bundled_authority().catalogues.sources[_SOURCE_REF]
    assert source.sha256 == _SOURCE_SHA256
    parsed = extract_record_design(bundled_path() / source.corpus_path).accept_partial()
    did = next(sheet for sheet in parsed if sheet.name == "DP303DID")
    assert did.total_positions == 823
    assert (
        tuple((field.ordinal, field.offset, field.length, field.type_code, field.content) for field in did.fields)
        == _OFFICIAL_DID_ROWS
    )

    modelo_dir = tmp_path / "registry" / "aeat" / "modelos" / "303"
    revision_dir = modelo_dir / "revisions" / _REVISION_ID
    export_layouts_dir = revision_dir / "export_layouts"
    export_layouts_dir.mkdir(parents=True)
    (modelo_dir / "manifest.toml").write_text(
        f'''\
[modelo]
id = "303"
tax_domain = "iva"
cadence = "quarterly"
jurisdiction = "ES-AEAT"
legal_refs = ["rd-1624-1992:art-71", "orden-eha-3786-2008:art-1"]
source_refs = ["{_SOURCE_REF}"]
''',
        encoding="utf-8",
        newline="\n",
    )
    (revision_dir / "revision.toml").write_text(
        f'''\
[revisions."{_REVISION_ID}"]
valid_from = {_YEAR}-01-01
period_selector = {{ years = [{_YEAR}], periods = ["1T"] }}
legal_refs = ["rd-1624-1992:art-71", "orden-eha-3786-2008:art-1"]
orden_aplicabilidad = ["orden-eha-3786-2008:art-1"]
source_refs = ["{_SOURCE_REF}"]
''',
        encoding="utf-8",
        newline="\n",
    )
    (export_layouts_dir / "0001-did.toml").write_text(_did_layout_toml(), encoding="utf-8", newline="\n")

    modelo = load_modelo_directory(modelo_dir)
    revision = modelo.revisions[_REVISION_ID]
    layout = revision.export_layouts[0]
    record = layout.records[0]
    assert record.encoding == "iso-8859-1"
    assert record.line_ending == "none"
    assert tuple((field.offset, field.length) for field in record.fields) == tuple(
        (offset, length) for _ordinal, offset, length, _type_code, _content in _OFFICIAL_DID_ROWS
    )
    # The renderer refuses a layout the selected snapshot does not own.  Build
    # that snapshot from the test-owned validated revision plus the real bundled
    # source catalogue, avoiding the unrelated filing-grade legal-review gate.
    return _test_snapshot(modelo=modelo, revision=revision), layout


def _m303_2026_snapshot() -> RegistrySnapshot:
    """Build the real 2026 revision through the canonical snapshot builder.

    ``build_snapshot`` defaults ``require_operator_review=False``, so the
    unrelated filing-grade legal-review gate ``build_validated_snapshot``
    hardcodes never engages here.
    """
    authority = compiled_bundled_authority()
    modelo = authority.modelo("303")
    return build_snapshot(
        modelo,
        authority.catalogues,
        source_root=bundled_path(),
        filing_year=_YEAR,
        period="1T",
    )


#: Modelo 303 prints the shared envelope grammar in its thirteen-row spelling:
#: every role except the composed opening tag, which is the ALTERNATIVE spelling
#: of the six rows this design prints separately.
_M303_PREFIX_ROLES: tuple[FilingEnvelopePrefixRole, ...] = (
    FilingEnvelopePrefixRole.OPENING_TAG,
    FilingEnvelopePrefixRole.MODELO,
    FilingEnvelopePrefixRole.DISCRIMINANT,
    FilingEnvelopePrefixRole.FILING_YEAR,
    FilingEnvelopePrefixRole.PERIOD,
    FilingEnvelopePrefixRole.RECORD_TYPE,
    FilingEnvelopePrefixRole.AUX_OPENING_TAG,
    FilingEnvelopePrefixRole.PRE_PROGRAM_FILLER,
    FilingEnvelopePrefixRole.PROGRAM_IDENTIFIER,
    FilingEnvelopePrefixRole.BETWEEN_IDENTITIES_FILLER,
    FilingEnvelopePrefixRole.DEVELOPER_TAX_ID,
    FilingEnvelopePrefixRole.POST_DEVELOPER_FILLER,
    FilingEnvelopePrefixRole.AUX_CLOSING_TAG,
)


def _filing_envelope_layout(
    snapshot: RegistrySnapshot,
    layout: ExportLayoutDefinition,
) -> tuple[RegistrySnapshot, ExportLayoutDefinition]:
    """Attach only the reviewed static DP30300 grammar to the test-owned layout."""
    envelope = FilingEnvelopeDefinition(
        source_ref=_SOURCE_REF,
        source_sha256=_SOURCE_SHA256,
        record_identity="DP30300",
        prefix_extent=328,
        prefix_fields=tuple(
            FilingEnvelopePrefixFieldDeclaration(role=role, length=length)
            for role, length in zip(_M303_PREFIX_ROLES, _DP30300_PREFIX_LENGTHS, strict=True)
        ),
        body_record_ids=(layout.records[0].id,),
        product_identity_requirement="aeat-product-software-identity-v1",
        closer_derivation="relative-closer-v1",
        total_derivation="emitted-byte-total-v1",
    )
    envelope_layout = layout.model_copy(update={"filing_envelope": envelope})
    revision = snapshot.revision.model_copy(update={"export_layouts": (envelope_layout,)})
    return snapshot.model_copy(update={"revision": revision}), envelope_layout


def _projection_rows_envelope_layout(
    snapshot: RegistrySnapshot,
    *,
    required: bool,
) -> tuple[RegistrySnapshot, ExportLayoutDefinition]:
    """Attach one canonical regimen-simplificado repeated record to a real 2026 snapshot."""
    projection_ref = M303RegimenSimplificadoActivityProjectionRef(
        projection_kind="m303_regimen_simplificado_activity",
        cohort=M303RegimenSimplificadoCohort.NO_AGRICOLA,
        slot=1,
        field=M303RegimenSimplificadoActivityField.IAE_EPIGRAFE,
    )
    legal_ref = snapshot.revision.legal_refs[0]
    record = ExportRecordDefinition(
        id="test-owned-m303-projection-rows",
        record_type="REGIMEN_SIMPLIFICADO",
        order=1,
        encoding="iso-8859-1",
        line_ending="none",
        required=required,
        repeat="projection_rows",
        fields=(
            ExportFieldDefinition(
                id="test-owned-m303-projection-iae",
                offset=1,
                length=10,
                kind=CasillaFieldKind.PROJECTION,
                projection_ref=projection_ref,
                data_type=CasillaDataType.TEXT,
                required=True,
                padding="right_space",
                justification="left",
                signed=False,
                legal_refs=(legal_ref,),
                source_refs=(_SOURCE_REF,),
            ),
        ),
    )
    layout = ExportLayoutDefinition(
        id="test-owned-m303-projection-rows-envelope",
        format="fixed_width",
        records=(record,),
        legal_refs=(legal_ref,),
        source_refs=(_SOURCE_REF,),
    )
    return _filing_envelope_layout(snapshot, layout)


def _product_software_identity() -> AeatProductSoftwareIdentity:
    return AeatProductSoftwareIdentity(
        program_identifier="C303",
        developer_tax_id="Y0001006P",
        evidence=(
            AeatProductSoftwareEvidence(
                reference="aeat-software-registration:isolated-m303-envelope",
                digest="a" * 64,
            ),
        ),
    )


def _schema_provider_for_snapshot(
    snapshot: RegistrySnapshot, *, authority: PinnedAuthorityOperation
) -> RegistrySchemaAccessor:
    """Project the test-owned validated snapshot through the real runtime accessor."""
    modelo_id = snapshot.modelo.id
    return RegistrySchemaAccessor(
        collections={modelo_id: collection_from_snapshot(snapshot, authority=authority)},
        subviews={modelo_id: subview_from_snapshot(snapshot)},
        snapshots={modelo_id: snapshot},
        sources=snapshot.sources,
    )


def _m303_did_producer_snapshot(
    disposition: ResultDisposition,
    *,
    registry_snapshot: RegistrySnapshot,
    non_agricultural_activity_count: int = 0,
    authority: PinnedAuthorityOperation,
) -> FilingProducerSnapshot:
    """Build real approved-draft producer authority for the isolated DID layout."""
    period = Period.from_year_and_code(_YEAR, "1T")
    taxpayer = _taxpayer_profile()
    iva_profile = taxpayer.iva
    assert iva_profile is not None
    return build_filing_producer_snapshot(
        modelo=Modelo("303"),
        taxpayer_tax_id=taxpayer.tax_id,
        taxpayer_identity=TaxpayerIdentityFacts(
            legal_name=None,
            given_name="María",
            surnames="García López",
            full_name="María García López",
        ),
        presenter=PresenterIdentity(tax_id="00000000T", full_name="Gestoría Ejemplo"),
        model_profile=iva_profile,
        elections=_elections(disposition),
        amendment_evidence=None,
        refund_account=_REFUND_ACCOUNT,
        charge_account=_CHARGE_ACCOUNT,
        m303_filing_facts=_m303_filing_facts(
            period,
            registry_snapshot=registry_snapshot,
            non_agricultural_activity_count=non_agricultural_activity_count,
            authority=authority,
        ),
        authority=authority,
    )


def _taxpayer_profile() -> TaxpayerProfile:
    return TaxpayerProfile(
        tax_id=_TAXPAYER_TAX_ID,
        iva_regime=IVARegime("GENERAL"),
        iva={
            "tax_territory": M303TaxTerritory.from_registry("common_regime"),
            "regime_composition": M303RegimeComposition.from_registry("general"),
            "redeme_enrolled": False,
            "cash_accounting_regime_enrolled": False,
            "voluntary_sii_enrolled": False,
            "hydrocarbon_deposit_advance_payment_deduction_entitled": False,
        },
    )


def _m303_filing_facts(
    period: Period,
    *,
    registry_snapshot: RegistrySnapshot,
    non_agricultural_activity_count: int = 0,
    authority: PinnedAuthorityOperation,
) -> M303FilingFacts:
    """Real M303 facts for the DID page and optional canonical repeated projection rows."""
    reference = FilingEvidenceReference(reference="test:did-wire:m303-facts")
    scope = M303RegimenSimplificadoScopeDecision(
        scope=(
            m303_regime_composition_simplified_scope("simplified", authority=compiled_bundled_authority())
            if non_agricultural_activity_count
            else m303_regime_composition_simplified_scope("general", authority=compiled_bundled_authority())
        ),
    )
    bienes_register = BienesInversionIvaRegister()
    regimen_snapshot = resolve_m303_regimen_simplificado_snapshot(
        registry_snapshot=registry_snapshot,
        scope_decision=scope,
        authority=authority,
    )
    annual_activities = tuple(
        activity
        for activity in regimen_snapshot.orden.activities
        if activity.kind == "no_agricola" and activity.iae_epigrafe is not None
    )[:non_agricultural_activity_count]
    assert len(annual_activities) == non_agricultural_activity_count
    regimen_rows = RegimenSimplificadoFilingRows(
        ejercicio=period.filing_year,
        activities=tuple(
            ActividadNoAgricolaSimplificado(
                orden_id=activity.orden_id,
                ejercicio=period.filing_year,
                activity_id=activity.orden_id,
                iae_epigrafe=_required_iae_epigrafe(activity.iae_epigrafe),
                auxiliary_activity_indicator=activity.auxiliary_activity_indicator,
                modulos=tuple(
                    EntradaModuloSimplificado(
                        module_identity=module.identity,
                        declared_quantity=Decimal("1"),
                        evidence_reference=reference,
                    )
                    for module in activity.modulos
                ),
                facts=tuple(
                    HechoActividadSimplificado(
                        fact=M303RegimenSimplificadoFact.CUOTA_DEVENGADA_OPERACIONES_CORRIENTES,
                        value=Decimal("1"),
                        evidence_reference=reference,
                    )
                    for _fact in activity.applicable_fact_identities
                ),
                evidence_reference=reference,
            )
            for activity in annual_activities
        ),
    )
    with bundled_indexed_authority().operation() as operation:
        regimen_evidence = M303RegimenSimplificadoFilingEvidence(
            scope_decision=scope,
            rows=regimen_rows,
            regimen_snapshot=regimen_snapshot,
            dana_eligibility=None,
            calculation_result=calculate_m303_regimen_simplificado_result(
                period=period,
                scope_decision=scope,
                rows=regimen_rows,
                regimen_snapshot=regimen_snapshot,
                dana_eligibility=None,
                operation=operation,
            ),
        )
    return M303FilingFacts(
        joint_return_elected=False,
        annual_volume_nonzero=False,
        insolvency=None,
        period=period,
        exonerado_390=M303Exonerado390FilingEvidence(
            applicable=False,
            applicability_reference=reference,
            endpoints=(),
            activity_rows=(),
            operaciones_terceros_declarables=None,
            operaciones_terceros_reference=None,
        ),
        regimen_simplificado=regimen_evidence,
        regimen_simplificado_result=regimen_evidence.calculation_result,
        supplier_regime=M303SupplierRegimeArrival(
            period=period,
            recipient_of_cash_accounting_operations=False,
            source_ledger_ids=(),
        ),
        prorrata_transition=M303ProrrataTransitionArrival(
            period=period,
            is_applicable=False,
            transition=None,
            register_evidence=(),
        ),
        prorrata_register=ProrrataRegister(),
        differentiated_contributions=(),
        bienes_register=bienes_register,
        regularisation_result=RegistroRegularizacionResult(
            regularizacion_year=period.filing_year,
            rows=(),
            proposed_casilla_43=Decimal("0"),
            computed_count=0,
            pending_percentage_count=0,
            sector_contributions=(),
            parameters_provenance=_params_for(period.filing_year).provenance,
        ),
        bienes_parameters=_params_for(period.filing_year),
    )


def _elections(disposition: ResultDisposition) -> FilingElectionFacts:
    return FilingElectionFacts(
        result_disposition=disposition,
        payment=(
            PaymentElection.DOMICILIACION if disposition is ResultDisposition.DOMICILIACION else PaymentElection.INGRESO
        ),
        refund=RefundElection.DEVOLVER if disposition is ResultDisposition.DEVOLUCION else RefundElection.COMPENSAR,
        prior_domiciliation=PriorDomiciliationElection.KEEP,
    )


def _draft() -> ModeloDraft:
    period = Period.from_year_and_code(_YEAR, "1T")
    timestamp = datetime(_YEAR, 8, 11, 12, 0, tzinfo=UTC)
    return ModeloDraft(
        draft_id="d" + "0" * 63,
        modelo="303",
        period=period,
        profile_tax_id=_TAXPAYER_TAX_ID,
        subject_tax_id=_TAXPAYER_TAX_ID,
        snapshot_ref=RegistrySnapshotRef(
            modelo="303",
            revision_id=_REVISION_ID,
            modelo_year=period.filing_year,
            period=period.registry_token,
        ),
        status=ModeloDraftStatus.APROBADO,
        values=(),
        created_at=timestamp,
        updated_at=timestamp,
        schema_version=f"registry:303:{_REVISION_ID}",
    )


@pytest.mark.parametrize(
    ("disposition", "expected_iban", "unselected_iban", "expected_refund_detail"),
    (
        (ResultDisposition.DEVOLUCION, _REFUND_IBAN, _CHARGE_IBAN, b"DEUTDEFF   "),
        (ResultDisposition.DOMICILIACION, _CHARGE_IBAN, _REFUND_IBAN, b" " * 11),
    ),
)
def test_isolated_m303_did_wire_uses_only_the_snapshot_selected_account(
    tmp_path: Path,
    disposition: ResultDisposition,
    expected_iban: str,
    unselected_iban: str,
    expected_refund_detail: bytes,
    operation: PinnedAuthorityOperation,
) -> None:
    registry_snapshot, layout = _load_isolated_did_layout(tmp_path)
    snapshot = _m303_did_producer_snapshot(disposition, registry_snapshot=registry_snapshot, authority=operation)

    wire = render_filing_layout(
        layout,
        registry_snapshot=registry_snapshot,
        draft=_draft(),
        headers=filing_producer_values(snapshot, authority=operation),
        producer_snapshot=snapshot,
        prior_domiciliation_election=PriorDomiciliationElection.KEEP,
        product_software_identity=_product_software_identity(),
        authority=operation,
    )

    assert len(wire) == 823
    assert wire[:11] == b"<T303DID00>"
    assert wire[11:22] == expected_refund_detail
    assert wire[22:56] == expected_iban.encode("latin-1").ljust(34, b" ")
    assert unselected_iban.encode("latin-1") not in wire
    assert wire[811:] == b"</T303DID00>"


def test_filing_envelope_facade_derives_ordered_bytes_from_the_canonical_resolver(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """The public carrier accepts facts, not caller-composed body bytes or plans."""
    snapshot, layout = _load_isolated_did_layout(tmp_path)
    registry_snapshot, envelope_layout = _filing_envelope_layout(snapshot, layout)
    producer_snapshot = _m303_did_producer_snapshot(
        ResultDisposition.DEVOLUCION,
        registry_snapshot=registry_snapshot,
        authority=operation,
    )

    with validating_governed_facts(operation):
        request = FilingEnvelopeRenderRequest(
            registry_snapshot=registry_snapshot,
            layout=envelope_layout,
            draft=_draft(),
            producer_snapshot=producer_snapshot,
            prior_domiciliation_election=PriorDomiciliationElection.KEEP,
            product_software_identity=_product_software_identity(),
        )
    result = render_filing_envelope(request, authority=operation)

    assert tuple((item.record_id, item.occurrence) for item in result.occurrences) == (("test-owned-m303-page-did", 1),)
    assert result.occurrences[0].payload == render_filing_layout(
        envelope_layout,
        registry_snapshot=registry_snapshot,
        draft=_draft(),
        headers=filing_producer_values(producer_snapshot, authority=operation),
        producer_snapshot=producer_snapshot,
        prior_domiciliation_election=PriorDomiciliationElection.KEEP,
        product_software_identity=_product_software_identity(),
        authority=operation,
    )
    assert result.prefix.startswith(f"<T3030{_YEAR}1T0000><AUX>".encode("ascii"))
    assert result.payload == result.prefix + result.occurrences[0].payload + result.closer
    assert result.closer == f"</T3030{_YEAR}1T0000>".encode("ascii")
    assert result.total_length == len(result.payload)
    assert result.payload_sha256 == sha256(result.payload).hexdigest()


def test_export_draft_routes_m303_only_through_the_full_envelope_and_refuses_open_authority(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """The public draft writer has no body-only Modelo 303 renderer or defaults."""
    snapshot, layout = _load_isolated_did_layout(tmp_path)
    registry_snapshot, envelope_layout = _filing_envelope_layout(snapshot, layout)
    producer_snapshot = _m303_did_producer_snapshot(
        ResultDisposition.DEVOLUCION,
        registry_snapshot=registry_snapshot,
        authority=operation,
    )
    product_identity = _product_software_identity()
    provider = _schema_provider_for_snapshot(registry_snapshot, authority=operation)
    draft = _draft()

    with validating_governed_facts(operation):
        request = FilingEnvelopeRenderRequest(
            registry_snapshot=registry_snapshot,
            layout=envelope_layout,
            draft=draft,
            producer_snapshot=producer_snapshot,
            prior_domiciliation_election=PriorDomiciliationElection.KEEP,
            product_software_identity=product_identity,
        )
    rendered = render_filing_envelope(request, authority=operation)
    output_path = tmp_path / "modelo-303-envelope.boe"
    with bundled_indexed_authority().operation() as operation:
        receipt = export_draft(
            draft,
            output_path=output_path,
            producer_snapshot=producer_snapshot,
            prior_domiciliation_election=PriorDomiciliationElection.KEEP,
            product_software_identity=product_identity,
            schema_provider=provider,
            operation=operation,
        )

    assert output_path.read_bytes() == rendered.payload
    assert receipt.byte_size == len(rendered.payload)
    assert receipt.file_sha256 == sha256(rendered.payload).hexdigest()

    with (
        pytest.raises(FilingExportValidationError, match="prior-domiciliation election"),
        bundled_indexed_authority().operation() as operation,
    ):
        export_draft(
            draft,
            output_path=tmp_path / "missing-election.boe",
            producer_snapshot=producer_snapshot,
            product_software_identity=product_identity,
            schema_provider=provider,
            operation=operation,
        )
    with (
        pytest.raises(FilingExportValidationError, match="product/software identity"),
        bundled_indexed_authority().operation() as operation,
    ):
        export_draft(
            draft,
            output_path=tmp_path / "missing-product.boe",
            producer_snapshot=producer_snapshot,
            prior_domiciliation_election=PriorDomiciliationElection.KEEP,
            schema_provider=provider,
            operation=operation,
        )
    with (
        pytest.raises(ValueError, match="election must match"),
        bundled_indexed_authority().operation() as operation,
    ):
        export_draft(
            draft,
            output_path=tmp_path / "mismatched-election.boe",
            producer_snapshot=producer_snapshot,
            prior_domiciliation_election=PriorDomiciliationElection.CANCEL_OR_MODIFY,
            product_software_identity=product_identity,
            schema_provider=provider,
            operation=operation,
        )


@pytest.mark.parametrize(
    ("envelope_update", "message"),
    (
        ({"source_ref": "aeat-dr-303-2023"}, "source must belong"),
        ({"source_sha256": "b" * 64}, "source SHA-256"),
    ),
)
def test_filing_envelope_request_refuses_cross_source_or_digest_drift(
    tmp_path: Path,
    envelope_update: dict[str, str],
    message: str,
    operation: PinnedAuthorityOperation,
) -> None:
    snapshot, layout = _load_isolated_did_layout(tmp_path)
    registry_snapshot, envelope_layout = _filing_envelope_layout(snapshot, layout)
    envelope = envelope_layout.filing_envelope
    assert envelope is not None
    source_refs = envelope_layout.source_refs
    if "source_ref" in envelope_update:
        source_refs = (*source_refs, envelope_update["source_ref"])
    invalid_layout = envelope_layout.model_copy(
        update={
            "filing_envelope": envelope.model_copy(update=envelope_update),
            "source_refs": source_refs,
        },
    )
    invalid_snapshot = registry_snapshot.model_copy(
        update={"revision": registry_snapshot.revision.model_copy(update={"export_layouts": (invalid_layout,)})},
    )

    with pytest.raises(ValueError, match=message):
        FilingEnvelopeRenderRequest(
            registry_snapshot=invalid_snapshot,
            layout=invalid_layout,
            draft=_draft(),
            producer_snapshot=_m303_did_producer_snapshot(
                ResultDisposition.DEVOLUCION,
                registry_snapshot=invalid_snapshot,
                authority=operation,
            ),
            prior_domiciliation_election=PriorDomiciliationElection.KEEP,
            product_software_identity=_product_software_identity(),
        )


@pytest.mark.parametrize(
    ("disposition", "refund_account", "charge_account", "message"),
    (
        (ResultDisposition.DEVOLUCION, RefundAccount(iban=None), None, "refund account"),
        (ResultDisposition.DOMICILIACION, None, None, "charge account"),
    ),
)
def test_m303_account_bearing_dispositions_refuse_without_their_selected_account(
    tmp_path: Path,
    disposition: ResultDisposition,
    refund_account: RefundAccount | None,
    charge_account: ChargeAccount | None,
    message: str,
    operation: PinnedAuthorityOperation,
) -> None:
    registry_snapshot, _ = _load_isolated_did_layout(tmp_path)
    taxpayer = _taxpayer_profile()
    iva_profile = taxpayer.iva
    assert iva_profile is not None

    with pytest.raises(FilingProducerSnapshotError, match=message):
        build_filing_producer_snapshot(
            modelo=Modelo("303"),
            taxpayer_tax_id=taxpayer.tax_id,
            taxpayer_identity=TaxpayerIdentityFacts(
                legal_name=None,
                given_name="María",
                surnames="García López",
                full_name="María García López",
            ),
            presenter=PresenterIdentity(tax_id="00000000T", full_name="Gestoría Ejemplo"),
            model_profile=iva_profile,
            elections=_elections(disposition),
            amendment_evidence=None,
            refund_account=refund_account,
            charge_account=charge_account,
            m303_filing_facts=_m303_filing_facts(
                Period.from_year_and_code(_YEAR, "1T"),
                registry_snapshot=registry_snapshot,
                authority=operation,
            ),
            authority=operation,
        )
