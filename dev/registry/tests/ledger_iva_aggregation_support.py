"""Shared helpers for ledger IVA aggregation binding tests."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import lru_cache
from typing import Final

from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.application.calculations.iva_compensation_annual_partition import (
    resolve_iva_compensation_annual_partition_binding_values,
)
from cadrumo.application.calculations.m303_carry_ingress import normalize_m303_carry_observation_envelope
from cadrumo.application.calculations.observations_repository import (
    ObservationEnvelopePayload,
    ResultDispositionProjection,
)
from cadrumo.core.aggregation import BindingAggregation, BindingAggregationOp, BindingSourceKind
from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.iva_deduction_fact import IvaDeductionEvidenceAuthority, IvaDeductionFactKind
from cadrumo.core.period import Period
from cadrumo.core.result_disposition import ResultDisposition
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.binding_selector_utils import provider_member
from cadrumo.domain.calculations.registry.bindings import (
    RegistryModeloObservation,
    resolve_available_bound_inputs_by_casilla_id,
)
from cadrumo.domain.calculations.registry.formula_runtime import RegistryCalculationResult, calculate_registry_snapshot
from cadrumo.domain.calculations.registry.ids import BindingId
from cadrumo.domain.calculations.registry.iva_cash_accounting_vocabulary import (
    require_iva_cash_accounting_treatment,
)
from cadrumo.domain.calculations.registry.iva_category_catalogue import require_iva_category
from cadrumo.domain.calculations.registry.iva_deduction_catalogue import (
    require_iva_deduction_evidence_authority,
    require_iva_deduction_fact_kind,
)
from cadrumo.domain.calculations.registry.iva_flow_catalogue import require_iva_flow_direction
from cadrumo.domain.calculations.registry.iva_legal_vocabulary import require_iva_exemption_article
from cadrumo.domain.calculations.registry.iva_rate_kind_catalogue import require_iva_rate_kind
from cadrumo.domain.calculations.registry.ledger_iva_bindings import (
    IvaLedgerObservation,
    LedgerIvaProvider,
    resolve_ledger_iva_aggregation_binding_values,
)
from cadrumo.domain.calculations.registry.result_casillas import (
    derive_result_disposition,
    result_disposition_casilla_ids,
)
from cadrumo.domain.calculations.registry.schema import BindingDefinition, ModeloRevision
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope, revision_covering
from cadrumo.domain.calculations.registry.tests.relation_fixture import (
    relation_prefill_values_as_binding_values,
    resolve_relation_values_from_observations,
)
from cadrumo.domain.iva.deduction_facts import (
    IvaDeductionClassificationProvenance,
    required_deduction_evidence_authority,
)
from cadrumo.domain.iva.flow import IvaFlowDirection
from cadrumo.domain.iva.schema import (
    IvaCashAccountingTreatment,
    IvaCategory,
    IvaExemptionArticle,
    IvaLedgerObservationRole,
    IvaRateKind,
)
from cadrumo.domain.iva_compensation.filed_derivation import M303CompensationBasis
from dev.registry.compiler.authority import compiled_bundled_authority

_FIXTURE_YEAR = filing_year_envelope().horizon - 1
"""The year the fixture rows are dated in: the latest filing year whose four quarters have closed."""

_M303_APP_FILING_CAPTURED_AT = datetime(_FIXTURE_YEAR + 2, 1, 20, 9, 0, 0, tzinfo=UTC)


def ledger_iva_aggregation_deduction_provenance(
    kind: IvaDeductionFactKind,
    *,
    source_locator: str,
    effective_date: date = date(_FIXTURE_YEAR, 6, 15),
) -> IvaDeductionClassificationProvenance:
    """Build fixture provenance from the production kind-to-authority contract."""
    return IvaDeductionClassificationProvenance(
        authority=required_deduction_evidence_authority(
            kind, effective_date=effective_date, authority=compiled_bundled_authority()
        ),
        source_locator=source_locator,
        evidence_digest="a" * 64,
    )


def general_settlement_observations(
    *,
    exercise: int,
    devengado: Decimal,
    deducible: Decimal,
    ledger_id_prefix: str = "",
) -> tuple[IvaLedgerObservation, IvaLedgerObservation]:
    """One general-rate devengado and one general-rate deducible settlement row for the 15th of March."""
    return (
        IvaLedgerObservation(
            ledger_id=f"{ledger_id_prefix}devengado-general",
            transaction_date=date(exercise, 3, 15),
            category=IvaCategory("domestic_general"),
            rate_kind=IvaRateKind("general"),
            flow_direction=IvaFlowDirection.from_registry("repercutido"),
            base_amount=Decimal("0"),
            iva_amount=devengado,
            observation_role=IvaLedgerObservationRole.SETTLEMENT,
        ),
        IvaLedgerObservation(
            ledger_id=f"{ledger_id_prefix}deducible-general",
            transaction_date=date(exercise, 3, 15),
            category=IvaCategory("domestic_general"),
            rate_kind=IvaRateKind("general"),
            flow_direction=IvaFlowDirection.from_registry("soportado"),
            base_amount=Decimal("0"),
            iva_amount=deducible,
            deduction_fact_kind=IvaDeductionFactKind.from_registry("domestic_current"),
            deduction_provenance=ledger_iva_aggregation_deduction_provenance(
                IvaDeductionFactKind.from_registry("domestic_current"),
                source_locator=f"invoice:{ledger_id_prefix}deducible-general",
            ),
            observation_role=IvaLedgerObservationRole.SETTLEMENT,
        ),
    )


M303_AUTOREPERCUTIDO_INTERIOR_DEVENGADO_CASILLA: CasillaId = validated_casilla_id(
    "iva.autorepercutido.interior.devengado"
)
M303_AUTOREPERCUTIDO_INTERIOR_DEDUCIBLE_CASILLA: CasillaId = validated_casilla_id(
    "iva.autorepercutido.interior.deducible"
)
M303_AUTOREPERCUTIDO_INTRACOMUNITARIA_DEVENGADO_CASILLA: CasillaId = validated_casilla_id(
    "iva.autorepercutido.intracomunitaria.devengado"
)
M303_AUTOREPERCUTIDO_INTRACOMUNITARIA_DEDUCIBLE_CASILLA: CasillaId = validated_casilla_id(
    "iva.autorepercutido.intracomunitaria.deducible"
)
M303_SOPORTADO_IMPORTACIONES_CASILLA: CasillaId = validated_casilla_id("iva.soportado.importaciones")
M303_CUOTA_DEVENGADA_TOTAL_CASILLA: CasillaId = validated_casilla_id("iva.cuota-devengada-total")
M303_CUOTA_DEDUCIBLE_TOTAL_CASILLA: CasillaId = validated_casilla_id("iva.cuota-deducible-total")
M303_RESULTADO_REGIMEN_GENERAL_CASILLA: CasillaId = validated_casilla_id("iva.resultado-regimen-general")
M303_COMPENSACION_GENERADA_PERIODO_CASILLA: CasillaId = validated_casilla_id("iva.compensacion-generada-periodo")
M390_CUOTA_DEVENGADA_TOTAL_CASILLA: CasillaId = validated_casilla_id("iva.anual.cuota-devengada-total")
M390_CUOTA_DEDUCIBLE_TOTAL_CASILLA: CasillaId = validated_casilla_id("iva.anual.cuota-deducible-total")
M390_RESULTADO_REGIMEN_GENERAL_CASILLA: CasillaId = validated_casilla_id("iva.anual.resultado-regimen-general")
M390_RECONCILIACION_DEVENGADA_303_CASILLA: CasillaId = validated_casilla_id("iva.anual.reconciliacion.devengada-303")
M390_RECONCILIACION_DEDUCIBLE_303_CASILLA: CasillaId = validated_casilla_id("iva.anual.reconciliacion.deducible-303")
M390_RECONCILIACION_RESULTADO_303_CASILLA: CasillaId = validated_casilla_id("iva.anual.reconciliacion.resultado-303")
M390_COMPENSACION_ULTIMO_PERIODO_97_CASILLA: CasillaId = validated_casilla_id(
    "iva.anual.compensacion-ultimo-periodo-97"
)
M390_COMPENSACION_GENERADA_EJERCICIO_NO_97_CASILLA: CasillaId = validated_casilla_id(
    "iva.anual.compensacion-generada-ejercicio-no-97"
)
M303_REPERCUTIDO_GENERAL_BASE_CASILLA: CasillaId = validated_casilla_id("07")
M303_SOPORTADO_INTERIORES_BASE_CASILLA: CasillaId = validated_casilla_id("28")
M303_REPERCUTIDO_GENERAL_CUOTA_CASILLA: CasillaId = validated_casilla_id("09")
M303_SOPORTADO_INTERIORES_CUOTA_CASILLA: CasillaId = validated_casilla_id("29")
M303_REPERCUTIDO_SUPER_REDUCIDO_BASE_CASILLA: CasillaId = validated_casilla_id("01")
M303_REPERCUTIDO_REDUCIDO_BASE_CASILLA: CasillaId = validated_casilla_id("04")


@lru_cache(maxsize=1)
def modelo_303_revision() -> ModeloRevision:
    modelo = compiled_bundled_authority().modelo("303")
    return modelo.revisions[str(revision_covering("303", filing_year_envelope().floor).id)]


def ledger_iva_aggregation_binding(binding_id: str = "modelo-303-iva-repercutido-general-cuota") -> BindingDefinition:
    return next(item for item in modelo_303_revision().bindings if item.id == binding_id)


def with_selector(binding: BindingDefinition, **updates: object) -> BindingDefinition:
    provider = provider_member(binding, LedgerIvaProvider)
    return binding.model_copy(update={"provider": provider.model_copy(update=updates)})


def with_aggregation(binding: BindingDefinition, op: BindingAggregationOp) -> BindingDefinition:
    return binding.model_copy(update={"aggregation": BindingAggregation(op=op)})


def _filing_result_disposition(
    result: RegistryCalculationResult, *, filing_year: int, period: str, authority: PinnedAuthorityOperation
) -> ResultDisposition:
    """Use the production result-disposition resolver at this test filing boundary."""
    casilla_ids = result_disposition_casilla_ids("303", authority=authority)
    assert casilla_ids is not None
    disposition = derive_result_disposition(
        "303",
        {casilla_id: Decimal(result.values[casilla_id]) for casilla_id in casilla_ids},
        period=Period.from_year_and_code(filing_year, period),
        authority=authority,
    )
    assert disposition is not None
    return disposition


#: The tiers on which a real line always carries a rate, so a fixture that omits
#: one is modelling a row no production path can mint.
_DOMESTIC_RATE_TIERS: Final[frozenset[str]] = frozenset({"general", "reduced", "super_reduced"})


def ledger_iva_aggregation_rate_kind(value: str, *, effective_date: date = date(_FIXTURE_YEAR, 6, 15)) -> IvaRateKind:
    """Resolve a fixture token through the same dated governed catalogue as production."""
    return require_iva_rate_kind(value, effective_date=effective_date, authority=compiled_bundled_authority())


def ledger_iva_aggregation_category(value: str, *, effective_date: date = date(_FIXTURE_YEAR, 6, 15)) -> IvaCategory:
    """Resolve a fixture category through the dated governed catalogue."""
    return require_iva_category(value, effective_date=effective_date, authority=compiled_bundled_authority())


def ledger_iva_aggregation_flow(value: str, *, effective_date: date = date(_FIXTURE_YEAR, 6, 15)) -> IvaFlowDirection:
    """Resolve a fixture flow through the dated governed catalogue."""
    return require_iva_flow_direction(value, effective_date=effective_date, authority=compiled_bundled_authority())


def exemption(value: str, *, effective_date: date = date(_FIXTURE_YEAR, 6, 15)) -> IvaExemptionArticle:
    """Resolve a fixture exemption through the dated governed catalogue."""
    return require_iva_exemption_article(value, effective_date=effective_date, authority=compiled_bundled_authority())


def cash_treatment(value: str, *, effective_date: date = date(_FIXTURE_YEAR, 6, 15)) -> IvaCashAccountingTreatment:
    """Resolve a fixture cash treatment through the dated governed catalogue."""
    return require_iva_cash_accounting_treatment(
        value, effective_date=effective_date, authority=compiled_bundled_authority()
    )


def deduction_kind(value: str, *, effective_date: date = date(_FIXTURE_YEAR, 6, 15)) -> IvaDeductionFactKind:
    """Resolve a fixture deduction kind through the dated governed catalogue."""
    return require_iva_deduction_fact_kind(value, effective_date=effective_date, authority=compiled_bundled_authority())


def deduction_authority(
    value: str,
    *,
    effective_date: date = date(_FIXTURE_YEAR, 6, 15),
) -> IvaDeductionEvidenceAuthority:
    """Resolve fixture evidence authority through the dated governed catalogue."""
    return require_iva_deduction_evidence_authority(
        value, effective_date=effective_date, authority=compiled_bundled_authority()
    )


def ledger_iva_aggregation_observation(
    *,
    ledger_id: str = "ledger-1",
    txn_date: date = date(_FIXTURE_YEAR, 6, 15),
    category: IvaCategory | None = None,
    exemption_article: IvaExemptionArticle | None = None,
    rate_kind: IvaRateKind | None = None,
    flow: IvaFlowDirection | None = None,
    base: Decimal = Decimal("1000"),
    iva: Decimal = Decimal("210"),
    recargo: Decimal = Decimal("0"),
    applied_rate: Decimal | None = None,
    deduction_fact_kind: IvaDeductionFactKind | None = None,
    deduction_authority: IvaDeductionEvidenceAuthority | None = None,
) -> IvaLedgerObservation:
    """Build an observation fixture, requiring the rate on the domestic tiers.

    ``applied_rate`` is MANDATORY whenever ``rate_kind`` is general, reducido or
    super-reducido, because every production path that mints such an observation
    supplies it: the ledger classifier refuses a transaction with no ``iva_rate``
    before classification and derives the tier FROM the rate, and the invoice
    classifier reads the rate off the line's slot. A fixture omitting it models a
    row production cannot produce, which is how a binding narrowed to a specific
    rate came to look like a silent under-declaration when it was not.

    It is NOT defaulted from ``rate_kind``, and that is deliberate rather than
    ergonomic. Deriving a rate from a tier is the one inference production
    explicitly refuses: the tier-to-rate mapping is date-dependent, so it answers
    "what does this tier mean today" when the question is "what was this line
    actually charged". A tier default would be silently wrong for exactly the
    rows this matters for -- a 2024 reducido line charged 7,5 % or 5 %, or a
    super-reducido line charged 2 % -- and the fixture would pass while encoding
    a rate the statute did not offer on that date.

    Left optional for every other tier, where production legitimately leaves it
    unset: an exempt or not-subject line carries no rate to state.
    """
    selected_rate_kind = rate_kind or ledger_iva_aggregation_rate_kind("general", effective_date=txn_date)
    selected_category = category or ledger_iva_aggregation_category("domestic_general", effective_date=txn_date)
    selected_flow = flow or ledger_iva_aggregation_flow("repercutido", effective_date=txn_date)
    if selected_rate_kind in _DOMESTIC_RATE_TIERS and applied_rate is None:
        raise AssertionError(
            f"fixture builds a {selected_rate_kind.value} observation with no applied_rate; "
            "every production path supplies one on the domestic tiers, so this models "
            "a row that cannot occur. State the rate the line carried.",
        )
    if deduction_fact_kind is None and deduction_authority is not None:
        raise AssertionError("deduction evidence authority cannot be stated without its fact kind")
    if deduction_fact_kind is not None and deduction_authority not in {
        None,
        required_deduction_evidence_authority(
            deduction_fact_kind, effective_date=txn_date, authority=compiled_bundled_authority()
        ),
    }:
        raise AssertionError("fixture deduction authority disagrees with the production kind-to-authority contract")
    deduction_provenance = (
        ledger_iva_aggregation_deduction_provenance(
            deduction_fact_kind,
            source_locator=f"test-ledger:{ledger_id}",
            effective_date=txn_date,
        )
        if deduction_fact_kind is not None
        else None
    )
    return IvaLedgerObservation(
        ledger_id=ledger_id,
        transaction_date=txn_date,
        category=selected_category,
        exemption_article=exemption_article,
        rate_kind=selected_rate_kind,
        flow_direction=selected_flow,
        base_amount=base,
        iva_amount=iva,
        recargo_amount=recargo,
        applied_rate=applied_rate,
        deduction_fact_kind=deduction_fact_kind,
        deduction_provenance=deduction_provenance,
        observation_role=IvaLedgerObservationRole.SETTLEMENT,
    )


def revision_with_bindings(*bindings: BindingDefinition) -> ModeloRevision:
    return modelo_303_revision().model_copy(update={"bindings": bindings})


def calculate_303_from_observations(
    *,
    filing_year: int,
    period: str,
    observations: tuple[IvaLedgerObservation, ...],
    compensacion_pendiente_anteriores: Decimal = Decimal("0"),
    operator_inputs: Mapping[CasillaId, Decimal] | None = None,
) -> RegistryCalculationResult:
    # Stays on ``compiled_bundled_authority()`` (unlike the M390 helper below):
    # M303 snapshots include the compiled annual-Orden authority, and the
    # production access point is the only source of that cross-cutting
    # projection -- bypassing it via ``load_registry_tree`` would silently
    # produce a partial snapshot rather than a scoped one.
    snapshot = compiled_bundled_authority().snapshot("303", filing_year=filing_year, period=period)
    declared_binding_ids = {binding.id for binding in snapshot.revision.bindings}
    # Profile-sourced pins apply only where the edition declares the binding;
    # an edition that keeps the box as operator input has nothing to pin.
    profile_pins = {
        binding_id: value
        for binding_id, value in (
            ("modelo-303-compensacion-pendiente-anteriores", compensacion_pendiente_anteriores),
            ("modelo-303-autoconsumo-promotor-base", Decimal("0")),
            ("modelo-303-profile-state-attribution-ratio", Decimal("100")),
        )
        if binding_id in declared_binding_ids
    }
    binding_values = {
        **profile_pins,
        **resolve_ledger_iva_aggregation_binding_values(snapshot.revision, observations),
    }
    inputs = {
        **resolve_available_bound_inputs_by_casilla_id(snapshot.revision, binding_values),
        **(operator_inputs or {}),
    }
    return calculate_registry_snapshot(
        snapshot,
        operation=pinned_operation_for_tests(),
        inputs=inputs,
        binding_values=binding_values,
        date_context={"filing_period": observations[-1].transaction_date},
    )


def _empty_register_bienes_inversion_binding_values(
    revision: ModeloRevision,
) -> dict[BindingId, Decimal]:
    """Zero the capital-goods regularización bindings for a no-register scenario.

    These annual ledger/303 reconciliation fixtures carry no bienes de inversión
    register, so the ``bienes_inversion_regularizacion`` source resolves to its
    empty-register zero (LIVA arts. 107-110): nothing acquired, nothing to
    regularise. This mirrors the empty-register branch of the live
    ``BienesInversionRegularizacionSourceResolver``, keeping the fixture faithful
    to the calculate-path mesh without pulling a profile register into a pure
    registry-engine test.
    """
    return {
        binding.id: Decimal("0.00")
        for binding in revision.bindings
        if binding.source == BindingSourceKind.BIENES_INVERSION_REGULARIZACION
    }


def calculate_390_from_observations_and_303_filings(
    *,
    filing_year: int,
    observations: tuple[IvaLedgerObservation, ...],
    quarterly_results: dict[str, RegistryCalculationResult],
    operator_inputs: Mapping[CasillaId, Decimal] | None = None,
) -> RegistryCalculationResult:
    snapshot = compiled_bundled_authority().snapshot(
        "390",
        filing_year=filing_year,
        period="0A",
        grade=RegistryAuthorityGrade.CALCULATION,
    )
    ledger_binding_values = resolve_ledger_iva_aggregation_binding_values(snapshot.revision, observations)
    m303_observations = tuple(
        RegistryModeloObservation(
            modelo="303",
            filing_year=filing_year,
            period=period,
            observations=result.observations,
        )
        for period, result in quarterly_results.items()
    )
    with bundled_indexed_authority().operation() as operation:
        normalized_m303_envelopes = tuple(
            normalize_m303_carry_observation_envelope(
                ObservationEnvelopePayload(
                    observation=observation,
                    captured_at=_M303_APP_FILING_CAPTURED_AT,
                    source_kind="app_filing",
                    stamped_revision_id=str(
                        compiled_bundled_authority()
                        .snapshot(
                            "303",
                            filing_year=filing_year,
                            period=period,
                        )
                        .revision.id
                    ),
                    result_disposition=ResultDispositionProjection(
                        disposition=_filing_result_disposition(
                            result, filing_year=filing_year, period=period, authority=operation
                        ),
                        provenance_kind="app_filing",
                        provenance_locator=f"test-local-filing:{filing_year}:{period}",
                    ),
                    m303_compensation_basis=M303CompensationBasis.RESULTADO,
                ),
                operation=operation,
            )
            for (period, result), observation in zip(
                quarterly_results.items(),
                m303_observations,
                strict=True,
            )
        )
    relation_values = resolve_relation_values_from_observations(
        snapshot.revision,
        m303_observations,
        filing_year=filing_year,
        period="0A",
    )
    relation_binding_values = relation_prefill_values_as_binding_values(snapshot.revision, relation_values, period="0A")
    with bundled_indexed_authority().operation() as operation:
        annual_partition_values = resolve_iva_compensation_annual_partition_binding_values(
            snapshot.revision,
            normalized_m303_envelopes,
            filing_year=filing_year,
            operation=operation,
        )
    binding_values = {
        **ledger_binding_values,
        **relation_binding_values,
        **annual_partition_values,
        **_empty_register_bienes_inversion_binding_values(snapshot.revision),
    }
    inputs = {
        **resolve_available_bound_inputs_by_casilla_id(snapshot.revision, binding_values),
        **(operator_inputs or {}),
    }
    return calculate_registry_snapshot(
        snapshot,
        operation=pinned_operation_for_tests(),
        inputs=inputs,
        binding_values=binding_values,
        date_context={"filing_period": date(filing_year, 12, 31)},
    )
