"""M180/M190/M193 renta annual reconciliations fold LIVE.

Three cross-modelo annual reconciliations are proven end-to-end on the
LIVE operator calculate path
(:func:`calculate_modelo_revision_from_bucket_aggregation_with_diagnostics`).
Each annual summary modelo derives its declarante totals by folding the four
quarterly source filings (1T-4T) through the enrolled
:class:`RelationPrefillSourceResolver`:

* **Modelo 180** (revision ``2023-y-siguientes``) folds **Modelo 115** quarterly
  retención-de-alquileres monetary filings. Source casilla ids ``02`` (base)
  and ``03`` (retenciones) feed ``decl.base-total`` /
  ``decl.retenciones-total`` via ``copy``-from-relation formulas.
  ``decl.total-perceptores`` comes from the dedicated per-perceptor retención
  store, because quarterly perceptor counts double-count recurring perceptors.
* **Modelo 190** is the counter-case: every edition totals its declarante
  summary over its own type-2 records, as the designs and the 2025
  instrucciones define it, so **Modelo 111** quarters never fold into it. They
  remain a reconciliation check whose difference is a warning.
* **Modelo 193** (revision ``2024``) folds **Modelo 123** quarterly
  retención-capital-mobiliario monetary filings. Source casilla ids ``06``
  (base), ``09`` (retenciones) feed the monetary declarante casillas; the
  perceptor count is the number of type-2 records the withholding detalle
  store produces, as the record design states.

Each source quarter is seeded as a filed observation through the production
observation-persistence API
(:meth:`CalculationObservationRepository.save_observation`, the same write path
the local-file carry flow uses), stamped with the non-official ``app_filing``
source_kind, over a real encrypted-SQLite object store
(:class:`SecureObjectRepository` + :class:`EphemeralBucketSession` via
:func:`isolated_runtime_profile`). No mocks, stubs, skips, or xfail.

The relation aggregation assertions (annual monetary casilla == sum of the four
DISTINCT seeded quarterly inputs) are fold-WIRING invariants, not tautologies: the seeded
per-quarter values are distinct non-equal known Decimals, so an off-by-quarter,
a single-quarter copy, a silent blank, or a coincidental sum cannot satisfy the
assertion. The test does not recompute any registry IRPF formula — it proves
the enrolled relation resolver wires the four prior periodic filings through to
each annual monetary declarante casilla. Perceptor counts are asserted against
real persisted per-perceptor records instead.

Both M190 and M193 additionally declare ``source = "withholding"`` per-perceptor
detalle bindings (the tipo-2 row producers). The live withholding resolver is
enrolled; when the dedicated per-perceptor-clave store is empty, it materialises
an explicit zero and emits a ``source_issue`` diagnostic naming ``withholding``.
That diagnostic is EXPECTED and is asserted present alongside the clean relation
fold — M190/M193 are deliberately NOT the empty-diagnostics shape that M180 has
after its retenciones_aggregation and monetary relations are both satisfied.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

from cadrumo.entrypoints.quickfile_operation_composition import build_quickfile_operation_ports
from cadrumo.entrypoints.tests.profile_persistence.verification_repository_support import (
    build_test_certificate_secret_backend_factory,
    build_test_verification_repository_bundle,
)
from cadrumo.tests.withholding_zero_blocks import zeroed_withholding_blocks

from ....adapters.persistence.profile.buckets import BucketEventHistoryRepository
from ....adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from ....adapters.persistence.profile.counterparty_establishment import CounterpartyEstablishmentRepository
from ....adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from ....adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
from ....adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from ....adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
from ....adapters.persistence.profile.modelos_verification_reports import VerificationReportCatalogueRepository
from ....adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from ....adapters.persistence.profile.participation_index import TransactionParticipationIndexRepository
from ....adapters.persistence.profile.percepciones_observations import PercepcionObservationRepositoryAdapter
from ....adapters.persistence.profile.prorrata_register import ProrrataRegisterRepository
from ....adapters.persistence.profile.retencion_observations import RetencionObservationRepositoryAdapter
from ....adapters.persistence.profile.tests.percepcion_observation_authoring import replace_percepcion_observations
from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....adapters.persistence.profile.tests.ready_profile_support import (
    WITHHOLDING_PAYER_PERSONA,
    persona_taxpayer_tax_id,
    seed_persona_profile,
    seed_ready_profile,
)
from ....adapters.persistence.profile.tests.retencion_observation_authoring import replace_retencion_observations
from ....adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ....adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from ....adapters.persistence.storage.tests.profile_capsule_runtime import (
    load_test_profile_record,
    replace_test_profile_record,
)
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.aggregation.retenciones import (
    Modelo180PropertyEvidence,
    Modelo180StructuredAddress,
    RetencionObservation,
)
from ....application.calculations.observations_repository import APP_FILING_SOURCE_KIND
from ....application.ledger.counterparty_establishment import record_counterparty_filing_name
from ....application.modelo import verification_actions
from ....application.modelo.calculation_bucket_actions import (
    BucketAggregationCalculationResult,
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from ....application.modelo.filing_revision_persistence import persist_filed_revision
from ....application.modelo.quickfile import QuickfileStage, QuickfileStageStatus
from ....application.modelo.quickfile_operation import (
    QUICKFILE_OPERATION_DEFINITION_ID,
    QuickfileExecutionResult,
    QuickfileExecutor,
)
from ....application.modelo.quickfile_operation_contracts import QuickfileCalculationInputs, QuickfileRequest
from ....application.modelo.tests.m036_operation_support import CommitFence
from ....application.modelo.verification_actions import verify_modelo_revision_with_preconditions
from ....application.modelo.work_lifecycle import create_work_unit
from ....application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from ....application.operations.models import OperationRequest
from ....application.operations.public_period import PublicPeriod
from ....application.tests.operation_host_fakes import RecordingEvents, RecordingOperands, executor_context
from ....application.tests.operator_scope_fakes import (
    build_inward_operator_scope_ports_for_active_route,
)
from ....application.workflow.run_models import WorkflowResult
from ....core.aggregation import (
    AggregationCaptureKind,
    BindingSourceKind,
    RetencionClave,
    RetencionScheme,
)
from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.config import override_settings
from ....core.operations import profile_operation_subject
from ....core.period import Period
from ....domain.buckets.event import BucketEventType
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.bindings import RegistryModeloObservation
from ....domain.calculations.registry.tests.registry_observations import (
    registry_grounded_observations,
)
from ....domain.calculations.registry.withholding_bindings import WithholdingObservation
from ....domain.deadlines.models import IVARegime, TaxpayerProfile
from ....domain.filing.declared_party_name import DeclaredPartyFilingName, DeclaredPartyKind
from ....domain.modelos.calculation_revision import CalculationRevisionState
from ....domain.user_profile.values import UserProfileFact
from ....tests.env_scope import ready_clave_settings
from .file_flow_test_support import calculation_ports_for_test
from .fold_in_assertions_support import assert_distinct_positive
from .observation_seeding_support import save_stamped_observation

_OPERATOR_SCOPE_PORTS = build_inward_operator_scope_ports_for_active_route()


pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET_ID = "00000000-0000-4000-8000-000000000190"
_PROFILE_LABEL = "Renta annual reconciliation profile"
_T0 = datetime(2026, 1, 10, 10, 0, tzinfo=UTC)
_T1 = datetime(2026, 1, 10, 11, 0, tzinfo=UTC)
_YEAR = 2024
# The first exercise whose Modelo 190 totals fold the Modelo 111 quarters.
_M190_YEAR = 2025
_ANNUAL_PERIOD = "0A"
_QUARTERS: tuple[str, ...] = ("1T", "2T", "3T", "4T")
_RELATION_PREFILL_SOURCE = "relation_prefill"
_WITHHOLDING_SOURCE = "withholding"

# Declarante summary casilla ids shared by the M180 / M193 copy-from-relation
# reconciliations (M180 2023 and M193 2024 both expose these three).
_DECL_PERCEPTORES: CasillaId = validated_casilla_id("decl.total-perceptores", surface="_DECL_PERCEPTORES")
_DECL_BASE: CasillaId = validated_casilla_id("decl.base-total", surface="_DECL_BASE")
_DECL_RETENCIONES: CasillaId = validated_casilla_id("decl.retenciones-total", surface="_DECL_RETENCIONES")
# M190 declarante summary casilla ids (percepciones rather than perceptores).
_DECL_PERCEPCIONES_COUNT: CasillaId = validated_casilla_id(
    "decl.total-percepciones",
    surface="_DECL_PERCEPCIONES_COUNT",
)
_DECL_PERCEPCIONES_AMOUNT: CasillaId = validated_casilla_id(
    "decl.percepciones-total",
    surface="_DECL_PERCEPCIONES_AMOUNT",
)
_M115_PERCEPTORES_OUTPUT: CasillaId = validated_casilla_id("01", surface="_M115_PERCEPTORES_OUTPUT")
_M115_BASE_OUTPUT: CasillaId = validated_casilla_id("02", surface="_M115_BASE_OUTPUT")
_M115_RETENCIONES_OUTPUT: CasillaId = validated_casilla_id("03", surface="_M115_RETENCIONES_OUTPUT")
_M123_PERCEPTORES_OUTPUT: CasillaId = validated_casilla_id("03", surface="_M123_PERCEPTORES_OUTPUT")
_M123_BASE_OUTPUT: CasillaId = validated_casilla_id("06", surface="_M123_BASE_OUTPUT")
_M123_RETENCIONES_OUTPUT: CasillaId = validated_casilla_id("09", surface="_M123_RETENCIONES_OUTPUT")


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    """Yield the active profile's real encrypted-SQLite object repository."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID, label=_PROFILE_LABEL) as profile:
        seed_ready_profile(bucket_id=_BUCKET_ID, at=_T0)
        yield profile.repository


@pytest.fixture
def capital_payer_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    """Yield the repository of a profile that pays withheld capital income, so Modelos 123 and 193 apply."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID, label=_PROFILE_LABEL) as profile:
        seed_ready_profile(
            bucket_id=_BUCKET_ID,
            at=_T0,
            facts=(UserProfileFact(path="withholding.pays_capital_income_with_retencion", value=True),),
        )
        yield profile.repository


@pytest.fixture
def withholding_payer_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    """Yield the repository of a profile whose taxpayer pays withheld income, so Modelos 111 and 190 apply."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID, label=_PROFILE_LABEL) as profile:
        seed_persona_profile(WITHHOLDING_PAYER_PERSONA, bucket_id=_BUCKET_ID, at=_T0)
        yield profile.repository


def _seed_quarterly_filing(
    *,
    obs_repo: CalculationObservationRepository,
    source_modelo: str,
    period: str,
    casilla_values: dict[CasillaId, Decimal],
    year: int = _YEAR,
) -> None:
    """Persist one filed source-modelo quarter carrying every needed source casilla id.

    The relation resolver requires exactly ONE observation per
    ``(source_modelo, filing_year, period)`` carrying every source casilla id the
    annual relations consume, so each quarter is written as a single
    :class:`RegistryModeloObservation` whose ``observations`` tuple covers all
    outputs. Persisted through the production
    :meth:`CalculationObservationRepository.save_observation` write path with the
    non-official ``app_filing`` source_kind.
    """
    save_stamped_observation(
        obs_repo,
        RegistryModeloObservation(
            modelo=source_modelo,
            filing_year=year,
            period=period,
            observations=registry_grounded_observations(
                modelo=source_modelo,
                filing_year=year,
                period=period,
                casilla_values=casilla_values,
            ),
        ),
        source_kind=APP_FILING_SOURCE_KIND,
        captured_at=_T0,
    )


def _calculate_annual(
    secure_objects: SecureObjectRepository,
    *,
    modelo: str,
    operation: PinnedAuthorityOperation,
    year: int = _YEAR,
) -> BucketAggregationCalculationResult:
    """Run the live annual calculate for ``modelo`` / ``_YEAR`` / ``0A``.

    These annual summary modelos declare no ``profile`` bindings and no caller
    inputs other than the relation-folded values; the only bindings are the
    ``relation_prefill`` reconciliations (folded by the enrolled resolver from
    the seeded source store) and, for M190/M193, the enrolled ``withholding``
    detalle bindings. No ``binding_values`` are supplied so the live mesh is the
    sole value source.
    """
    wu_repo = WorkUnitCatalogueRepository(objects=secure_objects)
    cr_repo = CalculationRevisionCatalogueRepository(objects=secure_objects)
    tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects)
    invoice_repo = InvoiceCatalogueRepository(objects=secure_objects)
    bucket_event_repo = BucketEventHistoryRepository(objects=secure_objects)
    snapshot = published_authority_operation().snapshot(modelo, filing_year=year, period=_ANNUAL_PERIOD)
    work_unit = create_work_unit(
        bucket_id=_BUCKET_ID,
        modelo=modelo,
        filing_year=year,
        period=Period.from_year_and_code(year, _ANNUAL_PERIOD),
        revision_id=snapshot.revision.id,
        ports=WorkLifecyclePorts(work_unit_repository=wu_repo, bucket_event_repository=bucket_event_repo),
        clock=_T0,
        operation=operation,
    )
    with calculation_ports_for_test(
        bucket_id=_BUCKET_ID,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=bucket_event_repo,
        transaction_repository=tx_repo,
        invoice_repository=invoice_repo,
    ) as _calculation_ports_283:
        return calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            ports=_calculation_ports_283,
            clock=_T1,
        )


def _calculate_periodic(
    secure_objects: SecureObjectRepository,
    *,
    modelo: str,
    period: str,
    operation: PinnedAuthorityOperation,
    year: int = _YEAR,
) -> BucketAggregationCalculationResult:
    """Run the live periodic calculate for ``modelo`` / ``_YEAR`` / ``period``."""
    wu_repo = WorkUnitCatalogueRepository(objects=secure_objects)
    cr_repo = CalculationRevisionCatalogueRepository(objects=secure_objects)
    tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects)
    invoice_repo = InvoiceCatalogueRepository(objects=secure_objects)
    bucket_event_repo = BucketEventHistoryRepository(objects=secure_objects)
    snapshot = published_authority_operation().snapshot(modelo, filing_year=year, period=period)
    work_unit = create_work_unit(
        bucket_id=_BUCKET_ID,
        modelo=modelo,
        filing_year=year,
        period=Period.from_year_and_code(year, period),
        revision_id=snapshot.revision.id,
        ports=WorkLifecyclePorts(work_unit_repository=wu_repo, bucket_event_repository=bucket_event_repo),
        clock=_T0,
        operation=operation,
    )
    with calculation_ports_for_test(
        bucket_id=_BUCKET_ID,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=bucket_event_repo,
        transaction_repository=tx_repo,
        invoice_repository=invoice_repo,
    ) as _calculation_ports_319:
        return calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            ports=_calculation_ports_319,
            clock=_T1,
        )


def _state_perceptor_filing_name(secure_objects: SecureObjectRepository, *, tax_id: str, nombre: str) -> None:
    """State the name a perceptor is filed under, as the operator does before an informative return.

    The record designs prescribe surnames then name for a natural person and give
    no rule for deriving it from a free-text name, so an unstated filing name
    leaves the perceptor's name field without content.
    """
    record_counterparty_filing_name(
        bucket_id=_BUCKET_ID,
        tax_identifier=tax_id,
        filing_name=DeclaredPartyFilingName(
            kind=DeclaredPartyKind.NATURAL_PERSON,
            primer_apellido="Ejemplo",
            segundo_apellido="Ficticio",
            nombre=nombre,
        ),
        asserted_by="test-operator",
        asserted_at=_T0,
        repository=CounterpartyEstablishmentRepository(bucket_id=_BUCKET_ID, objects=secure_objects),
        operation=published_authority_operation(),
    )


def _assert_empty_withholding_store_source_issue(result: BucketAggregationCalculationResult, *, modelo: str) -> None:
    """Assert enrolled withholding resolver reports an empty detail store loudly."""
    assert not any(
        diag.source_kind == _WITHHOLDING_SOURCE and diag.reason == "unhandled_binding_source"
        for diag in result.source_diagnostics
    ), (
        f"M{modelo} withholding is enrolled and must not surface as unhandled; "
        f"source_diagnostics: {result.source_diagnostics}"
    )
    withholding_issues = [
        diag
        for diag in result.source_diagnostics
        if diag.source_kind == _WITHHOLDING_SOURCE and diag.reason == "withholding_detail_absent"
    ]
    assert withholding_issues, (
        f"M{modelo} must surface a 'withholding_detail_absent' advisory when the enrolled withholding "
        f"resolver finds no per-perceptor-clave observations; source_diagnostics: {result.source_diagnostics}"
    )
    assert all(diag.resolver_id == _WITHHOLDING_SOURCE for diag in withholding_issues)
    assert all(diag.binding_id is None for diag in withholding_issues)
    assert all("zero" in diag.message for diag in withholding_issues)


# ---------------------------------------------------------------------------
# Modelo 180 <- Modelo 115 monetary relations + retenciones distinct count.
# ---------------------------------------------------------------------------

# Four DISTINCT non-equal quarterly values per M115 monetary output. M115 c01 is
# still seeded as source evidence, but M180 no longer consumes it for the annual
# perceptor count.
_M115_C01_PERCEPTORES = {"1T": Decimal("1"), "2T": Decimal("2"), "3T": Decimal("3"), "4T": Decimal("4")}
_M115_C02_BASE = {
    "1T": Decimal("1000.00"),
    "2T": Decimal("2500.50"),
    "3T": Decimal("750.25"),
    "4T": Decimal("3000.00"),
}
_M115_C03_RETENCIONES = {
    "1T": Decimal("190.00"),
    "2T": Decimal("475.10"),
    "3T": Decimal("142.55"),
    "4T": Decimal("570.00"),
}
_M180_RETENCION_PERCEPTOR_NIFS: tuple[str, ...] = ("00001500M", "00001501Y")
# The per-perceptor rental detail M180 counts is the quarterly M115 detail; it is
# filed under the quarter its accrual date falls in.
_M180_DETAIL_SOURCE_MODELO = "115"
_M180_DETAIL_QUARTER = "1T"
_RETENCION_ACCRUED_ON = date(_YEAR, 3, 15)
_RETENCION_TAXABLE_BASE = Decimal("1000.00")
_RETENCION_AMOUNT = Decimal("190.00")
# Supplied rental withholding percentage, consistent with 190.00 / 1000.00.
_M180_WITHHOLDING_PERCENTAGE = Decimal("19.00")


def _m180_property_evidence(index: int) -> Modelo180PropertyEvidence:
    """Return synthetic, distinct urban-property evidence for one rental perceptor."""
    return Modelo180PropertyEvidence(
        property_key=f"property-{index}",
        situation="1",
        cadastral_reference=f"{index:07d}TS0000S0001ZZ",
        recipient_province_code="28",
        modality="1",
        accrual_year=_YEAR,
        withholding_percentage=_M180_WITHHOLDING_PERCENTAGE,
        address=Modelo180StructuredAddress(
            province_code="28",
            municipality_code="28079",
            municipality="Madrid",
            locality="Madrid",
            postal_code="28001",
            street_type="CL",
            street_name="Ejemplo",
            number_type="NUM",
            house_number=str(index),
        ),
    )


def _retencion_observation(
    nif: str,
    *,
    scheme: RetencionScheme,
    source_prefix: str,
    modelo_180_property: Modelo180PropertyEvidence | None = None,
) -> RetencionObservation:
    return RetencionObservation(
        source_kind=BindingSourceKind.LEDGER_TRANSACTION,
        source_object_id=f"{source_prefix}-{nif}",
        perceptor_nif=nif,
        perceptor_name="Perceptor Ejemplo",
        scheme=scheme,
        taxable_base=_RETENCION_TAXABLE_BASE,
        retencion_amount=_RETENCION_AMOUNT,
        accrued_on=_RETENCION_ACCRUED_ON.isoformat(),
        modelo_180_property=modelo_180_property,
    )


def _seed_retencion_perceptors(
    secure_objects: SecureObjectRepository,
    *,
    modelo: str,
    period_code: str,
    observations: tuple[RetencionObservation, ...],
) -> None:
    """Persist one complete retenciones observation window and state each perceptor's filing name."""
    period = Period.from_year_and_code(_YEAR, period_code)
    assert period.contains(_RETENCION_ACCRUED_ON), (period_code, _RETENCION_ACCRUED_ON)
    replace_retencion_observations(
        RetencionObservationRepositoryAdapter(objects=secure_objects),
        modelo=modelo,
        filing_year=_YEAR,
        period=period,
        observations=list(observations),
        source_kind=AggregationCaptureKind.AGGREGATE_PULL,
    )
    for observation in observations:
        _state_perceptor_filing_name(secure_objects, tax_id=observation.perceptor_nif, nombre="Perceptor")


def workflow_profile() -> TaxpayerProfile:
    return TaxpayerProfile(tax_id=persona_taxpayer_tax_id(WITHHOLDING_PAYER_PERSONA), iva_regime=IVARegime("GENERAL"))


def test_m180_folds_in_four_m115_quarters_on_live_calculate(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    """E2E: four filed M115 quarters fold into the M180 annual declarante totals.

    The M180 monetary declarante casillas are ``copy`` formulas over
    annual_summary relations whose ``sum`` aggregation folds the four seeded M115
    quarters. The perceptor count is resolved through ``retenciones_aggregation``
    over the quarterly M115 per-perceptor rental detail, each row carrying its
    property evidence. With both sources supplied, the live resolution is clean.
    """
    obs_repo = CalculationObservationRepository()
    expected_base = assert_distinct_positive(_M115_C02_BASE)
    expected_retenciones = assert_distinct_positive(_M115_C03_RETENCIONES)
    expected_perceptores = Decimal(len(set(_M180_RETENCION_PERCEPTOR_NIFS)))
    _seed_retencion_perceptors(
        secure_objects,
        modelo=_M180_DETAIL_SOURCE_MODELO,
        period_code=_M180_DETAIL_QUARTER,
        observations=tuple(
            _retencion_observation(
                nif,
                scheme=RetencionScheme("arrendamiento_urbano"),
                source_prefix=f"retencion-{_M180_DETAIL_SOURCE_MODELO}",
                modelo_180_property=_m180_property_evidence(index),
            )
            for index, nif in enumerate(_M180_RETENCION_PERCEPTOR_NIFS, start=1)
        ),
    )
    for period in _QUARTERS:
        _seed_quarterly_filing(
            obs_repo=obs_repo,
            source_modelo="115",
            period=period,
            casilla_values={
                _M115_PERCEPTORES_OUTPUT: _M115_C01_PERCEPTORES[period],
                _M115_BASE_OUTPUT: _M115_C02_BASE[period],
                _M115_RETENCIONES_OUTPUT: _M115_C03_RETENCIONES[period],
            },
        )

    result = _calculate_annual(secure_objects, modelo="180", operation=operation)

    values = result.revision.casilla_values
    assert Decimal(values[_DECL_PERCEPTORES]) == expected_perceptores, (
        f"M180 {_DECL_PERCEPTORES} must use the persisted distinct perceptor count "
        f"({expected_perceptores}); got {values[_DECL_PERCEPTORES]}"
    )
    assert Decimal(values[_DECL_BASE]) == expected_base, (
        f"M180 {_DECL_BASE} must fold the four M115 c02 quarters (sum {expected_base}); got {values[_DECL_BASE]}"
    )
    assert Decimal(values[_DECL_RETENCIONES]) == expected_retenciones, (
        f"M180 {_DECL_RETENCIONES} must fold the four M115 c03 quarters "
        f"(sum {expected_retenciones}); got {values[_DECL_RETENCIONES]}"
    )

    # relation_prefill is a claimed source: no diagnostic names it.
    assert not any(diag.source_kind == _RELATION_PREFILL_SOURCE for diag in result.source_diagnostics)
    # M180 has no withholding detalle bindings, so the whole resolution is clean.
    assert result.source_diagnostics == (), f"M180 source_diagnostics must be clean; got {result.source_diagnostics}"


# ---------------------------------------------------------------------------
# Modelo 190 <- Modelo 111 (importes / retenciones),
# relation fold + enrolled withholding detalle advisory.
# ---------------------------------------------------------------------------

# The nine importe source casilla ids (M111 c02,05,08,11,14,17,20,23,26) sum into
# decl.percepciones-total.
_M190_IMPORTE_OUTPUTS: tuple[CasillaId, ...] = tuple(
    validated_casilla_id(value, surface="_M190_IMPORTE_OUTPUTS")
    for value in ("02", "05", "08", "11", "14", "17", "20", "23", "26")
)
# Output 28 (M111 retenciones total) copies into decl.retenciones-total via the
# retenciones relation (still summed over the four quarters per the binding).
_M190_RETENCIONES_OUTPUT: CasillaId = validated_casilla_id("28", surface="_M190_RETENCIONES_OUTPUT")
# The M190 percepciones count reads the quarterly M111 per-perceptor-clave detail;
# the seeded row is filed under the quarter its transaction date falls in.
_M190_DETAIL_SOURCE_MODELO = "111"
_M190_DETAIL_QUARTER = "1T"
_M190_DETAIL_TRANSACTION_DATE = date(_M190_YEAR, 3, 15)
_M190_DETAIL_PERCIBIDO = Decimal("1000.00")
_M190_DETAIL_RETENCION = Decimal("150.00")


def _m190_seed_value(output: CasillaId, period: str) -> Decimal:
    """Return a distinct seed for one M111 output in one quarter.

    Encodes the output index and the quarter index into the integer/decimal so
    every (output, quarter) pair carries a unique value — a wrong-output or
    wrong-quarter fold cannot reproduce the per-casilla expected sum.
    """
    quarter_index = _QUARTERS.index(period) + 1
    # Monetary relation inputs are distinct per (output, quarter); the leading
    # digit is the output index and the trailing the quarter index.
    base = (int(output) * 100) + quarter_index
    return Decimal(base) + Decimal("0.50")


def _seed_m190_withholding_detail(
    secure_objects: SecureObjectRepository,
    *,
    clave: str = "G",
    subclave: str = "01",
) -> None:
    """Persist one per-perceptor-clave row as quarterly M111 detail, the M190 records' source, with its filing name."""
    period = Period.from_year_and_code(_M190_YEAR, _M190_DETAIL_QUARTER)
    assert period.contains(_M190_DETAIL_TRANSACTION_DATE), (_M190_DETAIL_QUARTER, _M190_DETAIL_TRANSACTION_DATE)
    replace_percepcion_observations(
        PercepcionObservationRepositoryAdapter(objects=secure_objects),
        modelo=_M190_DETAIL_SOURCE_MODELO,
        filing_year=_M190_YEAR,
        period=period,
        observations=[
            WithholdingObservation(
                source_id="m190-professional-row-001",
                perceptor_tax_id="12345678Z",
                perceptor_legal_name="Profesional Ejemplo",
                province_code="28",
                territorial_deduction_clave=0,
                transaction_date=_M190_DETAIL_TRANSACTION_DATE,
                clave=RetencionClave.from_registry(clave),
                subclave=subclave,
                percibido_dinerario=_M190_DETAIL_PERCIBIDO,
                retencion_practicada=_M190_DETAIL_RETENCION,
                **zeroed_withholding_blocks(),
                base_retenciones=Decimal("0"),
            )
        ],
        source_kind=AggregationCaptureKind.AGGREGATE_PULL,
    )
    _state_perceptor_filing_name(secure_objects, tax_id="12345678Z", nombre="Profesional")


def _seed_m111_quarterly_m190_evidence() -> None:
    obs_repo = CalculationObservationRepository()
    all_outputs = (*_M190_IMPORTE_OUTPUTS, _M190_RETENCIONES_OUTPUT)
    for period in _QUARTERS:
        _seed_quarterly_filing(
            obs_repo=obs_repo,
            source_modelo="111",
            period=period,
            casilla_values={output: _m190_seed_value(output, period) for output in all_outputs},
            year=_M190_YEAR,
        )


def _attest_m111_no_retenciones_periods(
    secure_objects: SecureObjectRepository,
    *,
    periods: tuple[str, ...],
) -> None:
    record = load_test_profile_record(_BUCKET_ID)
    replace_test_profile_record(
        record.model_copy(
            update={
                "facts": (
                    *record.facts,
                    UserProfileFact(
                        path="withholding.modelo_111_no_retenciones_periods",
                        value=",".join(f"{_M190_YEAR}:{period}" for period in periods),
                    ),
                ),
                "updated_at": _T1,
            },
        ),
    )


def _seed_and_file_m111_1t(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> BucketAggregationCalculationResult:
    replace_retencion_observations(
        RetencionObservationRepositoryAdapter(objects=secure_objects),
        modelo="111",
        filing_year=_M190_YEAR,
        period=Period.from_year_and_code(_M190_YEAR, "1T"),
        observations=[
            RetencionObservation(
                source_kind=BindingSourceKind.LEDGER_TRANSACTION,
                source_object_id="m111-1t-payroll-001",
                perceptor_nif="12345678Z",
                perceptor_name="Empleado Ejemplo",
                scheme=RetencionScheme("rendimientos_trabajo"),
                taxable_base=Decimal("1000.00"),
                retencion_amount=Decimal("150.00"),
                accrued_on=f"{_M190_YEAR}-03-15",
            )
        ],
        source_kind=AggregationCaptureKind.AGGREGATE_PULL,
    )
    result = _calculate_periodic(secure_objects, modelo="111", period="1T", operation=operation, year=_M190_YEAR)
    with bundled_indexed_authority().operation() as operation:
        report = verify_modelo_revision_with_preconditions(
            result.revision.calculation_revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            verification_repositories=build_test_verification_repository_bundle(),
            actor="test-operator",
            workflow_profile=workflow_profile(),
            settings=ready_clave_settings(workflow_profile().tax_id),
            clock=_T1,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        ).report
    assert report.granted_verificado_completo is True, report.findings
    wu_repo = WorkUnitCatalogueRepository(objects=secure_objects)
    cr_repo = CalculationRevisionCatalogueRepository(objects=secure_objects, bucket_id=_BUCKET_ID)
    work_units = wu_repo.load()
    work_unit = work_units.get(result.revision.work_unit_id)
    assert work_unit is not None
    verified_revision = cr_repo.load(operation=operation).get(result.revision.calculation_revision_id)
    assert verified_revision is not None
    filing_repository = ModeloRecordCatalogueRepository(objects=secure_objects, bucket_id=_BUCKET_ID)
    _, filing_baseline_revision_id = filing_repository.load_revisioned(operation=operation)
    with bundled_indexed_authority().operation() as operation:
        persist_filed_revision(
            target=verified_revision,
            approved_verification_report_id=report.verification_report_id,
            filing_baseline_revision_id=filing_baseline_revision_id,
            work_unit=work_unit,
            work_units=work_units,
            notes=None,
            actor="test-operator",
            now=_T1,
            calculation_repository=cr_repo,
            filing_repository=filing_repository,
            verification_repository=VerificationReportCatalogueRepository(objects=secure_objects, bucket_id=_BUCKET_ID),
            work_unit_repository=wu_repo,
            bucket_event_repository=BucketEventHistoryRepository(objects=secure_objects),
            calculation_observation_repository=CalculationObservationRepository(objects=secure_objects),
            participation_index_repository=TransactionParticipationIndexRepository(
                bucket_id=_BUCKET_ID,
                objects=secure_objects,
            ),
            prorrata_register_repository=ProrrataRegisterRepository(
                bucket_id=_BUCKET_ID,
                objects=secure_objects,
            ),
            taxpayer_nif=workflow_profile().tax_id,
            iva_compensation_history_repository=IvaCompensationHistoryRepository(),
            operation=operation,
        )
    return result


def test_m190_totals_its_own_records_and_never_the_m111_quarters(
    withholding_payer_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    """The M190 declarante summary totals the declaration's own type-2 records, whatever M111 quarters hold.

    Every design and the 2025 instrucciones define ``decl.total-percepciones``,
    ``decl.percepciones-total`` and ``decl.retenciones-total`` over the type-2
    records of the declaration itself. Four filed M111 quarters with distinct
    positive values are seeded beside an empty detail store, so a summary that
    still folded them would show their sums; with no record every total is an
    explicit zero and the enrolled withholding resolver reports the empty store.
    """
    _seed_m111_quarterly_m190_evidence()

    result = _calculate_annual(withholding_payer_objects, modelo="190", operation=operation, year=_M190_YEAR)

    values = result.revision.casilla_values
    for casilla_id in (_DECL_PERCEPCIONES_COUNT, _DECL_PERCEPCIONES_AMOUNT, _DECL_RETENCIONES):
        assert Decimal(values[casilla_id]) == Decimal("0"), (
            f"M190 {casilla_id} must total the declaration's own records, of which there are none; "
            f"got {values[casilla_id]}"
        )
    assert not any(diag.source_kind == _RELATION_PREFILL_SOURCE for diag in result.source_diagnostics)
    _assert_empty_withholding_store_source_issue(result, modelo="190")


def test_m190_verify_compares_observed_m111_quarters_with_its_records_without_depending_on_them(
    withholding_payer_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    """Observed M111 quarters are a reconciliation check on the M190 summary, not a source it waits for.

    The summary totals its own records, so unfiled M111 quarters raise no
    cross-period blocker. Their retenciones are still compared with the summary,
    and a difference is a warning naming both totals and the quarters checked.
    """
    _seed_m111_quarterly_m190_evidence()
    _seed_m190_withholding_detail(withholding_payer_objects)

    result = _calculate_annual(withholding_payer_objects, modelo="190", operation=operation, year=_M190_YEAR)
    with bundled_indexed_authority().operation() as operation:
        report = verify_modelo_revision_with_preconditions(
            result.revision.calculation_revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            verification_repositories=build_test_verification_repository_bundle(),
            actor="test-operator",
            workflow_profile=workflow_profile(),
            settings=ready_clave_settings(workflow_profile().tax_id),
            clock=_T1,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        ).report

    assert Decimal(result.revision.casilla_values[_DECL_PERCEPCIONES_COUNT]) == Decimal("1")
    assert Decimal(result.revision.casilla_values[_DECL_RETENCIONES]) == _M190_DETAIL_RETENCION
    assert not any(
        finding.kind.value == "cross_period_dependency_unclean" and finding.message_facts.get("source_modelo") == "111"
        for finding in report.findings
    ), report.findings
    mismatches = tuple(
        finding
        for finding in report.findings
        if finding.message_locale_key == "application.modelo.findings.withholding_total_differs_from_periodic_returns"
    )
    assert len(mismatches) == 1, report.findings
    (mismatch,) = mismatches
    assert mismatch.severity.value == "warning"
    assert mismatch.message_facts["source_modelo"] == "111"
    assert mismatch.message_facts["checked_periods"] == "|".join(_QUARTERS)
    assert mismatch.message_facts["summary_total"] == _M190_DETAIL_RETENCION
    assert mismatch.message_facts["periodic_total"] == sum(
        (_m190_seed_value(_M190_RETENCIONES_OUTPUT, period) for period in _QUARTERS),
        Decimal("0"),
    )


def test_m190_verify_accepts_filed_1t_m111_and_attested_no_obligation_zero_quarters(
    withholding_payer_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    """M190 verify accepts a clean filed M111 1T plus explicit 2T-4T no-obligation evidence.

    The summary totals the declaration's one record, so its figures are that
    record's percibido and retención.
    """
    _seed_and_file_m111_1t(withholding_payer_objects, operation=operation)
    _attest_m111_no_retenciones_periods(withholding_payer_objects, periods=("2T", "3T", "4T"))
    _seed_m190_withholding_detail(withholding_payer_objects)

    result = _calculate_annual(withholding_payer_objects, modelo="190", operation=operation, year=_M190_YEAR)
    assert Decimal(result.revision.casilla_values[_DECL_PERCEPCIONES_AMOUNT]) == _M190_DETAIL_PERCIBIDO
    assert Decimal(result.revision.casilla_values[_DECL_RETENCIONES]) == _M190_DETAIL_RETENCION
    assert not any(diag.source_kind == _RELATION_PREFILL_SOURCE for diag in result.source_diagnostics)

    with bundled_indexed_authority().operation() as operation:
        report = verify_modelo_revision_with_preconditions(
            result.revision.calculation_revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            verification_repositories=build_test_verification_repository_bundle(),
            actor="test-operator",
            workflow_profile=workflow_profile(),
            settings=ready_clave_settings(workflow_profile().tax_id),
            clock=_T1,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        ).report

    assert report.granted_verificado_completo is True, report.findings
    blocking_cross_period = tuple(
        finding
        for finding in report.findings
        if finding.kind.value == "cross_period_dependency_unclean" and finding.severity.value == "blocking"
    )
    assert not blocking_cross_period
    assert not any(
        finding.message_facts.get("source_modelo") == "111"
        and "missing_current_filing_record" in str(finding.message_facts.get("blocker_codes", "")).split("|")
        for finding in report.findings
    )


@pytest.mark.asyncio
async def test_quickfile_m190_refuses_a_late_m111_perceptor_count(
    withholding_payer_objects: SecureObjectRepository,
    *,
    operation: PinnedAuthorityOperation,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_m190_withholding_detail(withholding_payer_objects)
    observation = CalculationObservationRepository(objects=withholding_payer_objects)
    perceptor_box = validated_casilla_id("01", surface="M111 withholding count test")
    _seed_quarterly_filing(
        obs_repo=observation,
        source_modelo="111",
        period="2T",
        year=_M190_YEAR,
        casilla_values={perceptor_box: Decimal(1)},
    )
    fence = CommitFence()
    original_gate = verification_actions.run_revision_workflow_gate

    def gate_then_record_count(**kwargs) -> WorkflowResult:
        assert not fence.active
        result = original_gate(**kwargs)
        _seed_quarterly_filing(
            obs_repo=observation,
            source_modelo="111",
            period="2T",
            year=_M190_YEAR,
            casilla_values={perceptor_box: Decimal(4)},
        )
        return result

    monkeypatch.setattr(verification_actions, "run_revision_workflow_gate", gate_then_record_count)
    output = tmp_path / "synthetic-m190.txt"
    request = OperationRequest[QuickfileRequest](
        definition_id=QUICKFILE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET_ID),
        payload=QuickfileRequest(
            profile_id=UUID(_BUCKET_ID),
            modelo="190",
            period=PublicPeriod.from_period(Period.from_year_and_code(_M190_YEAR, "0A")),
            output_path=str(output),
            actor="synthetic-withholding-payer",
            inputs=QuickfileCalculationInputs(),
        ),
    )
    operands = RecordingOperands("synthetic-m190-quickfile")
    context = executor_context(
        QUICKFILE_OPERATION_DEFINITION_ID,
        profile_id=_BUCKET_ID,
        operation=operation,
        cancellation=fence,
        events=RecordingEvents(),
        operands=operands,
    )
    settings = ready_clave_settings(workflow_profile().tax_id)
    with override_settings(
        cadrumo_auth_provider=settings.cadrumo_auth_provider,
        cadrumo_clave_movil_dni_nie=settings.cadrumo_clave_movil_dni_nie,
    ):
        await QuickfileExecutor(build_quickfile_operation_ports).execute(request, context)

    (result,) = operands.stored
    assert isinstance(result, QuickfileExecutionResult)
    assert result.projection.stopped_at_stage is QuickfileStage.VERIFY, result.projection.stages
    assert result.projection.stages[-1].status is QuickfileStageStatus.SKIPPED
    assert not output.exists()
    report_repo = VerificationReportCatalogueRepository(bucket_id=_BUCKET_ID, objects=withholding_payer_objects)
    (report,) = report_repo.load(operation=operation).reports.values()
    (finding,) = [row for row in report.findings if row.severity.value == "blocking"]
    assert finding.message_locale_key == "application.modelo.findings.withholding_count_exceeds_summary_perceptors"
    assert finding.message_facts["declared_perceptors"] == "4"
    assert finding.message_facts["summary_perceptors"] == 1
    assert not report.granted_verificado_completo
    stored = CalculationRevisionCatalogueRepository(objects=withholding_payer_objects).load(operation=operation)
    assert stored.revisions[report.calculation_revision_id].state is CalculationRevisionState.BORRADOR
    events = BucketEventHistoryRepository(objects=withholding_payer_objects).load().events.values()
    assert [event.event_type for event in events if event.object_id == report.verification_report_id] == [
        BucketEventType.MODELO_VERIFICATION_REFUSED
    ]


def test_m190_verify_refuses_a_work_income_row_missing_its_family_data(
    withholding_payer_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    """The registry scopes descendant data to work-income claves, so a clave A row must carry it.

    The companion above files a clave G row without that data and verifies; the
    same row as clave A is refused on exactly the casillas its clave carries.
    """
    _seed_and_file_m111_1t(withholding_payer_objects, operation=operation)
    _attest_m111_no_retenciones_periods(withholding_payer_objects, periods=("2T", "3T", "4T"))
    _seed_m190_withholding_detail(withholding_payer_objects, clave="A", subclave="")

    result = _calculate_annual(withholding_payer_objects, modelo="190", operation=operation, year=_M190_YEAR)
    with bundled_indexed_authority().operation() as operation:
        report = verify_modelo_revision_with_preconditions(
            result.revision.calculation_revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            verification_repositories=build_test_verification_repository_bundle(),
            actor="test-operator",
            workflow_profile=workflow_profile(),
            settings=ready_clave_settings(workflow_profile().tax_id),
            clock=_T1,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        ).report

    assert report.granted_verificado_completo is False
    missing = {
        str(finding.casilla_id) for finding in report.findings if finding.kind.value == "missing_required_casilla"
    }
    assert "perc.descendientes-menores-3-total" in missing
    assert "perc.contrato-relacion" in missing
    # A casilla the row does carry is not reported.
    assert "perc.percepcion-dineraria" not in missing


# ---------------------------------------------------------------------------
# Modelo 193 <- Modelo 123 (perceptores / base / retenciones),
# relation fold + enrolled withholding detalle advisory.
# ---------------------------------------------------------------------------

# Four DISTINCT non-equal quarterly values per M123 monetary output. M123 c03 is
# still seeded as source evidence, but M193 does not consume it for the annual
# perceptor count, which counts the type-2 records.
_M123_C03_PERCEPTORES = {"1T": Decimal("5"), "2T": Decimal("7"), "3T": Decimal("11"), "4T": Decimal("13")}
_M123_C06_BASE = {
    "1T": Decimal("4000.00"),
    "2T": Decimal("1250.75"),
    "3T": Decimal("9000.20"),
    "4T": Decimal("333.05"),
}
_M123_C09_RETENCIONES = {
    "1T": Decimal("760.00"),
    "2T": Decimal("237.64"),
    "3T": Decimal("1710.04"),
    "4T": Decimal("63.28"),
}
_M193_RETENCION_PERCEPTOR_NIFS: tuple[str, ...] = ("00001502F", "00001503P", "00001504D")


def test_m193_folds_in_four_m123_quarters_with_withholding_advisory(
    capital_payer_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    """E2E: four filed M123 quarters fold into M193 annual totals; withholding advisory present.

    M193 monetary declarante casillas are ``copy`` formulas over annual_summary
    relations whose ``sum`` aggregation folds the four seeded M123 quarters
    (outputs ``06`` base and ``09`` retenciones). The perceptor count is the
    number of type-2 records (design positions 136-144), resolved through the
    same ``withholding`` detalle store that emits them, so a distinct-NIF count
    from the retención store does not reach it: with that store seeded and the
    detalle store empty the count is an explicit zero, and the enrolled
    withholding resolver emits a ``source_issue`` advisory.
    """
    obs_repo = CalculationObservationRepository()
    expected_base = assert_distinct_positive(_M123_C06_BASE)
    expected_retenciones = assert_distinct_positive(_M123_C09_RETENCIONES)
    _seed_retencion_perceptors(
        capital_payer_objects,
        modelo="193",
        period_code=_ANNUAL_PERIOD,
        observations=tuple(
            _retencion_observation(nif, scheme=RetencionScheme("intereses"), source_prefix="retencion-193")
            for nif in _M193_RETENCION_PERCEPTOR_NIFS
        ),
    )
    for period in _QUARTERS:
        _seed_quarterly_filing(
            obs_repo=obs_repo,
            source_modelo="123",
            period=period,
            casilla_values={
                _M123_PERCEPTORES_OUTPUT: _M123_C03_PERCEPTORES[period],
                _M123_BASE_OUTPUT: _M123_C06_BASE[period],
                _M123_RETENCIONES_OUTPUT: _M123_C09_RETENCIONES[period],
            },
        )

    result = _calculate_annual(capital_payer_objects, modelo="193", operation=operation)

    values = result.revision.casilla_values
    assert Decimal(values[_DECL_PERCEPTORES]) == Decimal("0"), (
        f"M193 {_DECL_PERCEPTORES} must count the type-2 records of the empty detalle store, not the "
        f"{len(_M193_RETENCION_PERCEPTOR_NIFS)} distinct retención perceptors; got {values[_DECL_PERCEPTORES]}"
    )
    assert Decimal(values[_DECL_BASE]) == expected_base, (
        f"M193 {_DECL_BASE} must fold the four M123 c06 quarters (sum {expected_base}); got {values[_DECL_BASE]}"
    )
    assert Decimal(values[_DECL_RETENCIONES]) == expected_retenciones, (
        f"M193 {_DECL_RETENCIONES} must fold the four M123 c09 quarters "
        f"(sum {expected_retenciones}); got {values[_DECL_RETENCIONES]}"
    )

    assert not any(diag.source_kind == _RELATION_PREFILL_SOURCE for diag in result.source_diagnostics)
    _assert_empty_withholding_store_source_issue(result, modelo="193")
