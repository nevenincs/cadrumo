"""In-memory history and register authority for activity-asset application tests."""

from __future__ import annotations

import calendar
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from functools import cache

from cadrumo.application.actividad_asset.activity_asset_read_models import ActivityAssetEdition
from cadrumo.application.actividad_asset.disposal_calculation import pinned_disposal_bounds
from cadrumo.application.actividad_asset.filing_box_names import pinned_box_name
from cadrumo.application.actividad_asset.history import ActivityAssetHistory, ActivityAssetHistoryClaimResult
from cadrumo.application.actividad_asset.operations import (
    ActivityAssetRegisterAuthority,
    pinned_edition,
    pinned_m130_periods,
)
from cadrumo.core.casilla_id import CasillaId
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.period import Period
from cadrumo.core.tipos_actividad import TipoActividad
from cadrumo.domain.calculations.registry.actividad_asset_bindings import (
    ActivityAssetDisposalBounds,
    resolve_activity_asset_schedule_authority,
)
from cadrumo.domain.calculations.registry.actividad_asset_form_options import resolve_activity_asset_class_labels
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.form_codes import form_for_role
from cadrumo.domain.calculations.registry.ledger_renta_gastos_estimacion_directa_bindings import (
    activity_asset_amortization_casillas,
)
from cadrumo.domain.calculations.registry.ledger_renta_gastos_pago_fraccionado_bindings import (
    renta_gastos_pago_fraccionado_target_casilla,
)
from cadrumo.domain.calculations.registry.prorrata_vocabulary import (
    InputClassificationDefinition,
    resolve_input_classification_definition,
)
from cadrumo.domain.calculations.registry.schema import ModeloRevision
from cadrumo.domain.calculations.registry.schema_references import LegalReference
from cadrumo.domain.calculations.registry.snapshot_globals import SupportedFilingYearsCatalogue
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.contribuyente.tax_residence import ResidenceTerritory
from cadrumo.domain.iva.prorrata import InputClassification
from cadrumo.domain.renta.actividad_asset.claims import AmortizationClaim
from cadrumo.domain.renta.actividad_asset.election import DirectEstimationRegime
from cadrumo.domain.renta.actividad_asset.errors import ActividadAssetClaimConflictError
from cadrumo.domain.renta.actividad_asset.lifecycle import ActivityAssetRevision
from cadrumo.domain.renta.actividad_asset.register_records import ActivityAssetDescriptorFacts
from cadrumo.domain.renta.actividad_asset.schedule import ScheduleAuthority


class MemoryRepository:
    """Apply the real history rules to a document held in memory."""

    def __init__(self) -> None:
        """Start from the empty document."""
        self.history = ActivityAssetHistory()

    def load(self) -> ActivityAssetHistory:
        """Return the held document."""
        return self.history

    def append_revision(self, revision: ActivityAssetRevision) -> ActivityAssetHistory:
        """Append one revision."""
        self.history = self.history.append_revision(revision)
        return self.history

    def apply(self, mutation: Callable[[ActivityAssetHistory], ActivityAssetHistory]) -> ActivityAssetHistory:
        """Apply one change to the held document."""
        self.history = mutation(self.history)
        return self.history

    def record_claim(
        self,
        claim: AmortizationClaim,
        *,
        expected_history: ActivityAssetHistory | None = None,
        recorded_at: datetime | None = None,
    ) -> ActivityAssetHistoryClaimResult:
        """Record one claim, refusing a document that moved under its forecast."""
        if expected_history is not None and not self.history.same_tax_facts(expected_history):
            raise ActividadAssetClaimConflictError(
                translated_message="ledger.actividad_asset.errors.history_changed_after_forecast",
            )
        result = self.history.record_claim(claim, recorded_at=recorded_at)
        self.history = result.history
        return result


@cache
def _published_modelo_100() -> ModeloRevision:
    with bundled_indexed_authority().operation() as operation:
        return operation.revision_for_context("100", filing_year=filing_year_envelope().horizon, period="0A")


def _published_m130_box(period: Period) -> CasillaId:
    with bundled_indexed_authority().operation() as operation:
        return renta_gastos_pago_fraccionado_target_casilla(
            operation.revision_for_context("130", filing_year=period.filing_year, period=period.registry_token),
            modelo="130",
        )


@cache
def _published_support() -> SupportedFilingYearsCatalogue:
    with bundled_indexed_authority().operation() as operation:
        return operation.supported_filing_years()


def _published_edition(tax_year: int) -> tuple[ActivityAssetEdition, ModeloRevision]:
    with bundled_indexed_authority().operation() as operation:
        return pinned_edition(operation)(tax_year)


def _published_box_name(
    modelo: str, filing_year: int, period: str, casilla_id: CasillaId, language: OutputLanguage
) -> str:
    with bundled_indexed_authority().operation() as operation:
        return pinned_box_name(operation)(modelo, filing_year, period, casilla_id, language)


def _published_form_for_role(role: str) -> str:
    with bundled_indexed_authority().operation() as operation:
        return form_for_role(role, authority=operation)


def _published_m130_periods(tax_year: int) -> tuple[str, ...]:
    with bundled_indexed_authority().operation() as operation:
        return pinned_m130_periods(operation)(tax_year)


def published_authority(revision: ActivityAssetRevision, tax_year: int) -> ScheduleAuthority:
    with bundled_indexed_authority().operation() as operation:
        return resolve_activity_asset_schedule_authority(
            operation.revision_for_context("100", filing_year=tax_year, period="0A"),
            tax_year=tax_year,
            asset_revision=revision,
            authority_generation="register-support",
            workforce=(),
            legal_reference=operation.legal_reference,
        )


def published_class_labels(regime: DirectEstimationRegime, tax_year: int) -> Mapping[str, str]:
    with bundled_indexed_authority().operation() as operation:
        return resolve_activity_asset_class_labels(operation, regime=regime, tax_year=tax_year)


def _published_legal_reference(reference_id: str) -> LegalReference:
    with bundled_indexed_authority().operation() as operation:
        return operation.legal_reference(reference_id)


def _published_disposal_bounds(revision: ActivityAssetRevision, tax_year: int) -> ActivityAssetDisposalBounds:
    with bundled_indexed_authority().operation() as operation:
        return pinned_disposal_bounds(operation)(revision, tax_year)


def _published_input_classification(value: InputClassification) -> InputClassificationDefinition:
    with bundled_indexed_authority().operation() as operation:
        return resolve_input_classification_definition(value, authority=operation)


def memory_register_authority(
    *,
    today: date | None = None,
    consumers: Mapping[str, tuple[str, ...]] | None = None,
    territory: ResidenceTerritory = ResidenceTerritory.COMMON,
    last_admitted_year: int | None = None,
    declared_activities: tuple[TipoActividad, ...] = (),
) -> ActivityAssetRegisterAuthority:
    """Answer the register's profile and edition questions with fixed facts."""

    def claim_consumers(claim_ids: Iterable[str]) -> Mapping[str, tuple[str, ...]]:
        if consumers is None:
            return {claim_id: () for claim_id in claim_ids}
        return {claim_id: consumers.get(claim_id, ()) for claim_id in claim_ids}

    return ActivityAssetRegisterAuthority(
        edition=_published_edition,
        m130_periods=_published_m130_periods,
        box_name=_published_box_name,
        admits_filing_year=_published_support().admits_filing_year,
        m130_amortization_casilla=_published_m130_box,
        m100_amortization_casillas=lambda _year: activity_asset_amortization_casillas(_published_modelo_100()),
        projection_coordinate=lambda year: (
            _published_support().projection_coordinate(year)
            if last_admitted_year is None or not _published_support().admits_filing_year(year)
            else min(year, last_admitted_year)
        ),
        clamp_filing_year=_published_support().clamp_coordinate,
        agrarian_activities=lambda _on: frozenset(),
        declared_activities=lambda: declared_activities,
        residence_territory=lambda _on: territory,
        claim_consumers=claim_consumers,
        today=lambda: date(filing_year_envelope().horizon, 12, 31) if today is None else today,
        schedule_authority=published_authority,
        disposal_bounds=_published_disposal_bounds,
        class_labels=published_class_labels,
        legal_reference=_published_legal_reference,
        form_for_role=_published_form_for_role,
        input_classification=_published_input_classification,
    )


def accrued_through(annual: Decimal, before: date) -> Decimal:
    """Return the linear charge accrued from 1 January of ``before.year`` up to ``before``, to the cent.

    The expectation the schedule's day-count rule gives independently of the engine: the annual charge times the
    elapsed days over the days of that calendar year, half-up, so a leap year spreads over 366.
    """
    first_day = date(before.year, 1, 1)
    year_days = 366 if calendar.isleap(before.year) else 365
    return (annual * Decimal((before - first_day).days) / Decimal(year_days)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )


def describing(revision: ActivityAssetRevision | None = None) -> ActivityAssetDescriptorFacts:
    """State the minimum descriptor a creation requires."""
    return ActivityAssetDescriptorFacts(name="Element" if revision is None else revision.asset_id)
