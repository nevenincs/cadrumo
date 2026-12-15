"""Typed, authority-selected recognition evidence for withholding observations.

This is an application boundary: it derives a filing recognition coordinate
from the underlying legal event evidence.  It deliberately has no writable
storage and accepts no caller-authored ``recognized_on`` value.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum

from pydantic import BaseModel, Field

from ...core.errors.hierarchy import CadrumoError
from ...core.filing_year import FourDigitYear
from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.calculations.registry.form_codes import resolve_form_codes
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource


class WithholdingRecognitionRule(StrEnum):
    """The recognition rules: RIRPF art. 78, with art. 94 for exigibility and art. 98 for formalization.

    An IS recipient's urban rent follows RIS art. 65, exigibility or earlier payment.
    """

    PAID_OR_SATISFIED = "paid_or_satisfied"
    EXIGIBILITY_OR_EARLIER_PAYMENT = "exigibility_or_earlier_payment"
    FORMALIZATION = "formalization"


class WithholdingRecipientTaxStatus(StrEnum):
    """The recipient residence status relevant to the first supported slice."""

    RESIDENT = "resident"
    NONRESIDENT = "nonresident"
    UNKNOWN = "unknown"


class WithholdingRecipientTaxRegime(StrEnum):
    """The recipient tax regime relevant to withholding recognition."""

    IRPF = "irpf"
    IS = "is"
    IRNR = "irnr"
    UNKNOWN = "unknown"


class WithholdingIncomeKind(StrEnum):
    """Income kinds with a distinct recognition treatment."""

    WORK = "work"
    PROFESSIONAL = "professional"
    URBAN_RENT = "urban_rent"
    ORDINARY_MOVABLE_CAPITAL = "ordinary_movable_capital"
    INVESTMENT_FUND = "investment_fund"
    PRIZE = "prize"


class WithholdingOperationKind(StrEnum):
    """Narrow operation distinction required by the supported rules."""

    ORDINARY = "ordinary"
    FORMALIZATION = "formalization"


class WithholdingRecognitionError(CadrumoError):
    """A stable, payload-free refusal at the recognition boundary."""

    def __init__(self, refusal_code: str) -> None:
        """Build a refusal that never echoes financial source evidence."""
        super().__init__(f"withholding recognition refused: {refusal_code}")
        self.refusal_code = refusal_code


class WithholdingDatedEvent(BaseModel):
    """One immutable underlying event used to derive recognition or settlement."""

    model_config = STRICT_FROZEN_CONFIG

    event_id: str = Field(min_length=1, max_length=128)
    occurred_on: date


class WithholdingRecognitionEvidence(BaseModel):
    """Facts from which the application derives, rather than accepts, recognition."""

    model_config = STRICT_FROZEN_CONFIG

    applicable_year: FourDigitYear
    recipient_tax_status: WithholdingRecipientTaxStatus
    recipient_tax_regime: WithholdingRecipientTaxRegime
    income_kind: WithholdingIncomeKind
    operation_kind: WithholdingOperationKind
    payment_or_satisfaction: WithholdingDatedEvent | None = None
    exigibility: WithholdingDatedEvent | None = None
    formalization: WithholdingDatedEvent | None = None


class WithholdingRecognition(BaseModel):
    """The derived recognition coordinate and independent later settlement link."""

    model_config = STRICT_FROZEN_CONFIG

    rule: WithholdingRecognitionRule
    recognized_on: date
    recognition_event_id: str = Field(min_length=1, max_length=128)
    settlement_event_id: str | None = Field(default=None, min_length=1, max_length=128)


def derive_withholding_recognition(
    evidence: WithholdingRecognitionEvidence,
    *,
    modelo: str | None = None,
    authority: GovernedFactSource,
) -> WithholdingRecognition:
    """Derive recognition from grounded evidence or refuse before mutation.

    The applicable year is the filer cadence's, which the callers resolve through
    the support envelope; the rules themselves come from the RIRPF provisions
    :class:`WithholdingRecognitionRule` cites.

    ``modelo`` is intentionally optional while rule derivation is shared.  The
    formalization representation is retained as evidence, but filing into 123
    or 193 refuses until the selected modelo mapping is grounded.
    """
    _validate_recipient(evidence)

    if evidence.recipient_tax_regime is WithholdingRecipientTaxRegime.IS:
        return _corporate_urban_rent_recognition(evidence)

    if evidence.income_kind in {
        WithholdingIncomeKind.WORK,
        WithholdingIncomeKind.PROFESSIONAL,
        WithholdingIncomeKind.URBAN_RENT,
        WithholdingIncomeKind.PRIZE,
    }:
        _require_ordinary_operation(evidence)
        _reject_event(evidence.exigibility, "conflicting_exigibility_evidence")
        _reject_event(evidence.formalization, "conflicting_formalization_evidence")
        event = _require_event(evidence.payment_or_satisfaction, "missing_payment_or_satisfaction_evidence")
        return WithholdingRecognition(
            rule=WithholdingRecognitionRule.PAID_OR_SATISFIED,
            recognized_on=event.occurred_on,
            recognition_event_id=event.event_id,
            settlement_event_id=event.event_id,
        )

    if evidence.income_kind is WithholdingIncomeKind.ORDINARY_MOVABLE_CAPITAL:
        _require_ordinary_operation(evidence)
        _reject_event(evidence.formalization, "conflicting_formalization_evidence")
        exigibility = _require_event(evidence.exigibility, "missing_exigibility_evidence")
        payment = evidence.payment_or_satisfaction
        if payment is not None and payment.occurred_on < exigibility.occurred_on:
            return WithholdingRecognition(
                rule=WithholdingRecognitionRule.EXIGIBILITY_OR_EARLIER_PAYMENT,
                recognized_on=payment.occurred_on,
                recognition_event_id=payment.event_id,
                settlement_event_id=payment.event_id,
            )
        return WithholdingRecognition(
            rule=WithholdingRecognitionRule.EXIGIBILITY_OR_EARLIER_PAYMENT,
            recognized_on=exigibility.occurred_on,
            recognition_event_id=exigibility.event_id,
            settlement_event_id=payment.event_id if payment is not None else None,
        )

    if evidence.income_kind is WithholdingIncomeKind.INVESTMENT_FUND:
        if evidence.operation_kind is not WithholdingOperationKind.FORMALIZATION:
            raise WithholdingRecognitionError("unsupported_operation_kind")
        event = _require_event(evidence.formalization, "missing_formalization_evidence")
        _reject_event(evidence.exigibility, "conflicting_exigibility_evidence")
        if modelo in resolve_form_codes("withholding-modelo-routing", authority=authority).codes(
            "formalization.refused.modelos"
        ):
            raise WithholdingRecognitionError("unsupported_formalization_projection")
        return WithholdingRecognition(
            rule=WithholdingRecognitionRule.FORMALIZATION,
            recognized_on=event.occurred_on,
            recognition_event_id=event.event_id,
        )

    raise WithholdingRecognitionError("unsupported_income_kind")


def _validate_recipient(evidence: WithholdingRecognitionEvidence) -> None:
    if evidence.recipient_tax_status is WithholdingRecipientTaxStatus.UNKNOWN:
        raise WithholdingRecognitionError("unknown_recipient_tax_status")
    if evidence.recipient_tax_status is WithholdingRecipientTaxStatus.NONRESIDENT:
        raise WithholdingRecognitionError("irnr_unsupported")
    if evidence.recipient_tax_regime is WithholdingRecipientTaxRegime.UNKNOWN:
        raise WithholdingRecognitionError("unknown_recipient_tax_regime")
    if evidence.recipient_tax_regime is WithholdingRecipientTaxRegime.IRNR:
        raise WithholdingRecognitionError("irnr_unsupported")
    if evidence.recipient_tax_regime is WithholdingRecipientTaxRegime.IS:
        # RIS art. 60.1 lists urban rent (letter e) among an IS taxpayer's income
        # subject to retención and lists no professional fee; the other kinds have
        # no IS rule here.
        if evidence.income_kind is not WithholdingIncomeKind.URBAN_RENT:
            raise WithholdingRecognitionError("corporate_income_tax_unsupported")
        return
    if evidence.recipient_tax_regime is not WithholdingRecipientTaxRegime.IRPF:
        raise WithholdingRecognitionError("recipient_status_regime_conflict")


def _corporate_urban_rent_recognition(evidence: WithholdingRecognitionEvidence) -> WithholdingRecognition:
    """Recognise urban rent paid to an IS taxpayer when it falls due, or when paid if that is earlier.

    RIS art. 65 places the retención on an IS taxpayer's income at its
    exigibility or at its earlier payment, unlike the RIRPF paid-or-satisfied
    rule for the same rent paid to a natural person.
    """
    _require_ordinary_operation(evidence)
    _reject_event(evidence.formalization, "conflicting_formalization_evidence")
    exigibility = _require_event(evidence.exigibility, "missing_exigibility_evidence")
    payment = evidence.payment_or_satisfaction
    if payment is not None and payment.occurred_on < exigibility.occurred_on:
        return WithholdingRecognition(
            rule=WithholdingRecognitionRule.EXIGIBILITY_OR_EARLIER_PAYMENT,
            recognized_on=payment.occurred_on,
            recognition_event_id=payment.event_id,
            settlement_event_id=payment.event_id,
        )
    return WithholdingRecognition(
        rule=WithholdingRecognitionRule.EXIGIBILITY_OR_EARLIER_PAYMENT,
        recognized_on=exigibility.occurred_on,
        recognition_event_id=exigibility.event_id,
        settlement_event_id=payment.event_id if payment is not None else None,
    )


def _require_ordinary_operation(evidence: WithholdingRecognitionEvidence) -> None:
    if evidence.operation_kind is not WithholdingOperationKind.ORDINARY:
        raise WithholdingRecognitionError("unsupported_operation_kind")


def _require_event(
    event: WithholdingDatedEvent | None,
    refusal_code: str,
) -> WithholdingDatedEvent:
    if event is None:
        raise WithholdingRecognitionError(refusal_code)
    return event


def _reject_event(event: WithholdingDatedEvent | None, refusal_code: str) -> None:
    if event is not None:
        raise WithholdingRecognitionError(refusal_code)


__all__ = [
    "WithholdingDatedEvent",
    "WithholdingIncomeKind",
    "WithholdingOperationKind",
    "WithholdingRecipientTaxRegime",
    "WithholdingRecipientTaxStatus",
    "WithholdingRecognition",
    "WithholdingRecognitionError",
    "WithholdingRecognitionEvidence",
    "WithholdingRecognitionRule",
    "derive_withholding_recognition",
]
