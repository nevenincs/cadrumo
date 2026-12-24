"""Invoice-to-ledger IVA screening for modelo binding resolution.

The calculation-facing ledger resolver remains in ._modelo_bindings. This sibling
owns the supporting invoice evidence comparison, category and recargo diagnostics,
and candidate screening required by that resolver.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Final, Protocol

from pydantic import ValidationError

from ...core.aggregation import BindingSourceKind
from ...core.i18n.translatable import Translatable as tr
from ...core.iva_deduction_fact import IvaDeductionFactKind
from ...core.money.rounding import round_to_cents
from ...core.period import Period, PeriodKind
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.binding_selector_utils import provider_member
from ...domain.calculations.registry.errors import RegistryError, RegistryValidationError
from ...domain.calculations.registry.facts.resolution import MappingFactQuery, ResolvedMappingFact
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.calculations.registry.invoice_legal_classification import (
    resolve_invoice_legal_classification_catalogue,
)
from ...domain.calculations.registry.iva_category_catalogue import (
    registry_category_projection as one_stop_shop_statement_categories,
)
from ...domain.calculations.registry.iva_category_catalogue import resolve_iva_category_catalogue
from ...domain.calculations.registry.iva_deduction_catalogue import resolve_iva_deduction_catalogue
from ...domain.calculations.registry.iva_rate_kind_catalogue import resolve_iva_rate_kind_catalogue
from ...domain.calculations.registry.ledger_iva_bindings import (
    IvaLedgerObservation,
    LedgerIvaProvider,
    validate_observation_deduction_authority,
)
from ...domain.calculations.registry.schema_base import DateAxis
from ...domain.invoices.catalogue import refusal_naming_invoice
from ...domain.invoices.enums import IvaRate, iva_rate_kind, iva_rate_percentage, iva_rate_slots_on
from ...domain.invoices.errors import InvoiceValidationError
from ...domain.invoices.models import Invoice, InvoiceLine
from ...domain.invoices.rectification_modification import (
    DerivedRectificationModification,
    RectificationModification,
    derive_rectification_modification,
)
from ...domain.invoices.rectification_period import (
    DecidedRectificationPeriod,
    RectificationPeriodRoute,
    decide_rectification_period,
)
from ...domain.invoices.service import recipient_self_assesses
from ...domain.iva.components import registry_category_projection
from ...domain.iva.deduction_facts import (
    IvaDeductionClassificationProvenance,
    admits_iva_deduction_classification,
    purchase_document_deduction_authority,
)
from ...domain.iva.errors import IvaRateNotFoundError, IvaValidationError
from ...domain.iva.establishment import SPAIN_COUNTRY_CODE
from ...domain.iva.flow import (
    IvaFlowDirection,
    derive_flow_for_classification,
    is_deducible_flow,
    is_devengada_flow,
    is_inversion_sujeto_pasivo_flow,
)
from ...domain.iva.invoice_classification import classify_invoice_line_for_iva, invoice_line_to_iva_observation
from ...domain.iva.prorrata import InputClassification
from ...domain.iva.recargo_equivalencia import recargo_rate_record_for_applied_rate
from ...domain.iva.schema import (
    InvoiceKind,
    IvaCategory,
    IvaLedgerObservationRole,
    IvaRateKind,
)
from ...domain.modelos.calculation_revision_sources import CalculationNoteFact, CalculationNoteSentence
from ...domain.transactions.date_partition import OutOfWindowTransactionSummary
from ...domain.transactions.enums import BusinessClassification
from ...domain.transactions.models import Transaction
from ..invoices.source_observations import is_rectificativa, rectified_invoices
from .errors import AggregationValidationError
from .invoice_devengo import (
    invoice_devengo_in_period,
    resolve_invoice_devengo,
)
from .invoice_rectification_issued_observations import (
    IssuedRectificationDeclarationRefusal,
    issued_rectification_observations,
)
from .invoice_rectification_observations import (
    RectificationDeclarationRefusal,
    received_rectification_observations,
)
from .iva_ledger import IvaLedgerAggregation
from .iva_ledger_classification import (
    bien_inversion_threshold,
    business_proportionality_for,
    purchases_undeclared_on_periodic_return,
    validate_intracom_export_counterparty,
)
from .iva_recargo_screen import charged_recargo_finding
from .source_mesh import (
    CalculationSourceDiagnostic,
    out_of_window_summary_source_diagnostic,
)
from .source_resolution_operations import source_diagnostics_for


class DeductionAuthority(Protocol):
    """The deduction identity an input-side invoice line is declared under.

    A linked movement's recorded classification, a frozen ledger observation,
    or the received invoice itself as ``invoice_evidence`` all carry it.
    """

    @property
    def deduction_fact_kind(self) -> IvaDeductionFactKind | None:
        """The statutory deduction fact family, when one is recorded."""

    @property
    def deduction_provenance(self) -> IvaDeductionClassificationProvenance | None:
        """Where that deduction family was established."""

    @property
    def investment_asset_id(self) -> str | None:
        """The bienes de inversion register record the deduction belongs to."""

    @property
    def rectifies_ledger_id(self) -> str | None:
        """The ledger row a rectification corrects."""

    @property
    def input_classification(self) -> InputClassification | None:
        """The input-side classification the line is declared under."""

    @property
    def prorrata_sector_id(self) -> str | None:
        """The differentiated prorrata sector the deduction is apportioned to."""


#: The deduction catalogue's category groups the supplier's invoice justifies, with the current kind of each.
_DOMESTIC_CATEGORY_PROJECTION: Final[str] = "category.domestic"
_CURRENT_KIND_BY_CATEGORY_PROJECTION: Final[tuple[tuple[str, str], ...]] = (
    (_DOMESTIC_CATEGORY_PROJECTION, "domestic_current"),
    ("category.intra_eu", "intra_eu_current"),
)


@dataclass(frozen=True, slots=True)
class InvoiceEvidenceDeduction:
    """A received invoice as its own current deduction authority.

    LIVA art. 97.Uno makes the supplier's invoice the document that justifies
    the deduction of a domestic purchase (1.º), of an intra-community
    acquisition of goods (2.º) and of a service from another member state (4.º);
    fact 0085 names the evidence each requires. LIVA art. 108.Dos.5.º excludes
    from the bienes de inversión every acquisition below the escaso-valor
    threshold, so such a line can only be a current deduction.
    """

    deduction_fact_kind: IvaDeductionFactKind
    deduction_provenance: IvaDeductionClassificationProvenance
    investment_asset_id: None = None
    rectifies_ledger_id: None = None
    input_classification: None = None
    prorrata_sector_id: None = None


def _resolve_invoice_iva_registry_declarations(
    *,
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> tuple[object, ...]:
    """Resolve the selected M303/M390 bindings and typed IVA mapping facts."""
    operation.require_modelo("303")
    operation.require_modelo("390")
    fact_ids = (
        "iva-invoice-classification-catalogue",
        "iva-category-component-catalogue",
        "iva-deduction-applicability-catalogue",
    )
    facts = tuple(
        operation.resolve_governed_fact(
            MappingFactQuery(
                fact_id=fact_id,
                date_axis=DateAxis.FILING_PERIOD,
                effective_date=effective_date,
            ),
        )
        for fact_id in fact_ids
    )
    if not all(isinstance(fact, ResolvedMappingFact) for fact in facts):
        raise TypeError("IVA binding and applicability declarations must resolve as mapping facts")
    return facts


def line_contributes_to_the_iva_screen(base_amount: Decimal, iva_amount: Decimal) -> bool:
    """Return whether one invoice line has anything the IVA screen can declare.

    A line contributes when it carries a base OR a cuota. Screening on the cuota
    alone reads as a sensible "nothing to declare" filter and is not one: an
    exempt operation (LIVA art. 20), an intra-community supply (art. 25) and an
    issued-side reverse charge all carry a real base with a cuota that is zero
    BY LAW. The component table says so outright -- both categories are
    ``base=required, cuota=zero_by_law`` -- and Modelo 303 declares those bases
    in its own base-only casillas.

    So a cuota-only filter dropped exactly the lines whose base was the only
    thing they were ever going to contribute, and the declaration understated
    the exempt base by the whole amount with nothing reporting it.

    A line carrying neither is the only shape that genuinely contributes
    nothing, and is the only one this predicate declines.

    **This predicate alone does not make an exempt base reach Modelo 303, and
    was mistakenly reported as doing so.** The loop classifies from the RATE
    SLOT, so an exempt line becomes ``domestic_exempt``/``exempt`` while casilla
    59 selects ``intra_community_supply``/``zero`` and casilla 60 the two export
    categories -- a miss on both axes. No M303 binding selects
    ``domestic_exempt`` or ``domestic_zero``, so such an observation routes
    nowhere rather than into a wrong casilla; the effect is inert, not harmful.

    Keeping the line is a PRECONDITION of the real fix, not the fix. The real
    fix is to construct the observation from the invoice's own
    ``iva_category`` the way the bank-transaction path already does
    (``_iva_ledger.py``: explicit category first, rate-derived domestic
    category only as a fallback, with the intracom/export counterparty gate).
    Two feeds populating one binding source with divergent logic is what
    ``one-aggregation-path-pull-equals-calculate`` exists to prevent.
    """
    return base_amount > Decimal("0") or iva_amount > Decimal("0")


def invoice_line_iva_observation(
    *,
    invoice: Invoice,
    line: InvoiceLine,
    line_index: int,
    devengo_date: date,
    recargo_amount: Decimal,
    base_amount_eur: Decimal,
    iva_amount_eur: Decimal,
    deduction_authority: DeductionAuthority | None = None,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerObservation | None:
    """Project one invoice line into the observation the screen declares from.

    Both SOPORTADO and INVERSION_SUJETO_PASIVO observations require the exact
    statutory deduction family and its provenance. They arrive as
    ``deduction_authority`` and are copied across unchanged: the agreed
    classification of the movements that pay the invoice, or, for a received
    domestic invoice whose every cuota line is below the art. 108 escaso-valor
    threshold, the invoice itself as ``invoice_evidence``. When neither
    resolves, the enclosing screen withholds the invoice and reports it rather
    than invent a domestic-current default.

    A line carrying a cuota takes the standard-case classification, which
    derives the domestic category from the line's rate slot, unless the invoice
    declares a reverse-charge category. That cuota is the one the recipient
    self-assesses (LIVA art. 84.Uno.2.º): the rate slot alone would read it as
    domestic soportado, a category its linked intra-EU or reverse-charge
    deduction cannot pair with, so the declared category governs it as it
    governs a cuota-less line.

    A line carrying NO cuota cannot be classified that way, and that is the
    defect this branch closes. An intra-community supply, an export and a
    domestic exemption all print the same exempt slot, so the rate alone
    collapses three different declarations into ``domestic_exempt`` -- which
    casilla 59 and 60 do not select, on either category or rate kind. The base
    then reached no casilla at all while the line looked handled.

    The invoice's OWN declared category is what distinguishes them, which is
    exactly how the bank-transaction path resolves the same question: explicit
    category first, rate-derived domestic category only as a fallback. Two feeds
    of one binding source reading it differently is what
    ``one-aggregation-path-pull-equals-calculate`` exists to prevent.

    Returns ``None`` when the invoice's IVA category is absent or ``unknown``, when the line
    has no cuota and its category is not one a base-only casilla selects, or
    when the counterparty contradicts that category. Each case is withheld
    rather than mis-routed. A missing category is never read as a domestic
    one: the rate slot cannot tell peninsula and Baleares from Canarias, Ceuta
    or Melilla, or a domestic supply from one the recipient self-assesses, and
    the screen reports the invoice instead.

    Args:
        invoice: The invoice the line belongs to, read for its declared
            category and counterparty country.
        line: The line being projected.
        line_index: Position of the line, folded into the observation id.
        devengo_date: The date the observation is declared on.
        recargo_amount: Recargo attributable to this line, already resolved.
        base_amount_eur: ``line.subtotal`` already converted to EUR via
            :meth:`~domain.invoices.models.Invoice.line_amount_eur` -- the caller
            gates on a resolvable EUR amount before this is ever invoked, so
            every downstream construction reads this instead of the line's
            own native-currency field.
        iva_amount_eur: ``line.iva_amount`` already converted to EUR, same
            shape as *base_amount_eur*.
        deduction_authority: Deduction identity resolved for a received
            invoice, or ``None`` for an issued invoice.
        operation: Generation-pinned authority the declared category and the
            counterparty gate are resolved against.

    Returns:
        The observation to declare from, or ``None`` when the line routes
        nowhere.
    """
    if iva_category_unresolved(invoice.iva_category, effective_date=devengo_date, operation=operation):
        return None
    ledger_id = f"invoice:{invoice.invoice_id}:{line_index}"
    if _declared_through_a_one_stop_shop(invoice, devengo_date=devengo_date, operation=operation):
        return _one_stop_shop_line_observation(
            ledger_id=ledger_id,
            invoice=invoice,
            line=line,
            devengo_date=devengo_date,
            recargo_amount=recargo_amount,
            base_amount_eur=base_amount_eur,
            operation=operation,
        )
    if iva_amount_eur > Decimal("0") and not _declares_reverse_charge(
        invoice, devengo_date=devengo_date, operation=operation
    ):
        return _standard_invoice_line_iva_observation(
            ledger_id=ledger_id,
            invoice=invoice,
            line=line,
            devengo_date=devengo_date,
            recargo_amount=recargo_amount,
            base_amount_eur=base_amount_eur,
            iva_amount_eur=iva_amount_eur,
            deduction_authority=deduction_authority,
            operation=operation,
        )
    return _invoice_line_iva_observation_by_declaration(
        ledger_id=ledger_id,
        invoice=invoice,
        line=line,
        devengo_date=devengo_date,
        recargo_amount=recargo_amount,
        base_amount_eur=base_amount_eur,
        iva_amount_eur=iva_amount_eur,
        deduction_authority=deduction_authority,
        operation=operation,
    )


def _declared_through_a_one_stop_shop(
    invoice: Invoice, *, devengo_date: date, operation: PinnedAuthorityOperation
) -> bool:
    """Whether an issued invoice declares a not-subject supply made through a one-stop-shop scheme."""
    if invoice.kind is not InvoiceKind.ISSUED or invoice.oss_ioss_regime is None:
        return False
    category = _declared_invoice_category(invoice, devengo_date=devengo_date, operation=operation)
    return category is not None and category in one_stop_shop_statement_categories(
        "issued_one_stop_shop_statement_required", effective_date=devengo_date, authority=operation
    )


def _one_stop_shop_line_observation(
    *,
    ledger_id: str,
    invoice: Invoice,
    line: InvoiceLine,
    devengo_date: date,
    recargo_amount: Decimal,
    base_amount_eur: Decimal,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerObservation | None:
    """Project a one-stop-shop line by its regime, never by the Spanish rate it is printed at.

    The supply is not subject to Spanish IVA by the place-of-supply rules (LIVA
    arts. 68 and 70) and is taxed in the Member State of consumption at that
    state's rate (art. 163 octiesdecies), so its base is declared in the
    one-stop-shop box and the tax it charges is never a Spanish cuota: the
    observation carries the base alone. A destination rate such as 19 % has no
    Spanish slot, so the line names its tier in ``oss_rate_kind``; without one,
    the slot's own tier stands, and a slot with no tier (the not-subject slot)
    takes the catalogue's no-percentage tier. Each is the same base in the same
    box, which selects every tier.
    """
    category = _declared_invoice_category(invoice, devengo_date=devengo_date, operation=operation)
    if category is None or _invoice_category_counterparty_contradicted(
        invoice,
        category=category,
        devengo_date=devengo_date,
        operation=operation,
    ):
        return None
    rate_kind = (
        line.oss_rate_kind
        or iva_rate_kind(line.iva_rate, devengo_date, authority=operation)
        or resolve_iva_rate_kind_catalogue(effective_date=devengo_date, authority=operation).exempt_token
    )
    with validating_governed_facts(operation):
        return IvaLedgerObservation(
            ledger_id=ledger_id,
            transaction_date=devengo_date,
            category=category,
            rate_kind=rate_kind,
            flow_direction=derive_flow_for_classification(
                category=category, invoice_direction=invoice.kind, effective_date=devengo_date, authority=operation
            ),
            base_amount=base_amount_eur,
            iva_amount=Decimal("0"),
            recargo_amount=recargo_amount,
            applied_rate=None,
            observation_role=IvaLedgerObservationRole.SETTLEMENT,
            # An issued supply bears no deduction.
            deduction_fact_kind=None,
            deduction_provenance=None,
            one_stop_shop_regime=invoice.oss_ioss_regime,
        )


def _declares_reverse_charge(invoice: Invoice, *, devengo_date: date, operation: PinnedAuthorityOperation) -> bool:
    """Whether the invoice declares a category whose cuota the recipient self-assesses."""
    category = _declared_invoice_category(invoice, devengo_date=devengo_date, operation=operation)
    return category is not None and is_inversion_sujeto_pasivo_flow(
        derive_flow_for_classification(
            category=category, invoice_direction=invoice.kind, effective_date=devengo_date, authority=operation
        ),
        effective_date=devengo_date,
        authority=operation,
    )


def _invoice_line_iva_observation_by_declaration(
    *,
    ledger_id: str,
    invoice: Invoice,
    line: InvoiceLine,
    devengo_date: date,
    recargo_amount: Decimal,
    base_amount_eur: Decimal,
    iva_amount_eur: Decimal,
    deduction_authority: DeductionAuthority | None,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerObservation | None:
    category = _declared_invoice_category(invoice, devengo_date=devengo_date, operation=operation)
    if category is None or _invoice_category_counterparty_contradicted(
        invoice,
        category=category,
        devengo_date=devengo_date,
        operation=operation,
    ):
        return None
    return _declared_category_line_observation(
        ledger_id=ledger_id,
        invoice=invoice,
        line=line,
        category=category,
        devengo_date=devengo_date,
        recargo_amount=recargo_amount,
        base_amount_eur=base_amount_eur,
        iva_amount_eur=iva_amount_eur,
        deduction_authority=deduction_authority,
        operation=operation,
    )


def _declared_category_line_observation(
    *,
    ledger_id: str,
    invoice: Invoice,
    line: InvoiceLine,
    category: IvaCategory,
    devengo_date: date,
    recargo_amount: Decimal,
    base_amount_eur: Decimal,
    iva_amount_eur: Decimal,
    deduction_authority: DeductionAuthority | None,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerObservation | None:
    # The rate slot still supplies the rate kind and the applied rate; only the
    # category, and the flow it implies, come from the invoice's declaration --
    # the order the bank-transaction feed resolves them in.
    rate_kind = iva_rate_kind(line.iva_rate, devengo_date, authority=operation)
    if rate_kind is None:
        # The not-subject slot carries no tier. A supply the place-of-supply
        # rules locate abroad still declares its base, at the catalogue's
        # no-percentage tier; an art. 7 operation has no box to declare it in.
        if _is_domestic_not_subject(category, effective_date=devengo_date, operation=operation):
            return None
        rate_kind = resolve_iva_rate_kind_catalogue(effective_date=devengo_date, authority=operation).exempt_token
    flow_direction = derive_flow_for_classification(
        category=category, invoice_direction=invoice.kind, effective_date=devengo_date, authority=operation
    )
    if (
        is_deducible_flow(flow_direction, effective_date=devengo_date, authority=operation)
        and not is_devengada_flow(flow_direction, effective_date=devengo_date, authority=operation)
        and deduction_authority is None
    ):
        # An input-side fact needs the linked ledger's deduction authority; the
        # screen withholds the line rather than invent one. A self-assessed
        # cuota is the exception: it accrues with the operation (LIVA arts. 75
        # and 84.Uno.2.º), so it is declared bearing no authority and only its
        # deduction waits (art. 97.Uno).
        return None
    with validating_governed_facts(operation):
        return IvaLedgerObservation(
            ledger_id=ledger_id,
            transaction_date=devengo_date,
            category=category,
            rate_kind=rate_kind,
            flow_direction=flow_direction,
            base_amount=base_amount_eur,
            iva_amount=iva_amount_eur,
            recargo_amount=recargo_amount,
            applied_rate=iva_rate_percentage(line.iva_rate, devengo_date, authority=operation),
            observation_role=IvaLedgerObservationRole.SETTLEMENT,
            deduction_fact_kind=(deduction_authority.deduction_fact_kind if deduction_authority is not None else None),
            deduction_provenance=(
                deduction_authority.deduction_provenance if deduction_authority is not None else None
            ),
            investment_asset_id=(deduction_authority.investment_asset_id if deduction_authority is not None else None),
            rectifies_ledger_id=(deduction_authority.rectifies_ledger_id if deduction_authority is not None else None),
            input_classification=(
                deduction_authority.input_classification if deduction_authority is not None else None
            ),
            prorrata_sector_id=(deduction_authority.prorrata_sector_id if deduction_authority is not None else None),
            one_stop_shop_regime=invoice.oss_ioss_regime,
        )


def _is_domestic_not_subject(
    category: IvaCategory, *, effective_date: date, operation: PinnedAuthorityOperation
) -> bool:
    """Whether ``category`` is the LIVA art. 7 one: an operation in Spain that the tax does not reach."""
    catalogue = resolve_iva_category_catalogue(effective_date=effective_date, authority=operation)
    return catalogue.require(category) == catalogue.require("domestic_not_subject")


def _sale_abroad_recorded_as_domestic(
    invoice: Invoice, *, devengo_date: date, operation: PinnedAuthorityOperation
) -> bool:
    """Whether an issued invoice to a customer abroad is recorded as an operation in Spain that is not subject.

    A supply the customer's country takes out of the territory (LIVA arts. 68 to
    70) is declared in its own box, and an art. 7 operation in none. The record
    may be right, so nothing is reclassified: the invoice is named for the
    person to say which of the two it is.
    """
    return (
        invoice.kind is InvoiceKind.ISSUED
        and invoice.iva_category is not None
        and invoice.counterparty_country != SPAIN_COUNTRY_CODE
        and _is_domestic_not_subject(invoice.iva_category, effective_date=devengo_date, operation=operation)
        and any(line_contributes_to_the_iva_screen(line.subtotal, line.iva_amount) for line in invoice.lines)
    )


def iva_category_unresolved(
    category: IvaCategory | None, *, effective_date: date, operation: PinnedAuthorityOperation
) -> bool:
    """Whether ``category`` leaves the IVA situation undetermined: absent, or the registry's ``unknown``.

    Both say the same thing, that nobody has decided which territory or regime
    the operation falls under, so neither is read as any category.
    """
    if category is None:
        return True
    catalogue = resolve_iva_category_catalogue(effective_date=effective_date, authority=operation)
    return catalogue.require(category) == catalogue.require("unknown")


def _declared_invoice_category(
    invoice: Invoice,
    *,
    devengo_date: date,
    operation: PinnedAuthorityOperation,
) -> IvaCategory | None:
    """Return the invoice's declared category when it produces a ledger IVA observation."""
    if invoice.iva_category is None:
        return None
    category = resolve_iva_category_catalogue(effective_date=devengo_date, authority=operation).require(
        invoice.iva_category,
    )
    if category in registry_category_projection(
        "m303_base_out_of_scope",
        effective_date=devengo_date,
        authority=operation,
    ):
        return None
    return category


def _invoice_category_counterparty_contradicted(
    invoice: Invoice,
    *,
    category: IvaCategory,
    devengo_date: date,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Whether the counterparty contradicts the declared category, under the bank feed's gate."""
    return (
        validate_intracom_export_counterparty(
            transaction_id=f"invoice:{invoice.invoice_id}",
            category=category,
            counterparty_country=invoice.counterparty_country,
            eu_member_state=None,
            identification_state=invoice.counterparty_identification_state,
            effective_date=devengo_date,
            operation=operation,
        )
        is not None
    )


def _standard_invoice_line_iva_observation(
    *,
    ledger_id: str,
    invoice: Invoice,
    line: InvoiceLine,
    devengo_date: date,
    recargo_amount: Decimal,
    base_amount_eur: Decimal,
    iva_amount_eur: Decimal,
    deduction_authority: DeductionAuthority | None = None,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerObservation:
    """Project a rate-classified line, preserving linked ledger deduction facts."""
    return invoice_line_to_iva_observation(
        invoice_id=ledger_id,
        issued_at=devengo_date,
        invoice_kind=invoice.kind,
        iva_rate=line.iva_rate,
        operation=operation,
        base_amount=base_amount_eur,
        iva_amount=iva_amount_eur,
        recargo_amount=recargo_amount,
        deduction_fact_kind=(deduction_authority.deduction_fact_kind if deduction_authority is not None else None),
        deduction_provenance=(deduction_authority.deduction_provenance if deduction_authority is not None else None),
        investment_asset_id=(deduction_authority.investment_asset_id if deduction_authority is not None else None),
        rectifies_ledger_id=(deduction_authority.rectifies_ledger_id if deduction_authority is not None else None),
        input_classification=(deduction_authority.input_classification if deduction_authority is not None else None),
        prorrata_sector_id=(deduction_authority.prorrata_sector_id if deduction_authority is not None else None),
    )


def reverse_charge_cuota_not_derivable(invoice: Invoice, *, operation: PinnedAuthorityOperation) -> bool:
    """Whether a declared reverse charge carries no rate to self-assess against.

    A reverse charge obliges the RECIPIENT to settle the cuota (LIVA art.
    84.Uno.2 for the domestic case, art. 84.Uno.2.o for an intra-community
    acquisition), and the supplier charges nothing -- so the line legitimately
    carries no cuota. What the record must still carry is the RATE the
    self-assessment applies, and an exempt-slotted line does not.

    Refusing to invent that rate is correct: it decides how much tax is owed, and
    the invoice as recorded does not state it. Refusing SILENTLY is not, which is
    why this predicate exists -- the operator is told the self-assessment could
    not be derived instead of filing a return that is quietly short.

    Scoped to the recipient side. On the supplier side the same category carries
    no self-assessment at all, and its base already reaches its own casilla.

    Args:
        invoice: The invoice being screened.
        operation: The pinned authority operation resolving the flow and rate vocabularies.

    Returns:
        ``True`` when a self-assessment is owed and the record cannot support
        computing it.
    """
    if invoice.kind is not InvoiceKind.RECEIVED:
        return False
    if invoice.iva_category is None:
        return False
    devengo_date = invoice.operation_date or invoice.issued_at
    if not is_inversion_sujeto_pasivo_flow(
        derive_flow_for_classification(
            category=invoice.iva_category,
            invoice_direction=invoice.kind,
            effective_date=devengo_date,
            authority=operation,
        ),
        effective_date=devengo_date,
        authority=operation,
    ):
        return False
    # A rate-bearing line supplies its own evidence. Whether a slot carries a
    # rate is the registry's answer for the invoice date, not a local tier list.
    return not any(
        (iva_rate_percentage(line.iva_rate, invoice.issued_at, authority=operation) or Decimal("0")) > Decimal("0")
        for line in invoice.lines
    )


def self_assessed_invoice(
    invoice: Invoice,
    *,
    linked_movements: Sequence[Transaction],
    devengo_date: date,
    operation: PinnedAuthorityOperation,
) -> Invoice:
    """Read a received reverse charge with the cuota its recipient owes, at the rate the records state.

    The supplier charges no IVA, so the document states no cuota and mostly no
    rate; the recipient owes the cuota all the same (LIVA art. 84.Uno.2.º), at
    the rate of the operation. A line that states a rate is read at it, and any
    other at the one the filer recorded on the payment. No rate is assumed: with
    none recorded, or payments that record different ones, the line stays as it
    is and :func:`reverse_charge_cuota_not_derivable` names the invoice.

    The stored invoice keeps what the document says; this reading feeds the
    declaration alone.
    """
    if not recipient_self_assesses(invoice, authority=operation):
        return invoice
    recorded = _recorded_iva_rate_slot(linked_movements, devengo_date, operation=operation)
    lines: list[InvoiceLine] = []
    for line in invoice.lines:
        slot, percentage = line.iva_rate, iva_rate_percentage(line.iva_rate, devengo_date, authority=operation)
        if (percentage is None or percentage == Decimal("0")) and recorded is not None:
            slot, percentage = recorded
        if line.iva_amount == Decimal("0") and percentage is not None and percentage > Decimal("0"):
            cuota = round_to_cents(line.subtotal * percentage)
            lines.append(line.model_copy(update={"iva_rate": slot, "iva_amount": cuota}))
        else:
            lines.append(line)
    return invoice.model_copy(update={"lines": tuple(lines)})


def _recorded_iva_rate_slot(
    linked_movements: Sequence[Transaction], on_date: date, *, operation: PinnedAuthorityOperation
) -> tuple[IvaRate, Decimal] | None:
    """The slot in force on ``on_date`` of the one positive rate the payments record, or ``None``."""
    recorded = {
        movement.iva_rate
        for movement in linked_movements
        if movement.iva_rate is not None and movement.iva_rate > Decimal("0")
    }
    if len(recorded) != 1:
        return None
    (rate,) = recorded
    for slot in iva_rate_slots_on(on_date, authority=operation):
        try:
            percentage = iva_rate_percentage(slot, on_date, authority=operation)
        except (IvaRateNotFoundError, RegistryValidationError):
            # A transitional slot outside its statutory window is no rate of that day.
            continue
        if percentage is not None and percentage == rate:
            return slot, percentage
    return None


def category_counterparty_mismatch_diagnostics(
    invoices: Sequence[Invoice],
    *,
    resolver_id: str,
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Return one advisory per invoice withheld for a category the counterparty contradicts.

    Withholding the volume is correct: an intra-community supply to a third
    country is not an intra-community supply whatever it claims, and routing it
    on the category alone would declare volume the taxpayer never supplied that
    way. What was missing is the operator being told, so a real operation left a
    declaration with nothing on any surface saying so.

    The remedy names both fields, because either could be the wrong one -- the
    category may be mis-tagged, or the counterparty country may be. The record
    does not know which, and guessing would point the operator at the wrong fix.
    """
    return source_diagnostics_for(
        invoices,
        reason="invoice_category_counterparty_mismatch",
        source_kind="ledger_iva_aggregation",
        resolver_id=resolver_id,
        source_ref=lambda invoice: f"invoice:{invoice.invoice_id}",
        message=lambda invoice: (
            f"invoice {invoice.invoice_number!r} declares "
            + (
                invoice.iva_category.value
                if invoice.iva_category is not None and invoice.iva_category
                else "no category"
            )
            + f" but its counterparty country {invoice.counterparty_country!r} cannot bear it, so its base "
            "is NOT declared on this modelo"
        ),
        remedy=lambda _invoice: (
            "Correct either the invoice's IVA category or its counterparty country so the two "
            "agree, then recalculate so the operation reaches its casilla"
        ),
    )


def _named_invoice_fact(sentence: CalculationNoteSentence, invoice: Invoice) -> CalculationNoteFact:
    """Name ``invoice`` in ``sentence`` by its number, counterparty, date and total."""
    return CalculationNoteFact.of(
        sentence,
        rows=(invoice.invoice_id,),
        row_date=invoice.issued_at.isoformat(),
        invoice_number=invoice.invoice_number,
        counterparty=invoice.counterparty_name,
        row_amount=invoice.grand_total,
        row_currency=invoice.currency,
    )


def sale_abroad_recorded_as_domestic_diagnostics(
    invoices: Sequence[Invoice],
    *,
    resolver_id: str,
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Name each sale to a customer abroad left out because it is recorded as not subject within Spain."""
    return source_diagnostics_for(
        invoices,
        reason="ledger_movement_incomplete",
        source_kind="ledger_iva_aggregation",
        resolver_id=resolver_id,
        source_ref=lambda invoice: f"invoice:{invoice.invoice_id}",
        message=lambda _invoice: "sale to a customer abroad recorded as a domestic operation that is not subject",
        fact=lambda invoice: _named_invoice_fact(CalculationNoteSentence.INVOICE_NOT_SUBJECT_CUSTOMER_ABROAD, invoice),
    )


def reverse_charge_underivable_diagnostics(
    invoices: Sequence[Invoice],
    *,
    resolver_id: str,
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Return one advisory per received reverse charge whose cuota cannot be derived.

    The operation IS declarable and the operator is liable for the cuota; what
    is missing is the rate to compute it against. Naming the invoice and the
    missing fact is what turns a silently short return into one the operator can
    correct, and it makes the population countable -- which is what a decision
    about whether an invoice line may carry a rated slot with a zero cuota needs
    in order to be made on evidence.
    """
    return source_diagnostics_for(
        invoices,
        reason="invoice_reverse_charge_cuota_not_derivable",
        source_kind="ledger_iva_aggregation",
        resolver_id=resolver_id,
        source_ref=lambda invoice: f"invoice:{invoice.invoice_id}",
        message=lambda invoice: (
            f"invoice {invoice.invoice_number!r} declares "
            + (
                invoice.iva_category.value
                if invoice.iva_category is not None and invoice.iva_category
                else "no category"
            )
            + ", so the recipient owes the self-assessed cuota, but neither it nor its payment "
            "states a rate to compute it from -- the cuota is NOT declared on this modelo"
        ),
        remedy=lambda _invoice: (
            "Record the IVA rate on the payment or on the invoice, then recalculate so the "
            "self-assessment reaches its casilla"
        ),
        fact=lambda invoice: _named_invoice_fact(CalculationNoteSentence.INVOICE_REVERSE_CHARGE_RATE_MISSING, invoice),
    )


def excluded_rectification_diagnostics(
    rectificativas: Sequence[ScreenedRectificativa],
    *,
    resolver_id: str,
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Disclose each modification this period holds a document for and does not declare.

    One modification reaches exactly one declaración-liquidación, so a
    rectificativa whose period is another one contributing nothing here is the
    correct outcome, not a gap. It is still said: the person sees a document in
    their Libro whose figures are absent from the return, and without this they
    would have no way to tell that from an omission.

    Advisory, never blocking. It names the period the modification IS declared
    in, where that period is one of these returns, and the legal route
    otherwise, because the art. 120.3 LGT procedure and a declaración-
    liquidación rectificativa are declarations this application does not
    produce.
    """
    return tuple(
        _excluded_rectification_diagnostic(screened, modification=modification, resolver_id=resolver_id)
        for screened in rectificativas
        if (modification := screened.derived.modification) is not None
        and screened.decided.need is None
        and screened.decided.refusal is None
        and not screened.declared_in_period
    )


def _excluded_rectification_diagnostic(
    screened: ScreenedRectificativa,
    *,
    modification: RectificationModification,
    resolver_id: str,
) -> CalculationSourceDiagnostic:
    """One disclosure: the figures, where they are declared, and on what route."""
    placed = (
        f"declared in {screened.decided.period!s}"
        if screened.decided.period is not None
        else "declared outside these autoliquidaciones"
    )
    route = screened.decided.route.value if screened.decided.route is not None else "unknown"
    return CalculationSourceDiagnostic(
        reason="invoice_rectificativa_declared_in_another_period",
        source_kind="ledger_iva_aggregation",
        resolver_id=resolver_id,
        source_ref=f"invoice:{screened.invoice.invoice_id}",
        message=(
            f"invoice {screened.invoice.invoice_number!r} is a factura rectificativa whose modification of "
            f"{modification.base} base and {modification.cuota} cuota is {placed} by the route {route}, so it "
            "contributes nothing to this one"
        ),
        remedy=(
            "No action is needed if that is the period and the route you chose; where it is not, correct the "
            "invoice's cause, direction or recorded election and recalculate"
        ),
    )


@dataclass(frozen=True, slots=True)
class _RecargoRateDivergence:
    """One invoice whose recorded recargo departs from the published rate.

    Carries both figures and the rate that produced the expected one, because
    an advisory that states only "these disagree" cannot be acted on: the
    operator needs to see which of the two to go and check.
    """

    invoice: Invoice
    recorded: Decimal
    expected: Decimal
    applied_rate: Decimal
    recargo_rate: Decimal
    legal_refs: tuple[str, ...]
    provisions: tuple[str, ...]


def modelo_bindings_invoice_iva_recargo_rate_divergence(
    invoice: Invoice,
    *,
    devengo_date: date,
    operation: PinnedAuthorityOperation,
) -> _RecargoRateDivergence | None:
    """Compare a received invoice's recorded recargo against the rate art. 161 publishes for that slot.

    A recargo borne on a purchase reaches no IVA casilla and the buyer's cost is
    what the supplier charged, so the figure stands and a departure is only
    said. An issued invoice's recargo is screened by
    :func:`_issued_recargo_not_declarable` instead, which refuses it.

    Silent in three cases, each for its own reason and none of them a pass:

    * no recargo recorded at all, which is the ordinary invoice and not this
      screen's business;
    * no line identifiable as the one bearing it, so there is no base to
      compare against and a guess would be worse than silence;
    * the authority containing no pairing for that (applied rate, date).
      An unmodelled window must NOT read as a mismatch -- that would turn a
      gap in our own data into an accusation about the supplier's invoice.
    """
    if invoice.kind is InvoiceKind.ISSUED:
        return None
    recargo_inputs = _recargo_comparison_inputs(invoice, devengo_date=devengo_date, operation=operation)
    if recargo_inputs is None:
        return None
    recorded, taxable_base, applied_rate = recargo_inputs
    record = recargo_rate_record_for_applied_rate(applied_rate, devengo_date, operation=operation)
    if record is None:
        return None
    expected = round_to_cents(taxable_base * record.recargo_rate)
    if round_to_cents(recorded) == expected:
        return None
    # The provision the advisory names is the pairing fact's own grounding,
    # so the message cites whatever the registry cites for that window.
    legal_refs = record.legal_refs
    provisions = tuple(
        f"art. {article}"
        for article in (operation.legal_reference(ref).article for ref in legal_refs)
        if article is not None
    )
    return _RecargoRateDivergence(
        invoice=invoice,
        recorded=round_to_cents(recorded),
        expected=expected,
        applied_rate=applied_rate,
        recargo_rate=record.recargo_rate,
        legal_refs=legal_refs,
        provisions=provisions,
    )


def _recargo_comparison_inputs(
    invoice: Invoice,
    *,
    devengo_date: date,
    operation: PinnedAuthorityOperation,
) -> tuple[Decimal, Decimal, Decimal] | None:
    recorded = invoice.recargo_amount
    if recorded is None or recorded == 0:
        return None
    line_index = _sole_recargo_line_index(invoice)
    if line_index is None:
        return None
    line = invoice.lines[line_index]
    # Pairing uses the same explicit devengo date as the persisted rate slot.
    applied_rate = iva_rate_percentage(line.iva_rate, devengo_date, authority=operation)
    if applied_rate is None:
        return None
    return recorded, line.subtotal, applied_rate


def recargo_rate_mismatch_diagnostics(
    divergences: Sequence[_RecargoRateDivergence],
    *,
    resolver_id: str,
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Return one advisory per invoice whose recargo departs from the published rate.

    Advisory, never a refusal, and the filed figure is unchanged whether or not
    this fires. A legitimate invoice can carry a figure the table does not
    predict, so refusing here would block a correct filing on a correct
    invoice.

    The message names both figures and the provision. Without the provision the
    advisory reads as the application second-guessing the supplier, and an
    operator who cannot see what authority is being cited will learn to dismiss
    it -- which costs more than never having emitted it.
    """
    return tuple(
        CalculationSourceDiagnostic(
            reason="invoice_recargo_departs_from_published_rate",
            source_kind="ledger_iva_aggregation",
            resolver_id=resolver_id,
            source_ref=f"invoice:{divergence.invoice.invoice_id}",
            message=(
                f"invoice {divergence.invoice.invoice_number!r} records a recargo de equivalencia of "
                f"{divergence.recorded}, while the published schedule "
                f"({', '.join(divergence.provisions) or ', '.join(divergence.legal_refs)}) pairs the "
                f"{divergence.applied_rate} IVA rate "
                f"with a recargo of {divergence.recargo_rate} on that date, which would give "
                f"{divergence.expected}. The recorded figure is the one declared -- this does not change it"
            ),
            remedy=(
                "Check the supplier invoice. Where the printed recargo is right, no action is needed and "
                "the declared figure already matches it; where it was mistyped, correct the transaction "
                "and recalculate"
            ),
            # Asserted by the advisory itself: the comparison is per invoice,
            # so no casilla carries this grounding.
            asserted_legal_refs=divergence.legal_refs,
        )
        for divergence in divergences
    )


@dataclass(frozen=True, slots=True)
class ScreenedRectificativa:
    """One factura rectificativa this period holds or declares, and what became of its modification.

    ``derived`` carries either the signed per-rate modification RD 1619/2012
    art. 15.5 reads out of the document, or the refusal that stands in its way.
    ``decided`` carries the one period LIVA art. 89.Cinco and art. 114.Dos
    place that modification in, or the fact the record must state before either
    can. The invoice is declared on no RATE row in any case: a modification
    reaches casillas 40 and 41, or 14 and 15, and not the ordinary rate rows.

    Attributes:
        invoice: the rectificativa.
        derived: its signed modification, or the refusal in the way.
        decided: the period its side and cause place the modification in.
        declared_in_period: whether that period is the one being calculated.
            ``False`` is the ordinary out-of-period case, disclosed and not
            blocked, because one modification reaches exactly one period.
        declaration_refusal: why a received modification declared in this
            period reached no casilla 40/41 observation, when it did not.
        issued_declaration_refusal: why an issued modification declared in this
            period reached no casilla 14/15 observation, when it did not.
    """

    invoice: Invoice
    derived: DerivedRectificationModification
    decided: DecidedRectificationPeriod
    declared_in_period: bool = False
    declaration_refusal: RectificationDeclarationRefusal | None = None
    issued_declaration_refusal: IssuedRectificationDeclarationRefusal | None = None


@dataclass(frozen=True, slots=True)
class ScreenedInvoiceIva:
    """What the invoice IVA screen found, named rather than positional.

    Several fields are ``tuple[Invoice, ...]`` and one more is a tuple of ids,
    so as a positional return they would be mutually substitutable and a type
    checker could not tell a mis-ordering from correct code. That is not
    hypothetical: the tuple was widened repeatedly as findings landed, the
    annotation fell out of step with the returns on the way, and every widening
    broke unpack sites in unrelated test modules.

    Attributes:
        observations: the IVA observations the screen built.
        invoice_ids: source invoice ids behind those observations.
        compared: invoices whose IVA was compared against the ledger, so the
            caller can disclose how their period placement was arrived at.
        category_counterparty_mismatches: invoices withheld because the declared
            category and the counterparty country contradict each other.
        reverse_charge_underivable: received reverse charges neither the
            document nor its payment records a rate for, so their self-assessed
            cuota is left out and they are named.
        deduction_authority_missing: received invoices whose lines contribute
            IVA evidence but whose deduction family resolves neither from the
            paying movements' agreed classification nor from the invoice itself
            under the escaso-valor threshold.
        recargo_rate_divergences: invoices whose recorded recargo departs from
            the rate art. 161 publishes for that slot. Unlike the two above,
            these are NOT withheld -- the figure is declared exactly as
            recorded and the advisory is a cross-check beside it.
        recargo_split_unresolved: issued invoices whose one recorded recargo
            spans several IVA rates and differs from the sum of each rate's
            art. 161 share. No figure says how it divides, so it is declared
            under no rate and the period is blocked until it is corrected.
        recargo_not_declarable: issued invoices whose recargo, at one IVA rate,
            is more than a cent from base times the art. 161 rate, is the
            tobacco rate, or has no published rate on the date. The period is
            blocked until the invoice is corrected.
        rectificativas: facturas rectificativas this period holds or declares,
            issued or received, each with the signed modification its record
            supports or the refusal in its way, and the one period its side
            and cause place that modification in. Their lines state
            magnitudes, so no rate row declares them: a received modification
            declared in this period reaches casillas 40 and 41 with its sign
            through ``observations``, one declared in another period
            contributes nothing here and is disclosed, and an issued one
            blocks until casillas 14 and 15 carry an invoice-sourced binding.
        used_goods_margin_unmodelled: issued invoices under the régimen
            especial de los bienes usados. LIVA art. 137 taxes the margin de
            beneficio, IVA included, not the invoiced price, and art. 138
            forbids stating the cuota, so no line carries what the return
            declares. They are declared on no rate row and the period is
            blocked until the operator enters the margin base and its cuota.
        iva_category_unresolved: invoices whose IVA category is absent or
            the registry's ``unknown``, and that carry a base or a cuota. The rate slot alone cannot say which
            territory or regime the operation falls under, so they are
            declared under none and the period is blocked until the operator
            records the category on the invoice.
        sales_abroad_recorded_as_domestic: issued invoices to a customer abroad
            recorded as an operation in Spain that is not subject (LIVA art. 7),
            which no box declares. They are left out and named, and block nothing.
    """

    observations: tuple[IvaLedgerObservation, ...] = ()
    invoice_ids: tuple[str, ...] = ()
    compared: tuple[Invoice, ...] = ()
    category_counterparty_mismatches: tuple[Invoice, ...] = ()
    reverse_charge_underivable: tuple[Invoice, ...] = ()
    deduction_authority_missing: tuple[Invoice, ...] = ()
    recargo_rate_divergences: tuple[_RecargoRateDivergence, ...] = ()
    recargo_split_unresolved: tuple[Invoice, ...] = ()
    recargo_not_declarable: tuple[Invoice, ...] = ()
    rectificativas: tuple[ScreenedRectificativa, ...] = ()
    used_goods_margin_unmodelled: tuple[Invoice, ...] = ()
    iva_category_unresolved: tuple[Invoice, ...] = ()
    sales_abroad_recorded_as_domestic: tuple[Invoice, ...] = ()


@dataclass(frozen=True, slots=True)
class _ScreenedInvoiceIvaResult:
    """One invoice's screen facts, kept separate from the aggregate result."""

    observations: tuple[IvaLedgerObservation, ...]
    reverse_charge_underivable: bool
    recargo_rate_divergence: _RecargoRateDivergence | None
    recargo_split_unresolved: bool
    recargo_not_declarable: bool
    deduction_authority_missing: bool
    category_counterparty_mismatch: bool
    #: The modification a rectificativa makes, or the refusal that stands in
    #: its way; ``None`` for every other invoice class.
    rectificativa: DerivedRectificationModification | None = None
    #: Where that modification is declared, beside it.
    rectificativa_period: DecidedRectificationPeriod | None = None
    #: Whether the decided period is the one being screened.
    rectificativa_declared_in_period: bool = False
    #: Why a received modification declared in this period reached no casilla.
    rectificativa_declaration_refusal: RectificationDeclarationRefusal | None = None
    #: Why an issued modification declared in this period reached no casilla
    #: 14/15 observation, when it did not.
    rectificativa_issued_refusal: IssuedRectificationDeclarationRefusal | None = None
    used_goods_margin_unmodelled: bool = False
    iva_category_unresolved: bool = False
    sale_abroad_recorded_as_domestic: bool = False


def invoice_screen_of(aggregation: IvaLedgerAggregation) -> ScreenedInvoiceIva:
    """The invoice screen the aggregation projected, or an empty one."""
    screen = aggregation.invoice_screen
    return screen if isinstance(screen, ScreenedInvoiceIva) else ScreenedInvoiceIva()


def invoice_iva_in_period(
    invoice: Invoice,
    *,
    bucket_id: str,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Whether ``invoice`` accrues in ``period`` for this bucket (LIVA art. 75).

    Only a POPULATED, mismatching bucket excludes: an unattributed invoice
    belongs to the store it was loaded from.
    """
    return (invoice.bucket_id is None or invoice.bucket_id == bucket_id) and invoice_devengo_in_period(
        invoice, period=period, operation=operation
    )


def screened_invoice_iva_observations(
    invoices: Iterable[Invoice],
    *,
    bucket_id: str,
    period: Period,
    linked_movements: Mapping[str, Transaction],
    operation: PinnedAuthorityOperation,
) -> ScreenedInvoiceIva:
    """Project the period's invoices into the IVA observations the filing declares.

    The invoice is the IVA document (LIVA art. 75 for accrual, art. 97 and RIVA
    art. 99 for deduction), so every invoice accruing in ``period`` contributes,
    linked to a payment or not. ``linked_movements`` holds the movements the
    invoices name, read only for the deduction classification one may record.

    ``invoices`` is the bucket's invoices and not only the period's, because
    the period selection happens here. A substitution rectificativa reads the
    invoice it replaces out of that same reading: RD 1619/2012 art. 15.5 states
    the post-rectification figures, and the original it replaces ordinarily
    accrued in an earlier period.

    A rectificativa is selected on a second ground too. Its modification is
    declared in the period LIVA art. 89.Cinco and art. 114.Dos place it in,
    which is routinely not the period the document itself accrued in: a
    document issued in one quarter and received in the next is declared in the
    next. So every rectificativa the bucket holds whose decided period is this
    one is screened here as well, and one whose decided period is another is
    disclosed as excluded rather than declared twice.
    """
    _resolve_invoice_iva_registry_declarations(effective_date=period.end_date, operation=operation)
    catalogue = tuple(invoices)
    return _collect_screened_invoice_results(
        _invoices_screened_for_period(catalogue, bucket_id=bucket_id, period=period, operation=operation),
        catalogue=catalogue,
        period=period,
        linked_movements=linked_movements,
        operation=operation,
    )


def _invoices_screened_for_period(
    catalogue: Sequence[Invoice],
    *,
    bucket_id: str,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> tuple[Invoice, ...]:
    """The bucket's invoices this period screens: those that accrue in it, plus the modifications it declares."""
    in_period = tuple(
        invoice
        for invoice in catalogue
        if invoice_iva_in_period(invoice, bucket_id=bucket_id, period=period, operation=operation)
    )
    selected = {invoice.invoice_id for invoice in in_period}
    declared = tuple(
        invoice
        for invoice in catalogue
        if invoice.invoice_id not in selected
        and invoice.bucket_id in (None, bucket_id)
        and is_rectificativa(invoice, authority=operation)
        and decided_rectificativa_period(invoice, cadence=period.kind, operation=operation).period == period
    )
    return (*in_period, *declared)


@dataclass(slots=True)
class _FlaggedInvoices:
    """The invoices each screen flag names, gathered whether or not the invoice is declared."""

    reverse_charge_underivable: list[Invoice] = field(default_factory=list)
    recargo_rate_divergences: list[_RecargoRateDivergence] = field(default_factory=list)
    recargo_split_unresolved: list[Invoice] = field(default_factory=list)
    recargo_not_declarable: list[Invoice] = field(default_factory=list)
    rectificativas: list[ScreenedRectificativa] = field(default_factory=list)
    used_goods_margin_unmodelled: list[Invoice] = field(default_factory=list)
    iva_category_unresolved: list[Invoice] = field(default_factory=list)
    sales_abroad_recorded_as_domestic: list[Invoice] = field(default_factory=list)

    def record(self, invoice: Invoice, screened: _ScreenedInvoiceIvaResult) -> None:
        if screened.rectificativa is not None and screened.rectificativa_period is not None:
            self.rectificativas.append(
                ScreenedRectificativa(
                    invoice=invoice,
                    derived=screened.rectificativa,
                    decided=screened.rectificativa_period,
                    declared_in_period=screened.rectificativa_declared_in_period,
                    declaration_refusal=screened.rectificativa_declaration_refusal,
                    issued_declaration_refusal=screened.rectificativa_issued_refusal,
                )
            )
        if screened.used_goods_margin_unmodelled:
            self.used_goods_margin_unmodelled.append(invoice)
        if screened.iva_category_unresolved:
            self.iva_category_unresolved.append(invoice)
        if screened.sale_abroad_recorded_as_domestic:
            self.sales_abroad_recorded_as_domestic.append(invoice)
        if screened.reverse_charge_underivable:
            self.reverse_charge_underivable.append(invoice)
        if screened.recargo_rate_divergence is not None:
            self.recargo_rate_divergences.append(screened.recargo_rate_divergence)
        if screened.recargo_split_unresolved:
            self.recargo_split_unresolved.append(invoice)
        if screened.recargo_not_declarable:
            self.recargo_not_declarable.append(invoice)


def _collect_screened_invoice_results(
    invoices: Iterable[Invoice],
    *,
    catalogue: Sequence[Invoice] = (),
    period: Period,
    linked_movements: Mapping[str, Transaction],
    operation: PinnedAuthorityOperation,
) -> ScreenedInvoiceIva:
    observations: list[IvaLedgerObservation] = []
    invoice_ids: set[str] = set()
    compared_invoices: list[Invoice] = []
    category_counterparty_mismatches: list[Invoice] = []
    deduction_authority_missing: list[Invoice] = []
    flagged = _FlaggedInvoices()
    for stored in invoices:
        paying = tuple(
            movement
            for transaction_id in stored.linked_transaction_ids
            if (movement := linked_movements.get(transaction_id)) is not None
        )
        # Every list below names the classified invoice, so a finding states
        # the category the projection actually read.
        try:
            invoice = invoice_with_paying_movement_category(stored, paying, operation=operation)
            screened = screened_invoice_iva_result(
                invoice,
                linked_movements=paying,
                catalogue=catalogue,
                period=period,
                operation=operation,
            )
        except (InvoiceValidationError, ValidationError) as exc:
            # The period's figures cannot be read past an invoice that fails
            # validation, so the refusal names it for the operator to correct.
            raise refusal_naming_invoice(stored.invoice_id, exc) from exc
        flagged.record(invoice, screened)
        if screened.deduction_authority_missing:
            deduction_authority_missing.append(invoice)
            if not screened.observations:
                continue
        if screened.observations:
            observations.extend(screened.observations)
            invoice_ids.add(invoice.invoice_id)
            if screened.rectificativa is None:
                # A rectificativa's period comes from the period rule, not from
                # a devengo proxy, so the proxy-attribution advisory the
                # ``compared`` population feeds would misdescribe it.
                compared_invoices.append(invoice)
        elif screened.category_counterparty_mismatch:
            category_counterparty_mismatches.append(invoice)
    return ScreenedInvoiceIva(
        observations=tuple(observations),
        invoice_ids=tuple(sorted(invoice_ids)),
        compared=tuple(compared_invoices),
        category_counterparty_mismatches=tuple(category_counterparty_mismatches),
        reverse_charge_underivable=tuple(flagged.reverse_charge_underivable),
        deduction_authority_missing=tuple(deduction_authority_missing),
        recargo_rate_divergences=tuple(flagged.recargo_rate_divergences),
        recargo_split_unresolved=tuple(flagged.recargo_split_unresolved),
        recargo_not_declarable=tuple(flagged.recargo_not_declarable),
        rectificativas=tuple(flagged.rectificativas),
        used_goods_margin_unmodelled=tuple(flagged.used_goods_margin_unmodelled),
        iva_category_unresolved=tuple(flagged.iva_category_unresolved),
        sales_abroad_recorded_as_domestic=tuple(flagged.sales_abroad_recorded_as_domestic),
    )


def invoice_with_paying_movement_category(
    invoice: Invoice, linked_movements: Sequence[Transaction], *, operation: PinnedAuthorityOperation
) -> Invoice:
    """Return ``invoice`` under the IVA category its paying movements record, when it states none.

    The invoice is the IVA source and its paying movement only the payment
    evidence, yet the operator may have classified the operation on the
    movement: an intra-community service, an export or a reverse charge. An
    invoice read from the Libro de facturas can carry a base, a rate and a
    counterparty but no category, and its cuota-less line would otherwise be
    classified from the rate slot alone. That places a 0 % intra-community or
    export base in a domestic category no base casilla selects.

    The category recorded on the movement is the explicit classification of the
    same operation, so it is read the way the deduction family already is: only
    when every paying movement records one and they all agree. A movement with
    no category reads as the rate-derived domestic default, which is itself a
    classification, so a mixed set grounds nothing and the rate slot stays the
    only signal. A category the invoice states itself always governs, and the
    counterparty gate still screens the category either way. An ``unknown``
    category states none, on the invoice and on a movement alike.
    """
    devengo_date = resolve_invoice_devengo(invoice).devengo_date
    if not linked_movements or not iva_category_unresolved(
        invoice.iva_category, effective_date=devengo_date, operation=operation
    ):
        return invoice
    categories = {movement.iva_category for movement in linked_movements}
    if len(categories) != 1:
        return invoice
    (category,) = categories
    if iva_category_unresolved(category, effective_date=devengo_date, operation=operation):
        return invoice
    return invoice.model_copy(update={"iva_category": category})


def decided_rectificativa_period(
    invoice: Invoice,
    *,
    cadence: PeriodKind,
    operation: PinnedAuthorityOperation,
) -> DecidedRectificationPeriod:
    """Decide the one period ``invoice``'s modification is declared in, under the pinned authority.

    The decision reads only the document's own facts and the dated
    vocabularies, never the catalogue and never the period being calculated,
    which is why a period can ask it about a rectificativa it does not hold.
    """
    return decide_rectification_period(
        kind=invoice.kind,
        cause=invoice.rectification_cause,
        direction=invoice.rectification_direction,
        issued_at=invoice.issued_at,
        document_received_on=invoice.document_received_on,
        issuer_increase_election=invoice.issuer_increase_election,
        issuer_minoracion_election=invoice.issuer_minoracion_election,
        issuer_minoracion_regularisation_period=invoice.issuer_minoracion_regularisation_period,
        recipient_increase_period=invoice.recipient_increase_period,
        art_80_tres_obligations_attested=invoice.art_80_tres_obligations_attested,
        exercised_deduction_period=invoice.exercised_deduction_period,
        cadence=cadence,
        catalogue=resolve_invoice_legal_classification_catalogue(
            effective_date=invoice.issued_at,
            authority=operation,
        ),
    )


def _screened_rectificativa_result(
    invoice: Invoice,
    *,
    catalogue: Sequence[Invoice],
    period: Period,
    operation: PinnedAuthorityOperation,
) -> _ScreenedInvoiceIvaResult:
    """Derive one rectificativa's modification, place it, and declare it where this period holds it."""
    derived = derive_rectification_modification(
        invoice,
        originals=rectified_invoices(invoice, catalogue, authority=operation),
        authority=operation,
    )
    decided = decided_rectificativa_period(invoice, cadence=period.kind, operation=operation)
    declared_here = decided.period is not None and decided.period == period
    observations: tuple[IvaLedgerObservation, ...] = ()
    refusal: RectificationDeclarationRefusal | None = None
    issued_refusal: IssuedRectificationDeclarationRefusal | None = None
    if declared_here and derived.modification is not None:
        if invoice.kind is InvoiceKind.ISSUED:
            observations, issued_refusal = _issued_rectification_declaration(
                invoice,
                modification=derived.modification,
                catalogue=catalogue,
                decided=decided,
                period=period,
                operation=operation,
            )
        else:
            observations, refusal = _received_rectification_declaration(
                invoice,
                modification=derived.modification,
                catalogue=catalogue,
                decided=decided,
                period=period,
                operation=operation,
            )
    return _ScreenedInvoiceIvaResult(
        observations=observations,
        reverse_charge_underivable=False,
        recargo_rate_divergence=None,
        recargo_split_unresolved=False,
        recargo_not_declarable=False,
        deduction_authority_missing=False,
        category_counterparty_mismatch=False,
        rectificativa=derived,
        rectificativa_period=decided,
        rectificativa_declared_in_period=declared_here,
        rectificativa_declaration_refusal=refusal,
        rectificativa_issued_refusal=issued_refusal,
    )


def _issued_rectification_declaration(
    invoice: Invoice,
    *,
    modification: RectificationModification,
    catalogue: Sequence[Invoice],
    decided: DecidedRectificationPeriod,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> tuple[tuple[IvaLedgerObservation, ...], IssuedRectificationDeclarationRefusal | None]:
    """Project an issued modification into casillas 14 and 15, or say why it reached none.

    The original is passed where the catalogue resolves exactly one. Unlike the
    received side it is not required: casillas 14 and 15 hold every category's
    modification, so nothing about the box depends on the original; it supplies
    only the devengo date the rate is read on.
    """
    originals = rectified_invoices(invoice, catalogue, authority=operation)
    declaration = issued_rectification_observations(
        invoice,
        modification=modification,
        original=originals[0] if len(originals) == 1 else None,
        period=period,
        declared_on=_issued_declaration_date(decided=decided, period=period),
        binding_selectors=_modification_binding_selectors(period=period, operation=operation),
        operation=operation,
    )
    return declaration.observations, declaration.refusal


def _modification_binding_selectors(
    *,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> tuple[LedgerIvaProvider, ...]:
    """The selected Modelo 303 edition's ledger IVA selectors, or none when it cannot be read.

    Fail closed on purpose: with no selectors every modification row is held,
    which is the right answer for an edition whose modification casillas are
    still operator input and for a year whose edition cannot be resolved at
    all. Admitting the rows instead would emit observations that reach no
    casilla, and a cuota-less row is excluded from the unrouted-observation
    screen as well, so the period would be filed short in silence.
    """
    try:
        revision = operation.reading_snapshot(
            "303",
            filing_year=period.filing_year,
            period=period.registry_token,
        ).revision
    except RegistryError:
        return ()
    return tuple(
        provider_member(binding, LedgerIvaProvider)
        for binding in revision.bindings
        if binding.source is BindingSourceKind.LEDGER_IVA_AGGREGATION
    )


def _issued_declaration_date(*, decided: DecidedRectificationPeriod, period: Period) -> date:
    """The date inside the decided period an issued modification is declared on.

    The issuer's routes name a period rather than a day: the art. 89.Cinco
    inclusion is the period the rectification is made in, and the elected
    regularisation is a declaración-liquidación the operator chose. The
    observation only needs a date the period holds.
    """
    del decided
    return period.start_date


def _received_rectification_declaration(
    invoice: Invoice,
    *,
    modification: RectificationModification,
    catalogue: Sequence[Invoice],
    decided: DecidedRectificationPeriod,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> tuple[tuple[IvaLedgerObservation, ...], RectificationDeclarationRefusal | None]:
    """Project a received modification into casillas 40 and 41, or say why it reached none."""
    originals = rectified_invoices(invoice, catalogue, authority=operation)
    declaration = received_rectification_observations(
        invoice,
        modification=modification,
        original=originals[0] if len(originals) == 1 else None,
        period=period,
        declared_on=_received_declaration_date(invoice, decided=decided, period=period),
        operation=operation,
    )
    return declaration.observations, declaration.refusal


def _received_declaration_date(
    invoice: Invoice,
    *,
    decided: DecidedRectificationPeriod,
    period: Period,
) -> date:
    """The date inside the decided period the modification is declared on.

    The reception route's period IS the reception date's period, so that date
    stands. An elected or exercised-deduction period names a period rather than
    a day, and the observation only needs a date the period holds.
    """
    if decided.route is RectificationPeriodRoute.RECIPIENT_MINORACION_RECEPTION and invoice.document_received_on:
        return invoice.document_received_on
    return period.start_date


def screened_invoice_iva_result(
    invoice: Invoice,
    *,
    linked_movements: Sequence[Transaction],
    catalogue: Sequence[Invoice] = (),
    period: Period,
    operation: PinnedAuthorityOperation,
) -> _ScreenedInvoiceIvaResult:
    """Resolve one already-period-selected invoice into its IVA observations and findings.

    ``catalogue`` is the bucket's invoices, read only to resolve the original a
    substitution rectificativa replaces and the deduction family a received
    modification inherits from it. ``period`` is the period being calculated,
    read only to place a rectificativa's modification: no other invoice's
    declaration depends on it, because the period selection already happened.
    """
    if is_rectificativa(invoice, authority=operation):
        # A rectificativa's lines are magnitudes with no direction, so a rate
        # row would add an abono to the tax it reduces. The Modelo 303 states
        # the modification with its sign in casillas 14/15 (LIVA art. 80) or
        # 40/41, so the derivation reads that signed figure out of the document
        # and the period rule places it in exactly one period.
        return _screened_rectificativa_result(
            invoice,
            catalogue=catalogue,
            period=period,
            operation=operation,
        )
    # The date the observation carries must be the date it was SELECTED on,
    # or the record would state one quarter while being declared in another.
    devengo = resolve_invoice_devengo(invoice)
    if _taxed_on_its_margin(invoice, devengo_date=devengo.devengo_date, operation=operation):
        # No line states what the return declares: the base is the margin de
        # beneficio, IVA included (LIVA art. 137), and the cuota is never on
        # the invoice (art. 138). An issued one blocks until the operator
        # enters the margin; a received one carries no deductible cuota at all
        # (art. 138, second paragraph), so it declares nothing and finds nothing.
        return _ScreenedInvoiceIvaResult(
            observations=(),
            reverse_charge_underivable=False,
            recargo_rate_divergence=None,
            recargo_split_unresolved=False,
            recargo_not_declarable=False,
            deduction_authority_missing=False,
            category_counterparty_mismatch=False,
            used_goods_margin_unmodelled=invoice.kind is InvoiceKind.ISSUED,
        )
    if iva_category_unresolved(invoice.iva_category, effective_date=devengo.devengo_date, operation=operation) and any(
        line_contributes_to_the_iva_screen(line.subtotal, line.iva_amount) for line in invoice.lines
    ):
        # No category, or the registry's ``unknown``, means no territory and no regime: the rate slot reads the
        # same under peninsula and Baleares, Canarias, Ceuta and Melilla, and
        # under a supply the recipient self-assesses. Counting it as domestic
        # would be a guess, so it is declared under none and the period waits
        # for the operator to record the category on the invoice.
        return _ScreenedInvoiceIvaResult(
            observations=(),
            reverse_charge_underivable=False,
            recargo_rate_divergence=None,
            recargo_split_unresolved=False,
            recargo_not_declarable=False,
            deduction_authority_missing=False,
            category_counterparty_mismatch=False,
            iva_category_unresolved=True,
        )
    invoice = self_assessed_invoice(
        invoice, linked_movements=linked_movements, devengo_date=devengo.devengo_date, operation=operation
    )
    reverse_charge_underivable = reverse_charge_cuota_not_derivable(invoice, operation=operation)
    recargo_rate_divergence = modelo_bindings_invoice_iva_recargo_rate_divergence(
        invoice,
        devengo_date=devengo.devengo_date,
        operation=operation,
    )
    deduction_authority = invoice_deduction_authority(
        invoice,
        linked_movements=linked_movements,
        devengo_date=devengo.devengo_date,
        operation=operation,
    )
    deduction_authority_missing = (
        invoice.kind is InvoiceKind.RECEIVED
        and any(line.iva_amount > Decimal("0") for line in invoice.lines)
        and deduction_authority is None
    )
    declared_category = _declared_invoice_category(invoice, devengo_date=devengo.devengo_date, operation=operation)
    category_counterparty_mismatch = declared_category is not None and _invoice_category_counterparty_contradicted(
        invoice,
        category=declared_category,
        devengo_date=devengo.devengo_date,
        operation=operation,
    )
    observations: tuple[IvaLedgerObservation, ...] = ()
    # A reverse-charge invoice still declares its self-assessed devengo when its
    # deduction family is unresolved; the missing family is reported either way.
    withholds_for_deduction = deduction_authority_missing and not _declares_reverse_charge(
        invoice, devengo_date=devengo.devengo_date, operation=operation
    )
    if not withholds_for_deduction and not category_counterparty_mismatch:
        observations = screened_invoice_line_observations(
            invoice,
            devengo_date=devengo.devengo_date,
            deduction_authority=deduction_authority,
            business_share=invoice_business_share(linked_movements),
            operation=operation,
        )
    return _ScreenedInvoiceIvaResult(
        observations=observations,
        reverse_charge_underivable=reverse_charge_underivable,
        recargo_rate_divergence=recargo_rate_divergence,
        # Only a recargo the filer charged reaches a casilla (the 303 recargo
        # bindings read repercutido rows alone), so only an issued invoice blocks.
        recargo_split_unresolved=(
            invoice.kind is InvoiceKind.ISSUED
            and recargo_eur_by_line_index(invoice, devengo_date=devengo.devengo_date, operation=operation) is None
        ),
        recargo_not_declarable=_issued_recargo_not_declarable(
            invoice, devengo_date=devengo.devengo_date, operation=operation
        ),
        deduction_authority_missing=deduction_authority_missing,
        category_counterparty_mismatch=category_counterparty_mismatch,
        sale_abroad_recorded_as_domestic=_sale_abroad_recorded_as_domestic(
            invoice, devengo_date=devengo.devengo_date, operation=operation
        ),
    )


def _taxed_on_its_margin(invoice: Invoice, *, devengo_date: date, operation: PinnedAuthorityOperation) -> bool:
    """Whether the invoice's declared category takes its taxable base from a margin, not its lines."""
    if invoice.iva_category is None:
        return False
    catalogue = resolve_iva_category_catalogue(effective_date=devengo_date, authority=operation)
    return catalogue.require(invoice.iva_category) in catalogue.projection("margin_taxable_base")


def line_eur_amounts_or_refuse(invoice: Invoice, line_index: int, line: InvoiceLine) -> tuple[Decimal, Decimal]:
    """Return one line's (base, cuota) in EUR, refusing when the invoice cannot convert.

    InvoiceLine carries no currency of its own: its amounts are denominated in
    ``invoice.currency``, while ledger values and casillas are EUR. Every
    consumer that weighs a line against a EUR figure converts here, so an
    invoice that resolves no EUR amount (foreign currency, no ``fx_rate``)
    refuses loudly instead of contributing a native figure to a EUR comparison.
    """
    base_amount_eur = invoice.line_amount_eur(line.subtotal)
    iva_amount_eur = invoice.line_amount_eur(line.iva_amount)
    if base_amount_eur is None or iva_amount_eur is None:
        raise AggregationValidationError(
            tr("aggregation.modelo_bindings.errors.invoice_line_currency_unconverted"),
            context={
                "invoice_id": invoice.invoice_id,
                "invoice_number": invoice.invoice_number,
                "currency": invoice.currency,
                "line_index": str(line_index),
            },
        )
    return base_amount_eur, iva_amount_eur


def screened_invoice_line_observations(
    invoice: Invoice,
    *,
    devengo_date: date,
    deduction_authority: DeductionAuthority | None,
    business_share: Decimal = Decimal("1"),
    operation: PinnedAuthorityOperation,
) -> tuple[IvaLedgerObservation, ...]:
    """Return the line observations eligible for one invoice comparison.

    ``business_share`` is the part of a received invoice used in the activity,
    as its payments state it. It reaches only the lines that bear no cuota,
    whose amount the annual summary declares by that part.
    """
    # An unplaceable recargo declares on no line; the screen reports the issued
    # invoice that leaves one, so the period cannot reach filing grade without it.
    recargo_by_line = recargo_eur_by_line_index(invoice, devengo_date=devengo_date, operation=operation) or {}
    observations: list[IvaLedgerObservation] = []
    for line_index, line in enumerate(invoice.lines):
        if not line_contributes_to_the_iva_screen(line.subtotal, line.iva_amount):
            continue
        cuota_less_category = None
        if invoice.kind is InvoiceKind.RECEIVED and line.iva_amount == Decimal("0"):
            cuota_less_category = _cuota_less_purchase_category(
                invoice, line, devengo_date=devengo_date, operation=operation
            )
            if cuota_less_category is None:
                continue
        # line.subtotal / line.iva_amount are denominated in invoice.currency
        # (InvoiceLine carries no currency of its own); IvaLedgerObservation's
        # base_amount/iva_amount are EUR-denominated (they feed M303 casillas
        # directly), so this converts through the same fx_rate resolution the
        # invoice-level totals already use, rather than folding the invoice's
        # native fields straight in. A line whose invoice cannot itself resolve
        # a EUR amount (foreign currency, unconverted) REFUSES -- by operator
        # ruling ("aim for explicit red signals... until schema and api
        # converges"), a would-be-silently-dropped declarable line is a hard
        # stop, not an advisory beside a smaller-but-green figure. Fail-closed
        # AND loud, not fail-closed-and-quiet.
        # The base/iva conversion proves this invoice resolves a EUR rate, so a
        # None recargo_amount_eur behind recargo_by_line can only mean no
        # recargo was declared, the genuine-absence zero.
        base_amount_eur, iva_amount_eur = line_eur_amounts_or_refuse(invoice, line_index, line)
        if cuota_less_category is not None:
            observations.append(
                _cuota_less_purchase_observation(
                    invoice,
                    line,
                    line_index,
                    category=cuota_less_category,
                    devengo_date=devengo_date,
                    base_amount_eur=base_amount_eur,
                    business_share=business_share,
                    operation=operation,
                )
            )
            continue
        try:
            observation = invoice_line_iva_observation(
                invoice=invoice,
                line=line,
                line_index=line_index,
                devengo_date=devengo_date,
                recargo_amount=recargo_by_line.get(line_index, Decimal("0")),
                base_amount_eur=base_amount_eur,
                iva_amount_eur=iva_amount_eur,
                deduction_authority=deduction_authority,
                operation=operation,
            )
        except (InvoiceValidationError, ValidationError) as exc:
            raise refusal_naming_invoice(invoice.invoice_id, exc, field=f"lines[{line_index}]") from exc
        if observation is not None:
            observations.append(observation)
    return tuple(observations)


def _agreed_classification(classified: Sequence[Transaction]) -> Transaction | None:
    """Return the first classified movement when all of them record the same identity."""
    identities = {
        (
            movement.deduction_fact_kind,
            movement.deduction_provenance,
            movement.investment_asset_id,
            movement.rectifies_ledger_id,
        )
        for movement in classified
    }
    return classified[0] if len(identities) == 1 else None


def invoice_business_share(linked_movements: Sequence[Transaction]) -> Decimal:
    """Return the part of an invoice used in the activity, as the movements paying it state it.

    Each payment settles its own amount, so several payments with different
    shares weigh by what each one paid. A payment marked personal is worth
    nothing, and an invoice nothing pays yet is wholly the activity's, as its
    record in the activity's books says.
    """
    paid = sum((movement.raw.amount for movement in linked_movements), Decimal("0"))
    if not paid:
        return Decimal("1")
    used = sum(
        (movement.raw.amount * _movement_business_share(movement) for movement in linked_movements), Decimal("0")
    )
    return used / paid


def _movement_business_share(movement: Transaction) -> Decimal:
    if movement.business_classification is BusinessClassification.PERSONAL:
        return Decimal("0")
    share = business_proportionality_for(movement)
    return Decimal("1") if share is None else share


def _cuota_less_purchase_category(
    invoice: Invoice, line: InvoiceLine, *, devengo_date: date, operation: PinnedAuthorityOperation
) -> IvaCategory | None:
    """The exempt or 0 % category a received line without cuota is declared under, or ``None`` for no such line.

    The invoice's own category decides, as it does for every line without cuota,
    except for a line whose slot bears no rate tier: it is not subject to the
    tax, as the surcharges on an insurance receipt are, and is no exempt purchase.
    An invoice for a taxed domestic purchase can still carry an exempt line, and
    there the line's own rate slot says so. A reverse-charge invoice prints no
    IVA on a taxed line either, so its slot says nothing of an exemption.
    """
    declared = _declared_invoice_category(invoice, devengo_date=devengo_date, operation=operation)
    classification = classify_invoice_line_for_iva(
        iva_rate=line.iva_rate, invoice_kind=invoice.kind, on_date=devengo_date, operation=operation
    )
    if declared is None or classification is None:
        return None
    undeclared = purchases_undeclared_on_periodic_return(devengo_date, operation=operation)
    if declared in undeclared:
        return declared
    if _declares_reverse_charge(invoice, devengo_date=devengo_date, operation=operation):
        return None
    domestic = resolve_iva_deduction_catalogue(effective_date=devengo_date, authority=operation).declarations[
        _DOMESTIC_CATEGORY_PROJECTION
    ]
    if declared.value not in {token.strip() for token in domestic.split(",")}:
        return None
    return classification.category if classification.category in undeclared else None


def _cuota_less_purchase_observation(
    invoice: Invoice,
    line: InvoiceLine,
    line_index: int,
    *,
    category: IvaCategory,
    devengo_date: date,
    base_amount_eur: Decimal,
    business_share: Decimal,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerObservation:
    """Project an exempt or 0 % purchase line.

    An exempt line has no deduction identity. A 0 % one is a taxed purchase whose
    deduction is worth nothing, and the supplier's own invoice identifies it.
    """
    rate_kind = (
        iva_rate_kind(line.iva_rate, devengo_date, authority=operation)
        or resolve_iva_rate_kind_catalogue(effective_date=devengo_date, authority=operation).exempt_token
    )
    flow_direction = derive_flow_for_classification(
        category=category, invoice_direction=invoice.kind, effective_date=devengo_date, authority=operation
    )
    deduction = (
        _own_document_deduction(invoice, devengo_date=devengo_date, operation=operation)
        if admits_iva_deduction_classification(
            category=category, flow_direction=flow_direction, effective_date=devengo_date, authority=operation
        )
        else None
    )
    try:
        with validating_governed_facts(operation):
            return IvaLedgerObservation(
                ledger_id=f"invoice:{invoice.invoice_id}:{line_index}",
                transaction_date=devengo_date,
                category=category,
                rate_kind=rate_kind,
                flow_direction=flow_direction,
                deduction_fact_kind=None if deduction is None else deduction.deduction_fact_kind,
                deduction_provenance=None if deduction is None else deduction.deduction_provenance,
                base_amount=base_amount_eur,
                business_share=business_share,
                iva_amount=Decimal("0"),
                applied_rate=iva_rate_percentage(line.iva_rate, devengo_date, authority=operation),
                observation_role=IvaLedgerObservationRole.SETTLEMENT,
            )
    except (InvoiceValidationError, ValidationError) as exc:
        raise refusal_naming_invoice(invoice.invoice_id, exc, field=f"lines[{line_index}]") from exc


def _current_deduction_kind(
    invoice: Invoice, *, devengo_date: date, operation: PinnedAuthorityOperation
) -> IvaDeductionFactKind | None:
    """The current deduction the invoice's own category belongs to, or ``None`` when its document is not enough.

    A domestic purchase and an intra-community one are justified by the
    supplier's invoice (LIVA art. 97.Uno.1.º, 2.º and 4.º). An import is not.
    """
    if invoice.iva_category is None:
        return None
    catalogue = resolve_iva_deduction_catalogue(effective_date=devengo_date, authority=operation)
    for category_projection, kind_token in _CURRENT_KIND_BY_CATEGORY_PROJECTION:
        declared = catalogue.declarations[category_projection].split(",")
        if invoice.iva_category.value in {token.strip() for token in declared}:
            return IvaDeductionFactKind.from_registry(kind_token)
    return None


def _has_line_at_or_above(invoice: Invoice, threshold: Decimal) -> bool:
    """Return whether any cuota-bearing line's EUR base reaches ``threshold``, refusing an unrated line."""
    for line_index, line in enumerate(invoice.lines):
        if line.iva_amount <= Decimal("0"):
            continue
        base_amount_eur, _iva_amount_eur = line_eur_amounts_or_refuse(invoice, line_index, line)
        if base_amount_eur >= threshold:
            return True
    return False


def invoice_deduction_authority(
    invoice: Invoice,
    *,
    linked_movements: Sequence[Transaction],
    devengo_date: date,
    operation: PinnedAuthorityOperation,
) -> DeductionAuthority | None:
    """Return the deduction identity a received invoice is declared under, or ``None``.

    The linked movements' recorded classification wins when they carry one and
    agree on all of it. Otherwise a domestic or intra-community invoice whose
    every cuota line sits below the LIVA art. 108.Dos.5.º escaso-valor threshold
    is its own current deduction (LIVA art. 97.Uno, fact 0085). Anything else --
    a line that may be a bien de inversión, an import, linked movements that
    disagree -- has no identity, and the caller reports the invoice instead of
    inventing one.
    """
    if invoice.kind is not InvoiceKind.RECEIVED:
        return None
    classified = tuple(
        movement
        for movement in linked_movements
        if movement.deduction_fact_kind is not None and movement.deduction_provenance is not None
    )
    if classified:
        agreed = _agreed_classification(classified)
        if agreed is None or not _classification_fits_invoice(
            agreed, invoice, devengo_date=devengo_date, operation=operation
        ):
            return None
        return agreed
    own = _own_document_deduction(invoice, devengo_date=devengo_date, operation=operation)
    if own is None:
        return None
    threshold = bien_inversion_threshold(operation_date=devengo_date, operation=operation)
    return None if _has_line_at_or_above(invoice, threshold) else own


def _own_document_deduction(
    invoice: Invoice, *, devengo_date: date, operation: PinnedAuthorityOperation
) -> InvoiceEvidenceDeduction | None:
    """The current deduction the received invoice itself justifies, or ``None`` when its document is not enough."""
    kind = _current_deduction_kind(invoice, devengo_date=devengo_date, operation=operation)
    if kind is None:
        return None
    evidence_authority = purchase_document_deduction_authority(kind, effective_date=devengo_date, authority=operation)
    if evidence_authority is None:
        return None
    return InvoiceEvidenceDeduction(
        deduction_fact_kind=kind,
        deduction_provenance=IvaDeductionClassificationProvenance(
            authority=evidence_authority,
            source_locator=f"invoice:{invoice.invoice_id}",
            evidence_digest=invoice.invoice_id,
        ),
    )


def _classification_fits_invoice(
    authority: DeductionAuthority,
    invoice: Invoice,
    *,
    devengo_date: date,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Whether the paying movements' classification can stand as the deduction of every cuota line.

    The invoice owns the IVA figures and the movement only the payment, so the
    classification recorded on the movement is checked against the invoice's own
    lines, under the fact 0085 rule every observation enforces. A movement
    classified as, for example, an intra-community acquisition cannot ground a
    domestic purchase; the invoice then has no deduction identity and is
    reported, rather than built into a row the rule refuses.
    """
    for line_index, line in enumerate(invoice.lines):
        if line.iva_amount <= Decimal("0"):
            # A received line without cuota has no cuota for the classification to deduct.
            continue
        frame = _cuota_line_frame(invoice, line, devengo_date=devengo_date, operation=operation)
        if frame is None:
            continue
        category, rate_kind, flow_direction = frame
        base_amount_eur, iva_amount_eur = line_eur_amounts_or_refuse(invoice, line_index, line)
        try:
            validate_observation_deduction_authority(
                category=category,
                rate_kind=rate_kind,
                flow_direction=flow_direction,
                base_amount=base_amount_eur,
                iva_amount=iva_amount_eur,
                deduction_fact_kind=authority.deduction_fact_kind,
                deduction_provenance=authority.deduction_provenance,
                investment_asset_id=authority.investment_asset_id,
                rectifies_ledger_id=authority.rectifies_ledger_id,
                effective_date=devengo_date,
                authority=operation,
            )
        except (IvaValidationError, RegistryValidationError):
            return False
    return True


def _cuota_line_frame(
    invoice: Invoice,
    line: InvoiceLine,
    *,
    devengo_date: date,
    operation: PinnedAuthorityOperation,
) -> tuple[IvaCategory, IvaRateKind, IvaFlowDirection] | None:
    """The category, rate tier and flow a received cuota line is declared under, as the line builders read them.

    ``None`` where the builders declare the line nowhere, so no deduction is asked of it.
    """
    classification = classify_invoice_line_for_iva(
        iva_rate=line.iva_rate,
        invoice_kind=invoice.kind,
        on_date=devengo_date,
        operation=operation,
    )
    if classification is None or classification.rate_kind is None:
        return None
    if not _declares_reverse_charge(invoice, devengo_date=devengo_date, operation=operation):
        return classification.category, classification.rate_kind, classification.flow_direction
    category = _declared_invoice_category(invoice, devengo_date=devengo_date, operation=operation)
    if category is None or _invoice_category_counterparty_contradicted(
        invoice, category=category, devengo_date=devengo_date, operation=operation
    ):
        return None
    flow_direction = derive_flow_for_classification(
        category=category, invoice_direction=invoice.kind, effective_date=devengo_date, authority=operation
    )
    return category, classification.rate_kind, flow_direction


def _cuota_lines_by_rate(invoice: Invoice) -> dict[IvaRate, list[int]]:
    """The indices of the invoice's cuota-bearing lines, grouped by IVA rate in line order."""
    groups: dict[IvaRate, list[int]] = {}
    for index, line in enumerate(invoice.lines):
        if line.iva_amount > Decimal("0"):
            groups.setdefault(line.iva_rate, []).append(index)
    return groups


def _sole_recargo_line_index(invoice: Invoice) -> int | None:
    """The first cuota line when every cuota line sits at one rate, the casilla the recargo names."""
    groups = _cuota_lines_by_rate(invoice)
    if len(groups) != 1:
        return None
    (indices,) = groups.values()
    return indices[0]


def _issued_recargo_not_declarable(
    invoice: Invoice,
    *,
    devengo_date: date,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Whether an issued invoice's one-rate recargo cannot reach its casilla as recorded.

    The recargo base is the IVA base of the lines at that rate (LIVA art. 160),
    weighed at invoice level the way the invoice states it. A recargo over
    several rates is screened by the split instead.
    """
    recorded = invoice.recargo_amount
    sole_index = _sole_recargo_line_index(invoice)
    if invoice.kind is not InvoiceKind.ISSUED or recorded is None or sole_index is None:
        return False
    rate = invoice.lines[sole_index].iva_rate
    applied_rate = iva_rate_percentage(rate, devengo_date, authority=operation)
    if applied_rate is None:
        return False
    base = sum((invoice.lines[index].subtotal for index in _cuota_lines_by_rate(invoice)[rate]), Decimal("0"))
    finding = charged_recargo_finding(
        base=base,
        applied_rate=applied_rate,
        declared=recorded,
        devengo_date=devengo_date,
        operation=operation,
    )
    return finding is not None


def _recargo_parts_by_rate(
    invoice: Invoice,
    *,
    recorded: Decimal,
    devengo_date: date,
    operation: PinnedAuthorityOperation,
) -> dict[int, Decimal] | None:
    """Each rate's share of a recargo spread over several rates, keyed by that rate's first line.

    LIVA art. 161 pairs every IVA rate with one recargo rate, so each rate's
    share is its base times that published rate. The shares stand only when
    they add up to the recorded recargo: otherwise the invoice records no
    figure that says how its recargo divides, and ``None`` keeps a share from
    being guessed into the wrong casilla.
    """
    parts: dict[int, Decimal] = {}
    for rate, indices in _cuota_lines_by_rate(invoice).items():
        applied_rate = iva_rate_percentage(rate, devengo_date, authority=operation)
        if applied_rate is None:
            return None
        record = recargo_rate_record_for_applied_rate(applied_rate, devengo_date, operation=operation)
        if record is None:
            return None
        base = sum((invoice.lines[index].subtotal for index in indices), Decimal("0"))
        parts[indices[0]] = round_to_cents(base * record.recargo_rate)
    if not parts or sum(parts.values(), Decimal("0")) != round_to_cents(recorded):
        return None
    return parts


def recargo_eur_by_line_index(
    invoice: Invoice,
    *,
    devengo_date: date,
    operation: PinnedAuthorityOperation,
) -> dict[int, Decimal] | None:
    """The recargo each line declares, in EUR, or ``None`` when no rate can be named for it.

    The recargo is recorded once on the invoice while the Modelo 303 recargo
    casillas are per IVA rate. Over one rate the recorded figure lands on that
    rate's first line as it stands. Over several, each rate's art. 161 share
    lands on that rate's first line, and the EUR figures are apportioned from
    the invoice's own EUR recargo so they add up to it exactly. An invoice with
    no recargo declares none on any line.
    """
    recorded = invoice.recargo_amount
    if recorded is None or recorded == Decimal("0"):
        return {}
    recargo_eur = invoice.recargo_amount_eur or Decimal("0")
    sole_index = _sole_recargo_line_index(invoice)
    if sole_index is not None:
        return {sole_index: recargo_eur}
    parts = _recargo_parts_by_rate(invoice, recorded=recorded, devengo_date=devengo_date, operation=operation)
    if parts is None:
        return None
    indices = list(parts)
    eur_parts = {index: round_to_cents(recargo_eur * parts[index] / recorded) for index in indices[:-1]}
    eur_parts[indices[-1]] = recargo_eur - sum(eur_parts.values(), Decimal("0"))
    return eur_parts


def out_of_window_summary_diagnostics(
    summary: OutOfWindowTransactionSummary | None,
    *,
    source_kind: str,
    resolver_id: str,
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Return the source diagnostics describing transactions outside the filing window, or none without a summary."""
    if summary is None:
        return ()
    return (
        out_of_window_summary_source_diagnostic(
            source_kind=source_kind,
            resolver_id=resolver_id,
            count=summary.count,
            min_filing_date=summary.min_filing_date,
            max_filing_date=summary.max_filing_date,
        ),
    )
