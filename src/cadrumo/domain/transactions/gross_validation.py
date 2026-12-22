"""Whether a movement's base, cuota and recargo add up to its amount, and the field that settles it when not."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType

from cadrumo.domain.calculations.registry.governed_fact_scope import require_governed_fact_authority

from ...core.money.rounding import round_to_cents
from ..calculations.registry.form_codes import form_for_role
from ..calculations.registry.governed_fact_scope import GovernedFactSource
from ..calculations.registry.iva_category_catalogue import registry_category_projection
from ..iva.schema import InvoiceKind, IvaCategory
from .enums import TransactionDirection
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
    authority: GovernedFactSource,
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
    authority: GovernedFactSource,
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
    *, category_id: str | None, direction: TransactionDirection, authority: GovernedFactSource
) -> bool:
    """Return whether an IRPF category could legitimately explain this row's gap.

    Only where one of the three shapes is reachable is the missing fact named;
    a transfer or an uncategorised expense keeps the bare arithmetic refusal
    rather than pointing at a field that would not settle it.
    """
    if direction is TransactionDirection.INCOMING:
        return True
    return direction is TransactionDirection.OUTGOING and is_net_paid_related_category(category_id, authority=authority)


GROSS_SELF_ASSESSED_BASE_MISMATCH_LOCALE_KEY = "errors.error.ledger_gross_self_assessed_base_mismatch"
"""The sentence said for a self-assessed row whose base misses the movement's amount.

It names the two figures that disagree, as ``{taxable_base}`` and ``{expected}``.
"""

GROSS_WITHHOLDING_ABOVE_SUPPORTED_RATE_LOCALE_KEY = "errors.error.ledger_gross_withholding_above_supported_rate"
"""The sentence said for an activity row whose gap is larger than the highest supported withholding.

It names the gap, ``{inferred_withholding}``, and the largest withholding the rate allows,
``{maximum_withholding}``.
"""

GROSS_DOES_NOT_RECONSTITUTE_LOCALE_KEY = "errors.error.ledger_gross_does_not_reconstitute"
"""The sentence said for a base, IVA amount and surcharge that do not add up to the movement's amount.

It names the two figures that disagree, as ``{reconstituted}`` and ``{expected}``, and the way out:
correct the split or the amount. It names no field identifier and no command option.
"""

GROSS_NEEDS_WITHHOLDING_CATEGORY_LOCALE_KEY = "errors.error.ledger_gross_above_cash_needs_withholding_category"
"""The sentence said for a substrate above the cash that a declared withholding category would settle."""

GROSS_WITHHOLDING_CATEGORY_ACCEPTED_LOCALE_KEY = "errors.error.ledger_gross_withholding_category_accepted"
"""The field-naming sentence after the needs-category refusal.

It names the request field, ``{irpf_category_field}``, and the values accepted
for this row, ``{accepted_irpf_categories}``.
"""

GROSS_NET_PAID_PAIRS_LOCALE_KEY = "errors.error.ledger_gross_net_paid_pairs"
"""The field-naming sentence after an outgoing mismatch that a net-paid pair would settle.

It names both request fields, ``{category_id_field}`` and ``{irpf_category_field}``,
and the taxonomy's pairs, ``{net_paid_pairs}``.
"""

GROSS_RECARGO_NOT_RECORDED_LOCALE_KEY = "errors.error.ledger_gross_recargo_not_recorded"
"""The field-naming sentence after a mismatch whose cash is above a substrate that records no surcharge.

It names the request field ``{recargo_amount_field}`` that would carry the recargo de equivalencia.
"""

WITHHOLDING_ROUTE_LOCALE_KEY = "errors.error.ledger_withholding_route"
"""Where a withheld amount reaches a return, said after a refusal a declared withholding would settle.

Every identifier is a placeholder filled from :func:`withholding_route_context`.
"""

GROSS_TAXABLE_BASE_FIELD = "taxable_base"
"""The field a mismatch names first: the base the cuota and the amount are read against."""

GROSS_NEEDS_WITHHOLDING_CATEGORY_FIELD = "irpf_category"
"""The field that settles it. A frontend leads to it from its own typed field list."""

GROSS_CATEGORY_FIELD = "category_id"
"""The field whose spending category decides whether a payment may be settled net of a withholding."""

GROSS_RECARGO_AMOUNT_FIELD = "recargo_amount"
"""The field that carries a recargo de equivalencia inside the movement's amount."""

ACCEPTED_IRPF_CATEGORIES_CONTEXT_KEY = "accepted_irpf_categories"
"""Context entry of the needs-category refusal: the taxonomy's IRPF categories that would settle it."""

NET_PAID_PAIRS_CONTEXT_KEY = "net_paid_pairs"
"""Context entry of an outgoing mismatch: the taxonomy's net-paid ``category_id``/``irpf_category`` pairs."""

RECARGO_AMOUNT_FIELD_CONTEXT_KEY = "recargo_amount_field"
"""Context entry of a mismatch an unrecorded recargo de equivalencia would explain."""

ROUTE_INVOICE_ADD_OPERATION_CONTEXT_KEY = "invoice_add_operation"
"""Context entry naming the operation that records the invoice a retención is declared on."""

_WITHHOLDING_ROUTE_TOKENS: Mapping[str, str] = MappingProxyType(
    {
        ROUTE_INVOICE_ADD_OPERATION_CONTEXT_KEY: "ledger.invoice.add",
        "link_operation": "ledger.link",
        "kind_field": "kind",
        "issued_kind": InvoiceKind.ISSUED.value,
        "received_kind": InvoiceKind.RECEIVED.value,
        "retention_field": "retention_amount",
    }
)
"""The invoice is recorded through the invoice-add operation and joined to the movement through the link operation."""

_ISSUED_INVOICE_RETENTION_ROLES = ("renta.direct_instalment", "renta.annual")
"""The returns a retención borne on an issued invoice is credited in: the instalment, then the annual return."""

_RECEIVED_INVOICE_RETENTION_ROLES = ("withholding.work_periodic", "withholding.lease_periodic")
"""The periodic returns a retención practised on a received invoice is paid in: professional services, then rent."""


def withholding_route_context(*, authority: GovernedFactSource) -> Mapping[str, str]:
    """Return the untranslated tokens of a retención's route to its return, its modelos read from the registry."""
    return MappingProxyType(
        {
            **_WITHHOLDING_ROUTE_TOKENS,
            "issued_invoice_modelos": ", ".join(
                form_for_role(role, authority=require_governed_fact_authority(authority, subject="form for role"))
                for role in _ISSUED_INVOICE_RETENTION_ROLES
            ),
            "received_invoice_modelos": ", ".join(
                form_for_role(role, authority=require_governed_fact_authority(authority, subject="form for role"))
                for role in _RECEIVED_INVOICE_RETENTION_ROLES
            ),
        }
    )


GROSS_REFUSAL_GUIDANCE_LOCALE_KEYS: Mapping[str, str] = MappingProxyType(
    {
        ACCEPTED_IRPF_CATEGORIES_CONTEXT_KEY: GROSS_WITHHOLDING_CATEGORY_ACCEPTED_LOCALE_KEY,
        NET_PAID_PAIRS_CONTEXT_KEY: GROSS_NET_PAID_PAIRS_LOCALE_KEY,
        RECARGO_AMOUNT_FIELD_CONTEXT_KEY: GROSS_RECARGO_NOT_RECORDED_LOCALE_KEY,
        ROUTE_INVOICE_ADD_OPERATION_CONTEXT_KEY: WITHHOLDING_ROUTE_LOCALE_KEY,
    }
)
"""Which field-naming sentence each context entry of a gross refusal is said through, in order.

A refusal carries an entry exactly when the field it names would settle it, so
a reader that serves field names learns from the entry both that the sentence
applies and the values it needs; the rest of the context fills its placeholders.
"""


def _withholding_context(*, direction: TransactionDirection, category_id: str | None) -> dict[str, object]:
    """The typed facts every withholding-shaped refusal carries: the row's direction and category."""
    context: dict[str, object] = {"direction": direction.value}
    if category_id is not None:
        context["category_id"] = category_id
    return context


@dataclass(frozen=True, slots=True)
class AmountInconsistency:
    """The figures of a movement that disagree: the field to look at first and the sentence that says why.

    The ledger keeps the movement as it was written. This marks it, and a
    declaration leaves it out and names it until the figures agree.
    """

    field: str
    locale_key: str
    context: Mapping[str, object]


def _self_assessed_mismatch(*, taxable_base: Decimal, expected: Decimal) -> AmountInconsistency:
    """Describe a self-assessed row whose base misses the cash."""
    return AmountInconsistency(
        field=GROSS_TAXABLE_BASE_FIELD,
        locale_key=GROSS_SELF_ASSESSED_BASE_MISMATCH_LOCALE_KEY,
        context={"taxable_base": round_to_cents(taxable_base), "expected": expected},
    )


def _withholding_above_supported_rate(
    *,
    taxable_base: Decimal,
    iva_amount: Decimal,
    recargo_amount: Decimal | None,
    expected: Decimal,
    effective_date: date,
    authority: GovernedFactSource,
) -> AmountInconsistency:
    """Describe an activity row whose gap exceeds the supported withholding rate."""
    reconstituted = round_to_cents(taxable_base + (iva_amount + (recargo_amount or Decimal("0"))))
    return AmountInconsistency(
        field=GROSS_TAXABLE_BASE_FIELD,
        locale_key=GROSS_WITHHOLDING_ABOVE_SUPPORTED_RATE_LOCALE_KEY,
        context={
            "inferred_withholding": round_to_cents(reconstituted - expected),
            "maximum_withholding": round_to_cents(
                taxable_base
                * maximum_supported_activity_retencion_rate(effective_date=effective_date, authority=authority)
            ),
        },
    )


def _gross_mismatch(
    *,
    recargo_amount: Decimal | None,
    direction: TransactionDirection,
    category_id: str | None,
    reconstituted: Decimal,
    expected: Decimal,
    authority: GovernedFactSource,
) -> AmountInconsistency:
    """Describe figures that do not add up to the amount, with the field that would explain the gap.

    The direction of the gap selects the field: a substrate *above* the cash is
    the withholding shape, which a net-paid pair settles for an outgoing row
    under an ordinary category, and a substrate *below* it is the
    unrecorded-surcharge shape. Where no field would explain the gap, the
    figures speak for themselves.
    """
    context: dict[str, object] = {"reconstituted": reconstituted, "expected": expected}
    if reconstituted < expected and recargo_amount is None:
        context[RECARGO_AMOUNT_FIELD_CONTEXT_KEY] = GROSS_RECARGO_AMOUNT_FIELD
    elif _names_net_paid_pairs(
        direction=direction,
        category_id=category_id,
        reconstituted=reconstituted,
        expected=expected,
        authority=authority,
    ):
        context |= _withholding_context(direction=direction, category_id=category_id)
        context |= {
            NET_PAID_PAIRS_CONTEXT_KEY: _net_paid_pairs(authority=authority),
            "category_id_field": GROSS_CATEGORY_FIELD,
            "irpf_category_field": GROSS_NEEDS_WITHHOLDING_CATEGORY_FIELD,
            **withholding_route_context(authority=authority),
        }
    return AmountInconsistency(
        field=GROSS_TAXABLE_BASE_FIELD, locale_key=GROSS_DOES_NOT_RECONSTITUTE_LOCALE_KEY, context=context
    )


def _accepted_irpf_categories(
    *, direction: TransactionDirection, category_id: str | None, authority: GovernedFactSource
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


def _net_paid_pairs(*, authority: GovernedFactSource) -> str:
    """Name the taxonomy's net-paid ``category_id``/``irpf_category`` pairs, in untranslated tokens."""
    return "; ".join(
        f"{GROSS_CATEGORY_FIELD}={'/'.join(descriptor.related_ids)} + "
        f"{GROSS_NEEDS_WITHHOLDING_CATEGORY_FIELD}={descriptor.id}"
        for descriptor in ledger_irpf_category_catalogue(authority=authority)
        if descriptor.net_paid and descriptor.related_ids
    )


def _names_net_paid_pairs(
    *,
    direction: TransactionDirection,
    category_id: str | None,
    reconstituted: Decimal,
    expected: Decimal,
    authority: GovernedFactSource,
) -> bool:
    """Return whether a mismatch is a payment above its substrate that a net-paid pair would settle.

    An outgoing payment above its substrate could be one settled net of a
    withholding only under a net-paid category; an incoming one never reaches
    this refusal, because a withholding category always settles it.
    """
    return (
        reconstituted > expected
        and direction is TransactionDirection.OUTGOING
        and not is_net_paid_related_category(category_id, authority=authority)
    )


def _needs_withholding_category(
    *, direction: TransactionDirection, category_id: str | None, authority: GovernedFactSource
) -> AmountInconsistency:
    """Say what is missing instead of restating the arithmetic.

    The served sentence carries no field identifier, so the operator meets the
    fact and a frontend leads to the column through
    :data:`GROSS_NEEDS_WITHHOLDING_CATEGORY_FIELD`. The context carries the
    accepted values and the retención's route for a reader that serves field names.
    """
    accepted = _accepted_irpf_categories(direction=direction, category_id=category_id, authority=authority)
    return AmountInconsistency(
        field=GROSS_NEEDS_WITHHOLDING_CATEGORY_FIELD,
        locale_key=GROSS_NEEDS_WITHHOLDING_CATEGORY_LOCALE_KEY,
        context={
            **_withholding_context(direction=direction, category_id=category_id),
            ACCEPTED_IRPF_CATEGORIES_CONTEXT_KEY: ", ".join(accepted),
            "irpf_category_field": GROSS_NEEDS_WITHHOLDING_CATEGORY_FIELD,
            **withholding_route_context(authority=authority),
        },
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
    authority: GovernedFactSource,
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
        "self_assessed",
        effective_date=effective_date,
        authority=require_governed_fact_authority(authority, subject="IVA category projection"),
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
    authority: GovernedFactSource,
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


def gross_inconsistency(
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
    authority: GovernedFactSource,
) -> AmountInconsistency | None:
    """Describe how a movement's figures miss its amount, or ``None`` when they add up or state too little to tell.

    :func:`gross_reconstitution_finding` owns the arithmetic; this names the
    field and the sentence of its answer.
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
        authority=authority,
    )
    if finding is GrossReconstitutionFinding.RECONSTITUTES or taxable_base is None or iva_amount is None:
        return None
    expected = round_to_cents(abs(raw_amount))
    if finding is GrossReconstitutionFinding.SELF_ASSESSED_BASE_MISMATCH:
        return _self_assessed_mismatch(taxable_base=taxable_base, expected=expected)
    if finding is GrossReconstitutionFinding.WITHHOLDING_ABOVE_SUPPORTED_RATE:
        return _withholding_above_supported_rate(
            taxable_base=taxable_base,
            iva_amount=iva_amount,
            recargo_amount=recargo_amount,
            expected=expected,
            effective_date=effective_date,
            authority=authority,
        )
    if finding is GrossReconstitutionFinding.NEEDS_IRPF_CATEGORY:
        return _needs_withholding_category(direction=direction, category_id=category_id, authority=authority)
    recargo = recargo_amount or Decimal("0")
    return _gross_mismatch(
        recargo_amount=recargo_amount,
        direction=direction,
        category_id=category_id,
        reconstituted=round_to_cents(taxable_base + iva_amount + recargo),
        expected=expected,
        authority=authority,
    )
