from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.core.modelo import Modelo
from cadrumo.core.payment_election import PaymentElection
from cadrumo.core.prior_domiciliation_election import PriorDomiciliationElection
from cadrumo.core.refund_election import RefundElection
from cadrumo.core.result_disposition import ResultDisposition
from cadrumo.domain.calculations.registry.bindings import resolve_available_bound_inputs_by_casilla_id
from cadrumo.domain.calculations.registry.export_parse import parse_export_payload
from cadrumo.domain.calculations.registry.tests.authored_editions import (
    filing_grade_exercises,
    newest_authored_edition,
    newest_authored_editions,
)
from cadrumo.domain.contribuyente.entity_type import EntityType
from cadrumo.domain.deadlines.models import IrpfEstimationRegime, IrpfIncomeCategory, IVARegime
from cadrumo.domain.filing.errors import FilingExportValidationError
from cadrumo.domain.identifiers import canonical_decimal_string
from cadrumo.domain.submission.models import ModeloDraftStatus

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.schema_input_kind import InputKind
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.calculations.registry.temporal import select_revision
from ....domain.calculations.registry.tests.published_authority import PublishedGovernedFactSource
from ....domain.calculations.registry.tests.registry_observations import registry_grounded_observations
from ....domain.calculations.registry.tests.registry_tree import bundled_registry_tree
from ....domain.deadlines.models import TaxpayerProfile
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.row_models import (
    Modelo232VinculadaRow,
    Modelo349OperadorRow,
    Modelo349RectificacionRow,
    ModeloDetailRow,
)
from ....domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from ...filing.draft_construction import build_draft
from ...filing.export import export_draft
from ...filing.producer_snapshot import (
    FilingElectionFacts,
    GeneralFilingProfileFacts,
    PresenterIdentity,
    TaxpayerIdentityFacts,
    build_filing_producer_snapshot,
)
from ...filing.runtime import ModeloOperatorProfile, build_runtime_schema_provider
from .. import revision_replay_inputs
from ..revision_replay_inputs import revision_filing_replay_inputs

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_SUPPORT = PublishedGovernedFactSource().supported_filing_years()
# The two newest Modelo 100 editions the registry authors; both accept the payee
# salary certificate as the 0596 retenciones source.
_SALARY_CERTIFICATE_EDITIONS = newest_authored_editions("100", 2)

_YEAR = _SUPPORT.horizon
_M100_YEAR = newest_authored_edition("100")
_M390_YEAR = filing_grade_exercises("390")[-1]
_CLOCK = datetime(_YEAR, 6, 27, 12, 45, tzinfo=UTC)
_BUCKET_ID = "e6d780ee-3271-4087-a705-7cc7e97010c9"  # was 'revision-replay-inputs'
_M390_EJERCICIO_CASILLA: CasillaId = validated_casilla_id(
    "decl.ejercicio",
    surface="_M390_EJERCICIO_CASILLA",
)
_M390_TIPO_DECLARACION_CASILLA: CasillaId = validated_casilla_id(
    "decl.tipo-declaracion",
    surface="_M390_TIPO_DECLARACION_CASILLA",
)
_M100_RETENCIONES_TRABAJO_CASILLA: CasillaId = validated_casilla_id(
    "0596",
    surface="_M100_RETENCIONES_TRABAJO_CASILLA",
)
_M100_RETENCION_SOPORTADA_TRABAJO_BINDING = "renta-retencion-soportada-trabajo"
_M100_M111_RETENCIONES_BINDING = "renta-modelo-111-retenciones-periodicas"


def _resolved_revision(*, modelo: str, filing_year: int, period_code: str):
    modelos, _catalogues = bundled_registry_tree()
    modelo_definition = next(candidate for candidate in modelos if candidate.id == modelo)
    return select_revision(modelo_definition, filing_year=filing_year, period=period_code)


def _work_unit(*, modelo: str, filing_year: int, period_code: str) -> WorkUnit:
    period = Period.from_year_and_code(filing_year, period_code)
    revision = _resolved_revision(modelo=modelo, filing_year=filing_year, period_code=period_code)
    return WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=_BUCKET_ID,
            modelo=modelo,
            filing_year=filing_year,
            period=period,
            revision_id=revision.id,
        ),
        bucket_id=_BUCKET_ID,
        modelo=ModeloCode(modelo),
        filing_year=filing_year,
        period=period,
        revision_id=revision.id,
        name=f"{modelo}-{filing_year}-{period_code}",
        created_at=_CLOCK,
        updated_at=_CLOCK,
    )


def _revision(
    work_unit: WorkUnit,
    *,
    state: CalculationRevisionState = CalculationRevisionState.BORRADOR,
    input_values_by_casilla_id: dict[CasillaId, str] | None = None,
    binding_overrides: dict[str, str] | None = None,
    row_binding_values: dict[str, dict[str, str]] | None = None,
    relation_overrides: dict[str, str] | None = None,
    casilla_values: dict[CasillaId, Decimal] | None = None,
    detail_rows: tuple[ModeloDetailRow, ...] = (),
) -> CalculationRevision:
    inputs = input_values_by_casilla_id or {}
    bindings = binding_overrides or {}
    row_bindings = row_binding_values or {}
    relations = relation_overrides or {}
    values = casilla_values or {}
    return CalculationRevision(
        calculation_revision_id=derive_calculation_revision_id(
            work_unit_id=work_unit.work_unit_id,
            input_values_by_casilla_id=inputs,
            binding_overrides=bindings,
            row_binding_values=row_bindings,
            relation_overrides=relations,
            casilla_values=values,
            detail_rows=detail_rows,
            filing_instance_evidence=None,
            source_provenance=(),
        ),
        work_unit_id=work_unit.work_unit_id,
        registry_snapshot_ref=RegistrySnapshotRef(
            modelo=work_unit.modelo,
            revision_id=work_unit.revision_id,
            modelo_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
        ),
        state=state,
        input_values_by_casilla_id=inputs,
        binding_overrides=bindings,
        row_binding_values=row_bindings,
        relation_overrides=relations,
        detail_rows=detail_rows,
        casilla_values=values,
        observations=registry_grounded_observations(
            modelo=work_unit.modelo,
            filing_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
            casilla_values=values,
        ),
        created_at=_CLOCK,
        updated_at=_CLOCK,
        verified_at=_CLOCK if state is not CalculationRevisionState.BORRADOR else None,
        verified_by="operator" if state is not CalculationRevisionState.BORRADOR else None,
        filing_instance_evidence=None,
        source_provenance=(),
    )


def test_revision_replay_inputs_include_calculated_informational_casillas() -> None:
    work_unit = _work_unit(modelo="390", filing_year=_M390_YEAR, period_code="0A")
    revision = _revision(
        work_unit,
        casilla_values={_M390_EJERCICIO_CASILLA: Decimal(_M390_YEAR)},
    )

    with bundled_indexed_authority().operation() as operation:
        replay_inputs = revision_filing_replay_inputs(revision=revision, work_unit=work_unit, operation=operation)

    assert replay_inputs[_M390_EJERCICIO_CASILLA] == str(_M390_YEAR)


def test_revision_replay_never_turns_a_text_casilla_placeholder_into_zero_text() -> None:
    """A stored numeric placeholder for a text casilla replays as absent, not as ``"0"``.

    Revisions calculated before text absence was typed carry a structural zero for
    every text casilla the operator left empty. Stringifying it would hand the
    filing renderer a ``"0"`` for a text field such as the declaration type.
    """
    work_unit = _work_unit(modelo="390", filing_year=_M390_YEAR, period_code="0A")
    revision = _revision(
        work_unit,
        casilla_values={
            _M390_EJERCICIO_CASILLA: Decimal(_M390_YEAR),
            _M390_TIPO_DECLARACION_CASILLA: Decimal("0"),
        },
    )

    with bundled_indexed_authority().operation() as operation:
        replay_inputs = revision_filing_replay_inputs(revision=revision, work_unit=work_unit, operation=operation)

    assert replay_inputs[_M390_EJERCICIO_CASILLA] == str(_M390_YEAR)
    assert _M390_TIPO_DECLARACION_CASILLA not in replay_inputs


def test_revision_replay_preserves_a_stated_date_and_omits_an_absent_date_placeholder() -> None:
    """M347's unfilled signature date never becomes an invalid filed date ``0``."""
    work_unit = _work_unit(modelo="347", filing_year=_YEAR, period_code="0A")
    signature_date = validated_casilla_id("firma-fecha")
    absent = _revision(work_unit, casilla_values={signature_date: Decimal("0")})
    stated = _revision(
        work_unit,
        input_values_by_casilla_id={signature_date: date(_YEAR, 2, 1).isoformat()},
        casilla_values={signature_date: Decimal("0")},
    )

    with bundled_indexed_authority().operation() as operation:
        assert signature_date not in revision_filing_replay_inputs(
            revision=absent, work_unit=work_unit, operation=operation
        )
    with bundled_indexed_authority().operation() as operation:
        assert (
            revision_filing_replay_inputs(revision=stated, work_unit=work_unit, operation=operation)[signature_date]
            == date(_YEAR, 2, 1).isoformat()
        )


def test_revision_replay_inputs_do_not_replay_required_manual_defaults() -> None:
    work_unit = _work_unit(modelo="180", filing_year=_YEAR, period_code="0A")
    revision = _resolved_revision(modelo="180", filing_year=_YEAR, period_code="0A")
    manual_required = next(
        casilla for casilla in revision.casillas if casilla.required and casilla.input_kind == InputKind.MANUAL
    )
    revision = _revision(
        work_unit,
        casilla_values={manual_required.id: Decimal("0")},
    )

    with bundled_indexed_authority().operation() as operation:
        replay_inputs = revision_filing_replay_inputs(revision=revision, work_unit=work_unit, operation=operation)

    assert manual_required.id not in replay_inputs


def test_revision_replay_inputs_zero_not_applicable_m100_pagos_relations_for_salaried_profile() -> None:
    work_unit = _work_unit(modelo="100", filing_year=_M100_YEAR, period_code="0A")
    revision = _revision(
        work_unit,
        relation_overrides={"renta-modelo-130-pagos-fraccionados": "123.45"},
    )
    profile = TaxpayerProfile(
        tax_id="12345678Z",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("trabajo")}),
        iva_regime=IVARegime("GENERAL"),
    )

    with bundled_indexed_authority().operation() as operation:
        replay_inputs = revision_filing_replay_inputs(
            revision=revision,
            work_unit=work_unit,
            workflow_profile=profile,
            operation=operation,
        )

    assert replay_inputs["renta-modelo-130-pagos-fraccionados"] == "123.45"
    assert replay_inputs["renta-modelo-131-pagos-fraccionados"] == "0"


def test_revision_replay_inputs_keep_applicable_m100_pagos_relation_unresolved() -> None:
    work_unit = _work_unit(modelo="100", filing_year=_M100_YEAR, period_code="0A")
    revision = _revision(work_unit)
    profile = TaxpayerProfile(
        tax_id="12345678Z",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("actividad_economica")}),
        irpf_estimation_regime=IrpfEstimationRegime.from_registry("directa_normal"),
        iva_regime=IVARegime("GENERAL"),
    )

    with bundled_indexed_authority().operation() as operation:
        replay_inputs = revision_filing_replay_inputs(
            revision=revision,
            work_unit=work_unit,
            workflow_profile=profile,
            operation=operation,
        )

    assert "renta-modelo-130-pagos-fraccionados" not in replay_inputs
    assert replay_inputs["renta-modelo-131-pagos-fraccionados"] == "0"


def test_revision_replay_inputs_reuse_the_callers_pinned_operation_for_relation_zero_applicability(
    operation: PinnedAuthorityOperation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Relation-zero synthesis must reuse the caller's pinned operation, not reopen a default.

    Before this fix, ``_not_applicable_relation_zero_ids`` called
    ``derive_modelo_applicability`` without ``operation=``, so it leased a fresh
    default authority generation instead of reusing the one the caller already
    pinned -- mixing authority generations within a single operation. This
    spies on the real applicability function to prove the exact pinned object
    reaches it unchanged.

    The filing year is the newest Modelo 100 edition the registry authors
    rather than a written year, because which exercise is replayed states
    nothing about the pin. It is not the support horizon: the horizon
    exercise of an annual Renta declaration still awaits its approving
    Orden, which the export path refuses before any relation is reached.
    """
    work_unit = _work_unit(modelo="100", filing_year=newest_authored_edition("100"), period_code="0A")
    revision = _revision(
        work_unit,
        relation_overrides={"renta-modelo-130-pagos-fraccionados": "123.45"},
    )
    profile = TaxpayerProfile(
        tax_id="12345678Z",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("trabajo")}),
        iva_regime=IVARegime("GENERAL"),
    )
    observed_operations: list[PinnedAuthorityOperation | None] = []
    original = revision_replay_inputs.derive_modelo_applicability

    def _spy(
        profile_arg: TaxpayerProfile,
        modelo_arg: str,
        *,
        reference_date: date,
        operation: PinnedAuthorityOperation,
    ) -> object:
        observed_operations.append(operation)
        return original(profile_arg, modelo_arg, reference_date=reference_date, operation=operation)

    monkeypatch.setattr(revision_replay_inputs, "derive_modelo_applicability", _spy)

    revision_filing_replay_inputs(
        revision=revision,
        work_unit=work_unit,
        workflow_profile=profile,
        operation=operation,
    )

    assert observed_operations
    assert all(observed is operation for observed in observed_operations)


@pytest.mark.parametrize("filing_year", _SALARY_CERTIFICATE_EDITIONS)
def test_revision_replay_inputs_replay_the_payer_record_credit_a_calculation_stored(filing_year: int) -> None:
    """The family value the calculation resolved for 0596 replays from the stored binding."""
    work_unit = _work_unit(modelo="100", filing_year=filing_year, period_code="0A")
    revision = _revision(
        work_unit,
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        binding_overrides={_M100_RETENCION_SOPORTADA_TRABAJO_BINDING: "4500.00"},
        casilla_values={_M100_RETENCIONES_TRABAJO_CASILLA: Decimal("4500.00")},
    )

    with bundled_indexed_authority().operation() as operation:
        replay_inputs = revision_filing_replay_inputs(revision=revision, work_unit=work_unit, operation=operation)

    assert replay_inputs[_M100_RETENCION_SOPORTADA_TRABAJO_BINDING] == "4500.00"
    assert _M100_RETENCIONES_TRABAJO_CASILLA not in replay_inputs
    assert _M100_M111_RETENCIONES_BINDING not in replay_inputs


@pytest.mark.parametrize("filing_year", _SALARY_CERTIFICATE_EDITIONS)
def test_revision_replay_inputs_never_turn_a_0596_figure_into_a_payer_record_credit(filing_year: int) -> None:
    """A 0596 figure with no stored binding is not recovered onto the payer-record family.

    The family is resolved from the taxpayer's payer records and refuses a
    caller value, so no figure, keyed or calculated, may be replayed as one.
    """
    work_unit = _work_unit(modelo="100", filing_year=filing_year, period_code="0A")
    keyed = _revision(
        work_unit,
        input_values_by_casilla_id={_M100_RETENCIONES_TRABAJO_CASILLA: "4500"},
        casilla_values={_M100_RETENCIONES_TRABAJO_CASILLA: Decimal("4500")},
    )
    verified = _revision(
        work_unit,
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        relation_overrides={
            "renta-modelo-130-pagos-fraccionados": "1520.00",
            "renta-modelo-131-pagos-fraccionados": "0",
        },
        casilla_values={
            _M100_RETENCIONES_TRABAJO_CASILLA: Decimal("4500.00"),
            "0604": Decimal("1520.00"),
            "0609": Decimal("6020.00"),
        },
    )

    with bundled_indexed_authority().operation() as operation:
        keyed_inputs = revision_filing_replay_inputs(revision=keyed, work_unit=work_unit, operation=operation)
    with bundled_indexed_authority().operation() as operation:
        verified_inputs = revision_filing_replay_inputs(revision=verified, work_unit=work_unit, operation=operation)

    for replay_inputs in (keyed_inputs, verified_inputs):
        assert _M100_RETENCION_SOPORTADA_TRABAJO_BINDING not in replay_inputs
        assert _M100_M111_RETENCIONES_BINDING not in replay_inputs
    assert verified_inputs["renta-modelo-130-pagos-fraccionados"] == "1520.00"


@pytest.mark.parametrize("filing_year", _SALARY_CERTIFICATE_EDITIONS)
def test_revision_replay_inputs_replay_an_override_for_a_binding_the_registry_retired(filing_year: int) -> None:
    """A sealed revision naming a retired binding stays replayable.

    A revision sealed under an earlier registry generation can name a binding a
    later generation no longer declares. Stored binding overrides replay
    verbatim, so the figure the operator filed survives the retirement and the
    filed declaration can still be rendered and exported.
    """
    work_unit = _work_unit(modelo="100", filing_year=filing_year, period_code="0A")
    resolved = _resolved_revision(modelo="100", filing_year=filing_year, period_code="0A")
    assert _M100_M111_RETENCIONES_BINDING not in {binding.id for binding in resolved.bindings}
    revision = _revision(
        work_unit,
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        binding_overrides={_M100_M111_RETENCIONES_BINDING: "4500.00"},
        casilla_values={_M100_RETENCIONES_TRABAJO_CASILLA: Decimal("4500.00")},
    )

    with bundled_indexed_authority().operation() as operation:
        replay_inputs = revision_filing_replay_inputs(revision=revision, work_unit=work_unit, operation=operation)

    assert replay_inputs[_M100_M111_RETENCIONES_BINDING] == "4500.00"


def test_revision_replay_inputs_strip_m349_country_prefix_from_export_nif_subfield() -> None:
    work_unit = _work_unit(modelo="349", filing_year=_YEAR, period_code="1T")
    revision = _revision(
        work_unit,
        detail_rows=(
            Modelo349OperadorRow(
                codigo_pais="DE",
                nif_comunitario="DE123456789",
                razon_social="ALEMAN GMBH",
                clave_operacion="E",
                importe=Decimal("1500.00"),
            ),
        ),
    )

    with bundled_indexed_authority().operation() as operation:
        replay_inputs = revision_filing_replay_inputs(revision=revision, work_unit=work_unit, operation=operation)

    assert replay_inputs["iva-349-operador-row-codigo-pais"] == {"1": "DE"}
    assert replay_inputs["iva-349-operador-row-nif"] == {"1": "123456789"}


def test_revision_replay_inputs_project_m349_rectification_row_bindings() -> None:
    work_unit = _work_unit(modelo="349", filing_year=_YEAR, period_code="1T")
    revision = _revision(
        work_unit,
        detail_rows=(
            Modelo349RectificacionRow(
                codigo_pais="DE",
                nif_comunitario="DE123456789",
                razon_social="ALEMAN GMBH",
                clave_operacion="E",
                ejercicio=str(_SUPPORT.floor),
                periodo="2T",
                base_rectificada=Decimal("1100.00"),
                base_anterior=Decimal("1000.00"),
            ),
        ),
    )

    with bundled_indexed_authority().operation() as operation:
        replay_inputs = revision_filing_replay_inputs(revision=revision, work_unit=work_unit, operation=operation)

    assert replay_inputs["iva-349-rectificacion-row-codigo-pais"] == {"1": "DE"}
    assert replay_inputs["iva-349-rectificacion-row-nif"] == {"1": "123456789"}
    assert replay_inputs["iva-349-rectificacion-row-apellidos"] == {"1": "ALEMAN GMBH"}
    assert replay_inputs["iva-349-rectificacion-row-clave"] == {"1": "E"}
    assert replay_inputs["iva-349-rectificacion-row-ejercicio"] == {"1": str(_SUPPORT.floor)}
    assert replay_inputs["iva-349-rectificacion-row-periodo"] == {"1": "2T"}
    assert replay_inputs["iva-349-rectificacion-row-base-rectificada"] == {"1": Decimal("1100.00")}
    assert replay_inputs["iva-349-rectificacion-row-base-anterior"] == {"1": Decimal("1000.00")}


def test_revision_replay_inputs_project_m720_row_binding_values_into_draft_rows() -> None:
    work_unit = _work_unit(modelo="720", filing_year=_YEAR, period_code="0A")
    row_binding_values = {
        "modelo-720-asset-row-class": {"1": "C"},
        "modelo-720-asset-row-country": {"1": "AD"},
        "modelo-720-asset-row-currency": {"1": "EUR"},
        "modelo-720-asset-row-identifier": {"1": "AD-ACCOUNT-001"},
        "modelo-720-asset-row-acquisition-date": {"1": date(_SUPPORT.floor, 1, 15).isoformat()},
        "modelo-720-asset-row-valuation": {"1": "40000"},
    }
    revision = _revision(work_unit, row_binding_values=row_binding_values)

    with bundled_indexed_authority().operation() as operation:
        replay_inputs = revision_filing_replay_inputs(revision=revision, work_unit=work_unit, operation=operation)
    with bundled_indexed_authority().operation() as operation:
        draft = build_draft(
            operation=pinned_operation_for_tests(),
            modelo="720",
            period=work_unit.period,
            profile=ModeloOperatorProfile(tax_id="12345678Z", display_name="TEST DECLARANTE"),
            inputs=replay_inputs,
            schema_provider=build_runtime_schema_provider(
                modelos=("720",),
                filing_year=work_unit.filing_year,
                period=work_unit.period,
                operation=operation,
            ),
        )

    assert revision.binding_overrides == {}
    assert revision.row_binding_values == row_binding_values
    assert replay_inputs["modelo-720-asset-row-class"] == {"1": "C"}
    assert "modelo-720-asset-row-class:1" not in replay_inputs
    draft_rows = {
        (value.binding_id, value.row_index): value.value
        for value in draft.binding_values
        if value.binding_id.startswith("modelo-720-asset-row-")
    }
    assert draft_rows[("modelo-720-asset-row-class", 1)] == "C"
    assert draft_rows[("modelo-720-asset-row-country", 1)] == "AD"
    assert draft_rows[("modelo-720-asset-row-currency", 1)] == "EUR"
    assert draft_rows[("modelo-720-asset-row-identifier", 1)] == "AD-ACCOUNT-001"
    assert draft_rows[("modelo-720-asset-row-acquisition-date", 1)] == date(_SUPPORT.floor, 1, 15).isoformat()
    assert draft_rows[("modelo-720-asset-row-valuation", 1)] == Decimal("40000")


def _annual_export_snapshot(modelo: str):
    """Build the typed producer facts shared by the annual export proofs."""
    return build_filing_producer_snapshot(
        modelo=Modelo(modelo),
        taxpayer_tax_id="12345678Z",
        taxpayer_identity=TaxpayerIdentityFacts(
            legal_name=None,
            given_name="Ana",
            surnames="Prueba",
            full_name="Ana Prueba",
        ),
        presenter=PresenterIdentity(tax_id="00000000T", full_name="Gestoría Prueba"),
        model_profile=GeneralFilingProfileFacts(),
        elections=FilingElectionFacts(
            result_disposition=ResultDisposition.NEGATIVA,
            payment=PaymentElection.INGRESO,
            refund=RefundElection.COMPENSAR,
            prior_domiciliation=PriorDomiciliationElection.KEEP,
        ),
        amendment_evidence=None,
        m303_filing_facts=None,
        refund_account=None,
        charge_account=None,
        authority=pinned_operation_for_tests(),
    )


def _replayed_annual_draft(
    *,
    modelo: str,
    scalar_bindings: dict[str, Decimal],
    row_binding_values: dict[str, dict[str, str]],
    expected_values: dict[CasillaId, Decimal],
    filing_year: int = _YEAR,
    text_inputs: dict[CasillaId, str] | None = None,
):
    """Rehydrate one calculated annual revision through the public draft path."""
    work_unit = _work_unit(modelo=modelo, filing_year=filing_year, period_code="0A")
    with bundled_indexed_authority().operation() as operation:
        provider = build_runtime_schema_provider(
            modelos=(modelo,),
            filing_year=work_unit.filing_year,
            period=work_unit.period,
            operation=operation,
        )
    resolved_bound_inputs = resolve_available_bound_inputs_by_casilla_id(
        provider.get_snapshot(modelo).revision,
        scalar_bindings,
    )
    revision = _revision(
        work_unit,
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        input_values_by_casilla_id={
            **{casilla_id: canonical_decimal_string(value) for casilla_id, value in resolved_bound_inputs.items()},
            **(text_inputs or {}),
        },
        binding_overrides={
            binding_id: canonical_decimal_string(value) for binding_id, value in scalar_bindings.items()
        },
        row_binding_values=row_binding_values,
        casilla_values=expected_values,
    )
    with bundled_indexed_authority().operation() as operation:
        replay_inputs = revision_filing_replay_inputs(revision=revision, work_unit=work_unit, operation=operation)
    draft = build_draft(
        operation=pinned_operation_for_tests(),
        modelo=modelo,
        period=work_unit.period,
        profile=ModeloOperatorProfile(tax_id="12345678Z", display_name="TEST DECLARANTE"),
        inputs=replay_inputs,
        schema_provider=provider,
    )
    return draft.model_copy(update={"status": ModeloDraftStatus.APROBADO}), provider


def _parsed_field_values(parsed, field_id: str) -> tuple[object, ...]:
    return tuple(field.value for field in parsed.fields if field.field_id == field_id)


@pytest.mark.parametrize(
    ("first_withholding", "second_withholding", "expected_total", "expected_fraction"),
    (("570", "380", Decimal("950"), Decimal("0")), ("570.25", "380.50", Decimal("950.75"), Decimal("75"))),
)
def test_persisted_m180_row_bindings_export_two_records_with_control_totals(
    tmp_path: Path,
    first_withholding: str,
    second_withholding: str,
    expected_total: Decimal,
    expected_fraction: Decimal,
) -> None:
    """The canonical exporter carries two persisted property rows to disk."""
    rows = {
        "modelo-180-perceptor-row-nif": {"1": "B00015016", "2": "B00015016"},
        "modelo-180-perceptor-row-name": {"1": "ARRENDADOR UNO SL", "2": "ARRENDADOR DOS SL"},
        "modelo-180-perceptor-row-recipient-province": {"1": "28", "2": "28"},
        "modelo-180-perceptor-row-modality": {"1": "1", "2": "1"},
        "modelo-180-perceptor-row-base": {"1": "3500", "2": "1500"},
        "modelo-180-perceptor-row-withholding-percentage": {"1": "19", "2": "19"},
        "modelo-180-perceptor-row-retenciones": {"1": first_withholding, "2": second_withholding},
        "modelo-180-perceptor-row-accrual-year": {"1": str(_YEAR), "2": str(_YEAR)},
        "modelo-180-perceptor-row-property-situation": {"1": "1", "2": "1"},
        "modelo-180-perceptor-row-cadastral-reference": {
            "1": "1234567VK4713C0001XY",
            "2": "9872023VH5797S0001WX",
        },
        "modelo-180-perceptor-row-property-province": {"1": "28", "2": "28"},
        "modelo-180-perceptor-row-postal-code": {"1": "28001", "2": "28002"},
    }
    draft, provider = _replayed_annual_draft(
        modelo="180",
        scalar_bindings={
            "modelo-180-115-perceptores-anual": Decimal("2"),
            "modelo-180-115-base-anual": Decimal("5000"),
            "modelo-180-115-retenciones-anual": expected_total,
        },
        row_binding_values=rows,
        expected_values={
            validated_casilla_id("decl.total-perceptores"): Decimal("2"),
            validated_casilla_id("decl.base-total"): Decimal("5000"),
            validated_casilla_id("decl.retenciones-total"): expected_total,
        },
    )
    output_path = tmp_path / "modelo-180.txt"

    with bundled_indexed_authority().operation() as operation:
        receipt = export_draft(
            draft,
            output_path=output_path,
            producer_snapshot=_annual_export_snapshot("180"),
            schema_provider=provider,
            operation=operation,
        )
    layout = provider.get_subview("180").export_layouts[0]
    parsed = parse_export_payload(layout, output_path.read_bytes(), sources=provider.sources)

    assert receipt.byte_size == output_path.stat().st_size == 1500
    assert _parsed_field_values(parsed, "modelo-180-perc-nif") == ("B00015016", "B00015016")
    assert _parsed_field_values(parsed, "modelo-180-decl-total-perceptores") == (Decimal("2"),)
    assert _parsed_field_values(parsed, "modelo-180-decl-base-total") == (Decimal("5000.00"),)
    # Both contiguous components declare one total, so each parsed slot carries
    # the reconstructed amount. The independent wire check retains DR180's
    # positions 161-173 (euros) and 174-175 (cents).
    assert _parsed_field_values(parsed, "modelo-180-decl-retenciones-total-integer-part") == (expected_total,)
    assert _parsed_field_values(parsed, "modelo-180-decl-retenciones-total-fractional-part") == (expected_total,)
    assert output_path.read_bytes()[160:175] == f"{950:013d}{int(expected_fraction):02d}".encode("ascii")


def test_persisted_m190_row_bindings_export_optional_zero_filled_rows_with_control_totals(tmp_path: Path) -> None:
    """Optional annual-detail slots remain absent without breaking read-back."""
    rows = {
        "modelo-190-perceptor-row-nif": {"1": "B00015016", "2": "B00015016"},
        "modelo-190-perceptor-row-name": {"1": "PERCEPTOR UNO SL", "2": "PERCEPTOR DOS SL"},
        "modelo-190-perceptor-row-provincia": {"1": "28", "2": "28"},
        "modelo-190-perceptor-row-clave": {"1": "G", "2": "G"},
        "modelo-190-perceptor-row-subclave": {"1": "01", "2": "01"},
        "modelo-190-perceptor-row-percibido-dinerario": {"1": "500", "2": "100"},
        "modelo-190-perceptor-row-percibido-especie": {"1": "0", "2": "0"},
        "modelo-190-perceptor-row-retencion-practicada": {"1": "95", "2": "15"},
        "modelo-190-perceptor-row-ingreso-a-cuenta": {"1": "0", "2": "0"},
        "modelo-190-perceptor-row-territorial-deduccion": {"1": "0", "2": "0"},
    }
    draft, provider = _replayed_annual_draft(
        modelo="190",
        scalar_bindings={
            "modelo-190-percepciones-anual": Decimal("2"),
            "modelo-190-perceptor-rows-percepcion-dineraria-total": Decimal("600"),
            "modelo-190-perceptor-rows-percepcion-especie-total": Decimal("0"),
            "modelo-190-perceptor-rows-incapacidad-dineraria-total": Decimal("0"),
            "modelo-190-perceptor-rows-incapacidad-especie-total": Decimal("0"),
            "modelo-190-perceptor-rows-retencion-practicada-total": Decimal("110"),
            "modelo-190-perceptor-rows-ingreso-a-cuenta-total": Decimal("0"),
            "modelo-190-perceptor-rows-incapacidad-retencion-total": Decimal("0"),
            "modelo-190-perceptor-rows-incapacidad-ingreso-a-cuenta-total": Decimal("0"),
        },
        row_binding_values=rows,
        expected_values={
            validated_casilla_id("decl.total-percepciones"): Decimal("2"),
            validated_casilla_id("decl.percepciones-total"): Decimal("600"),
            validated_casilla_id("decl.retenciones-total"): Decimal("110"),
        },
    )
    output_path = tmp_path / "modelo-190.txt"

    with bundled_indexed_authority().operation() as operation:
        receipt = export_draft(
            draft,
            output_path=output_path,
            producer_snapshot=_annual_export_snapshot("190"),
            schema_provider=provider,
            operation=operation,
        )
    layout = provider.get_subview("190").export_layouts[0]
    parsed = parse_export_payload(layout, output_path.read_bytes(), sources=provider.sources)

    assert receipt.byte_size == output_path.stat().st_size == 1500
    assert _parsed_field_values(parsed, "modelo-190-perc-nif") == ("B00015016", "B00015016")
    # This optional unsigned-integer slot uses zero fill, and zero is a valid
    # count. The wire alone cannot distinguish absent input from measured zero.
    assert _parsed_field_values(parsed, "modelo-190-perc-descendientes-menores-3-total") == (
        Decimal("0"),
        Decimal("0"),
    )
    assert output_path.read_bytes()[722:723] == output_path.read_bytes()[1222:1223] == b"0"
    assert _parsed_field_values(parsed, "modelo-190-decl-total-percepciones") == (Decimal("2"),)
    assert _parsed_field_values(parsed, "modelo-190-decl-percepciones-total") == (Decimal("600.00"),)
    # DR190's contiguous euros (161-173) and cents (174-175) slots declare one
    # total. Parsing reconstructs it in both slots while preserving wire bytes.
    assert _parsed_field_values(parsed, "modelo-190-decl-retenciones-total-integer-part") == (Decimal("110.00"),)
    assert _parsed_field_values(parsed, "modelo-190-decl-retenciones-total-fractional-digits") == (Decimal("110.00"),)
    assert output_path.read_bytes()[160:175] == f"{110:013d}00".encode("ascii")


_M190_2022_TEXT_CONTACT_FIELDS: dict[str, CasillaId] = {
    "modelo-190-decl-persona-contacto-telefono": validated_casilla_id("decl.persona-contacto-telefono"),
    "modelo-190-decl-persona-contacto-nombre": validated_casilla_id("decl.persona-contacto-nombre"),
    "modelo-190-decl-correo-electronico": validated_casilla_id("decl.correo-electronico"),
    "modelo-190-decl-numero-identificativo": validated_casilla_id("decl.numero-identificativo"),
    "modelo-190-decl-numero-identificativo-anterior": validated_casilla_id("decl.numero-identificativo-anterior"),
}


def _m190_2022_draft(*, text_inputs: dict[CasillaId, str] | None = None):
    """Replay one calculated Modelo 190 2022 revision with a single perceptor."""
    return _replayed_annual_draft(
        modelo="190",
        filing_year=_SUPPORT.floor,
        scalar_bindings={
            "modelo-190-percepciones-anual": Decimal("1"),
            "modelo-190-perceptor-rows-percepcion-dineraria-total": Decimal("600"),
            "modelo-190-perceptor-rows-percepcion-especie-total": Decimal("0"),
            "modelo-190-perceptor-rows-incapacidad-dineraria-total": Decimal("0"),
            "modelo-190-perceptor-rows-incapacidad-especie-total": Decimal("0"),
            "modelo-190-perceptor-rows-retencion-practicada-total": Decimal("110"),
            "modelo-190-perceptor-rows-ingreso-a-cuenta-total": Decimal("0"),
            "modelo-190-perceptor-rows-incapacidad-retencion-total": Decimal("0"),
            "modelo-190-perceptor-rows-incapacidad-ingreso-a-cuenta-total": Decimal("0"),
        },
        row_binding_values={
            "modelo-190-perceptor-row-nif": {"1": "B00015016"},
            "modelo-190-perceptor-row-name": {"1": "PERCEPTOR UNO SL"},
            "modelo-190-perceptor-row-provincia": {"1": "28"},
            "modelo-190-perceptor-row-clave": {"1": "G"},
            "modelo-190-perceptor-row-subclave": {"1": "01"},
            "modelo-190-perceptor-row-percibido-dinerario": {"1": "600"},
            "modelo-190-perceptor-row-percibido-especie": {"1": "0"},
            "modelo-190-perceptor-row-retencion-practicada": {"1": "110"},
            "modelo-190-perceptor-row-ingreso-a-cuenta": {"1": "0"},
            "modelo-190-perceptor-row-territorial-deduccion": {"1": "0"},
        },
        expected_values={
            validated_casilla_id("decl.total-percepciones"): Decimal("1"),
            validated_casilla_id("decl.percepciones-total"): Decimal("600"),
            validated_casilla_id("decl.retenciones-total"): Decimal("110"),
        },
        text_inputs=text_inputs,
    )


def _parsed_declarante_fields(parsed) -> dict[str, tuple[str, object]]:
    return {
        field.field_id: (field.raw, field.value)
        for field in parsed.fields
        if field.field_id in _M190_2022_TEXT_CONTACT_FIELDS
    }


def test_absent_m190_2022_text_contact_fields_stay_absent_and_blank_fill_the_record(tmp_path: Path) -> None:
    """Empty contact and identity slots carry the design's own fill and read back as absent.

    Before text absence was typed, these casillas calculated as a numeric zero and
    the canonical parser read the zero-filled identifier slots back as the text
    ``"0"``. The record design lets a filer leave all five empty.
    """
    draft, provider = _m190_2022_draft()
    output_path = tmp_path / "modelo-190-2022.txt"

    with bundled_indexed_authority().operation() as operation:
        export_draft(
            draft,
            output_path=output_path,
            producer_snapshot=_annual_export_snapshot("190"),
            schema_provider=provider,
            operation=operation,
        )
    layout = provider.get_subview("190").export_layouts[0]
    fields = {field.id: field for record in layout.records for field in record.fields}
    parsed = _parsed_declarante_fields(
        parse_export_payload(layout, output_path.read_bytes(), sources=provider.sources),
    )

    draft_values = {value.casilla_id: value for value in draft.values}
    for field_id, casilla_id in _M190_2022_TEXT_CONTACT_FIELDS.items():
        assert draft_values[casilla_id].value is None
        assert fields[field_id].required is False
        raw, value = parsed[field_id]
        fill = "0" if fields[field_id].padding == "left_zero" else " "
        assert raw == fill * len(raw), f"{field_id} carried {raw!r} instead of its declared fill"
        assert value is None, f"{field_id} read back {value!r} for a slot the filer left empty"
    assert not any(finding.casilla_id in _M190_2022_TEXT_CONTACT_FIELDS.values() for finding in draft.findings)


def test_populated_m190_2022_text_contact_fields_round_trip_through_the_fichero(tmp_path: Path) -> None:
    supplied = {
        validated_casilla_id("decl.persona-contacto-telefono"): "600123456",
        validated_casilla_id("decl.persona-contacto-nombre"): "PERSONA DE CONTACTO",
        validated_casilla_id("decl.correo-electronico"): "contacto@example.org",
        validated_casilla_id("decl.numero-identificativo"): "1901234567890",
        validated_casilla_id("decl.numero-identificativo-anterior"): "1909876543210",
    }
    draft, provider = _m190_2022_draft(text_inputs=supplied)
    output_path = tmp_path / "modelo-190-2022-contact.txt"

    with bundled_indexed_authority().operation() as operation:
        export_draft(
            draft,
            output_path=output_path,
            producer_snapshot=_annual_export_snapshot("190"),
            schema_provider=provider,
            operation=operation,
        )
    layout = provider.get_subview("190").export_layouts[0]
    parsed = _parsed_declarante_fields(
        parse_export_payload(layout, output_path.read_bytes(), sources=provider.sources),
    )

    # The 190 design writes every alphanumeric field in upper case unless the field says otherwise,
    # and the e-mail field does not, so the address comes back as the design writes it.
    assert {_M190_2022_TEXT_CONTACT_FIELDS[field_id]: value for field_id, (_raw, value) in parsed.items()} == {
        field_id: value.upper() for field_id, value in supplied.items()
    }


@pytest.mark.parametrize("missing_row", ("1", "2"))
@pytest.mark.parametrize("missing_value", (None, "", " "))
def test_m180_required_row_binding_refuses_before_any_export_bytes_are_written(
    tmp_path: Path, missing_row: str, missing_value: str | None
) -> None:
    """A required property field cannot become an accepted blank wire slot."""
    rows = {
        "modelo-180-perceptor-row-nif": {"1": "B00015016"},
        "modelo-180-perceptor-row-name": {"1": "ARRENDADOR UNO SL"},
        "modelo-180-perceptor-row-recipient-province": {"1": "28"},
        "modelo-180-perceptor-row-modality": {"1": "1"},
        "modelo-180-perceptor-row-base": {"1": "3000"},
        "modelo-180-perceptor-row-withholding-percentage": {"1": "19"},
        "modelo-180-perceptor-row-retenciones": {"1": "570"},
        "modelo-180-perceptor-row-property-situation": {"1": "1"},
        "modelo-180-perceptor-row-cadastral-reference": {"1": "1234567VK4713C0001XY"},
        "modelo-180-perceptor-row-postal-code": {"1": "28001"},
    }
    # A province in the other row cannot discharge this row's requirement.
    rows = {binding_id: {"1": values["1"], "2": values["1"]} for binding_id, values in rows.items()}
    rows["modelo-180-perceptor-row-cadastral-reference"]["2"] = "9872023VH5797S0001WX"
    rows["modelo-180-perceptor-row-postal-code"]["2"] = "28002"
    rows["modelo-180-perceptor-row-property-province"] = {"2" if missing_row == "1" else "1": "28"}
    if missing_value is not None:
        rows["modelo-180-perceptor-row-property-province"][missing_row] = missing_value
    draft, provider = _replayed_annual_draft(
        modelo="180",
        scalar_bindings={
            "modelo-180-115-perceptores-anual": Decimal("2"),
            "modelo-180-115-base-anual": Decimal("6000"),
            "modelo-180-115-retenciones-anual": Decimal("1140"),
        },
        row_binding_values=rows,
        expected_values={
            validated_casilla_id("decl.total-perceptores"): Decimal("2"),
            validated_casilla_id("decl.base-total"): Decimal("6000"),
            validated_casilla_id("decl.retenciones-total"): Decimal("1140"),
        },
    )
    output_path = tmp_path / "modelo-180-incomplete.txt"
    snapshot = provider.get_snapshot("180")
    province = next(
        casilla for casilla in snapshot.revision.casillas if casilla.semantic_role == "payee_inmueble_provincia"
    )
    assert province.required
    # Refusal must honor the casilla, even though the generated wire slot is optional.
    field = next(
        field
        for record in provider.get_subview("180").export_layouts[0].records
        for field in record.fields
        if field.id == "modelo-180-perc-inmueble-provincia"
    )
    assert not field.required

    with (
        pytest.raises(FilingExportValidationError, match="modelo-180-perc-inmueble-provincia") as exc_info,
        bundled_indexed_authority().operation() as operation,
    ):
        export_draft(
            draft,
            output_path=output_path,
            producer_snapshot=_annual_export_snapshot("180"),
            schema_provider=provider,
            operation=operation,
        )

    assert f"binding-row {missing_row}" in str(exc_info.value)
    assert not output_path.exists()


def _m232_row(index: int) -> Modelo232VinculadaRow:
    return Modelo232VinculadaRow(
        nif=f"A1234567{index}",
        nombre=f"Vinculada {index}",
        pais="ES",
        tipo_vinculacion="A",
        tipo_operacion="01",
        metodo="1A",
        importe=Decimal(f"{index}25000"),
    )


def test_persisted_m232_rows_produce_no_replay_inputs_when_absent() -> None:
    """An M232 revision with no related-party rows contributes no vinculada keys.

    The empty case the finding asks for: without it the one-row assertion below
    could pass on a projection that emitted the slots unconditionally.
    """
    work_unit = _work_unit(modelo="232", filing_year=_YEAR, period_code="0A")
    revision = _revision(work_unit)

    with bundled_indexed_authority().operation() as operation:
        replay_inputs = revision_filing_replay_inputs(revision=revision, work_unit=work_unit, operation=operation)

    assert not [key for key in replay_inputs if str(key).startswith("vinculada-")]


def test_persisted_m232_row_reaches_filing_replay() -> None:
    """A persisted related-party row is projected into its positional casillas.

    A valid M232 revision could retain operator-supplied rows in encrypted
    storage while replay produced nothing for them, silently losing the rows
    during export or filing reconstruction.
    """
    work_unit = _work_unit(modelo="232", filing_year=_YEAR, period_code="0A")
    row = _m232_row(1)
    revision = _revision(work_unit, detail_rows=(row,))

    with bundled_indexed_authority().operation() as operation:
        replay_inputs = revision_filing_replay_inputs(revision=revision, work_unit=work_unit, operation=operation)

    assert replay_inputs["vinculada-1-nif"] == row.nif
    assert replay_inputs["vinculada-1-tipo-vinculacion"] == row.tipo_vinculacion
    assert replay_inputs["vinculada-1-tipo-operacion"] == row.tipo_operacion
    assert replay_inputs["vinculada-1-metodo-valoracion"] == row.metodo
    assert replay_inputs["vinculada-1-importe"] == "125000"


def test_persisted_m232_rows_fill_every_declared_row_slot() -> None:
    """Five rows populate all five slots, each in its own positional casilla.

    Row order is the slot order, so a projection that collapsed rows onto one
    slot or dropped the tail would surface here rather than in an export diff.
    """
    work_unit = _work_unit(modelo="232", filing_year=_YEAR, period_code="0A")
    rows = tuple(_m232_row(index) for index in range(1, 6))
    revision = _revision(work_unit, detail_rows=rows)

    with bundled_indexed_authority().operation() as operation:
        replay_inputs = revision_filing_replay_inputs(revision=revision, work_unit=work_unit, operation=operation)

    for index, row in enumerate(rows, start=1):
        assert replay_inputs[f"vinculada-{index}-nif"] == row.nif
        assert replay_inputs[f"vinculada-{index}-importe"] == str(row.importe)
    assert len([key for key in replay_inputs if str(key).endswith("-nif") and str(key).startswith("vinculada-")]) == 5


def test_m232_replay_keys_are_declared_casillas_of_the_resolved_revision() -> None:
    """Every projected key names a casilla the law-resolved revision declares.

    Guards against the projection inventing coordinates: an id that no casilla
    declares would be dropped downstream exactly as silently as no id at all.
    """
    work_unit = _work_unit(modelo="232", filing_year=_YEAR, period_code="0A")
    revision = _revision(work_unit, detail_rows=(_m232_row(1),))
    resolved_revision = _resolved_revision(modelo="232", filing_year=_YEAR, period_code="0A")
    declared = {casilla.id for casilla in resolved_revision.casillas}

    with bundled_indexed_authority().operation() as operation:
        replay_inputs = revision_filing_replay_inputs(revision=revision, work_unit=work_unit, operation=operation)

    projected = {key for key in replay_inputs if str(key).startswith("vinculada-")}
    assert projected
    assert projected <= declared
