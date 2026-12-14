"""Read-only Modelo 193 pending-payment disclosure materialization.

This module is deliberately narrower than an exporter.  It derives the two
accepted domain views from active 123 allocation evidence, but does not claim
that a later filing-year record layout is available or write a second annual
authority.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

from ...core.aggregation import BindingSourceKind
from ...core.errors.hierarchy import CadrumoError
from ...core.filing_year import FilingYear, FourDigitYear
from ...core.modelo import Modelo
from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.form_codes import (
    differs_from_role_for,
    form_for_role,
    resolve_form_codes,
)
from ...domain.calculations.registry.governed_fact_boundary import (
    create_governed_model,
    require_explicit_authority,
)
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource, require_governed_fact_authority
from ...domain.calculations.registry.withholding_bindings import WithholdingObservation
from ...domain.calculations.registry.withholding_party_rows import PENDING_PERCEPTOR_NAME, PENDING_PERCEPTOR_NIF
from .retenciones import Modelo193CapitalDetail, RetencionObservation

_PENDING_FLAG_ROLE = "payee_pendiente_flag"
_ANNUAL_PERIOD = "0A"


def _pending_flag(*, authority: GovernedFactSource) -> str:
    """Return the mark the Modelo 193 record design prints for a pending payment."""
    return resolve_form_codes("modelo-190-193-withholding-binding-catalogue", authority=authority).code(
        "modelo.193.pendiente.flag"
    )


def modelo_193_pending_disclosure_years(operation: PinnedAuthorityOperation) -> frozenset[int]:
    """Supported accrual years whose Modelo 193 edition declares the pending-payment disclosure field.

    The record design grounds the disclosure (keys A, B and D, an ``X`` in the
    pending field and the ``VALORES PENDIENTE DE ABONO`` perceptor); a year whose
    selected edition declares no such field has no grounded disclosure and is
    refused.
    """
    modelo = Modelo("193")
    return frozenset(
        year
        for year in operation.supported_filing_years().years
        if any(
            str(casilla.semantic_role) == _PENDING_FLAG_ROLE
            for casilla in operation.revision_for_context(modelo, filing_year=year, period=_ANNUAL_PERIOD).casillas
        )
    )


class Modelo193DisclosurePhase(StrEnum):
    """The authority-selected disclosure phase, not a second economic event."""

    PENDING = "pending"
    SETTLED_PRIOR_ACCRUAL = "settled_prior_accrual"


class Modelo193PhaseAmountField(StrEnum):
    """An amount field of a Modelo 193 perceptor record, named by its withholding row field."""

    BASE_RETENCIONES = "base_retenciones"
    """Base retenciones e ingresos a cuenta."""
    RETENCION_PRACTICADA = "retencion_practicada"
    """Retenciones e ingresos a cuenta."""


def modelo_193_settled_amount_advisory_defaults(authority: GovernedFactSource) -> dict[str, object]:
    """Return governed default modelo fields for :class:`Modelo193SettledAmountAuthorityAdvisory`."""
    selected = require_explicit_authority(authority, subject="modelo_193_settled_amount_advisory_defaults")
    return {
        "modelo": form_for_role("withholding.capital_annual", authority=selected),
        "source_modelo": form_for_role("withholding.capital_periodic", authority=selected),
    }


class Modelo193SettledAmountAuthorityAdvisory(BaseModel):
    """The payment-year record's amounts rest on the literal design, not on a settled authority.

    The withholding on a prior-accrual allocation was declared in the accrual
    year's Modelo 123, and the official 2025 record design does not state what
    the payment-year record carries in its base and withholding fields. The row
    keeps the full amounts the design literally supports; this advisory keeps
    that choice visible instead of letting it read as settled.
    """

    model_config = STRICT_FROZEN_CONFIG

    reason: Literal["m193_settled_row_amounts_unresolved_authority"] = "m193_settled_row_amounts_unresolved_authority"
    modelo: str = Field(min_length=1)
    filing_year: FilingYear
    accrual_year: FourDigitYear
    affected_fields: tuple[Modelo193PhaseAmountField, ...] = (
        Modelo193PhaseAmountField.BASE_RETENCIONES,
        Modelo193PhaseAmountField.RETENCION_PRACTICADA,
    )
    source_modelo: str = Field(min_length=1)
    """The periodic modelo whose captured capital allocation the row derives from."""
    source_kind: BindingSourceKind
    """The captured allocation's own source family."""

    @model_validator(mode="after")
    def _names_a_later_payment_year_and_both_amounts(self) -> Modelo193SettledAmountAuthorityAdvisory:
        if self.filing_year <= self.accrual_year:
            raise ValueError("Modelo 193 settled-row advisory belongs to a later payment year")
        if self.affected_fields != tuple(Modelo193PhaseAmountField):
            raise ValueError("Modelo 193 settled-row advisory must name both amount fields")
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate form-role identifiers against ``authority``."""
        selected = require_explicit_authority(authority, subject="Modelo193SettledAmountAuthorityAdvisory")
        if differs_from_role_for(self.modelo, "withholding.capital_annual", authority=selected):
            raise ValueError(f"modelo {self.modelo!r} does not match role 'withholding.capital_annual'")
        if differs_from_role_for(self.source_modelo, "withholding.capital_periodic", authority=selected):
            raise ValueError(f"source_modelo {self.source_modelo!r} does not match role 'withholding.capital_periodic'")
        return self


class Modelo193PhaseMaterializationError(CadrumoError):
    """Payload-free refusal when active capital evidence cannot support a phase."""

    def __init__(self, refusal_code: str) -> None:
        """Keep corrupted or incomplete evidence out of a filing-facing view."""
        super().__init__(f"Modelo 193 phase materialization refused: {refusal_code}")
        self.refusal_code = refusal_code


class Modelo193PhaseRow(BaseModel):
    """One derived annual disclosure row retaining source/allocation provenance."""

    model_config = STRICT_FROZEN_CONFIG

    phase: Modelo193DisclosurePhase
    filing_year: FilingYear
    original_accrual_year: FourDigitYear
    recognized_on: date
    source_kind: BindingSourceKind
    source_object_id: str = Field(min_length=1, max_length=128)
    allocation_id: str = Field(min_length=1, max_length=128)
    recognition_event_id: str = Field(min_length=1, max_length=128)
    settlement_event_id: str | None = Field(default=None, min_length=1, max_length=128)
    taxable_base: Decimal = Field(ge=Decimal("0"))
    retencion_amount: Decimal = Field(ge=Decimal("0"))
    annual_detail: WithholdingObservation
    amount_authority_advisory: Modelo193SettledAmountAuthorityAdvisory | None = None
    """Required on a settled prior-accrual row and absent on a pending one, whose amounts the design settles."""

    @model_validator(mode="after")
    def _matches_derived_phase_contract(self) -> Modelo193PhaseRow:
        if self.phase is Modelo193DisclosurePhase.PENDING:
            _validate_pending_phase_row(self)
        else:
            _validate_settled_phase_row(self)
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate the pending disclosure flag against ``authority``."""
        selected = require_explicit_authority(authority, subject="Modelo193PhaseRow")
        if self.phase is Modelo193DisclosurePhase.PENDING and self.annual_detail.pendiente_flag != _pending_flag(
            authority=selected
        ):
            raise ValueError("Modelo 193 pending disclosure must use the prescribed recipient values")
        return self


def _validate_pending_phase_row(row: Modelo193PhaseRow) -> None:
    _validate_phase_allocation(row)
    detail = row.annual_detail
    if row.filing_year != row.original_accrual_year:
        raise ValueError("Modelo 193 pending disclosure belongs to the accrual year")
    if (
        detail.perceptor_tax_id != PENDING_PERCEPTOR_NIF
        or detail.representative_tax_id != PENDING_PERCEPTOR_NIF
        or detail.perceptor_legal_name != PENDING_PERCEPTOR_NAME
        or detail.pendiente_flag is None
        or detail.accrual_year is not None
    ):
        raise ValueError("Modelo 193 pending disclosure must use the prescribed recipient values")
    if row.settlement_event_id is not None:
        raise ValueError("Modelo 193 pending disclosure cannot carry a settlement event")
    if row.amount_authority_advisory is not None:
        raise ValueError("Modelo 193 pending disclosure amounts are settled by the design")


def _validate_settled_phase_row(row: Modelo193PhaseRow) -> None:
    _validate_phase_allocation(row)
    detail = row.annual_detail
    advisory = row.amount_authority_advisory
    if (
        advisory is None
        or advisory.filing_year != row.filing_year
        or advisory.accrual_year != row.original_accrual_year
        or advisory.source_kind is not row.source_kind
    ):
        raise ValueError("Modelo 193 prior-accrual settlement must carry its unresolved-amount advisory")
    if row.filing_year <= row.original_accrual_year:
        raise ValueError("Modelo 193 prior-accrual settlement must be in a later payment year")
    if row.settlement_event_id is None:
        raise ValueError("Modelo 193 prior-accrual settlement requires its settlement event")
    if detail.pendiente_flag is not None or detail.accrual_year != row.original_accrual_year:
        raise ValueError("Modelo 193 prior-accrual settlement must carry only the original accrual year")


def _validate_phase_allocation(row: Modelo193PhaseRow) -> None:
    detail = row.annual_detail
    if detail.source_id != row.source_object_id or detail.source_allocation_id != row.allocation_id:
        raise ValueError("Modelo 193 phase annual detail must retain source/allocation provenance")
    if detail.percibido_dinerario != row.taxable_base or detail.retencion_practicada != row.retencion_amount:
        raise ValueError("Modelo 193 phase annual detail amounts must match the economic allocation")
    if detail.base_retenciones != row.taxable_base:
        raise ValueError("Modelo 193 phase retention base must match the economic allocation")


def materialize_modelo_193_disclosure_phases(
    observations: Iterable[RetencionObservation],
    *,
    filing_year: int,
    pending_disclosure_years: frozenset[int],
    authority: GovernedFactSource | None = None,
) -> tuple[Modelo193PhaseRow, ...]:
    """Derive active pending and later-settlement disclosure rows.

    ``pending_disclosure_years`` are the accrual years whose Modelo 193 edition
    grounds the disclosure, from :func:`modelo_193_pending_disclosure_years`.

    Callers provide active rows read from the existing encrypted 123
    projection.  This function neither creates an annual cache nor contributes
    a second row to Modelo 123; a later settlement is a disclosure phase of the
    same allocation.
    """
    selected = require_governed_fact_authority(authority, subject="materialize_modelo_193_disclosure_phases")
    rows: list[Modelo193PhaseRow] = []
    seen_allocations: set[tuple[str, str, str]] = set()
    for observation in observations:
        capital = observation.modelo_193_capital
        if capital is None:
            continue
        recognized_on = date.fromisoformat(observation.accrued_on)
        if recognized_on.year not in pending_disclosure_years:
            raise Modelo193PhaseMaterializationError("unsupported_accrual_year")
        allocation_key = _active_allocation_key(observation, capital)
        _remember_unique_allocation(allocation_key, seen_allocations)
        _validate_active_evidence(observation, capital, recognized_on)
        row = _row_for_filing_year(
            observation,
            capital,
            filing_year=filing_year,
            recognized_on=recognized_on,
            authority=selected,
        )
        if row is not None:
            rows.append(row)
    return tuple(sorted(rows, key=_phase_sort_key))


def _active_allocation_key(observation: RetencionObservation, capital: Modelo193CapitalDetail) -> tuple[str, str, str]:
    allocation_id = capital.pending_payment.actual_recipient_detail.source_allocation_id
    if not allocation_id:
        raise Modelo193PhaseMaterializationError("missing_allocation_provenance")
    return observation.source_kind.value, observation.source_object_id, allocation_id


def _remember_unique_allocation(
    allocation_key: tuple[str, str, str], seen_allocations: set[tuple[str, str, str]]
) -> None:
    if allocation_key in seen_allocations:
        raise Modelo193PhaseMaterializationError("duplicate_active_allocation")
    seen_allocations.add(allocation_key)


def _row_for_filing_year(
    observation: RetencionObservation,
    capital: Modelo193CapitalDetail,
    *,
    filing_year: int,
    recognized_on: date,
    authority: GovernedFactSource,
) -> Modelo193PhaseRow | None:
    settlement = capital.settlement_event
    if filing_year == recognized_on.year:
        if settlement is None or settlement.occurred_on.year > recognized_on.year:
            return _pending_row(observation, capital, recognized_on, authority=authority)
    elif settlement is not None and filing_year == settlement.occurred_on.year:
        return _settled_prior_accrual_row(observation, capital, recognized_on, authority=authority)
    return None


def modelo_193_phase_rows_may_settle_prior_accruals(
    filing_year: int,
    *,
    pending_disclosure_years: frozenset[int],
) -> bool:
    """Whether a disclosure phase row of ``filing_year`` can be a settled prior-accrual row.

    A phase row is pending in its accrual year and settled in a later payment
    year, and only the accrual years this module grounds can materialise at
    all. A phase row persisted without its accrual year leaves a consumer
    holding only the filing year, so it asks here: false means every phase row
    of that year is pending. A year holding both phases answers true, which
    over-refuses rather than lets a settled row through.
    """
    return any(filing_year > accrual_year for accrual_year in pending_disclosure_years)


def _validate_active_evidence(
    observation: RetencionObservation,
    capital: Modelo193CapitalDetail,
    recognized_on: date,
) -> None:
    """Fail closed if a persisted row no longer describes the accepted contract."""
    annual = capital.pending_payment.actual_recipient_detail
    if annual.source_id != observation.source_object_id:
        raise Modelo193PhaseMaterializationError("source_provenance_mismatch")
    if annual.percibido_dinerario != observation.taxable_base:
        raise Modelo193PhaseMaterializationError("taxable_base_mismatch")
    if annual.retencion_practicada != observation.retencion_amount:
        raise Modelo193PhaseMaterializationError("withholding_amount_mismatch")
    if annual.base_retenciones != observation.taxable_base:
        raise Modelo193PhaseMaterializationError("retention_base_mismatch")
    settlement = capital.settlement_event
    if settlement is not None and settlement.occurred_on.year <= recognized_on.year:
        raise Modelo193PhaseMaterializationError("nonpayment_cause_conflicts_with_same_year_settlement")


def _pending_row(
    observation: RetencionObservation,
    capital: Modelo193CapitalDetail,
    recognized_on: date,
    *,
    authority: GovernedFactSource,
) -> Modelo193PhaseRow:
    """Build the prescribed 2025 PENDING representation without exposing the holder."""
    actual = capital.pending_payment.actual_recipient_detail
    detail = actual.model_copy(
        update={
            "perceptor_tax_id": PENDING_PERCEPTOR_NIF,
            "representative_tax_id": PENDING_PERCEPTOR_NIF,
            "perceptor_legal_name": PENDING_PERCEPTOR_NAME,
            "country_code": None,
            "province_code": None,
            "perceptor_mediador_flag": None,
            "pendiente_flag": _pending_flag(authority=authority),
            "accrual_year": None,
            "transaction_date": recognized_on,
        }
    )
    return create_governed_model(
        Modelo193PhaseRow,
        authority=authority,
        phase=Modelo193DisclosurePhase.PENDING,
        filing_year=recognized_on.year,
        original_accrual_year=recognized_on.year,
        recognized_on=recognized_on,
        source_kind=observation.source_kind,
        source_object_id=observation.source_object_id,
        allocation_id=detail.source_allocation_id,
        recognition_event_id=capital.recognition_event_id,
        taxable_base=observation.taxable_base,
        retencion_amount=observation.retencion_amount,
        annual_detail=detail,
    )


def _settled_prior_accrual_row(
    observation: RetencionObservation,
    capital: Modelo193CapitalDetail,
    recognized_on: date,
    *,
    authority: GovernedFactSource,
) -> Modelo193PhaseRow:
    """Build the actual-recipient payment-year phase from the same allocation."""
    settlement = capital.settlement_event
    if settlement is None:  # pragma: no cover - guarded by caller branch
        raise Modelo193PhaseMaterializationError("missing_settlement_event")
    detail = capital.pending_payment.actual_recipient_detail.model_copy(
        update={
            "pendiente_flag": None,
            "accrual_year": recognized_on.year,
            "transaction_date": settlement.occurred_on,
        }
    )
    advisory = create_governed_model(
        Modelo193SettledAmountAuthorityAdvisory,
        authority=authority,
        defaults=modelo_193_settled_amount_advisory_defaults,
        filing_year=settlement.occurred_on.year,
        accrual_year=recognized_on.year,
        source_kind=observation.source_kind,
    )
    return create_governed_model(
        Modelo193PhaseRow,
        authority=authority,
        phase=Modelo193DisclosurePhase.SETTLED_PRIOR_ACCRUAL,
        filing_year=settlement.occurred_on.year,
        original_accrual_year=recognized_on.year,
        recognized_on=recognized_on,
        source_kind=observation.source_kind,
        source_object_id=observation.source_object_id,
        allocation_id=detail.source_allocation_id,
        recognition_event_id=capital.recognition_event_id,
        settlement_event_id=settlement.event_id,
        taxable_base=observation.taxable_base,
        retencion_amount=observation.retencion_amount,
        annual_detail=detail,
        amount_authority_advisory=advisory,
    )


def _phase_sort_key(row: Modelo193PhaseRow) -> tuple[str, str, str, str]:
    """Keep read-only materialization deterministic regardless of store order."""
    return (
        row.phase.value,
        row.source_kind.value,
        row.source_object_id,
        row.allocation_id,
    )


__all__ = [
    "Modelo193DisclosurePhase",
    "Modelo193PhaseAmountField",
    "Modelo193PhaseMaterializationError",
    "Modelo193PhaseRow",
    "Modelo193SettledAmountAuthorityAdvisory",
    "materialize_modelo_193_disclosure_phases",
    "modelo_193_pending_disclosure_years",
    "modelo_193_phase_rows_may_settle_prior_accruals",
]
