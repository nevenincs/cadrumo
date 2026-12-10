"""Private gross-reconstitution diagnostic helpers for transactions."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import NoReturn

from ...core.money.rounding import round_to_cents
from ..calculations.registry.governed_fact_scope import GovernedFactSource
from ..calculations.registry.iva_category_catalogue import registry_category_projection
from ..iva.schema import IvaCategory
from .enums import TransactionDirection
from .errors import TransactionValidationError
from .irpf_categories import (
    has_activity_irpf_category,
    has_non_work_irpf_category,
    has_rent_irpf_category,
    is_net_paid_related_category,
    ledger_irpf_category_catalogue,
    normalize_irpf_category,
)
from .retencion_facts import maximum_supported_activity_retencion_rate


class GrossReconstitutionFinding(StrEnum):
    """What the gross/tax-substrate identity says about one row.

    The identity has one owner, so a reader that must decide before a write
    (a staged-work check) and the writer's own admission rule read the same
    answer instead of each carrying a copy of the arithmetic.
    """

    RECONSTITUTES = "reconstitutes"
    """The declared substrate reconstitutes the cash, or no substrate is declared."""

    SELF_ASSESSED_BASE_MISMATCH = "self_assessed_base_mismatch"
    """A self-assessed row's base misses the cash."""

    NEEDS_IRPF_CATEGORY = "needs_irpf_category"
    """The substrate is above the cash in a shape an IRPF category would settle, and none is declared."""

    WITHHOLDING_ABOVE_SUPPORTED_RATE = "withholding_above_supported_rate"
    """The inferred withholding exceeds the supported activity rate."""

    MISMATCH = "mismatch"
    """The substrate and the cash disagree, and no declared fact explains the gap."""


def _within_supported_activity_rate(
    *,
    taxable_base: Decimal,
    expected: Decimal,
    reconstituted: Decimal,
    irpf_category: str | None,
    direction: TransactionDirection,
    effective_date: date,
    authority: GovernedFactSource | None,
) -> bool:
    """Return whether an activity row's cash gap stays inside the supported rate."""
    if not has_activity_irpf_category(irpf_category, direction=direction, authority=authority):
        return True
    inferred_withholding = round_to_cents(reconstituted - expected)
    maximum_supported_withholding = round_to_cents(
        taxable_base * maximum_supported_activity_retencion_rate(effective_date=effective_date, authority=authority),
    )
    return inferred_withholding <= maximum_supported_withholding


def _withholding_shape_declared(
    *,
    category_id: str | None,
    irpf_category: str | None,
    direction: TransactionDirection,
    authority: GovernedFactSource | None,
) -> bool:
    """Return whether a declared IRPF category explains cash below the substrate.

    An incoming non-employment row, an outgoing professional-service row and
    an outgoing rent row are the three settled-net-of-withholding shapes.
    """
    if direction is TransactionDirection.INCOMING:
        return has_non_work_irpf_category(irpf_category, direction=direction, authority=authority)
    if direction is not TransactionDirection.OUTGOING or not is_net_paid_related_category(
        category_id, authority=authority
    ):
        return False
    return has_activity_irpf_category(
        irpf_category, direction=direction, authority=authority
    ) or has_rent_irpf_category(irpf_category, direction=direction, authority=authority)


def _withholding_shape_available(
    *, category_id: str | None, direction: TransactionDirection, authority: GovernedFactSource | None
) -> bool:
    """Return whether an IRPF category could legitimately explain this row's gap.

    Only where one of the three shapes is reachable is the missing fact named;
    a transfer or an uncategorised expense keeps the bare arithmetic refusal
    rather than pointing at a field that would not settle it.
    """
    if direction is TransactionDirection.INCOMING:
        return True
    return direction is TransactionDirection.OUTGOING and is_net_paid_related_category(category_id, authority=authority)


def _raise_self_assessed_gross_mismatch(*, taxable_base: Decimal, expected: Decimal) -> NoReturn:
    """Raise the refusal for a self-assessed row whose base misses cash."""
    raise TransactionValidationError(
        f"taxable_base must equal the gross to the cent for self-assessed IVA: {taxable_base} != {expected}",
    )


def _raise_gross_mismatch(
    *,
    taxable_base: Decimal,
    iva_amount: Decimal,
    recargo: Decimal,
    recargo_amount: Decimal | None,
    direction: TransactionDirection,
    category_id: str | None,
    reconstituted: Decimal,
    expected: Decimal,
) -> NoReturn:
    """Raise the ordinary gross-reconstitution refusal with its operator detail."""
    detail = gross_mismatch_detail(
        direction=direction,
        category_id=category_id,
        recargo_amount=recargo_amount,
        reconstituted=reconstituted,
        expected=expected,
    )
    raise TransactionValidationError(
        "taxable_base + iva_amount + recargo_amount must equal the gross to the cent: "
        f"{taxable_base} + {iva_amount} + {recargo} = {reconstituted} != {expected}.{detail}",
        translated_message=GROSS_DOES_NOT_RECONSTITUTE_LOCALE_KEY,
        context={"reconstituted": reconstituted, "expected": expected},
    )


GROSS_DOES_NOT_RECONSTITUTE_LOCALE_KEY = "errors.error.ledger_gross_does_not_reconstitute"
"""The sentence said for a base, IVA amount and surcharge that do not add up to the movement's amount.

It names the two figures that disagree, as ``{reconstituted}`` and ``{expected}``, and the way out:
correct the split or the amount. It names no field identifier and no command option.
"""

GROSS_NEEDS_WITHHOLDING_CATEGORY_LOCALE_KEY = "errors.error.ledger_gross_above_cash_needs_withholding_category"
"""The sentence said for a substrate above the cash that a declared withholding category would settle."""

GROSS_NEEDS_WITHHOLDING_CATEGORY_DETAIL = (
    "the declared taxable_base and iva_amount exceed the cash movement; "
    "if it was settled net of an IRPF withholding, declare that in irpf_category"
)
"""The opening of the same refusal in untranslated text.

A traceback and a log carry it, and so does a request refusal that reports a
validator's own text verbatim, which is why it names the request fields.
"""

GROSS_NEEDS_WITHHOLDING_CATEGORY_FIELD = "irpf_category"
"""The field that settles it. A frontend leads to it from its own typed field list."""

WITHHOLDING_ROUTE_DETAIL = (
    "A retención on a ledger row reaches no return by itself: for Modelo 130 and 100 it is declared on the "
    "issued invoice linked to the incoming row, and for Modelo 111 and 115 on the received invoice linked to "
    "the payment; record the invoice with ledger.invoice.add (kind issued or received, retention_amount) "
    "and link it to the row with ledger.link."
)
"""Where a withheld amount reaches the casillas, in the untranslated refusal text."""


def _accepted_irpf_categories(
    *, direction: TransactionDirection, category_id: str | None, authority: GovernedFactSource | None
) -> tuple[str, ...]:
    """Return the taxonomy's IRPF categories that would settle this row's withholding gap."""
    catalogue = ledger_irpf_category_catalogue(authority=authority)
    if direction is TransactionDirection.INCOMING:
        return tuple(
            descriptor.id
            for descriptor in catalogue
            if has_non_work_irpf_category(descriptor.id, direction=direction, authority=authority)
        )
    token = normalize_irpf_category(category_id)
    return tuple(descriptor.id for descriptor in catalogue if descriptor.net_paid and token in descriptor.related_ids)


def _net_paid_pairs_detail(*, authority: GovernedFactSource | None) -> str:
    """Name the taxonomy's net-paid ``category_id``/``irpf_category`` pairs for an outgoing row."""
    pairs = "; ".join(
        f"category_id {' or '.join(descriptor.related_ids)} with irpf_category {descriptor.id}"
        for descriptor in ledger_irpf_category_catalogue(authority=authority)
        if descriptor.net_paid and descriptor.related_ids
    )
    return f"If this payment was settled net of an IRPF withholding, the gap is accepted only for {pairs}."


def _raise_needs_withholding_category(
    *, direction: TransactionDirection, category_id: str | None, authority: GovernedFactSource | None
) -> NoReturn:
    """Raise the refusal that says what is missing instead of restating the arithmetic.

    The served sentence carries no field identifier, so the operator meets the
    fact and a frontend leads to the column through
    :data:`GROSS_NEEDS_WITHHOLDING_CATEGORY_FIELD`; the untranslated text names
    the fields and the accepted values for a caller that only reads text.
    """
    accepted = ", ".join(_accepted_irpf_categories(direction=direction, category_id=category_id, authority=authority))
    raise TransactionValidationError(
        f"{GROSS_NEEDS_WITHHOLDING_CATEGORY_DETAIL} (accepted here: {accepted}). {WITHHOLDING_ROUTE_DETAIL}",
        translated_message=GROSS_NEEDS_WITHHOLDING_CATEGORY_LOCALE_KEY,
    )


def gross_reconstitution_finding(
    *,
    raw_amount: Decimal,
    taxable_base: Decimal | None,
    iva_amount: Decimal | None,
    recargo_amount: Decimal | None,
    iva_category: IvaCategory | None,
    direction: TransactionDirection,
    category_id: str | None,
    irpf_category: str | None,
    effective_date: date,
    authority: GovernedFactSource | None = None,
) -> GrossReconstitutionFinding:
    """Answer what the gross/tax-substrate identity says, without refusing anything.

    This is the one owner of the identity. The model validator turns the
    answer into its refusal, and a reader that must judge a row before it is
    written reads the same answer.
    """
    if taxable_base is None or iva_amount is None:
        return GrossReconstitutionFinding.RECONSTITUTES
    expected = round_to_cents(abs(raw_amount))
    if iva_category is not None and iva_category in registry_category_projection(
        "self_assessed", effective_date=effective_date, authority=authority
    ):
        if round_to_cents(taxable_base) != expected:
            return GrossReconstitutionFinding.SELF_ASSESSED_BASE_MISMATCH
        return GrossReconstitutionFinding.RECONSTITUTES
    reconstituted = round_to_cents(taxable_base + (iva_amount + (recargo_amount or Decimal("0"))))
    if reconstituted == expected:
        return GrossReconstitutionFinding.RECONSTITUTES
    # Only a substrate ABOVE the cash is the withholding shape; below it is
    # an unrecorded surcharge, which no IRPF category settles.
    if reconstituted < expected:
        return GrossReconstitutionFinding.MISMATCH
    return _substrate_above_cash_finding(
        taxable_base=taxable_base,
        expected=expected,
        reconstituted=reconstituted,
        direction=direction,
        category_id=category_id,
        irpf_category=irpf_category,
        effective_date=effective_date,
        authority=authority,
    )


def _substrate_above_cash_finding(
    *,
    taxable_base: Decimal,
    expected: Decimal,
    reconstituted: Decimal,
    direction: TransactionDirection,
    category_id: str | None,
    irpf_category: str | None,
    effective_date: date,
    authority: GovernedFactSource | None,
) -> GrossReconstitutionFinding:
    """Judge a tax substrate above the cash amount as the withholding shape or a mismatch."""
    if _withholding_shape_declared(
        category_id=category_id, irpf_category=irpf_category, direction=direction, authority=authority
    ):
        if _within_supported_activity_rate(
            taxable_base=taxable_base,
            expected=expected,
            reconstituted=reconstituted,
            irpf_category=irpf_category,
            direction=direction,
            effective_date=effective_date,
            authority=authority,
        ):
            return GrossReconstitutionFinding.RECONSTITUTES
        return GrossReconstitutionFinding.WITHHOLDING_ABOVE_SUPPORTED_RATE
    if _withholding_shape_available(category_id=category_id, direction=direction, authority=authority):
        return GrossReconstitutionFinding.NEEDS_IRPF_CATEGORY
    return GrossReconstitutionFinding.MISMATCH


def validate_gross_reconstitution(
    *,
    raw_amount: Decimal,
    taxable_base: Decimal | None,
    iva_amount: Decimal | None,
    recargo_amount: Decimal | None,
    iva_category: IvaCategory | None,
    direction: TransactionDirection,
    category_id: str | None,
    irpf_category: str | None,
    effective_date: date,
) -> None:
    """Validate the transaction's gross/tax-substrate identity.

    The model owns the fields, while :func:`gross_reconstitution_finding` owns
    the cohesive monetary invariant. This function is the thin boundary that
    turns its answer into the refusal the writer raises.
    """
    finding = gross_reconstitution_finding(
        raw_amount=raw_amount,
        taxable_base=taxable_base,
        iva_amount=iva_amount,
        recargo_amount=recargo_amount,
        iva_category=iva_category,
        direction=direction,
        category_id=category_id,
        irpf_category=irpf_category,
        effective_date=effective_date,
    )
    if finding is GrossReconstitutionFinding.RECONSTITUTES:
        return
    if taxable_base is None or iva_amount is None:  # pragma: no cover - a finding needs both
        return
    expected = round_to_cents(abs(raw_amount))
    if finding is GrossReconstitutionFinding.SELF_ASSESSED_BASE_MISMATCH:
        _raise_self_assessed_gross_mismatch(taxable_base=taxable_base, expected=expected)
    if finding is GrossReconstitutionFinding.WITHHOLDING_ABOVE_SUPPORTED_RATE:
        raise TransactionValidationError(
            "inferred IRPF withholding exceeds supported activity rate; cash amount may be invoice base without IVA",
        )
    if finding is GrossReconstitutionFinding.NEEDS_IRPF_CATEGORY:
        _raise_needs_withholding_category(direction=direction, category_id=category_id, authority=None)
    recargo = recargo_amount or Decimal("0")
    _raise_gross_mismatch(
        taxable_base=taxable_base,
        iva_amount=iva_amount,
        recargo=recargo,
        recargo_amount=recargo_amount,
        direction=direction,
        category_id=category_id,
        reconstituted=round_to_cents(taxable_base + iva_amount + recargo),
        expected=expected,
    )


def gross_mismatch_detail(
    *,
    direction: TransactionDirection,
    category_id: str | None,
    recargo_amount: Decimal | None,
    reconstituted: Decimal,
    expected: Decimal,
) -> str:
    """Build the operator hint appended to a gross-reconstitution refusal.

    Each branch names the one field that would legitimately explain the gap it
    sees, so the refusal is actionable rather than a bare arithmetic mismatch
    the operator has to decompose. The direction of the gap selects the
    vocabulary: a substrate *above* the cash is the withholding shape, and a
    substrate *below* it is the unrecorded-surcharge shape. Returns the empty
    string when no branch recognises the gap, which leaves the arithmetic to
    speak for itself rather than guessing.
    """
    if reconstituted < expected:
        if recargo_amount is not None:
            return ""
        return (
            " The cash movement is above the declared substrate. If this is a supply to or "
            "from a comerciante minorista under recargo de equivalencia (LIVA art. 161), the "
            "surcharge is part of what was charged: record it with --recargo-amount so the "
            "gross reconstitutes."
        )
    if reconstituted <= expected:
        return ""
    # An outgoing payment above its substrate could be one settled net of a
    # withholding only under a net-paid category; an incoming one never reaches
    # this refusal, because a withholding category always settles it.
    if direction is TransactionDirection.OUTGOING and not is_net_paid_related_category(category_id):
        return f" {_net_paid_pairs_detail(authority=None)} {WITHHOLDING_ROUTE_DETAIL}"
    return ""
