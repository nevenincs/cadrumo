"""The remedy for a foreign-currency invoice recorded without a euro rate.

An invoice whose currency has no published euro rate on its date is kept, but
it stays out of every euro figure until a rate is stated on it. The one way to
state it is the catalogue action that corrects the invoice with an exchange
rate. The invoice is known; the rate is a fact only the operator holds, so the
remedy names the invoice and leaves the rate for the operator to give.
"""

from __future__ import annotations

from datetime import date
from typing import Final

from ...core.operator_action_enums import (
    ActionArgumentSource,
    ActionArgumentStatus,
    ActionConditionality,
    ActionEvidenceProvenance,
)
from ..operator_actions.models import (
    ActionArgumentBinding,
    ActionReference,
    ConditionEvidence,
    PreconditionVerdict,
)

EURO_RATE_ACTION_ID: Final[str] = "operator.ledger.invoice.update.fx_rate"
"""The catalogue action that states a foreign invoice's exchange rate."""

EURO_VALUE_STATED_CONDITION_ID: Final[str] = "ledger.invoice.euro_value.stated"
"""The condition a foreign invoice meets once it carries a euro value."""

_EVIDENCE_ID: Final[str] = "ledger.invoice.euro_rate_unavailable"
_RATE_ARGUMENT: Final[str] = "fx_rate"


def euro_value_pending_verdict(*, invoice_id: str, currency: str, issued_at: date) -> PreconditionVerdict:
    """The statement of the exchange rate an invoice without a euro value waits on."""
    return PreconditionVerdict(
        failed_condition_id=EURO_VALUE_STATED_CONDITION_ID,
        evidence=(
            ConditionEvidence(
                condition_id=EURO_VALUE_STATED_CONDITION_ID,
                evidence_id=_EVIDENCE_ID,
                provenance=ActionEvidenceProvenance.APPLICATION_STATE,
                values={"invoice_id": invoice_id, "currency": currency, "issued_at": issued_at.isoformat()},
            ),
        ),
        action=ActionReference(action_id=EURO_RATE_ACTION_ID),
        argument_bindings=(
            ActionArgumentBinding(
                argument_name="invoice_id",
                status=ActionArgumentStatus.RESOLVED,
                value=invoice_id,
                source=ActionArgumentSource.VERDICT_CONTEXT,
                source_key="invoice_id",
            ),
            ActionArgumentBinding(argument_name=_RATE_ARGUMENT, status=ActionArgumentStatus.MISSING),
        ),
        missing_argument_names=(_RATE_ARGUMENT,),
        conditionality=ActionConditionality.REQUIRES_ARGUMENTS,
    )
