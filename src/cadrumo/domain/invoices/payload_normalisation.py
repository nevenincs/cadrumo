"""Deserialisation-boundary coercion for raw invoice payloads.

:class:`~domain.invoices.models.Invoice` is strict and frozen, so a payload arriving
from storage or a CLI boundary carries plain strings where the model declares
enums, and untrimmed text where it declares canonical values. These helpers are
the one place that gap is closed, before pydantic sees the mapping.

They are declared as rules rather than as one branch per field. Each field
differed only in its key, its target type, its refusal wording, its casing and
whether a blank means absence -- so as straight-line code the differences that
matter were the easiest thing to miss, and the shared shape was invisible.

The blank-handling axis is the load-bearing one. A field that is
``absent_when_blank`` treats the empty string as the same absence a missing key
is: an empty string is not a Member State, an IVA category or an OSS regime, and
must not become one. A field without it is required, so a blank is a value its
enum rejects, which is the refusal the caller wants.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from functools import cache
from typing import Final, NamedTuple

from ...core.aggregation import IntracomOperationType, TravelAgencyMediationType
from ...core.registry_token import RegistryToken
from ..calculations.registry.errors import RegistryValidationError
from ..calculations.registry.eu_member_state_catalogue import require_eu_member_state
from ..calculations.registry.governed_fact_boundary import GovernedValidationMemo
from ..calculations.registry.governed_fact_scope import GovernedFactSource
from ..calculations.registry.invoice_legal_classification import resolve_invoice_legal_classification_catalogue
from ..calculations.registry.iva_category_catalogue import require_iva_category
from ..calculations.registry.travel_agency_mediation import require_travel_agency_mediation
from ..iva.classification import TransactionKind
from ..iva.oss import OssIossRegime, require_oss_ioss_regime
from ..iva.schema import EUMemberState, InvoiceKind, IvaCategory
from .enums import (
    InvoiceClass,
    InvoiceLegalMention,
    InvoiceOperationDateRole,
    IssuerIncreaseElection,
    IssuerMinoracionElection,
    PaymentStatus,
    RectificationCause,
    RectificationDirection,
    RectificationMethod,
    require_invoice_class,
    require_invoice_operation_date_role,
    require_issuer_increase_election,
    require_issuer_minoracion_election,
    require_rectification_cause,
    require_rectification_direction,
    require_rectification_method,
    resolve_invoice_legal_mention,
)
from .errors import InvoiceValidationError
from .rule_findings import undeclared_vocabulary_finding, undeclared_vocabulary_refusal
from .validation_pass import answer_once, answer_once_per_edition

__all__ = [
    "LEGAL_MENTION_FACTS",
    "canonical_invoice_number",
    "normalise_invoice_enum_fields",
    "normalise_invoice_enum_fields_structural",
    "normalise_invoice_string_fields",
    "validate_invoice_enum_fields",
]


class _EnumFieldRule(NamedTuple):
    """How one raw payload string becomes its typed enum member."""

    field: str
    enum: type[str]
    message: str
    absent_when_blank: bool = False
    normalise: Callable[[str], str] | None = None


class _StringFieldRule(NamedTuple):
    """How one raw payload string is canonicalised before the model sees it."""

    field: str
    uppercase: bool = False
    absent_when_blank: bool = False


def _normalise_eu_member_state(value: str) -> str:
    """Return the canonical lower-case member-state code from raw input."""
    return value.strip().lower()


def _normalise_intracom_operation_type(value: str) -> str:
    """Return the canonical upper-case intracom operation code from raw input."""
    return value.strip().upper()


#: The governed fact the legal-mention declarations resolve.
LEGAL_MENTION_FACTS: Final[tuple[str, ...]] = ("iva-regime-legend-catalogue",)

#: The governed fact the travel-agency mediation vocabulary resolves.
_TRAVEL_AGENCY_MEDIATION_FACTS: Final[tuple[str, ...]] = ("travel-agency-mediation-catalogue",)

_ENUM_FIELD_RULES: Final[tuple[_EnumFieldRule, ...]] = (
    _EnumFieldRule("kind", InvoiceKind, "kind must be an InvoiceKind"),
    _EnumFieldRule("payment_status", PaymentStatus, "payment_status must be a PaymentStatus"),
    _EnumFieldRule("invoice_class", InvoiceClass, "invoice_class must be an InvoiceClass"),
    _EnumFieldRule(
        "operation_date_role",
        InvoiceOperationDateRole,
        "operation_date_role must be an InvoiceOperationDateRole",
        absent_when_blank=True,
        normalise=str.strip,
    ),
    _EnumFieldRule(
        "counterparty_identification_state",
        EUMemberState,
        "counterparty_identification_state must be an EUMemberState",
        absent_when_blank=True,
        normalise=_normalise_eu_member_state,
    ),
    _EnumFieldRule(
        "dispatch_member_state",
        EUMemberState,
        "dispatch_member_state must be an EUMemberState",
        absent_when_blank=True,
        normalise=_normalise_eu_member_state,
    ),
    _EnumFieldRule(
        "iva_category",
        IvaCategory,
        "iva_category must be an IvaCategory",
        absent_when_blank=True,
        normalise=str.strip,
    ),
    _EnumFieldRule(
        "operation_type",
        IntracomOperationType,
        "operation_type must be an IntracomOperationType",
        absent_when_blank=True,
        normalise=_normalise_intracom_operation_type,
    ),
    _EnumFieldRule(
        "oss_ioss_regime",
        OssIossRegime,
        "oss_ioss_regime must be an OssIossRegime",
        absent_when_blank=True,
        normalise=str.strip,
    ),
    _EnumFieldRule(
        "oss_transaction_kind",
        TransactionKind,
        "oss_transaction_kind must be a TransactionKind",
        absent_when_blank=True,
        normalise=str.strip,
    ),
    _EnumFieldRule(
        "rectification_method",
        RectificationMethod,
        "rectification_method must be a RectificationMethod",
        absent_when_blank=True,
        normalise=str.strip,
    ),
    _EnumFieldRule(
        "rectification_cause",
        RectificationCause,
        "rectification_cause must be a RectificationCause",
        absent_when_blank=True,
        normalise=str.strip,
    ),
    _EnumFieldRule(
        "rectification_direction",
        RectificationDirection,
        "rectification_direction must be a RectificationDirection",
        absent_when_blank=True,
        normalise=str.strip,
    ),
    _EnumFieldRule(
        "issuer_increase_election",
        IssuerIncreaseElection,
        "issuer_increase_election must be an IssuerIncreaseElection",
        absent_when_blank=True,
        normalise=str.strip,
    ),
    _EnumFieldRule(
        "issuer_minoracion_election",
        IssuerMinoracionElection,
        "issuer_minoracion_election must be an IssuerMinoracionElection",
        absent_when_blank=True,
        normalise=str.strip,
    ),
)

_ENUM_RULE_BY_FIELD: Final[Mapping[str, _EnumFieldRule]] = {rule.field: rule for rule in _ENUM_FIELD_RULES}

_STRING_FIELD_RULES: Final[tuple[_StringFieldRule, ...]] = (
    _StringFieldRule("bucket_id", absent_when_blank=True),
    _StringFieldRule("invoice_number", uppercase=True),
    _StringFieldRule("counterparty_name"),
    _StringFieldRule("notes"),
    _StringFieldRule("series", absent_when_blank=True),
    _StringFieldRule("issuer_address", absent_when_blank=True),
    _StringFieldRule("recipient_address", absent_when_blank=True),
    _StringFieldRule("exemption_reference", absent_when_blank=True),
    _StringFieldRule("rectifies_invoice_number", uppercase=True, absent_when_blank=True),
    _StringFieldRule("referencia_catastral", uppercase=True, absent_when_blank=True),
)


def _coerce_enum_field_structural(payload: dict[str, object], rule: _EnumFieldRule) -> None:
    """Coerce one enum-typed payload field structurally without reading governed facts."""
    raw = payload.get(rule.field)
    if not isinstance(raw, str):
        return
    text = rule.normalise(raw) if rule.normalise is not None else raw
    if rule.absent_when_blank and not text:
        payload[rule.field] = None
        return
    try:
        enum_cls = rule.enum
        if issubclass(enum_cls, RegistryToken):
            if not text:
                raise InvoiceValidationError(rule.message)
            payload[rule.field] = enum_cls.from_registry(text)
            return
        payload[rule.field] = enum_cls(text)
    except (TypeError, ValueError) as exc:
        raise InvoiceValidationError(rule.message, context={"field": rule.field}) from exc


def _resolve_enum_texts(
    stated: tuple[tuple[str, str], ...],
    *,
    effective_date: date | None,
    authority: GovernedFactSource,
) -> tuple[tuple[str, object], ...]:
    """Resolve every stated ``(field, text)`` in rule order, refusing the first its vocabulary omits."""
    resolved: list[tuple[str, object]] = []
    for field, text in stated:
        rule = _ENUM_RULE_BY_FIELD[field]
        try:
            value = _coerce_enum_value(rule, text, effective_date=effective_date, authority=authority)
        except (RegistryValidationError, TypeError, ValueError) as exc:
            raise _undeclared_value_refusal(rule, effective_date=effective_date, authority=authority) from exc
        resolved.append((field, value))
    return tuple(resolved)


def _resolve_stated_enums(
    stated: tuple[tuple[str, str], ...],
    *,
    effective_date: date | None,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None,
) -> tuple[tuple[str, object], ...]:
    """Judge one invoice's whole combination of tokens, once per combination and edition of the facts it reads.

    The answer depends on the tokens, the date and the authority only, so invoices stating the same
    tokens inside one edition share it. A refused combination is judged again each time.
    """
    if not stated:
        return ()
    facts = _facts_of_fields(tuple(field for field, _ in stated))
    if effective_date is None or not facts:
        return answer_once(_resolve_enum_texts, stated, effective_date=effective_date, authority=authority, memo=memo)
    return answer_once_per_edition(
        facts,
        _resolve_enum_texts,
        stated,
        effective_date=effective_date,
        authority=authority,
        memo=memo,
    )


def _undeclared_value_refusal(
    rule: _EnumFieldRule, *, effective_date: date | None, authority: GovernedFactSource
) -> InvoiceValidationError:
    """Refuse a value its vocabulary omits, naming the accepted ones where the invoice classification declares them."""
    if effective_date is not None and _DATED_ENUM_FACTS.get(rule.enum) == _LEGAL_CLASSIFICATION_FACTS:
        catalogue = resolve_invoice_legal_classification_catalogue(effective_date=effective_date, authority=authority)
        definitions = catalogue.stated_vocabularies.get(rule.field)
        if definitions is not None:
            return undeclared_vocabulary_refusal(
                undeclared_vocabulary_finding(rule.field, (item.token for item in definitions), rule.message)
            )
    return InvoiceValidationError(rule.message, context={"field": rule.field})


def _coerce_enum_value(
    rule: _EnumFieldRule,
    text: str,
    *,
    effective_date: date | None,
    authority: GovernedFactSource,
) -> object:
    if rule.enum is TransactionKind:
        return TransactionKind(text)
    if rule.enum is EUMemberState:
        return require_eu_member_state(text, authority=authority)
    if rule.enum not in _DATED_ENUMS:
        return rule.enum(text)
    if effective_date is None:
        raise InvoiceValidationError(f"{rule.field} requires a normalized issued_at date")
    if rule.enum is OssIossRegime:
        return require_oss_ioss_regime(text, effective_date=effective_date, authority=authority)
    if rule.enum is IvaCategory:
        return require_iva_category(text, effective_date=effective_date, authority=authority)
    if rule.enum is InvoiceClass:
        return require_invoice_class(text, effective_date=effective_date, authority=authority)
    if rule.enum is RectificationMethod:
        return require_rectification_method(text, effective_date=effective_date, authority=authority)
    if rule.enum is RectificationCause:
        return require_rectification_cause(text, effective_date=effective_date, authority=authority)
    if rule.enum is RectificationDirection:
        return require_rectification_direction(text, effective_date=effective_date, authority=authority)
    if rule.enum is IssuerIncreaseElection:
        return require_issuer_increase_election(text, effective_date=effective_date, authority=authority)
    if rule.enum is IssuerMinoracionElection:
        return require_issuer_minoracion_election(text, effective_date=effective_date, authority=authority)
    return require_invoice_operation_date_role(text, effective_date=effective_date, authority=authority)


_DATED_ENUMS: Final = (
    OssIossRegime,
    IvaCategory,
    InvoiceClass,
    InvoiceOperationDateRole,
    RectificationMethod,
    RectificationCause,
    RectificationDirection,
    IssuerIncreaseElection,
    IssuerMinoracionElection,
)


_LEGAL_CLASSIFICATION_FACTS: Final = ("invoice-legal-classification-catalogue",)

#: The governed facts each dated enum's vocabulary resolves, the only way its
#: coercion reads the issue date.
_DATED_ENUM_FACTS: Final[dict[type, tuple[str, ...]]] = {
    OssIossRegime: ("modelo-369-exterior-oss-projection-catalogue",),
    IvaCategory: ("iva-category-component-catalogue",),
    InvoiceClass: _LEGAL_CLASSIFICATION_FACTS,
    InvoiceOperationDateRole: _LEGAL_CLASSIFICATION_FACTS,
    RectificationMethod: _LEGAL_CLASSIFICATION_FACTS,
    RectificationCause: _LEGAL_CLASSIFICATION_FACTS,
    RectificationDirection: _LEGAL_CLASSIFICATION_FACTS,
    IssuerIncreaseElection: _LEGAL_CLASSIFICATION_FACTS,
    IssuerMinoracionElection: _LEGAL_CLASSIFICATION_FACTS,
}


@cache
def _facts_of_fields(fields: tuple[str, ...]) -> tuple[str, ...]:
    """The governed facts through which the vocabularies of ``fields`` read the issue date."""
    return tuple(
        dict.fromkeys(fact for field in fields for fact in _DATED_ENUM_FACTS.get(_ENUM_RULE_BY_FIELD[field].enum, ()))
    )


def _coerce_legal_mentions_structural(payload: dict[str, object]) -> None:
    """Coerce the legal-mention sequence structurally without reading governed facts."""
    if "legal_mentions" not in payload:
        return
    raw_mentions = payload["legal_mentions"]
    if not isinstance(raw_mentions, Sequence) or isinstance(raw_mentions, str | bytes):
        return
    coerced: list[InvoiceLegalMention] = []
    # Deserialisation boundary: the payload is a raw mapping, so the narrowed
    # sequence carries no element type. Each entry is inspected by isinstance
    # below before anything is read off it.
    entries: Sequence[object] = raw_mentions  # pyright: ignore[reportUnknownVariableType]  # reason: deserialisation boundary, the payload sequence carries no element type and every entry is isinstance-checked below
    for entry in entries:
        if isinstance(entry, InvoiceLegalMention):
            coerced.append(entry)
            continue
        if not isinstance(entry, str) or not entry:
            raise InvoiceValidationError("legal_mentions entries must be an InvoiceLegalMention or its value")
        coerced.append(InvoiceLegalMention.from_registry(entry))
    payload["legal_mentions"] = tuple(coerced)


def _coerce_legal_mentions(
    payload: dict[str, object],
    *,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
) -> None:
    """Coerce the legal-mention sequence in place.

    Kept as its own branch rather than folded into the rule table: this field is
    a SEQUENCE whose entries may already be typed, so it has no single raw
    string to normalise and no blank case to decide.
    """
    if "legal_mentions" not in payload:
        return
    raw_mentions = payload["legal_mentions"]
    if not isinstance(raw_mentions, Sequence) or isinstance(raw_mentions, str | bytes):
        return
    effective_date = payload.get("issued_at")
    if not isinstance(effective_date, date):
        raise InvoiceValidationError("legal_mentions requires a normalized issued_at date")
    coerced: list[InvoiceLegalMention] = []
    # Deserialisation boundary: the payload is a raw mapping, so the narrowed
    # sequence carries no element type. Each entry is inspected by isinstance
    # below before anything is read off it.
    entries: Sequence[object] = raw_mentions  # pyright: ignore[reportUnknownVariableType]  # reason: deserialisation boundary, the payload sequence carries no element type and every entry is isinstance-checked below
    for entry in entries:
        value = str(entry) if isinstance(entry, InvoiceLegalMention) else entry
        if not isinstance(value, str):
            raise InvoiceValidationError("legal_mentions entries must be an InvoiceLegalMention or its value")
        try:
            coerced.append(
                answer_once_per_edition(
                    LEGAL_MENTION_FACTS,
                    resolve_invoice_legal_mention,
                    value,
                    effective_date,
                    authority=authority,
                    memo=memo,
                )
            )
        except (RegistryValidationError, TypeError, ValueError) as exc:
            raise InvoiceValidationError(
                "legal_mentions entries must be an InvoiceLegalMention",
                context={"field": "legal_mentions"},
            ) from exc
    payload["legal_mentions"] = tuple(coerced)


def _coerce_travel_agency_mediation_structural(payload: dict[str, object]) -> None:
    """Coerce ``travel_agency_mediation`` structurally without reading governed facts."""
    if "travel_agency_mediation" not in payload:
        return
    raw = payload["travel_agency_mediation"]
    if raw is None or isinstance(raw, TravelAgencyMediationType):
        return
    if not isinstance(raw, str):
        raise InvoiceValidationError("travel_agency_mediation must be a TravelAgencyMediationType or its value")
    stripped = raw.strip()
    if not stripped:
        raise InvoiceValidationError("travel_agency_mediation must be declared by the facts registry")
    payload["travel_agency_mediation"] = TravelAgencyMediationType.from_registry(stripped)


def _coerce_travel_agency_mediation(
    payload: dict[str, object],
    *,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
) -> None:
    """Project the optional travel-agency mediation token through fact 0133."""
    if "travel_agency_mediation" not in payload:
        return
    raw = payload["travel_agency_mediation"]
    if raw is None:
        return
    if not isinstance(raw, (str, TravelAgencyMediationType)):
        raise InvoiceValidationError("travel_agency_mediation must be a TravelAgencyMediationType or its value")
    effective_date = payload.get("issued_at")
    if not isinstance(effective_date, date):
        raise InvoiceValidationError("travel_agency_mediation requires a normalized issued_at date")
    try:
        payload["travel_agency_mediation"] = answer_once_per_edition(
            _TRAVEL_AGENCY_MEDIATION_FACTS,
            require_travel_agency_mediation,
            raw,
            effective_date=effective_date,
            authority=authority,
            memo=memo,
        )
    except (RegistryValidationError, TypeError, ValueError) as exc:
        raise InvoiceValidationError(
            "travel_agency_mediation must be declared by the facts registry",
            context={"field": "travel_agency_mediation"},
        ) from exc


def normalise_invoice_enum_fields_structural(payload: dict[str, object]) -> dict[str, object]:
    """Coerce raw string enum/token fields structurally without reading governed facts."""
    for rule in _ENUM_FIELD_RULES:
        _coerce_enum_field_structural(payload, rule)
    _coerce_legal_mentions_structural(payload)
    _coerce_travel_agency_mediation_structural(payload)
    return payload


def normalise_invoice_enum_fields(
    payload: dict[str, object],
    *,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
) -> dict[str, object]:
    """Coerce every enum-typed invoice payload field, refusing off-catalogue values."""
    stated: list[tuple[str, str]] = []
    for rule in _ENUM_FIELD_RULES:
        raw = payload.get(rule.field)
        if not isinstance(raw, str):
            continue
        text = rule.normalise(raw) if rule.normalise is not None else raw
        if rule.absent_when_blank and not text:
            payload[rule.field] = None
            continue
        stated.append((rule.field, text))
    issued_at = payload.get("issued_at")
    payload.update(
        _resolve_stated_enums(
            tuple(stated),
            effective_date=issued_at if isinstance(issued_at, date) else None,
            authority=authority,
            memo=memo,
        )
    )
    _coerce_legal_mentions(payload, authority=authority, memo=memo)
    _coerce_travel_agency_mediation(payload, authority=authority, memo=memo)
    return payload


def validate_invoice_enum_fields(
    values: Mapping[str, object],
    *,
    issued_at: date,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
) -> dict[str, object]:
    """Validate already-constructed invoice enum/token fields against ``authority``."""
    stated: list[tuple[str, str]] = []
    for rule in _ENUM_FIELD_RULES:
        current = values.get(rule.field)
        if current is None:
            continue
        text = str(current)
        stated.append((rule.field, rule.normalise(text) if rule.normalise is not None else text))
    resolved = _resolve_stated_enums(tuple(stated), effective_date=issued_at, authority=authority, memo=memo)
    updates = {field: value for field, value in resolved if value != values.get(field)}
    mentions = values.get("legal_mentions")
    if isinstance(mentions, Sequence) and not isinstance(mentions, str | bytes) and mentions:
        mention_payload: dict[str, object] = {"issued_at": issued_at, "legal_mentions": mentions}
        _coerce_legal_mentions(mention_payload, authority=authority, memo=memo)
        if mention_payload["legal_mentions"] != mentions:
            updates["legal_mentions"] = mention_payload["legal_mentions"]
    mediation = values.get("travel_agency_mediation")
    if mediation is not None:
        mediation_payload: dict[str, object] = {"issued_at": issued_at, "travel_agency_mediation": mediation}
        _coerce_travel_agency_mediation(mediation_payload, authority=authority, memo=memo)
        if mediation_payload["travel_agency_mediation"] != mediation:
            updates["travel_agency_mediation"] = mediation_payload["travel_agency_mediation"]
    return updates


def _canonical_text(raw: str, rule: _StringFieldRule) -> str:
    return raw.strip().upper() if rule.uppercase else raw.strip()


def normalise_invoice_string_fields(payload: dict[str, object]) -> dict[str, object]:
    """Canonicalise every free-text invoice payload field."""
    for rule in _STRING_FIELD_RULES:
        raw = payload.get(rule.field)
        if not isinstance(raw, str):
            continue
        text = _canonical_text(raw, rule)
        payload[rule.field] = (text or None) if rule.absent_when_blank else text
    return payload


def canonical_invoice_number(raw: str) -> str:
    """The invoice number as the record keeps it, so a caller can recognise the invoice it stated."""
    return _canonical_text(raw, next(rule for rule in _STRING_FIELD_RULES if rule.field == "invoice_number"))
