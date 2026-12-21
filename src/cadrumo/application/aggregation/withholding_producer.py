"""Public capture command for grounded withholding recognition evidence.

This application boundary turns supported underlying evidence into exactly one
retención projection.  It deliberately has no invoice-date argument and never
accepts an authored recognition coordinate: :mod:`withholding_recognition`
remains the only owner of that derivation.  The window is the recognition
quarter, and only when the filer's canonical filing schedule assigns that
quarter; a monthly filer is refused before anything is written.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Final

from pydantic import BaseModel, Field, model_validator

from ...core.aggregation import BindingSourceKind, RetencionScheme, counterpart_source_kind
from ...core.errors.hierarchy import CadrumoError, CoreValidationError
from ...core.identity.tax_id import TaxIdIdentityToken
from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.calculations.registry.governed_fact_boundary import validate_governed_model
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.withholding_bindings import WithholdingObservation
from .retenciones import (
    Modelo180PropertyEvidence,
    Modelo193CapitalDetail,
    Modelo193PendingPaymentEvidence,
    RetencionObservation,
)
from .withholding_filing_cadence import WithholdingFilerCadence, quarterly_withholding_capture_period
from .withholding_modelo_routing import modelo_for_income_kind
from .withholding_observation_service import (
    EconomicAllocation,
    SourceLiabilitySnapshot,
    WithholdingMutationEnvelope,
    WithholdingMutationMode,
    WithholdingMutationResult,
    WithholdingObservationService,
    WithholdingProjectionEntry,
    WithholdingProjectionIdentity,
    WithholdingProjectionRole,
    WithholdingSourceCatalogueBaseline,
    WithholdingWindowBaseline,
    WithholdingWindowScope,
)
from .withholding_recognition import (
    WithholdingIncomeKind,
    WithholdingRecognition,
    WithholdingRecognitionEvidence,
    derive_withholding_recognition,
)


class WithholdingProducerError(CadrumoError):
    """Payload-free refusal for an unsupported producer-to-modelo route."""

    def __init__(self, refusal_code: str) -> None:
        """Keep public errors stable without echoing financial evidence."""
        super().__init__(f"withholding producer refused: {refusal_code}")
        self.refusal_code = refusal_code


class WithholdingEvidenceDefect(StrEnum):
    """Why caller-supplied withholding evidence cannot become a capture command.

    Each member is a stable, untranslated token naming one missing or
    forbidden fact, so a refusal can list every defect in one pass.
    """

    PAYMENT_EVENT_ID_MISSING = "payment_event_id_missing"
    """A payment date was given without the payment event's identifier."""

    PAYMENT_OCCURRED_ON_MISSING = "payment_occurred_on_missing"
    """A payment event identifier was given without its date."""

    EXIGIBILITY_EVENT_ID_MISSING = "exigibility_event_id_missing"
    """An exigibility date was given without the exigibility event's identifier."""

    EXIGIBILITY_OCCURRED_ON_MISSING = "exigibility_occurred_on_missing"
    """An exigibility event identifier was given without its date."""

    MODELO_180_PROPERTY_MISSING = "modelo_180_property_missing"
    """Urban rent carries no Modelo 180 property detail."""

    MODELO_180_PROPERTY_FORBIDDEN = "modelo_180_property_forbidden"
    """Income other than urban rent carries Modelo 180 property detail."""

    MODELO_180_ACCRUAL_YEAR_MISMATCH = "modelo_180_accrual_year_mismatch"
    """The Modelo 180 property accrual year differs from the recognition year."""

    MODELO_190_DETAIL_MISSING = "modelo_190_detail_missing"
    """Work, professional or prize income carries no Modelo 190 annual detail."""

    MODELO_190_DETAIL_FORBIDDEN = "modelo_190_detail_forbidden"
    """Income outside work, professional and prizes carries Modelo 190 annual detail."""

    MODELO_193_PENDING_PAYMENT_FORBIDDEN = "modelo_193_pending_payment_forbidden"
    """Income other than ordinary movable capital carries Modelo 193 pending-payment evidence."""


_DEFECT_DESCRIPTIONS: Final[dict[WithholdingEvidenceDefect, str]] = {
    WithholdingEvidenceDefect.PAYMENT_EVENT_ID_MISSING: "payment evidence requires both event id and date",
    WithholdingEvidenceDefect.PAYMENT_OCCURRED_ON_MISSING: "payment evidence requires both event id and date",
    WithholdingEvidenceDefect.EXIGIBILITY_EVENT_ID_MISSING: "exigibility evidence requires both event id and date",
    WithholdingEvidenceDefect.EXIGIBILITY_OCCURRED_ON_MISSING: "exigibility evidence requires both event id and date",
    WithholdingEvidenceDefect.MODELO_180_PROPERTY_MISSING: "urban rent requires Modelo 180 property detail",
    WithholdingEvidenceDefect.MODELO_180_PROPERTY_FORBIDDEN: (
        "income other than urban rent forbids Modelo 180 property detail"
    ),
    WithholdingEvidenceDefect.MODELO_180_ACCRUAL_YEAR_MISMATCH: (
        "Modelo 180 accrual year must match the recognition year"
    ),
    WithholdingEvidenceDefect.MODELO_190_DETAIL_MISSING: (
        "work, professional and prize income require Modelo 190 annual detail"
    ),
    WithholdingEvidenceDefect.MODELO_190_DETAIL_FORBIDDEN: (
        "income other than work, professional and prizes forbids Modelo 190 annual detail"
    ),
    WithholdingEvidenceDefect.MODELO_193_PENDING_PAYMENT_FORBIDDEN: (
        "only ordinary movable capital can carry Modelo 193 pending-payment evidence"
    ),
}

_INCOME_KINDS_WITH_MODELO_190_DETAIL: Final[frozenset[WithholdingIncomeKind]] = frozenset(
    {WithholdingIncomeKind.WORK, WithholdingIncomeKind.PROFESSIONAL, WithholdingIncomeKind.PRIZE}
)


def withholding_dated_evidence_defects(
    *,
    payment_event_id: str | None,
    payment_occurred_on: date | None,
    exigibility_event_id: str | None,
    exigibility_occurred_on: date | None,
) -> tuple[WithholdingEvidenceDefect, ...]:
    """Name every half-supplied underlying event: each needs both its identifier and its date."""
    defects: list[WithholdingEvidenceDefect] = []
    if payment_event_id is None and payment_occurred_on is not None:
        defects.append(WithholdingEvidenceDefect.PAYMENT_EVENT_ID_MISSING)
    if payment_event_id is not None and payment_occurred_on is None:
        defects.append(WithholdingEvidenceDefect.PAYMENT_OCCURRED_ON_MISSING)
    if exigibility_event_id is None and exigibility_occurred_on is not None:
        defects.append(WithholdingEvidenceDefect.EXIGIBILITY_EVENT_ID_MISSING)
    if exigibility_event_id is not None and exigibility_occurred_on is None:
        defects.append(WithholdingEvidenceDefect.EXIGIBILITY_OCCURRED_ON_MISSING)
    return tuple(defects)


def withholding_income_kind_detail_defects(
    *,
    income_kind: WithholdingIncomeKind,
    applicable_year: int,
    modelo_180_accrual_year: int | None,
    has_modelo_190_detail: bool,
    has_modelo_193_pending_payment: bool,
) -> tuple[WithholdingEvidenceDefect, ...]:
    """Name every annual detail the income kind requires but lacks, or forbids but carries.

    ``modelo_180_accrual_year`` is the accrual year of the supplied Modelo 180
    property detail, or ``None`` when no property detail was supplied.
    """
    defects: list[WithholdingEvidenceDefect] = []
    is_rent = income_kind is WithholdingIncomeKind.URBAN_RENT
    if is_rent and modelo_180_accrual_year is None:
        defects.append(WithholdingEvidenceDefect.MODELO_180_PROPERTY_MISSING)
    if not is_rent and modelo_180_accrual_year is not None:
        defects.append(WithholdingEvidenceDefect.MODELO_180_PROPERTY_FORBIDDEN)
    if modelo_180_accrual_year is not None and modelo_180_accrual_year != applicable_year:
        defects.append(WithholdingEvidenceDefect.MODELO_180_ACCRUAL_YEAR_MISMATCH)
    requires_modelo_190_detail = income_kind in _INCOME_KINDS_WITH_MODELO_190_DETAIL
    if requires_modelo_190_detail and not has_modelo_190_detail:
        defects.append(WithholdingEvidenceDefect.MODELO_190_DETAIL_MISSING)
    if not requires_modelo_190_detail and has_modelo_190_detail:
        defects.append(WithholdingEvidenceDefect.MODELO_190_DETAIL_FORBIDDEN)
    if income_kind is not WithholdingIncomeKind.ORDINARY_MOVABLE_CAPITAL and has_modelo_193_pending_payment:
        defects.append(WithholdingEvidenceDefect.MODELO_193_PENDING_PAYMENT_FORBIDDEN)
    return tuple(defects)


def require_no_withholding_evidence_defects(defects: tuple[WithholdingEvidenceDefect, ...]) -> None:
    """Raise one validation error naming every defect, for a model validator to surface."""
    if defects:
        raise ValueError("; ".join(f"{_DEFECT_DESCRIPTIONS[defect]} [{defect.value}]" for defect in defects))


class WithholdingEvidenceCaptureCommand(BaseModel):
    """One explicit allocation and its underlying recognition evidence.

    ``mode`` deliberately shares the atomic workflow vocabulary.  APPEND is
    the ordinary capture operation; a baseline-guarded REPLACE/CLEAR remains
    explicit rather than being inferred from an empty allocation collection.
    """

    model_config = STRICT_FROZEN_CONFIG

    source_kind: BindingSourceKind
    source_object_id: str = Field(min_length=1, max_length=128)
    source_revision_id: str = Field(min_length=1, max_length=128)
    allocation_id: str = Field(min_length=1, max_length=128)
    perceptor_nif: TaxIdIdentityToken = Field(min_length=1, max_length=16)
    perceptor_name: str = Field(default="", max_length=256)
    scheme: RetencionScheme
    taxable_base: Decimal = Field(ge=Decimal("0"))
    retencion_amount: Decimal = Field(ge=Decimal("0"))
    settlement_amount: Decimal = Field(ge=Decimal("0"))
    liability_snapshot: SourceLiabilitySnapshot
    recognition_evidence: WithholdingRecognitionEvidence
    mode: WithholdingMutationMode = WithholdingMutationMode.APPEND
    idempotency_key: str = Field(min_length=1, max_length=128)
    baseline: WithholdingWindowBaseline | None = None
    reason: str | None = Field(default=None, min_length=1, max_length=512)
    supersedes_generation_id: str | None = Field(default=None, min_length=64, max_length=64)
    modelo_180_property: Modelo180PropertyEvidence | None = None
    modelo_190_detail: WithholdingObservation | None = None
    modelo_193_pending_payment: Modelo193PendingPaymentEvidence | None = None

    @model_validator(mode="after")
    def _annual_detail_matches_income_kind(self) -> WithholdingEvidenceCaptureCommand:
        require_no_withholding_evidence_defects(
            withholding_income_kind_detail_defects(
                income_kind=self.recognition_evidence.income_kind,
                applicable_year=self.recognition_evidence.applicable_year,
                modelo_180_accrual_year=(
                    None if self.modelo_180_property is None else self.modelo_180_property.accrual_year
                ),
                has_modelo_190_detail=self.modelo_190_detail is not None,
                has_modelo_193_pending_payment=self.modelo_193_pending_payment is not None,
            )
        )
        return self


class WithholdingEvidenceCaptureResult(BaseModel):
    """The safe, derived result of a public evidence-capture command."""

    model_config = STRICT_FROZEN_CONFIG

    scope: WithholdingWindowScope
    recognition: WithholdingRecognition
    mutation: WithholdingMutationResult


class WithholdingProducer:
    """Capture a supported allocation through the sole atomic workflow port."""

    def __init__(self, *, service: WithholdingObservationService) -> None:
        """Bind the public command to the existing atomic mutation service."""
        self._service = service

    def capture(
        self,
        command: WithholdingEvidenceCaptureCommand | None,
        *,
        cadence: WithholdingFilerCadence,
        source_catalogue_revision_id: str | None = None,
        authority: GovernedFactSource,
    ) -> WithholdingEvidenceCaptureResult | None:
        """Capture evidence, or leave all persisted evidence untouched when omitted.

        ``cadence`` is the filer's canonical schedule for the command's
        applicable year; a quarter it does not assign is refused before the
        atomic service is reached.
        """
        if command is None:
            return None
        _require_counterpart_source(command.source_kind)
        source_baseline = None
        if source_catalogue_revision_id is not None:
            source_kind = command.source_kind
            if (
                source_kind is not BindingSourceKind.PAYABLE_INVOICE
                and source_kind is not BindingSourceKind.LEDGER_TRANSACTION
            ):
                raise WithholdingProducerError("unsupported_source_kind")
            source_baseline = WithholdingSourceCatalogueBaseline(
                source_kind=source_kind,
                revision_id=source_catalogue_revision_id,
            )
        if cadence.filing_year != command.recognition_evidence.applicable_year:
            raise WithholdingProducerError("filer_cadence_year_mismatch")
        modelo = modelo_for(command.recognition_evidence.income_kind, command.scheme, authority=authority)
        recognition = derive_withholding_recognition(command.recognition_evidence, modelo=modelo, authority=authority)
        if recognition.recognized_on.year != command.recognition_evidence.applicable_year:
            raise WithholdingProducerError("recognition_year_mismatch")
        scope = WithholdingWindowScope(
            modelo=modelo,
            period=quarterly_withholding_capture_period(
                cadence,
                modelo=modelo,
                recognized_on=recognition.recognized_on,
            ),
        )
        modelo_193_capital = _modelo_193_capital_detail(
            pending_payment=command.modelo_193_pending_payment,
            command=command,
            recognition=recognition,
        )
        retencion_entry = WithholdingProjectionEntry(
            identity=WithholdingProjectionIdentity(
                source_kind=command.source_kind.value,
                source_object_id=command.source_object_id,
                source_revision_id=command.source_revision_id,
                recognition_event_id=recognition.recognition_event_id,
                settlement_event_id=recognition.settlement_event_id,
                allocation_id=command.allocation_id,
                projection_role=WithholdingProjectionRole.RETENCION,
            ),
            allocation=EconomicAllocation(
                liability=command.liability_snapshot,
                recognition_event_id=recognition.recognition_event_id,
                allocation_id=command.allocation_id,
                allocated_base=command.taxable_base,
                allocated_withholding=command.retencion_amount,
                allocated_settlement=command.settlement_amount,
            ),
            retencion=_governed_retencion(
                RetencionObservation(
                    source_kind=command.source_kind,
                    source_object_id=command.source_object_id,
                    perceptor_nif=command.perceptor_nif,
                    perceptor_name=command.perceptor_name,
                    scheme=command.scheme,
                    taxable_base=command.taxable_base,
                    retencion_amount=command.retencion_amount,
                    accrued_on=recognition.recognized_on.isoformat(),
                    modelo_180_property=command.modelo_180_property,
                    modelo_193_capital=modelo_193_capital,
                ),
                authority=authority,
            ),
        )
        entries: tuple[WithholdingProjectionEntry, ...]
        if command.mode is WithholdingMutationMode.CLEAR:
            entries = ()
        elif command.modelo_190_detail is None:
            entries = (retencion_entry,)
        else:
            entries = (
                retencion_entry,
                WithholdingProjectionEntry(
                    identity=WithholdingProjectionIdentity(
                        source_kind=command.source_kind.value,
                        source_object_id=command.source_object_id,
                        source_revision_id=command.source_revision_id,
                        recognition_event_id=recognition.recognition_event_id,
                        settlement_event_id=recognition.settlement_event_id,
                        allocation_id=command.allocation_id,
                        projection_role=WithholdingProjectionRole.PERCEPCION,
                    ),
                    allocation=retencion_entry.allocation,
                    percepcion=_annual_percepcion(
                        detail=command.modelo_190_detail,
                        command=command,
                        recognition=recognition,
                    ),
                ),
            )
        mutation = self._service.apply(
            WithholdingMutationEnvelope(
                scope=scope,
                mode=command.mode,
                idempotency_key=command.idempotency_key,
                entries=entries,
                baseline=command.baseline,
                reason=command.reason,
                supersedes_generation_id=command.supersedes_generation_id,
                source_catalogue_baseline=source_baseline,
            )
        )
        if mutation is None:
            raise AssertionError("a non-omitted withholding command must produce a mutation result")
        return WithholdingEvidenceCaptureResult(scope=scope, recognition=recognition, mutation=mutation)


def _governed_retencion(observation: RetencionObservation, *, authority: GovernedFactSource) -> RetencionObservation:
    """Admit the observation against the pinned catalogue, refusing before anything is written."""
    try:
        return validate_governed_model(observation, authority=authority)
    except (ValueError, CoreValidationError) as exc:
        raise WithholdingProducerError("governed_fact_refused") from exc


def _require_counterpart_source(source_kind: BindingSourceKind) -> None:
    """Refuse any source provenance the retención aggregation cannot own."""
    try:
        counterpart_source_kind(source_kind)
    except ValueError as exc:
        raise WithholdingProducerError("unsupported_source_kind") from exc


def modelo_for(income_kind: WithholdingIncomeKind, scheme: RetencionScheme, *, authority: GovernedFactSource) -> str:
    """Return the one grounded periodic modelo for a supported evidence kind."""
    allowed: tuple[RetencionScheme, ...]
    if income_kind is WithholdingIncomeKind.WORK:
        allowed = (RetencionScheme("rendimientos_trabajo"), RetencionScheme("rendimientos_trabajo_administrador"))
    elif income_kind is WithholdingIncomeKind.PROFESSIONAL:
        allowed = (RetencionScheme("actividades_economicas"), RetencionScheme("actividades_profesionales"))
    elif income_kind is WithholdingIncomeKind.URBAN_RENT:
        allowed = (RetencionScheme("arrendamiento_urbano"),)
    elif income_kind is WithholdingIncomeKind.PRIZE:
        allowed = (RetencionScheme("premios"),)
    elif income_kind is WithholdingIncomeKind.ORDINARY_MOVABLE_CAPITAL:
        # The selected 2025 withholding-scheme catalogue is the scope here.
        # It deliberately does not make formalisation, IS, or IRNR branches
        # reachable through this resident-IRPF producer.
        allowed = (
            RetencionScheme("intereses"),
            RetencionScheme("dividendos"),
            RetencionScheme("otros_capital_mobiliario"),
        )
    else:
        raise WithholdingProducerError("unsupported_income_projection")
    if scheme not in allowed:
        raise WithholdingProducerError("scheme_income_kind_mismatch")
    modelo = modelo_for_income_kind(income_kind, authority=authority)
    if modelo is None:
        raise WithholdingProducerError("unsupported_income_projection")
    return modelo


def _annual_percepcion(
    *,
    detail: WithholdingObservation,
    command: WithholdingEvidenceCaptureCommand,
    recognition: WithholdingRecognition,
) -> WithholdingObservation:
    """Validate annual detail against its source evidence without inventing it.

    The annual row is deliberately supplied through the existing typed Modelo
    190 contract.  Its identity, recognition date, recipient and quarterly
    economic amounts are the shared producer's derived facts; any conflicting
    caller declaration is refused rather than becoming a second authority.
    All other annual fields remain explicitly supplied by the caller's typed
    annual-detail record and retain that record's own absence semantics.
    """
    expected = {
        "source_id": command.source_object_id,
        "perceptor_tax_id": command.perceptor_nif,
        "perceptor_legal_name": command.perceptor_name,
        "transaction_date": recognition.recognized_on,
        "percibido_dinerario": command.taxable_base,
        "retencion_practicada": command.retencion_amount,
    }
    for field, value in expected.items():
        if getattr(detail, field) != value:
            raise WithholdingProducerError(f"modelo_190_detail_{field}_mismatch")
    if detail.source_allocation_id and detail.source_allocation_id != command.allocation_id:
        raise WithholdingProducerError("modelo_190_detail_source_allocation_id_mismatch")
    return detail.model_copy(update={"source_allocation_id": command.allocation_id})


def _modelo_193_capital_detail(
    *,
    pending_payment: Modelo193PendingPaymentEvidence | None,
    command: WithholdingEvidenceCaptureCommand,
    recognition: WithholdingRecognition,
) -> Modelo193CapitalDetail | None:
    """Couple the narrow 2025 pending-payment facts to their capital allocation.

    The only accepted cause is retained through a later correction so the
    payment-year phase can prove why it carries an earlier accrual year.  A
    same-year payment conflicts with that cause: it must use a separately
    grounded ordinary Modelo 193 path, rather than an invented pending row.
    """
    if pending_payment is None:
        return None
    detail = pending_payment.actual_recipient_detail
    expected = {
        "source_id": command.source_object_id,
        "perceptor_tax_id": command.perceptor_nif,
        "perceptor_legal_name": command.perceptor_name,
        "percibido_dinerario": command.taxable_base,
        "retencion_practicada": command.retencion_amount,
        "base_retenciones": command.taxable_base,
    }
    for field, value in expected.items():
        if getattr(detail, field) != value:
            raise WithholdingProducerError(f"modelo_193_detail_{field}_mismatch")
    if detail.source_allocation_id and detail.source_allocation_id != command.allocation_id:
        raise WithholdingProducerError("modelo_193_detail_source_allocation_id_mismatch")

    settlement = command.recognition_evidence.payment_or_satisfaction
    if settlement is None:
        expected_detail_date = recognition.recognized_on
    else:
        if settlement.event_id != recognition.settlement_event_id:
            raise AssertionError("ordinary-capital recognition must preserve its settlement event")
        if settlement.occurred_on.year <= recognition.recognized_on.year:
            raise WithholdingProducerError("modelo_193_nonpayment_cause_conflicts_with_same_year_settlement")
        expected_detail_date = settlement.occurred_on
    if detail.transaction_date != expected_detail_date:
        raise WithholdingProducerError("modelo_193_detail_transaction_date_mismatch")

    return Modelo193CapitalDetail(
        pending_payment=pending_payment.model_copy(
            update={
                "actual_recipient_detail": detail.model_copy(update={"source_allocation_id": command.allocation_id})
            }
        ),
        recognition_event_id=recognition.recognition_event_id,
        settlement_event=settlement,
    )


__all__ = [
    "WithholdingEvidenceCaptureCommand",
    "WithholdingEvidenceCaptureResult",
    "WithholdingEvidenceDefect",
    "WithholdingProducer",
    "WithholdingProducerError",
    "require_no_withholding_evidence_defects",
    "withholding_dated_evidence_defects",
    "withholding_income_kind_detail_defects",
]
