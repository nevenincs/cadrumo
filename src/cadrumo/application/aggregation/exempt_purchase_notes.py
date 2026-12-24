"""What the box for exempt purchases rests on or leaves out, said on the return that has the box.

The box draws a purchase by the IVA category its row states. These notes say
three things about it: that an insurance purchase counts in full because nothing
separates the taxes and surcharges of its receipt from the premium, that a
purchase its spending category reads as exempt was recorded under another IVA
category, and that a 0 % purchase has no box because the instructions of the
edition name exempt purchases only. None of them changes a figure.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.ledger_binding_selector_support import LedgerIvaFact
from ...domain.calculations.registry.ledger_iva_bindings import (
    IvaLedgerObservation,
    LedgerIvaProvider,
    iva_build_matcher,
)
from ...domain.calculations.registry.schema import ModeloRevision
from ...domain.modelos.calculation_revision_sources import CalculationNoteFact, CalculationNoteSentence
from .exempt_category_purchase import ExemptCategoryPurchase
from .iva_ledger_classification import purchases_undeclared_on_periodic_return
from .source_diagnostic_reason import CalculationSourceDiagnosticReason
from .source_mesh import CalculationSourceDiagnostic


def exempt_purchase_selectors(revision: ModeloRevision) -> tuple[LedgerIvaProvider, ...]:
    """Return the selectors of the boxes that take the activity's share of a purchase's base."""
    return tuple(
        binding.provider
        for binding in revision.bindings
        if isinstance(binding.provider, LedgerIvaProvider)
        and binding.provider.fact == LedgerIvaFact.BUSINESS_SHARE_BASE_AMOUNT_SUM
    )


def iva_observation_record_ref(observation: IvaLedgerObservation) -> str:
    """Name the record an observation came from: its invoice, or the movement that carries its own facts."""
    if observation.ledger_id.startswith("invoice:"):
        return "invoice:" + observation.ledger_id.split(":", 2)[1]
    return f"transaction:{observation.ledger_id}"


def exempt_purchase_diagnostics(
    revision: ModeloRevision,
    observations: Iterable[IvaLedgerObservation],
    purchases: Sequence[ExemptCategoryPurchase],
    *,
    resolver_id: str,
    operation: PinnedAuthorityOperation,
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Name the insurance purchases counted without a split and the exempt-looking ones left out.

    The box asks for the exempt acquisition itself (LIVA art. 20), which in an
    insurance receipt is the premium: the insurance tax falls on the premium and
    is no part of it (Ley 13/1996 art. 12), nor are the surcharges the insurer
    collects for others. A receipt that separates them is counted by its premium
    and needs no note, and the part holding them is no exempt purchase at all.

    Nothing is said on a revision without the box. A purchase stated as exempt
    or 0 % that the box still leaves out is an amount without a box, which its
    own note names.
    """
    matchers = tuple(iva_build_matcher(selector) for selector in exempt_purchase_selectors(revision))
    if not matchers:
        return ()
    counted = {
        iva_observation_record_ref(observation)
        for observation in observations
        if any(matches(observation) for matches in matchers)
    }
    notes: list[CalculationSourceDiagnostic] = []
    for purchase in purchases:
        if purchase.insurance and purchase.surcharges_apart:
            continue
        if purchase.record_ref in counted:
            if purchase.insurance:
                notes.append(
                    _purchase_note(
                        purchase,
                        reason="insurance_premium_declared",
                        sentence=CalculationNoteSentence.INSURANCE_PREMIUM_DECLARED,
                        message="an insurance purchase counts in full, its surcharges not being apart from the premium",
                        resolver_id=resolver_id,
                    )
                )
        elif purchase.iva_category not in purchases_undeclared_on_periodic_return(
            purchase.operation_date, operation=operation
        ):
            notes.append(
                _purchase_note(
                    purchase,
                    reason="exempt_purchase_under_another_category",
                    sentence=CalculationNoteSentence.EXEMPT_PURCHASE_UNDER_ANOTHER_CATEGORY,
                    message=f"a usually exempt purchase is recorded under IVA category {purchase.iva_category.value!r}",
                    resolver_id=resolver_id,
                )
            )
    return tuple(notes)


def _purchase_note(
    purchase: ExemptCategoryPurchase,
    *,
    reason: CalculationSourceDiagnosticReason,
    sentence: CalculationNoteSentence,
    message: str,
    resolver_id: str,
) -> CalculationSourceDiagnostic:
    return CalculationSourceDiagnostic(
        reason=reason,
        source_kind="ledger_iva_aggregation",
        resolver_id=resolver_id,
        source_ref=f"transaction:{purchase.transaction_id}",
        message=message,
        fact=CalculationNoteFact.of(
            sentence,
            rows=(purchase.transaction_id,),
            row_date=purchase.movement.on.isoformat(),
            row_description=purchase.movement.description,
            row_amount=purchase.movement.amount,
            row_currency=purchase.movement.currency,
        ),
    )


__all__ = ["exempt_purchase_diagnostics", "exempt_purchase_selectors", "iva_observation_record_ref"]
