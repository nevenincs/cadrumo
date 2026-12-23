"""Document rules outside the invoice figures, each answering with a stable finding code.

A rule answers with an :class:`InvoiceRuleFinding` rather than raising, and
:func:`invoice_rule_refusal` turns that finding into the refusal the invoice
model raises. The arithmetic rules answer the same way from
:mod:`cadrumo.domain.invoices.figures`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Final

from pydantic import ValidationError

from ...core.type_adapters import OBJECT_TUPLE_ADAPTER
from .errors import InvoiceValidationError

#: The catalogue root under which each document rule's finding is worded, one key per finding code.
INVOICE_RULE_FINDING_WORDS_ROOT: Final = "application.invoices.figures_preview.rule_finding"


class InvoiceRuleFindingCode(StrEnum):
    """Stable, closed names of what a rule outside the figures found on one invoice document."""

    SERIES_REQUIRED_FOR_RECTIFICATIVA = "series_required_for_rectificativa"
    RECTIFIED_INVOICE_REQUIRED = "rectified_invoice_required"
    RECTIFIED_INVOICE_NOT_ALLOWED = "rectified_invoice_not_allowed"
    RECTIFICATION_FACT_NOT_ALLOWED = "rectification_fact_not_allowed"
    DOCUMENT_RECEIVED_ON_ONLY_ON_RECEIVED = "document_received_on_only_on_received"
    DOCUMENT_RECEIVED_BEFORE_ISSUED = "document_received_before_issued"
    RECTIFICATION_ELECTION_SIDE_MISMATCH = "rectification_election_side_mismatch"
    RECTIFICATION_ELECTION_DIRECTION_MISMATCH = "rectification_election_direction_mismatch"
    RECTIFICATION_REGULARISATION_PERIOD_WITHOUT_ELECTION = "rectification_regularisation_period_without_election"
    RECTIFICATION_ART_80_TRES_ATTESTATION_NOT_ALLOWED = "rectification_art_80_tres_attestation_not_allowed"
    RECTIFICATION_ELECTED_PERIOD_OUTSIDE_WINDOW = "rectification_elected_period_outside_window"
    SIMPLIFICADA_NOT_FOR_INTRA_COMMUNITY = "simplificada_not_for_intra_community"
    COUNTERPARTY_TAX_ID_REQUIRED = "counterparty_tax_id_required"
    COUNTERPARTY_TAX_ID_REQUIRED_BY_CATEGORY = "counterparty_tax_id_required_by_category"
    COUNTERPARTY_TAX_ID_INVALID = "counterparty_tax_id_invalid"
    COUNTERPARTY_COUNTRY_INVALID = "counterparty_country_invalid"
    COUNTERPARTY_NAME_BLANK = "counterparty_name_blank"
    COUNTERPARTY_NAME_TOO_LONG = "counterparty_name_too_long"
    INVOICE_NUMBER_BLANK = "invoice_number_blank"
    CURRENCY_INVALID = "currency_invalid"
    INVOICE_CLASS_UNDECLARED = "invoice_class_undeclared"
    IVA_CATEGORY_UNDECLARED = "iva_category_undeclared"
    RECTIFICATION_VALUE_UNDECLARED = "rectification_value_undeclared"
    INTRA_COMMUNITY_SPANISH_IDENTIFICATION = "intra_community_spanish_identification"
    OPERATION_TYPE_REQUIRED = "operation_type_required"
    M349_CLAVE_CATEGORY_MISMATCH = "m349_clave_category_mismatch"
    M349_CLAVE_WITHOUT_ANOTHER_MEMBER_STATE = "m349_clave_without_another_member_state"
    M349_SERVICE_CLAVE_GOODS_ONLY_IDENTIFICATION = "m349_service_clave_goods_only_identification"
    OPERATION_DATE_ROLE_MISMATCH = "operation_date_role_mismatch"
    ADVANCE_PAYMENT_NOT_FULLY_COLLECTED = "advance_payment_not_fully_collected"
    LEASE_ONLY_ON_ISSUED = "lease_only_on_issued"
    LEASE_SITUATION_UNDECLARED = "lease_situation_undeclared"
    LEASE_REFERENCE_NOT_ALLOWED = "lease_reference_not_allowed"
    LEASE_REFERENCE_TOO_LONG = "lease_reference_too_long"
    LINE_DESCRIPTION_BLANK = "line_description_blank"
    LINE_DESCRIPTION_TOO_LONG = "line_description_too_long"
    LINE_OSS_RATE_KIND_REFUSED = "line_oss_rate_kind_refused"
    OTHER_INVOICE_RULE = "other_invoice_rule"


@dataclass(frozen=True, slots=True)
class InvoiceRuleFinding:
    """One document rule's answer. It always refuses, and names the fields it concerns."""

    code: InvoiceRuleFindingCode
    message: str
    fields: tuple[str, ...]
    values: Mapping[str, Decimal | str] = field(default_factory=dict[str, Decimal | str])


def rule_finding_words_key(code: InvoiceRuleFindingCode) -> str:
    """The catalogue key of the sentence that words the finding ``code``."""
    return f"{INVOICE_RULE_FINDING_WORDS_ROOT}.{code.value}"


def invoice_rule_refusal(finding: InvoiceRuleFinding, *, carried: tuple[str, ...] = ()) -> InvoiceValidationError:
    """Return the refusal a validator raises for ``finding``, carrying its stable code and the key of its words.

    ``carried`` names the public values of the finding its words are filled from; no other value
    enters the refusal, since a finding may hold a document's own text.
    """
    return InvoiceValidationError(
        finding.message,
        context={
            "rule_finding_code": finding.code.value,
            "fields": finding.fields,
            **{name: str(finding.values[name]) for name in carried},
        },
        translated_message=rule_finding_words_key(finding.code),
    )


def undeclared_vocabulary_finding(field_name: str, accepted: Iterable[object], message: str) -> InvoiceRuleFinding:
    """Name a stated classification value the registry does not declare, its field and the values it accepts."""
    return InvoiceRuleFinding(
        InvoiceRuleFindingCode.INVOICE_CLASS_UNDECLARED
        if field_name == "invoice_class"
        else InvoiceRuleFindingCode.RECTIFICATION_VALUE_UNDECLARED,
        message,
        (field_name,),
        values={"field": field_name, "accepted": ", ".join(str(token) for token in accepted)},
    )


def undeclared_vocabulary_refusal(finding: InvoiceRuleFinding) -> InvoiceValidationError:
    """Return the refusal of an undeclared classification value, carrying its field and the accepted values."""
    return invoice_rule_refusal(finding, carried=("field", "accepted"))


def raise_first_rule_finding(findings: Iterable[InvoiceRuleFinding | None]) -> None:
    """Raise the refusal of the first present rule finding, in the order given."""
    for finding in findings:
        if finding is not None:
            raise invoice_rule_refusal(finding)


def refusal_causes(error: ValidationError | InvoiceValidationError) -> tuple[tuple[object, ...], tuple[str, ...]]:
    """The refusals behind ``error`` in the order validation met them, and the fields it located them at.

    A validator's refusal crosses the record's validation as the cause of the
    rule that failed, located at that rule's field; a refusal raised outside a
    record is its own cause and is located nowhere.
    """
    if isinstance(error, ValidationError):
        details = error.errors()
        return (
            tuple(getattr(detail.get("ctx", {}).get("error"), "__cause__", None) for detail in details),
            tuple(str(detail["loc"][-1]) for detail in details if detail["loc"]),
        )
    return (error,), ()


def stated_refusal_fields(cause: object) -> tuple[str, ...]:
    """The fields an invoice refusal states it concerns; none for any other cause."""
    if not isinstance(cause, InvoiceValidationError) or cause.context is None:
        return ()
    return tuple(str(name) for name in OBJECT_TUPLE_ADAPTER.validate_python(cause.context.get("fields", ())))


def refusal_fields(error: ValidationError | InvoiceValidationError) -> tuple[str, ...]:
    """The fields a refusal concerns: those the first refusal behind it states, else where validation located it."""
    causes, located = refusal_causes(error)
    for cause in causes:
        stated = stated_refusal_fields(cause)
        if stated:
            return stated
    return located


def invoice_class_rule_findings(
    *,
    rectificativa: bool,
    simplificada: bool,
    issued: bool | None,
    series: str | None,
    rectifies_invoice_number: str | None,
    intra_community_supply: bool,
    tax_id_missing: bool,
    category_mandates_tax_id: bool,
    counterparty_operation: CounterpartyTaxIdOperation,
    category_value: str = "",
) -> tuple[InvoiceRuleFinding, ...]:
    """Answer the RD 1619/2012 art. 6.1 class axis, in the order the rules are refused.

    ``issued`` is ``None`` while a draft has no kind yet: whether the simplificada
    relief applies is then unknown, so the rule that needs it stays unasked.
    """
    findings = (
        _series_required_finding(rectificativa=rectificativa, series=series),
        _rectified_invoice_required_finding(
            rectificativa=rectificativa, rectifies_invoice_number=rectifies_invoice_number
        ),
        _rectified_invoice_not_allowed_finding(
            rectificativa=rectificativa, rectifies_invoice_number=rectifies_invoice_number
        ),
        _simplificada_intra_community_finding(simplificada=simplificada, intra_community_supply=intra_community_supply),
        _tax_id_required_finding(
            tax_id_missing=tax_id_missing,
            issued=issued,
            simplificada=simplificada,
            intra_community_supply=intra_community_supply,
            operation=counterparty_operation,
        ),
        _tax_id_required_by_category_finding(
            tax_id_missing=tax_id_missing
            and simplificada
            and not (issued is False and _received_tax_id_requirement(counterparty_operation) is None),
            category_mandates_tax_id=category_mandates_tax_id,
            category_value=category_value,
        ),
    )
    return tuple(finding for finding in findings if finding is not None)


def _series_required_finding(*, rectificativa: bool, series: str | None) -> InvoiceRuleFinding | None:
    if rectificativa and series in (None, ""):
        return InvoiceRuleFinding(
            InvoiceRuleFindingCode.SERIES_REQUIRED_FOR_RECTIFICATIVA,
            "a factura rectificativa must be issued in a specific series (RD 1619/2012 art. 6.1.a.2.º)",
            ("series",),
        )
    return None


def _rectified_invoice_required_finding(
    *, rectificativa: bool, rectifies_invoice_number: str | None
) -> InvoiceRuleFinding | None:
    if rectificativa and rectifies_invoice_number in (None, ""):
        return InvoiceRuleFinding(
            InvoiceRuleFindingCode.RECTIFIED_INVOICE_REQUIRED,
            "a factura rectificativa must name the invoice it rectifies (LIVA art. 89)",
            ("rectifies_invoice_number",),
        )
    return None


def _rectified_invoice_not_allowed_finding(
    *, rectificativa: bool, rectifies_invoice_number: str | None
) -> InvoiceRuleFinding | None:
    if not rectificativa and rectifies_invoice_number is not None:
        return InvoiceRuleFinding(
            InvoiceRuleFindingCode.RECTIFIED_INVOICE_NOT_ALLOWED,
            "rectifies_invoice_number only applies to a factura rectificativa",
            ("rectifies_invoice_number", "invoice_class"),
        )
    return None


def _simplificada_intra_community_finding(
    *, simplificada: bool, intra_community_supply: bool
) -> InvoiceRuleFinding | None:
    if simplificada and intra_community_supply:
        return InvoiceRuleFinding(
            InvoiceRuleFindingCode.SIMPLIFICADA_NOT_FOR_INTRA_COMMUNITY,
            "a factura simplificada must not be issued for an entrega intracomunitaria exenta "
            "(RD 1619/2012 art. 4.4.a); issue an ordinaria or rectificativa instead",
            ("invoice_class", "iva_category"),
        )
    return None


@dataclass(frozen=True, slots=True)
class CounterpartyTaxIdOperation:
    """What the registry answers about a document that decides whether its counterparty's tax id is printed.

    ``foreign_counterparty`` is a stated country other than Spain;
    ``outside_spanish_iva`` is a not-subject category whose every line is
    NOT_SUBJECT; ``recipient_self_assesses`` is a category under which the
    recipient, not the supplier, accounts for the IVA (an inversión del sujeto
    pasivo, or an import assessed at customs).
    """

    foreign_counterparty: bool
    outside_spanish_iva: bool
    recipient_self_assesses: bool


def _tax_id_required_finding(
    *,
    tax_id_missing: bool,
    issued: bool | None,
    simplificada: bool,
    intra_community_supply: bool,
    operation: CounterpartyTaxIdOperation,
) -> InvoiceRuleFinding | None:
    if not tax_id_missing or issued is None or (simplificada and issued):
        return None
    reason = (
        _issued_tax_id_requirement(intra_community_supply=intra_community_supply, operation=operation)
        if issued
        else _received_tax_id_requirement(operation)
    )
    if reason is None:
        return None
    return InvoiceRuleFinding(InvoiceRuleFindingCode.COUNTERPARTY_TAX_ID_REQUIRED, reason, ("counterparty_tax_id",))


def _received_tax_id_requirement(operation: CounterpartyTaxIdOperation) -> str | None:
    """Why the issuer's tax id must be printed, or ``None`` when Spanish invoicing rules do not ask for it.

    RD 1619/2012 art. 2.3.b).a') leaves an operation located in Spain to the
    supplier's own rules when the supplier is not established there and the
    recipient is the sujeto pasivo; an operation outside Spanish IVA, or an
    import assessed at customs, is not invoiced under them either.
    """
    if operation.foreign_counterparty and (operation.recipient_self_assesses or operation.outside_spanish_iva):
        return None
    return (
        "counterparty_tax_id is required on a RECEIVED invoice: it names the issuer, whose NIF the invoice "
        "states (RD 1619/2012 art. 6.1.d); only a supplier outside Spain whose operation the recipient "
        "self-assesses, an import, or an operation outside Spanish IVA may print none"
    )


def _issued_tax_id_requirement(*, intra_community_supply: bool, operation: CounterpartyTaxIdOperation) -> str | None:
    """Which RD 1619/2012 art. 6.1.d case requires the recipient's tax id, or ``None`` when none applies."""
    if intra_community_supply:
        return "counterparty_tax_id is required on an exempt intra-community supply (RD 1619/2012 art. 6.1.d.1.º)"
    if operation.recipient_self_assesses:
        return (
            "counterparty_tax_id is required when the recipient is the sujeto pasivo of the operation "
            "(RD 1619/2012 art. 6.1.d.2.º)"
        )
    if operation.foreign_counterparty and operation.outside_spanish_iva:
        return None
    return (
        "counterparty_tax_id is required on an operation located in Spain by an issuer established there "
        "(RD 1619/2012 art. 6.1.d.3.º), unless the invoice is a simplified ISSUED one"
    )


def _tax_id_required_by_category_finding(
    *, tax_id_missing: bool, category_mandates_tax_id: bool, category_value: str
) -> InvoiceRuleFinding | None:
    if tax_id_missing and category_mandates_tax_id:
        return InvoiceRuleFinding(
            InvoiceRuleFindingCode.COUNTERPARTY_TAX_ID_REQUIRED_BY_CATEGORY,
            "counterparty_tax_id is required on a factura simplificada whose iva_category is "
            f"{category_value!r} (RD 1619/2012 art. 6.1.d)",
            ("counterparty_tax_id", "iva_category"),
        )
    return None


def operation_date_role_finding(*, date_stated: bool, role_stated: bool) -> InvoiceRuleFinding | None:
    """An operation date and its LIVA art. 75 role travel together."""
    if date_stated != role_stated:
        return InvoiceRuleFinding(
            InvoiceRuleFindingCode.OPERATION_DATE_ROLE_MISMATCH,
            "operation_date and operation_date_role must be set together",
            ("operation_date",),
        )
    return None


def advance_payment_collection_finding(*, advance_role: bool, fully_collected: bool) -> InvoiceRuleFinding | None:
    """A pago anticipado invoice states one collected amount, so it must be collected in full.

    LIVA art. 75.Dos devengues an advance "por los importes efectivamente
    percibidos". One invoice carries one devengo date, so an advance role on an
    invoice whose price is only partly collected would place the whole base in
    the advance's period at the rate then in force (art. 90.Dos), while the
    remainder devengues at the later entrega or prestación (art. 75.Uno).
    """
    if advance_role and not fully_collected:
        return InvoiceRuleFinding(
            InvoiceRuleFindingCode.ADVANCE_PAYMENT_NOT_FULLY_COLLECTED,
            "a pago anticipado devengues only for the amount collected (LIVA art. 75.Dos); record the "
            "advance as its own invoice, or mark this one PAID if the advance covers the whole price",
            ("operation_date_role", "payment_status"),
        )
    return None


def rectification_fact_rule_findings(
    *,
    rectificativa: bool,
    issued: bool | None,
    stated_facts: tuple[str, ...],
    issued_at: date | None,
    document_received_on: date | None,
) -> tuple[InvoiceRuleFinding, ...]:
    """Answer the coherence of the rectification facts, in the order the rules are refused.

    ``stated_facts`` names the rectification fields this invoice actually
    carries, in the order they are declared on the record, so a refusal can
    name the first one rather than the family. A rectificativa that states
    none of them is NOT refused here: the document's facts are supplied over
    time and the declaration refuses later, naming what is missing.

    ``issued`` is ``None`` while a draft has no kind yet, which leaves the
    reception-date rule unasked for the same reason the simplificada relief
    stays unasked above: on a received invoice the date is the fact a period
    rule consumes, on an issued one it names nothing at all.
    """
    findings = (
        _rectification_fact_not_allowed_finding(rectificativa=rectificativa, stated_facts=stated_facts),
        _document_received_on_kind_finding(issued=issued, document_received_on=document_received_on),
        _document_received_before_issued_finding(issued_at=issued_at, document_received_on=document_received_on),
    )
    return tuple(finding for finding in findings if finding is not None)


def _rectification_fact_not_allowed_finding(
    *, rectificativa: bool, stated_facts: tuple[str, ...]
) -> InvoiceRuleFinding | None:
    if rectificativa or not stated_facts:
        return None
    return InvoiceRuleFinding(
        InvoiceRuleFindingCode.RECTIFICATION_FACT_NOT_ALLOWED,
        f"{stated_facts[0]} only applies to a factura rectificativa",
        (stated_facts[0], "invoice_class"),
        {"rectification_fact": stated_facts[0]},
    )


def _document_received_on_kind_finding(
    *, issued: bool | None, document_received_on: date | None
) -> InvoiceRuleFinding | None:
    if document_received_on is None or issued is not True:
        return None
    return InvoiceRuleFinding(
        InvoiceRuleFindingCode.DOCUMENT_RECEIVED_ON_ONLY_ON_RECEIVED,
        "document_received_on records when the recipient received the rectificativa, so it only applies to a "
        "received invoice",
        ("document_received_on", "kind"),
    )


def _document_received_before_issued_finding(
    *, issued_at: date | None, document_received_on: date | None
) -> InvoiceRuleFinding | None:
    if document_received_on is None or issued_at is None or document_received_on >= issued_at:
        return None
    return InvoiceRuleFinding(
        InvoiceRuleFindingCode.DOCUMENT_RECEIVED_BEFORE_ISSUED,
        "a rectificativa cannot be received before it was issued",
        ("document_received_on", "issued_at"),
        {"document_received_on": document_received_on.isoformat(), "issued_at": issued_at.isoformat()},
    )


@dataclass(frozen=True, slots=True)
class RectificationElectionState:
    """What one rectificativa states about the elections, as plain answers.

    Every field is an answer the caller already resolved, so this module stays
    a leaf: the registry decides which token means a minoración, which cause is
    art. 80.Tres and how long each window runs, and hands the outcomes here.
    ``None`` on a direction or cause flag is "not stated yet", which leaves the
    rules that need it unasked rather than refusing a half-recorded document.
    """

    #: The election fields the record carries, in declaration order, grouped by
    #: the side and the direction whose question they answer, so a refusal
    #: names the first offending field rather than the family. One field
    #: appears in both a side group and a direction group.
    stated_issuer_fields: tuple[str, ...] = ()
    stated_recipient_fields: tuple[str, ...] = ()
    stated_increase_fields: tuple[str, ...] = ()
    stated_reduction_fields: tuple[str, ...] = ()
    #: ``None`` while the record states no direction.
    minoracion: bool | None = None
    #: ``None`` while the record states no cause.
    art_80_tres: bool | None = None
    attestation_stated: bool = False
    minoracion_election_stated: bool = False
    regularisation_period_stated: bool = False
    #: The first elected period field whose own legal window excludes it, when
    #: any. The window durations are the registry's, resolved by the caller.
    period_outside_window: str | None = None


def rectification_election_rule_findings(
    *,
    issued: bool | None,
    state: RectificationElectionState,
) -> tuple[InvoiceRuleFinding, ...]:
    """Answer the coherence of the recorded elections, in the order the rules are refused.

    An election belongs to one side and one direction: LIVA art. 89.Cinco gives
    the issuer its two, art. 114.Dos.1.º gives the recipient one, and each
    answers a question the other direction does not ask. Recording one against
    the wrong side or direction asserts a choice the law never offered, so it
    is refused here rather than ignored at declaration.

    ``issued`` is ``None`` while a draft has no kind yet, which leaves the side
    rules unasked for the reason the reception-date rule above states.

    Core types: :class:`RectificationElectionState`.
    """
    findings = (
        _election_side_finding(issued=issued, state=state),
        _election_direction_finding(state=state),
        _regularisation_period_without_election_finding(state=state),
        _art_80_tres_attestation_finding(state=state),
        _elected_period_window_finding(state=state),
    )
    return tuple(finding for finding in findings if finding is not None)


def _election_side_finding(*, issued: bool | None, state: RectificationElectionState) -> InvoiceRuleFinding | None:
    if issued is None:
        return None
    wrong_side = state.stated_recipient_fields if issued else state.stated_issuer_fields
    if not wrong_side:
        return None
    side = "an issued" if issued else "a received"
    return InvoiceRuleFinding(
        InvoiceRuleFindingCode.RECTIFICATION_ELECTION_SIDE_MISMATCH,
        f"{wrong_side[0]} records a choice the law gives the other party, so it does not apply to {side} invoice",
        (wrong_side[0], "kind"),
        {"rectification_fact": wrong_side[0]},
    )


def _election_direction_finding(*, state: RectificationElectionState) -> InvoiceRuleFinding | None:
    if state.minoracion is None:
        return None
    stated = state.stated_increase_fields if state.minoracion else state.stated_reduction_fields
    if not stated:
        return None
    direction = "a minoración" if state.minoracion else "an aumento"
    return InvoiceRuleFinding(
        InvoiceRuleFindingCode.RECTIFICATION_ELECTION_DIRECTION_MISMATCH,
        f"{stated[0]} records a choice the law gives the other direction, so it does not apply to {direction}",
        (stated[0], "rectification_direction"),
        {"rectification_fact": stated[0]},
    )


def _regularisation_period_without_election_finding(*, state: RectificationElectionState) -> InvoiceRuleFinding | None:
    if not state.regularisation_period_stated or state.minoracion_election_stated:
        return None
    return InvoiceRuleFinding(
        InvoiceRuleFindingCode.RECTIFICATION_REGULARISATION_PERIOD_WITHOUT_ELECTION,
        "issuer_minoracion_regularisation_period is the period LIVA art. 89.Cinco letter b) regularises in, so it "
        "needs that election recorded beside it",
        ("issuer_minoracion_regularisation_period", "issuer_minoracion_election"),
    )


def _art_80_tres_attestation_finding(*, state: RectificationElectionState) -> InvoiceRuleFinding | None:
    if not state.attestation_stated or state.art_80_tres is not False:
        return None
    return InvoiceRuleFinding(
        InvoiceRuleFindingCode.RECTIFICATION_ART_80_TRES_ATTESTATION_NOT_ALLOWED,
        "art_80_tres_obligations_attested attests the RIVA art. 24 obligations of a LIVA art. 80.Tres "
        "rectification, so it only applies on that cause",
        ("art_80_tres_obligations_attested", "rectification_cause"),
    )


def _elected_period_window_finding(*, state: RectificationElectionState) -> InvoiceRuleFinding | None:
    if state.period_outside_window is None:
        return None
    return InvoiceRuleFinding(
        InvoiceRuleFindingCode.RECTIFICATION_ELECTED_PERIOD_OUTSIDE_WINDOW,
        f"{state.period_outside_window} falls outside the window the law allows the chosen route",
        (state.period_outside_window,),
        {"rectification_fact": state.period_outside_window},
    )


def lease_kind_finding(*, lease_stated: bool, issued: bool) -> InvoiceRuleFinding | None:
    """The lessor records a business-premises lease, so only an issued invoice carries one."""
    if lease_stated and not issued:
        return InvoiceRuleFinding(
            InvoiceRuleFindingCode.LEASE_ONLY_ON_ISSUED,
            "a business-premises lease only applies to an issued invoice",
            ("business_premises_lease", "kind"),
        )
    return None


__all__ = [
    "INVOICE_RULE_FINDING_WORDS_ROOT",
    "CounterpartyTaxIdOperation",
    "InvoiceRuleFinding",
    "InvoiceRuleFindingCode",
    "RectificationElectionState",
    "invoice_class_rule_findings",
    "invoice_rule_refusal",
    "lease_kind_finding",
    "operation_date_role_finding",
    "raise_first_rule_finding",
    "rectification_election_rule_findings",
    "rectification_fact_rule_findings",
    "refusal_causes",
    "refusal_fields",
    "rule_finding_words_key",
    "stated_refusal_fields",
]
