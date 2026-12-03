"""The euro figures a foreign-currency ledger row declares for IVA.

A ledger row's ``taxable_base`` and ``iva_amount`` are facts in the row's own
currency, and a Modelo 303 declares euros. LIVA art. 79.Once fixes the
conversion: "En las operaciones cuya contraprestación se hubiese fijado en
moneda o divisa distintas de las españolas, se aplicará el tipo de cambio
vendedor, fijado por el Banco de España, que esté vigente en el momento del
devengo." Directive 2006/112/EC art. 91(2) has Member States accept the
latest rate the European Central Bank published at chargeability, the series
the Banco de España relays and the one this product stores at entry.

The conversion fixes the euros of the whole devengo, so a recargo de
equivalencia the row carries is declared in euros too: its base is the IVA base
(LIVA art. 161), and its euro figure is the published recargo rate applied to
the euro base. The euro base, cuota and recargo are therefore facts of their
own, held here with how each came to be: stated by the person, or worked out from the rate the row
stores. A derived pair names the rate, its date and who published it, so it
can be checked and replaced; nothing converts a native figure silently on the
way into a declaration.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, Field, model_validator

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.external_constants import DEFAULT_CURRENCY
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.money.rounding import round_to_cents
from ..currency.service import ECB_RATE_SOURCE_ID, OPERATOR_DECLARED_RATE_SOURCE, eur_at_rate
from .errors import TransactionValidationError

__all__ = [
    "ART_79_ONCE_RATE_SOURCES",
    "EurTaxSubstrate",
    "EurTaxSubstrateDerivationRefusal",
    "EurTaxSubstrateOrigin",
    "derive_eur_tax_substrate",
    "stated_eur_figures",
    "stated_eur_tax_substrate",
]

ART_79_ONCE_RATE_SOURCES: frozenset[str] = frozenset({ECB_RATE_SOURCE_ID, OPERATOR_DECLARED_RATE_SOURCE})
"""The stored rate sources a derivation may convert at.

The ECB reference series (Directive 2006/112/EC art. 91(2); Ley 46/1998 art.
36), and a rate the person stated was in force at the devengo. Any other
stored source is not shown to be the rate the article names, and the
derivation refuses it rather than guess.
"""


class EurTaxSubstrateOrigin(StrEnum):
    """How a row's euro base and cuota came to be."""

    STATED = "stated"
    DERIVED_FROM_STORED_RATE = "derived_from_stored_rate"


class EurTaxSubstrate(BaseModel):
    """One euro base and cuota a foreign-currency row declares, with how they came to be.

    ``recargo_amount_eur`` is the euro recargo de equivalencia, present exactly
    when the row carries one. ``rate``, ``rate_date`` and ``rate_source`` are the conversion a derived
    pair was worked out at, and are absent on a pair the person stated.
    """

    model_config = STRICT_FROZEN_CONFIG

    taxable_base_eur: Decimal = Field(ge=Decimal(0))
    iva_amount_eur: Decimal = Field(ge=Decimal(0))
    recargo_amount_eur: Decimal | None = Field(default=None, ge=Decimal(0))
    origin: EurTaxSubstrateOrigin
    rate: Decimal | None = Field(default=None, gt=Decimal(0))
    rate_date: date | None = None
    rate_source: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _conversion_names_itself_exactly_when_derived(self) -> Self:
        for name, value in (
            ("taxable_base_eur", self.taxable_base_eur),
            ("iva_amount_eur", self.iva_amount_eur),
            ("recargo_amount_eur", self.recargo_amount_eur),
        ):
            if value is not None and round_to_cents(value) != value:
                raise TransactionValidationError(
                    f"{name} is a euro amount and takes at most two decimals",
                    context={"field": name},
                    translated_message="errors.transaction.eur_figures.more_than_cents",
                )
        conversion = (self.rate, self.rate_date, self.rate_source)
        if self.origin is EurTaxSubstrateOrigin.DERIVED_FROM_STORED_RATE:
            if any(part is None for part in conversion):
                raise TransactionValidationError(
                    "derived euro figures must name their rate, its date and its source",
                    translated_message="errors.transaction.eur_figures.derived_without_rate",
                )
        elif any(part is not None for part in conversion):
            raise TransactionValidationError(
                "stated euro figures carry no conversion rate",
                translated_message="errors.transaction.eur_figures.stated_with_rate",
            )
        return self


def stated_eur_tax_substrate(
    *, taxable_base_eur: Decimal, iva_amount_eur: Decimal, recargo_amount_eur: Decimal | None = None
) -> EurTaxSubstrate:
    """Return the euro figures the person states for a foreign-currency row."""
    return EurTaxSubstrate(
        taxable_base_eur=taxable_base_eur,
        iva_amount_eur=iva_amount_eur,
        recargo_amount_eur=recargo_amount_eur,
        origin=EurTaxSubstrateOrigin.STATED,
    )


def stated_eur_figures(
    *, taxable_base_eur: Decimal | None, iva_amount_eur: Decimal | None, recargo_amount_eur: Decimal | None
) -> EurTaxSubstrate | None:
    """Return the euro figures one write states, or ``None`` when it states none.

    Raises:
        TransactionValidationError: A euro base or cuota is stated without the
            other; a base and its cuota are one pair.
    """
    if taxable_base_eur is None and iva_amount_eur is None and recargo_amount_eur is None:
        return None
    if taxable_base_eur is None or iva_amount_eur is None:
        raise TransactionValidationError(
            "the euro base and the euro cuota are stated together",
            translated_message="errors.transaction.eur_figures.pair_incomplete",
        )
    return stated_eur_tax_substrate(
        taxable_base_eur=taxable_base_eur, iva_amount_eur=iva_amount_eur, recargo_amount_eur=recargo_amount_eur
    )


class EurTaxSubstrateDerivationRefusal(StrEnum):
    """Why the euro figures cannot be worked out from a row's stored rate."""

    NOT_FOREIGN_CURRENCY = "not_foreign_currency"
    RATE_MISSING = "rate_missing"
    RATE_SOURCE_NOT_OFFICIAL = "rate_source_not_official"
    RATE_NOT_AT_DEVENGO = "rate_not_at_devengo"
    NATIVE_FIGURES_MISSING = "native_figures_missing"
    RECARGO_RATE_NOT_PUBLISHED = "recargo_rate_not_published"


def _refused(reason: EurTaxSubstrateDerivationRefusal, **context: str) -> TransactionValidationError:
    """Return the refusal naming ``reason`` and what the row held; ``context["reason"]`` carries it."""
    return TransactionValidationError(
        translated_message=f"errors.transaction.eur_figures_derivation.{reason.value}",
        context={"reason": reason.value, **context},
    )


def derive_eur_tax_substrate(
    *,
    currency: str,
    taxable_base: Decimal | None,
    iva_rate: Decimal | None,
    recargo_amount: Decimal | None,
    recargo_rate: Decimal | None,
    fx_rate: Decimal | None,
    rate_date: str | None,
    rate_source: str | None,
    devengo_date: date,
) -> EurTaxSubstrate:
    """Work out a foreign-currency row's euro base and cuota from the rate it stores.

    The base is the contraprestación, converted at the art. 79.Once rate in
    force at the devengo and rounded to the cent, half up (the ``money-2``
    rounding every Modelo 303 formula of the registry declares). The cuota is
    the tipo applied to that euro base (LIVA art. 90.Uno), rounded the same
    way: the article converts the base, and the cuota follows from it, so a
    native cuota is not converted on its own. A recargo de equivalencia
    follows the same way: ``recargo_rate`` is the rate the registry publishes
    for the row's tipo at the devengo (LIVA arts. 160 and 161), applied to the
    euro base and rounded alike; ``None`` when no published rate gives the
    native recargo the row records.

    Refuses, naming why, when the row is not foreign, stores no rate, stores
    a rate whose source is not one :data:`ART_79_ONCE_RATE_SOURCES` admits,
    stores a rate taken on a date other than the devengo, lacks the native
    base or tipo, or carries a recargo no published rate gives.

    Raises:
        TransactionValidationError: The stored facts cannot give the figures;
            ``context["reason"]`` is the :class:`EurTaxSubstrateDerivationRefusal`.
    """
    if currency == DEFAULT_CURRENCY:
        raise _refused(EurTaxSubstrateDerivationRefusal.NOT_FOREIGN_CURRENCY)
    if fx_rate is None or rate_date is None:
        raise _refused(EurTaxSubstrateDerivationRefusal.RATE_MISSING, currency=currency)
    if rate_source not in ART_79_ONCE_RATE_SOURCES:
        raise _refused(EurTaxSubstrateDerivationRefusal.RATE_SOURCE_NOT_OFFICIAL, rate_source=str(rate_source))
    stored_on = date.fromisoformat(rate_date)
    if stored_on != devengo_date:
        raise _refused(
            EurTaxSubstrateDerivationRefusal.RATE_NOT_AT_DEVENGO,
            rate_date=stored_on.isoformat(),
            devengo_date=devengo_date.isoformat(),
        )
    if taxable_base is None or iva_rate is None:
        raise _refused(EurTaxSubstrateDerivationRefusal.NATIVE_FIGURES_MISSING)
    carries_recargo = recargo_amount is not None and recargo_amount != Decimal(0)
    if carries_recargo and recargo_rate is None:
        raise _refused(EurTaxSubstrateDerivationRefusal.RECARGO_RATE_NOT_PUBLISHED, iva_rate=str(iva_rate))
    taxable_base_eur = eur_at_rate(taxable_base, fx_rate)
    return EurTaxSubstrate(
        taxable_base_eur=taxable_base_eur,
        iva_amount_eur=round_to_cents(taxable_base_eur * iva_rate),
        recargo_amount_eur=round_to_cents(taxable_base_eur * recargo_rate)
        if carries_recargo and recargo_rate is not None
        else None,
        origin=EurTaxSubstrateOrigin.DERIVED_FROM_STORED_RATE,
        rate=fx_rate,
        rate_date=stored_on,
        rate_source=rate_source,
    )
