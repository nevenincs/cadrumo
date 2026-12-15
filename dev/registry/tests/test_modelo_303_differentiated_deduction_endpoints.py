"""Real endpoint and immutable contribution proofs for M303 sectors."""

from __future__ import annotations

from datetime import date
from datetime import date as _prov_date
from decimal import Decimal

import pytest

from cadrumo.application.aggregation.iva_ledger import (
    IvaDifferentiatedDeductionContribution,
    IvaLedgerProrrataApportionment,
    IvaLedgerSectorApportionment,
)
from cadrumo.application.aggregation.iva_ledger_apportionment import resolve_iva_differentiated_deduction_contributions
from cadrumo.core.filing_projection_ref import (
    M303DifferentiatedDeductionProjectionField,
    M303DifferentiatedDeductionProjectionRef,
)
from cadrumo.core.iva_deduction_fact import IvaDeductionEvidenceAuthority, IvaDeductionFactKind
from cadrumo.core.prorrata_register import (
    ProrrataProvisionalProvenance,
    ProrrataRegisterRegime,
    SectorDiferenciadoLetra,
)
from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.domain.bienes_inversion.register import (
    BienesInversionSectorContribution,
    RegistroRegularizacionResult,
    RegistroRegularizacionRow,
)
from cadrumo.domain.bienes_inversion.regularizacion_parameters import BienesInversionParameterProvenance
from cadrumo.domain.bienes_inversion.vocabulary import BienInversionKind
from cadrumo.domain.calculations.registry.authority import (
    ValidatedRegistryAuthority,
    bundled_indexed_authority,
)
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.iva_deduction_catalogue import iva_deduction_fact_kinds
from cadrumo.domain.calculations.registry.ledger_iva_bindings import IvaLedgerObservation
from cadrumo.domain.calculations.registry.m303_differentiated_deduction_projection import (
    project_m303_differentiated_deduction_rows,
)
from cadrumo.domain.calculations.registry.schema_input_kind import InputKind
from cadrumo.domain.calculations.registry.tests.authored_editions import open_ended_revision
from cadrumo.domain.calculations.registry.tests.snapshot_support import build_snapshot
from cadrumo.domain.iva.deduction_facts import IvaDeductionClassificationProvenance
from cadrumo.domain.iva.flow import IvaFlowDirection
from cadrumo.domain.iva.prorrata import InputClassification
from cadrumo.domain.iva.schema import IvaCategory, IvaLedgerObservationRole, IvaRateKind
from cadrumo.domain.prorrata_register.register import ProrrataRegister, ProrrataRegisterEntry, SectorDefinition

from ..compiler.authority import compiled_bundled_authority
from ..compiler.loader import load_catalogue_file
from ..compiler.record_design import extract_record_design
from ..conformance.registry_schema_support import committed_modelo
from ..maintenance_support import resolve_record_design_binary
from .authored_edition_support import source_first_exercise, source_reference

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_REVISION = open_ended_revision("303")
_REVISION_ID = str(_REVISION.id)
_EXERCISE = _REVISION.valid_from.year


#: Provenance stamped onto directly-constructed projections in this module. A
#: result must name the registry declaration its figures came from; these tests
#: build results by hand rather than by projection, so they state it explicitly.
_PROVENANCE = BienesInversionParameterProvenance(
    modelo_id="303",
    revision_id=_REVISION_ID,
    parameter_ids=(
        "m303-bien-inversion-ventana-anos-mueble",
        "m303-bien-inversion-ventana-anos-inmueble",
        "m303-bien-inversion-divisor-mueble",
        "m303-bien-inversion-divisor-inmueble",
        "m303-bien-inversion-regularizacion-umbral-puntos",
    ),
    resolved_on=_prov_date(_EXERCISE, 6, 1),
)

# Each official design with the number of fields its DP30301 sheet prints; the filing year is the one the
# design opens and the epoch is the design's own suffix.
_DESIGNS = tuple(
    (source_ref, source_first_exercise(source_reference(source_ref)), source_ref.removeprefix("aeat-dr-303-"), fields)
    for source_ref, fields in (
        ("aeat-dr-303-2023", 228),
        ("aeat-dr-303-2024-early", 228),
        ("aeat-dr-303-2024-late", 228),
        ("aeat-dr-303-2025", 228),
        ("aeat-dr-303-2026", 233),
    )
)


def _revision():
    modelo, catalogues = committed_modelo("303")
    return build_snapshot(modelo, catalogues, source_root=bundled_path(), filing_year=_EXERCISE, period="4T").revision


def _prior_m303_snapshot_ref():
    return compiled_bundled_authority().snapshot("303", filing_year=_EXERCISE, period="4T").snapshot_ref


def _projection_refs() -> tuple[M303DifferentiatedDeductionProjectionRef, ...]:
    return tuple(
        M303DifferentiatedDeductionProjectionRef(
            projection_kind="m303_differentiated_deduction",
            slot=slot,
            field=field,
            casilla_id=str(700 + (slot - 1) * 18 + field_index),
        )
        for slot in range(1, 3)
        for field_index, field in enumerate(M303DifferentiatedDeductionProjectionField)
    )


def _register(*, percentage_b: Decimal = Decimal("60")) -> ProrrataRegister:
    definitions = (
        SectorDefinition(
            sector_id="a", letra=SectorDiferenciadoLetra.from_registry("a"), member_activity_codes=("4711",)
        ),
        SectorDefinition(
            sector_id="b", letra=SectorDiferenciadoLetra.from_registry("b"), member_activity_codes=("6820",)
        ),
    )
    entries = tuple(
        ProrrataRegisterEntry(
            ejercicio=_EXERCISE,
            sector_id=sector_id,
            regime=ProrrataRegisterRegime.from_registry("general"),
            especial_transition=None,
            provisional_percentage=percentage,
            provisional_provenance=ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
            source_registry_snapshot_refs=(_prior_m303_snapshot_ref(),),
        )
        for sector_id, percentage in (("a", Decimal("80")), ("b", percentage_b))
    )
    return ProrrataRegister(entries=entries, sector_definitions=definitions)


def _contributions(*, authority: ValidatedRegistryAuthority) -> tuple[IvaDifferentiatedDeductionContribution, ...]:
    kinds = iva_deduction_fact_kinds(
        effective_date=_PROVENANCE.resolved_on,
        authority=authority,
    )
    return tuple(
        IvaDifferentiatedDeductionContribution(
            sector_id=sector_id,
            deduction_fact_kind=kind,
            source_ledger_ids=(f"ledger-{sector_id}-{index}",),
            base_amount=Decimal(index * 100 + slot),
            deducible_iva_amount=Decimal(index * 10 + slot),
        )
        for slot, sector_id in enumerate(("a", "b"), 1)
        for index, kind in enumerate(kinds, 1)
    )


_DEFAULT_DEDUCTION_FACT_KIND = IvaDeductionFactKind.from_registry("domestic_current")
_DEFAULT_INPUT_CLASSIFICATION = InputClassification.from_registry("common")
_DEFAULT_PRORRATA_REGIME = ProrrataRegisterRegime.from_registry("general")


def _observation(
    ledger_id: str,
    *,
    sector_id: str | None = "a",
    kind: IvaDeductionFactKind = _DEFAULT_DEDUCTION_FACT_KIND,
    classification: InputClassification | None = _DEFAULT_INPUT_CLASSIFICATION,
) -> IvaLedgerObservation:
    return IvaLedgerObservation(
        ledger_id=ledger_id,
        transaction_date=date(_EXERCISE, 10, 1),
        category=IvaCategory("domestic_general"),
        rate_kind=IvaRateKind("general"),
        flow_direction=IvaFlowDirection.from_registry("soportado"),
        base_amount=Decimal("100"),
        iva_amount=Decimal("20"),
        input_classification=classification,
        prorrata_sector_id=sector_id,
        deduction_fact_kind=kind,
        deduction_provenance=IvaDeductionClassificationProvenance(
            authority=(
                IvaDeductionEvidenceAuthority.from_registry("bienes_inversion_register")
                if kind == IvaDeductionFactKind.from_registry("investment_goods_regularisation")
                else IvaDeductionEvidenceAuthority.from_registry("invoice_evidence")
            ),
            source_locator=f"invoice:{ledger_id}",
            evidence_digest="a" * 64,
        ),
        observation_role=IvaLedgerObservationRole.SETTLEMENT,
    )


def _apportionment(*, regime: ProrrataRegisterRegime = _DEFAULT_PRORRATA_REGIME) -> IvaLedgerProrrataApportionment:
    return IvaLedgerProrrataApportionment(
        percentage=Decimal("50"),
        provenance=ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
        regime=regime,
        sector_apportionments=(IvaLedgerSectorApportionment(sector_id="a", percentage=Decimal("50"), regime=regime),),
    )


def test_all_36_endpoints_are_projection_only_and_fixed_to_two_rows() -> None:
    endpoints = tuple(
        item
        for item in _revision().casillas
        if tuple(item.section[:3]) == ("iva", "deducciones", "sectores_diferenciados")
    )
    assert tuple(str(item.id) for item in endpoints) == tuple(str(number) for number in range(700, 736))
    assert all(item.input_kind is InputKind.PROJECTION_ONLY for item in endpoints)
    assert all(item.formula is None and item.binding is None and not item.alternate_bindings for item in endpoints)


@pytest.mark.parametrize(("source_ref", "filing_year", "epoch", "first_offset"), _DESIGNS)
def test_real_dp30305_geometry_is_exact_for_every_revision(
    source_ref: str, filing_year: int, epoch: str, first_offset: int
) -> None:
    catalogues = load_catalogue_file(bundled_path("registry", "aeat", "legal", "iva.toml"))
    resolved = resolve_record_design_binary(
        bundled_path(), catalogues.sources, source_ref=source_ref, filing_year=filing_year, design_epoch=epoch
    )
    sheet = next(item for item in extract_record_design(resolved.path).accept_partial() if item.name == "DP30305")
    fields = sheet.fields[30:66]
    assert tuple(field.offset for field in fields) == tuple(first_offset + 17 * index for index in range(36))
    assert all(field.length == 17 for field in fields)
    assert (
        tuple(f"[{number}]" in field.description for number, field in zip(range(700, 736), fields, strict=True))
        == (True,) * 36
    )


@pytest.mark.usefixtures("governed_fact_scope")
def test_apportioned_contributions_and_regularisation_project_once(
    registry_authority: ValidatedRegistryAuthority,
) -> None:
    regularisation = RegistroRegularizacionResult(
        regularizacion_year=_EXERCISE,
        rows=(
            RegistroRegularizacionRow(
                identifier="asset-a",
                kind=BienInversionKind.from_registry("mueble"),
                prorrata_sector_id="a",
                prorrata_anio_pct=Decimal("80"),
                result=None,
            ),
            RegistroRegularizacionRow(
                identifier="asset-b",
                kind=BienInversionKind.from_registry("mueble"),
                prorrata_sector_id="b",
                prorrata_anio_pct=Decimal("60"),
                result=None,
            ),
        ),
        proposed_casilla_43=Decimal("12"),
        computed_count=2,
        pending_percentage_count=0,
        sector_contributions=(
            BienesInversionSectorContribution(asset_id="asset-a", prorrata_sector_id="a", amount=Decimal("5")),
            BienesInversionSectorContribution(asset_id="asset-b", prorrata_sector_id="b", amount=Decimal("7")),
        ),
        parameters_provenance=_PROVENANCE,
    )
    projection = project_m303_differentiated_deduction_rows(
        projection_refs=_projection_refs(),
        register=_register(),
        ejercicio=_EXERCISE,
        contributions=_contributions(authority=registry_authority),
        regularisation_result=regularisation,
        authority=registry_authority,
    )
    assert tuple((row.slot, row.sector_id, row.percentage) for row in projection) == (
        (1, "a", Decimal("80")),
        (2, "b", Decimal("60")),
    )
    assert tuple(str(item.projection_ref.casilla_id) for row in projection for item in row.endpoints) == tuple(
        str(number) for number in range(700, 736)
    )
    assert projection[0].endpoints[-2].value == Decimal("5")
    assert projection[0].endpoints[-1].value == sum(
        (item.deducible_iva_amount for item in _contributions(authority=registry_authority) if item.sector_id == "a"),
        Decimal("5"),
    )


@pytest.mark.usefixtures("governed_fact_scope")
def test_projection_refuses_incomplete_or_double_consumed_sources(
    registry_authority: ValidatedRegistryAuthority,
) -> None:
    contributions = _contributions(authority=registry_authority)
    with pytest.raises(RegistryValidationError, match="incomplete apportioned source"):
        project_m303_differentiated_deduction_rows(
            projection_refs=_projection_refs(),
            register=_register(),
            ejercicio=_EXERCISE,
            contributions=contributions[:-1],
            authority=registry_authority,
        )
    with pytest.raises(RegistryValidationError, match="double-consumed"):
        project_m303_differentiated_deduction_rows(
            projection_refs=_projection_refs(),
            register=_register(),
            ejercicio=_EXERCISE,
            contributions=(*contributions, contributions[0]),
            authority=registry_authority,
        )


def test_canonical_aggregation_emits_apportioned_sector_kind_contributions() -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        provenance = IvaDeductionClassificationProvenance(
            authority=IvaDeductionEvidenceAuthority.from_registry("invoice_evidence"),
            source_locator="invoice:sector-a",
            evidence_digest="a" * 64,
        )
        observations = tuple(
            IvaLedgerObservation(
                ledger_id=f"input-{index}",
                transaction_date=date(_EXERCISE, 10, index),
                category=IvaCategory("domestic_general"),
                rate_kind=IvaRateKind("general"),
                flow_direction=IvaFlowDirection.from_registry("soportado"),
                base_amount=Decimal("100"),
                iva_amount=Decimal("20"),
                input_classification=classification,
                prorrata_sector_id="a",
                deduction_fact_kind=IvaDeductionFactKind.from_registry("domestic_current"),
                deduction_provenance=provenance,
                observation_role=IvaLedgerObservationRole.SETTLEMENT,
            )
            for index, classification in enumerate(
                (
                    InputClassification.from_registry("exclusively_deductible"),
                    InputClassification.from_registry("common"),
                ),
                1,
            )
        )
        apportioned = resolve_iva_differentiated_deduction_contributions(
            _revision(),
            observations,
            apportionment=IvaLedgerProrrataApportionment(
                percentage=Decimal("50"),
                provenance=ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
                regime=ProrrataRegisterRegime.from_registry("especial"),
                sector_apportionments=(
                    IvaLedgerSectorApportionment(
                        sector_id="a",
                        percentage=Decimal("50"),
                        regime=ProrrataRegisterRegime.from_registry("especial"),
                    ),
                ),
            ),
            operation=_authority_operation_for_test,
        )
        domestic = next(
            item
            for item in apportioned
            if item.sector_id == "a"
            and item.deduction_fact_kind == IvaDeductionFactKind.from_registry("domestic_current")
        )
        assert domestic.base_amount == Decimal("200")
        assert domestic.deducible_iva_amount == Decimal("30")


@pytest.mark.parametrize(
    ("rows", "message"),
    (
        ((("same", "a"), ("same", "a")), "duplicate ledger identity"),
        ((("missing", None),), "missing or unknown sectors"),
        ((("unknown", "unknown"),), "missing or unknown sectors"),
    ),
)
def test_canonical_aggregation_refuses_unattributable_duplicate_and_wrong_owner_rows(
    rows: tuple[tuple[str, str | None], ...], message: str
) -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        observations = tuple(_observation(ledger_id, sector_id=sector_id) for ledger_id, sector_id in rows)
        with pytest.raises(ValueError, match=message):
            resolve_iva_differentiated_deduction_contributions(
                _revision(), observations, apportionment=_apportionment(), operation=_authority_operation_for_test
            )


def test_especial_common_use_must_be_explicit() -> None:
    with (
        bundled_indexed_authority().operation() as _authority_operation_for_test,
        pytest.raises(ValueError, match="common-use classification must be explicit"),
    ):
        resolve_iva_differentiated_deduction_contributions(
            _revision(),
            (_observation("implicit-common", classification=None),),
            apportionment=_apportionment(regime=ProrrataRegisterRegime.from_registry("especial")),
            operation=_authority_operation_for_test,
        )


@pytest.mark.usefixtures("governed_fact_scope")
def test_wrong_owner_regularisation_cannot_become_a_ledger_observation() -> None:
    with pytest.raises(ValueError, match="emitted only by the bienes-inversion owner"):
        _observation("wrong-owner", kind=IvaDeductionFactKind.from_registry("investment_goods_regularisation"))


@pytest.mark.usefixtures("governed_fact_scope")
def test_projector_refuses_reused_source_ledger_across_kinds(
    registry_authority: ValidatedRegistryAuthority,
) -> None:
    contributions = list(_contributions(authority=registry_authority))
    contributions[1] = contributions[1].model_copy(update={"source_ledger_ids": contributions[0].source_ledger_ids})
    with pytest.raises(RegistryValidationError, match="source ledgers are double-consumed"):
        project_m303_differentiated_deduction_rows(
            projection_refs=_projection_refs(),
            register=_register(),
            ejercicio=_EXERCISE,
            contributions=contributions,
            authority=registry_authority,
        )


@pytest.mark.usefixtures("governed_fact_scope")
def test_projector_refuses_wrong_owner_contribution_even_when_structurally_forged(
    registry_authority: ValidatedRegistryAuthority,
) -> None:
    contributions = list(_contributions(authority=registry_authority))
    contributions[0] = contributions[0].model_copy(
        update={"deduction_fact_kind": IvaDeductionFactKind.from_registry("investment_goods_regularisation")}
    )
    with pytest.raises(RegistryValidationError, match="cannot enter the ordinary deduction contribution channel"):
        project_m303_differentiated_deduction_rows(
            projection_refs=_projection_refs(),
            register=_register(),
            ejercicio=_EXERCISE,
            contributions=contributions,
            authority=registry_authority,
        )


@pytest.mark.parametrize(
    ("regime", "message"),
    (
        ("ninguna", "no applicable regime"),
        ("general", "no resolved percentage"),
    ),
)
@pytest.mark.usefixtures("governed_fact_scope")
def test_projector_refuses_inactive_or_percentage_less_active_sector(
    regime: str,
    message: str,
    registry_authority: ValidatedRegistryAuthority,
) -> None:
    entry = ProrrataRegisterEntry(
        ejercicio=_EXERCISE,
        sector_id="a",
        regime=ProrrataRegisterRegime.from_registry(regime),
        especial_transition=None,
        source_registry_snapshot_refs=(),
    )
    register = _register().model_copy(update={"entries": (entry, _register().entry_for(2025, sector_id="b"))})
    with pytest.raises(RegistryValidationError, match=message):
        project_m303_differentiated_deduction_rows(
            projection_refs=_projection_refs(),
            register=register,
            ejercicio=_EXERCISE,
            contributions=_contributions(authority=registry_authority),
            authority=registry_authority,
        )


@pytest.mark.usefixtures("governed_fact_scope")
def test_projector_refuses_unlinked_and_duplicate_regularisation_assets(
    registry_authority: ValidatedRegistryAuthority,
) -> None:
    row = RegistroRegularizacionRow(
        identifier="asset-a",
        kind=BienInversionKind.from_registry("mueble"),
        prorrata_sector_id="a",
        prorrata_anio_pct=Decimal("80"),
        result=None,
    )
    unlinked = RegistroRegularizacionResult(
        regularizacion_year=_EXERCISE,
        rows=(row,),
        proposed_casilla_43=Decimal("1"),
        computed_count=1,
        pending_percentage_count=0,
        sector_contributions=(
            BienesInversionSectorContribution(asset_id="asset-x", prorrata_sector_id="a", amount=Decimal("1")),
        ),
        parameters_provenance=_PROVENANCE,
    )
    with pytest.raises(RegistryValidationError, match="no canonical asset row"):
        project_m303_differentiated_deduction_rows(
            projection_refs=_projection_refs(),
            register=_register(),
            ejercicio=_EXERCISE,
            contributions=_contributions(authority=registry_authority),
            regularisation_result=unlinked,
            authority=registry_authority,
        )
    duplicated = RegistroRegularizacionResult(
        regularizacion_year=_EXERCISE,
        rows=(row,),
        proposed_casilla_43=Decimal("2"),
        computed_count=2,
        pending_percentage_count=0,
        sector_contributions=(
            BienesInversionSectorContribution(asset_id="asset-a", prorrata_sector_id="a", amount=Decimal("1")),
            BienesInversionSectorContribution(asset_id="asset-a", prorrata_sector_id="a", amount=Decimal("1")),
        ),
        parameters_provenance=_PROVENANCE,
    )
    with pytest.raises(RegistryValidationError, match="double-consumed"):
        project_m303_differentiated_deduction_rows(
            projection_refs=_projection_refs(),
            register=_register(),
            ejercicio=_EXERCISE,
            contributions=_contributions(authority=registry_authority),
            regularisation_result=duplicated,
            authority=registry_authority,
        )


@pytest.mark.usefixtures("governed_fact_scope")
def test_projector_refuses_regularisation_asset_sector_mismatch(
    registry_authority: ValidatedRegistryAuthority,
) -> None:
    result = RegistroRegularizacionResult(
        regularizacion_year=_EXERCISE,
        rows=(
            RegistroRegularizacionRow(
                identifier="asset-a",
                kind=BienInversionKind.from_registry("mueble"),
                prorrata_sector_id="a",
                prorrata_anio_pct=Decimal("80"),
                result=None,
            ),
        ),
        proposed_casilla_43=Decimal("1"),
        computed_count=1,
        pending_percentage_count=0,
        sector_contributions=(
            BienesInversionSectorContribution(asset_id="asset-a", prorrata_sector_id="b", amount=Decimal("1")),
        ),
        parameters_provenance=_PROVENANCE,
    )
    with pytest.raises(RegistryValidationError, match="asset and contribution sectors differ"):
        project_m303_differentiated_deduction_rows(
            projection_refs=_projection_refs(),
            register=_register(),
            ejercicio=_EXERCISE,
            contributions=_contributions(authority=registry_authority),
            regularisation_result=result,
            authority=registry_authority,
        )
