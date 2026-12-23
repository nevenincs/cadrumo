"""Registry-projected enumerations and tokens for invoice records.

Defines :class:`IvaRate` and :class:`PaymentStatus`.  ``IvaRate`` is a
registry-validated token only: the legal number behind a numeric slot is
resolved from the IVA governed-fact authority at the explicit devengo date
held by the composition boundary.

:class:`IvaRate` keeps the typed token role for invoice records, and the IVA
facade is the sole legal-grade authority for which rates existed when.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Self

from pydantic import GetCoreSchemaHandler
from pydantic_core import CoreSchema, core_schema

from ...core.registry_token import RegistryToken, StrictRegistryToken
from ...core.time.clock import today_madrid
from ..calculations.registry.errors import RegistryValidationError
from ..calculations.registry.facts.resolution import MappingFactQuery, ResolvedMappingFact
from ..calculations.registry.governed_fact_editions import answer_per_edition, remembered_registry_answer
from ..calculations.registry.governed_fact_scope import (
    GovernedFactSource,
    require_governed_fact_authority,
)
from ..calculations.registry.iva_rate_kind_catalogue import (
    require_iva_rate_kind,
    resolve_iva_rate_kind_catalogue,
)
from ..calculations.registry.schema_base import DateAxis
from ..iva.errors import IvaRateNotFoundError
from ..iva.lookup import rate_kinds_for_declared_rate, rate_table_covers, rate_vocabulary_date, resolve_iva_rate
from ..iva.rates import IVA_RATE_FACT_ID, rate_record_from_fact
from ..iva.schema import IvaRateKind, spanish_eu_member_state
from .validation_pass import answer_once

if TYPE_CHECKING:
    from ..calculations.registry.authority import PinnedAuthorityOperation


class IvaRate(RegistryToken):
    """Opaque invoice-rate token projected from the dated slot catalogue.

    The slot membership and its substrate semantics are governed by the IVA
    rate-slot fact. A token can only be constructed by the registry projection;
    the numeric rate itself remains a separate dated schedule fact.
    """

    __slots__ = ()

    _projection_source = "registry"

    @classmethod
    def _require_registry_token(cls, value: object) -> Self:
        """Resolve Pydantic input through the scoped rate-slot fact."""
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            try:
                resolved = answer_once(
                    resolve_iva_rate_token,
                    value,
                    today_madrid(),
                    authority=require_governed_fact_authority(None, subject="IVA rate-slot catalogue"),
                )
                return cls.from_registry(str(resolved))
            except RegistryValidationError as exc:
                raise ValueError("IvaRate token is not declared by the scoped facts registry") from exc
        raise ValueError("IvaRate must be a registry-projected token or string")

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        _source_type: object,
        _handler: GetCoreSchemaHandler,
    ) -> CoreSchema:
        """Expose a scoped, resolver-backed token schema with string serialization."""
        return core_schema.no_info_plain_validator_function(
            cls._require_registry_token,
            json_schema_input_schema=core_schema.str_schema(),
            serialization=core_schema.to_string_ser_schema(),
        )

    @property
    def name(self) -> str:
        """Return the persisted token for diagnostics and structured context."""
        return str(self)


class PaymentStatus(StrEnum):
    """Lifecycle states for an invoice payment.

    Attributes:
        PAID: Settled in full.
        PENDING: Awaiting payment within agreed terms.
        PARTIALLY_PAID: Partially settled; remainder outstanding.
        OVERDUE: Past the due date and still outstanding.
        CANCELLED: Cancelled, regardless of whether previously paid.
    """

    PAID = "PAID"
    PENDING = "PENDING"
    PARTIALLY_PAID = "PARTIALLY_PAID"
    OVERDUE = "OVERDUE"
    CANCELLED = "CANCELLED"


class InvoiceClass(StrictRegistryToken):
    """Opaque invoice-class token projected from the dated facts registry."""

    __slots__ = ()


class InvoiceOperationDateRole(StrictRegistryToken):
    """Opaque operation-date role projected from the dated facts registry."""

    __slots__ = ()


class RectificationFact(StrEnum):
    """One operator-supplied fact a factura rectificativa needs, named by its invoice field.

    A closed Python vocabulary rather than a registry one: these are the names
    of fields on :class:`~cadrumo.domain.invoices.models.Invoice`, so a refusal
    or a declaration finding that carries them names the field the person
    opens. The registry owns the VALUES each of the first three may take; this
    owns only which facts exist to be stated. Which of them a given side needs
    is :mod:`cadrumo.domain.invoices.rectification`.
    """

    RECTIFICATION_METHOD = "rectification_method"
    RECTIFICATION_CAUSE = "rectification_cause"
    RECTIFICATION_DIRECTION = "rectification_direction"
    DOCUMENT_RECEIVED_ON = "document_received_on"
    #: The elections and attestations LIVA art. 89.Cinco, art. 114.Dos and
    #: art. 80.Tres leave to the taxpayer. They are not part of the facts every
    #: rectificativa states: which of them a document needs follows from its
    #: side, cause and direction, and
    #: :mod:`cadrumo.domain.invoices.rectification_period` is what asks for one.
    ISSUER_INCREASE_ELECTION = "issuer_increase_election"
    ISSUER_MINORACION_ELECTION = "issuer_minoracion_election"
    ISSUER_MINORACION_REGULARISATION_PERIOD = "issuer_minoracion_regularisation_period"
    RECIPIENT_INCREASE_PERIOD = "recipient_increase_period"
    ART_80_TRES_OBLIGATIONS_ATTESTED = "art_80_tres_obligations_attested"
    EXERCISED_DEDUCTION_PERIOD = "exercised_deduction_period"


class RectificationMethod(StrictRegistryToken):
    """How a factura rectificativa states its figures (RD 1619/2012 art. 15.5).

    The article permits two readings and only two, so this token says what the
    document's own amounts MEAN: under the difference method they are the
    modification itself, under the substitution method they are the figures as
    they stand after the rectification. Nothing derives it -- the two readings
    produce different modifications from identical amounts.
    """

    __slots__ = ()


class RectificationDirection(StrictRegistryToken):
    """Whether a rectification reduces or increases the original base and cuota.

    Stored amounts stay non-negative magnitudes, so this is where the economic
    sense lives, exactly as a ledger movement's direction carries it. The sign
    is applied where the modification is projected, never in the record.
    """

    __slots__ = ()


class RectificationCause(StrictRegistryToken):
    """The ground on which a rectificativa modifies base and cuota.

    A closed registry vocabulary of the LIVA art. 80 apartados that are
    modification grounds, the art. 89 error fundado de derecho, and the "any
    other modification" the Modelo 303 instructions for casillas 14 and 15
    name. The cause, not the class or the amount, is what places the
    modification in a period, so it is operator supplied and never inferred.
    """

    __slots__ = ()


class IssuerIncreaseElection(StrictRegistryToken):
    """Which route LIVA art. 89.Cinco's increase election takes.

    The article gives the issuer a genuine choice, and only where the
    rectification rests on an art. 80 ground or on an error fundado de derecho:
    include the difference in the declaración-liquidación of the period the
    rectification is effected in, or file a declaración-liquidación
    rectificativa with recargo and interest. An application may record that
    choice and may never make it.
    """

    __slots__ = ()


class IssuerMinoracionElection(StrictRegistryToken):
    """Which route LIVA art. 89.Cinco's minoración election takes.

    Letter a) is the art. 120.3 LGT self-assessment rectification procedure,
    which this application's declaraciones-liquidaciones do not carry. Letter
    b) regularises in a declaración-liquidación within one year and obliges
    reimbursement of the recipient, so it also records the period chosen.
    """

    __slots__ = ()


#: The governed fact the invoice-class and operation-date vocabulary resolves.
INVOICE_LEGAL_CLASSIFICATION_FACTS: tuple[str, ...] = ("invoice-legal-classification-catalogue",)


def require_invoice_class(
    value: object,
    *,
    effective_date: date | None = None,
    authority: GovernedFactSource,
) -> InvoiceClass:
    """Resolve an invoice-class token through the dated facts authority."""
    from ..calculations.registry.invoice_legal_classification import resolve_invoice_legal_classification_catalogue

    return resolve_invoice_legal_classification_catalogue(
        effective_date=effective_date,
        authority=authority,
    ).require_invoice_class(value)


def require_invoice_operation_date_role(
    value: object,
    *,
    effective_date: date | None = None,
    authority: GovernedFactSource,
) -> InvoiceOperationDateRole:
    """Resolve an operation-date role through the dated facts authority."""
    from ..calculations.registry.invoice_legal_classification import (
        resolve_invoice_legal_classification_catalogue,
    )

    return resolve_invoice_legal_classification_catalogue(
        effective_date=effective_date,
        authority=authority,
    ).require_operation_date_role(value)


def invoice_class_ordinaria(*, effective_date: date | None = None, authority: GovernedFactSource) -> InvoiceClass:
    """Return the registry-declared ordinary invoice-class token."""
    from ..calculations.registry.invoice_legal_classification import invoice_class_ordinaria

    # Read once per edition span: thousands of invoices share a handful of editions.
    return answer_per_edition(
        INVOICE_LEGAL_CLASSIFICATION_FACTS,
        invoice_class_ordinaria,
        effective_date=effective_date,
        authority=authority,
    )


def invoice_class_simplificada(*, effective_date: date | None = None, authority: GovernedFactSource) -> InvoiceClass:
    """Return the registry-declared simplified invoice-class token."""
    from ..calculations.registry.invoice_legal_classification import invoice_class_simplificada

    # Read once per edition span: thousands of invoices share a handful of editions.
    return answer_per_edition(
        INVOICE_LEGAL_CLASSIFICATION_FACTS,
        invoice_class_simplificada,
        effective_date=effective_date,
        authority=authority,
    )


def invoice_class_rectificativa(*, effective_date: date | None = None, authority: GovernedFactSource) -> InvoiceClass:
    """Return the registry-declared corrective invoice-class token."""
    from ..calculations.registry.invoice_legal_classification import invoice_class_rectificativa

    # Read once per edition span: thousands of invoices share a handful of editions.
    return answer_per_edition(
        INVOICE_LEGAL_CLASSIFICATION_FACTS,
        invoice_class_rectificativa,
        effective_date=effective_date,
        authority=authority,
    )


def operation_performed_role(
    *,
    effective_date: date | None = None,
    authority: GovernedFactSource,
) -> InvoiceOperationDateRole:
    """Return the registry-declared performed-operation date role."""
    from ..calculations.registry.invoice_legal_classification import operation_performed_role

    # Read once per edition span: thousands of invoices share a handful of editions.
    return answer_per_edition(
        INVOICE_LEGAL_CLASSIFICATION_FACTS,
        operation_performed_role,
        effective_date=effective_date,
        authority=authority,
    )


def advance_payment_received_role(
    *,
    effective_date: date | None = None,
    authority: GovernedFactSource,
) -> InvoiceOperationDateRole:
    """Return the registry-declared advance-payment date role."""
    from ..calculations.registry.invoice_legal_classification import advance_payment_received_role

    # Read once per edition span: thousands of invoices share a handful of editions.
    return answer_per_edition(
        INVOICE_LEGAL_CLASSIFICATION_FACTS,
        advance_payment_received_role,
        effective_date=effective_date,
        authority=authority,
    )


def require_rectification_method(
    value: object,
    *,
    effective_date: date | None = None,
    authority: GovernedFactSource,
) -> RectificationMethod:
    """Resolve an RD 1619/2012 art. 15.5 rectification method through the dated facts authority."""
    from ..calculations.registry.invoice_legal_classification import resolve_invoice_legal_classification_catalogue

    return resolve_invoice_legal_classification_catalogue(
        effective_date=effective_date,
        authority=authority,
    ).require_rectification_method(value)


def require_rectification_direction(
    value: object,
    *,
    effective_date: date | None = None,
    authority: GovernedFactSource,
) -> RectificationDirection:
    """Resolve a rectification direction through the dated facts authority."""
    from ..calculations.registry.invoice_legal_classification import resolve_invoice_legal_classification_catalogue

    return resolve_invoice_legal_classification_catalogue(
        effective_date=effective_date,
        authority=authority,
    ).require_rectification_direction(value)


def require_rectification_cause(
    value: object,
    *,
    effective_date: date | None = None,
    authority: GovernedFactSource,
) -> RectificationCause:
    """Resolve a rectification cause through the dated facts authority."""
    from ..calculations.registry.invoice_legal_classification import resolve_invoice_legal_classification_catalogue

    return resolve_invoice_legal_classification_catalogue(
        effective_date=effective_date,
        authority=authority,
    ).require_rectification_cause(value)


def require_issuer_increase_election(
    value: object,
    *,
    effective_date: date | None = None,
    authority: GovernedFactSource,
) -> IssuerIncreaseElection:
    """Resolve a LIVA art. 89.Cinco increase election through the dated facts authority."""
    from ..calculations.registry.invoice_legal_classification import resolve_invoice_legal_classification_catalogue

    return resolve_invoice_legal_classification_catalogue(
        effective_date=effective_date,
        authority=authority,
    ).require_issuer_increase_election(value)


def require_issuer_minoracion_election(
    value: object,
    *,
    effective_date: date | None = None,
    authority: GovernedFactSource,
) -> IssuerMinoracionElection:
    """Resolve a LIVA art. 89.Cinco minoración election through the dated facts authority."""
    from ..calculations.registry.invoice_legal_classification import resolve_invoice_legal_classification_catalogue

    return resolve_invoice_legal_classification_catalogue(
        effective_date=effective_date,
        authority=authority,
    ).require_issuer_minoracion_election(value)


def default_invoice_class(*, effective_date: date | None = None, authority: GovernedFactSource) -> InvoiceClass:
    """Return the registry-declared default invoice-class token."""
    return invoice_class_ordinaria(effective_date=effective_date, authority=authority)


@dataclass(frozen=True, slots=True)
class InvoiceLegalMentionDeclaration:
    """One registry-projected fixed legal notice for an invoice."""

    token: str
    phrase: str
    provision: str
    legal_refs: tuple[str, ...]
    declares: str | None
    expects_repercutido_line: bool


class InvoiceLegalMention(RegistryToken):
    """Opaque token for a printed notice validated against the dated registry.

    The legal-mention vocabulary is not a Python enum. A token can only be
    created by :func:`resolve_invoice_legal_mention`, after the selected
    registry variant has proved that its exact token is governed. This keeps
    invoice evidence typed while making missing or stale registry data fail
    closed instead of silently accepting an invented member.
    """

    __slots__ = ()

    _projection_source = "registry"

    @classmethod
    def _require_registry_token(cls, value: object) -> Self:
        """Resolve Pydantic input through the scoped legal-mention fact."""
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            try:
                resolved = resolve_invoice_legal_mention(
                    value,
                    today_madrid(),
                    authority=require_governed_fact_authority(None, subject="invoice legal-mention catalogue"),
                )
                return cls.from_registry(str(resolved))
            except RegistryValidationError as exc:
                raise ValueError("InvoiceLegalMention is not declared by the scoped facts registry") from exc
        raise ValueError("InvoiceLegalMention must be a registry-projected token or string")

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        _source_type: object,
        _handler: GetCoreSchemaHandler,
    ) -> CoreSchema:
        """Expose a scoped, resolver-backed token schema with string serialization."""
        return core_schema.no_info_plain_validator_function(
            cls._require_registry_token,
            json_schema_input_schema=core_schema.str_schema(),
            serialization=core_schema.to_string_ser_schema(),
        )


_INVOICE_LEGAL_MENTION_FACT_ID = "iva-regime-legend-catalogue"


def invoice_legal_mention_declarations(
    on_date: date,
    *,
    authority: GovernedFactSource,
) -> tuple[InvoiceLegalMentionDeclaration, ...]:
    """Project the dated legal-mention vocabulary and semantics from the registry."""
    selected = require_governed_fact_authority(authority, subject="invoice legal-mention catalogue")
    values = _invoice_legal_mention_values(on_date, selected)
    order = _invoice_legal_mention_order(values)
    return tuple(_invoice_legal_mention_declaration(token, values) for token in order)


def _invoice_legal_mention_values(on_date: date, authority: GovernedFactSource) -> Mapping[str, str]:
    resolved = authority.resolve_governed_fact(
        MappingFactQuery(
            fact_id=_INVOICE_LEGAL_MENTION_FACT_ID,
            date_axis=DateAxis.FILING_PERIOD,
            effective_date=on_date,
        ),
    )
    if not isinstance(resolved, ResolvedMappingFact):
        raise RegistryValidationError("invoice legal-mention catalogue must resolve as a mapping fact")
    return {str(entry.key): str(entry.value) for entry in resolved.payload.entries}


def _invoice_legal_mention_order(values: Mapping[str, str]) -> tuple[str, ...]:
    try:
        order = tuple(token.strip() for token in values["legal_mention_order"].split(",") if token.strip())
    except KeyError as exc:
        raise RegistryValidationError("invoice legal-mention catalogue is missing legal_mention_order") from exc
    if not order or len(order) != len(set(order)):
        raise RegistryValidationError("invoice legal-mention catalogue has an empty or duplicate token order")
    return order


def _invoice_legal_mention_declaration(token: str, values: Mapping[str, str]) -> InvoiceLegalMentionDeclaration:
    prefix = f"legal_mention.{token}."
    try:
        declared_value = values[f"{prefix}value"]
        phrase = values[f"{prefix}phrase"]
        provision = values[f"{prefix}provision"]
        references = tuple(ref.strip() for ref in values[f"{prefix}legal_refs"].split(",") if ref.strip())
        expects_line = values[f"{prefix}expects_repercutido_line"]
    except KeyError as exc:
        raise RegistryValidationError(f"invoice legal-mention catalogue is missing {prefix}{exc.args[0]}") from exc
    _validate_invoice_legal_mention_declaration(token, declared_value, phrase, provision, references, expects_line)
    declares = values.get(f"{prefix}declares")
    return InvoiceLegalMentionDeclaration(
        token=token,
        phrase=phrase,
        provision=provision,
        legal_refs=references,
        declares=None if declares in {None, "none"} else declares,
        expects_repercutido_line=expects_line == "true",
    )


def _validate_invoice_legal_mention_declaration(
    token: str,
    declared_value: str,
    phrase: str,
    provision: str,
    references: tuple[str, ...],
    expects_line: str,
) -> None:
    if declared_value != token or not phrase or not provision or not references:
        raise RegistryValidationError(f"invoice legal-mention catalogue has invalid declaration for {token}")
    if expects_line not in {"true", "false"}:
        raise RegistryValidationError(f"invoice legal-mention catalogue has invalid line expectation for {token}")


def resolve_invoice_legal_mention(
    value: str,
    on_date: date,
    *,
    authority: GovernedFactSource,
) -> InvoiceLegalMention:
    """Return a typed invoice-mention token only when the registry accepts it."""
    if not isinstance(value, str):
        raise RegistryValidationError("invoice legal-mention token must be a string")
    for declaration in invoice_legal_mention_declarations(on_date, authority=authority):
        if declaration.token == value:
            return InvoiceLegalMention.from_registry(value)
    raise RegistryValidationError(f"invoice legal-mention token is not governed: {value}")


_IVA_RATE_SLOT_FACT_ID = "iva-rate-slot-catalogue"

#: Every governed fact :func:`iva_rate_percentage` and
#: :func:`iva_rate_slot_is_published` resolve, the only way either reads its date:
#: the slot catalogue, the rate schedule and the member states naming Spain.
IVA_RATE_SLOT_FACTS: tuple[str, ...] = ("eu-member-state-catalogue", IVA_RATE_FACT_ID, _IVA_RATE_SLOT_FACT_ID)


def _iva_rate_slot_registry_values(
    on_date: date,
    *,
    authority: GovernedFactSource,
) -> Mapping[str, str]:
    """Resolve the dated slot membership and declarations from the registry."""
    resolved = authority.resolve_governed_fact(
        MappingFactQuery(
            fact_id=_IVA_RATE_SLOT_FACT_ID,
            date_axis=DateAxis.DEVENGO_DATE,
            effective_date=authority.supported_filing_years().date_envelope().clamp_coordinate(on_date),
        ),
    )
    if not isinstance(resolved, ResolvedMappingFact):
        raise RegistryValidationError("IVA rate slot catalogue must resolve as a mapping fact")
    return {str(entry.key): str(entry.value) for entry in resolved.payload.entries}


def _iva_rate_slot_registry_order(values: Mapping[str, str]) -> tuple[str, ...]:
    try:
        order = tuple(token.strip() for token in values["slot_order"].split(",") if token.strip())
    except KeyError as exc:
        raise RegistryValidationError("IVA rate slot catalogue is missing slot_order") from exc
    if not order or len(order) != len(set(order)):
        raise RegistryValidationError("IVA rate slot catalogue has an empty or duplicate slot order")
    for token in order:
        try:
            declared_value = values[f"slot.{token}.value"]
        except KeyError as exc:
            raise RegistryValidationError(f"IVA rate slot catalogue is missing slot.{token}.value") from exc
        if declared_value != token:
            raise RegistryValidationError(f"IVA rate slot catalogue has an invalid value for slot {token}")
    return order


def _iva_rate_slot_registry_declarations(
    rate: IvaRate,
    on_date: date,
    *,
    authority: GovernedFactSource,
) -> Mapping[str, str]:
    """Resolve one registry-validated slot's taxonomy."""
    values = _iva_rate_slot_registry_values(on_date, authority=authority)
    order = _iva_rate_slot_registry_order(values)
    token = str(rate)
    if token not in order:
        raise RegistryValidationError(f"IVA rate slot is not governed: {token}")
    prefix = f"slot.{token}."
    required = ("category", "substrate_kind", "numeric", "rate_role")
    try:
        return {key: values[f"{prefix}{key}"] for key in required}
    except KeyError as exc:
        raise RegistryValidationError(f"IVA rate slot catalogue is missing {prefix}{exc.args[0]}") from exc


def resolve_iva_rate_token(
    value: str,
    on_date: date,
    *,
    authority: GovernedFactSource,
) -> IvaRate:
    """Project one persisted rate token only when its registry membership exists."""
    if not isinstance(value, str):
        raise RegistryValidationError("IVA rate token must be a string")
    values = _iva_rate_slot_registry_values(on_date, authority=authority)
    if value not in _iva_rate_slot_registry_order(values):
        raise RegistryValidationError(f"IVA rate slot is not governed: {value}")
    return IvaRate.from_registry(value)


def iva_rate_slots_on(on_date: date, *, authority: GovernedFactSource) -> tuple[IvaRate, ...]:
    values = _iva_rate_slot_registry_values(on_date, authority=authority)
    return tuple(IvaRate.from_registry(token) for token in _iva_rate_slot_registry_order(values))


def _iva_rate_slot_kind(
    declarations: Mapping[str, str],
    on_date: date,
    *,
    authority: GovernedFactSource,
) -> IvaRateKind:
    """Parse the registry-declared substrate kind without a Python fallback."""
    try:
        return require_iva_rate_kind(
            declarations["substrate_kind"],
            effective_date=authority.supported_filing_years().date_envelope().clamp_coordinate(on_date),
            authority=authority,
        )
    except (KeyError, ValueError) as exc:
        raise RegistryValidationError("IVA rate slot catalogue has an invalid substrate kind") from exc


def _pinned_iva_rate_operation(authority: GovernedFactSource) -> PinnedAuthorityOperation:
    """Require the enclosing rate projection to use one pinned generation."""
    from ..calculations.registry.authority import PinnedAuthorityOperation

    if not isinstance(authority, PinnedAuthorityOperation):
        raise RegistryValidationError("IVA rate resolution requires a generation-pinned authority operation")
    return authority


def _resolve_numeric_iva_rate_slot_fact(
    rate: IvaRate,
    on_date: date,
    declarations: Mapping[str, str],
    kind: IvaRateKind,
    operation: PinnedAuthorityOperation,
) -> ResolvedMappingFact:
    """Resolve the rate fact of a numeric, nonzero slot whose declarations are already read."""
    resolved = resolve_iva_rate(
        spanish_eu_member_state(effective_date=rate_vocabulary_date(on_date, operation), authority=operation),
        kind,
        on_date,
        rate_role=declarations["rate_role"],
        operation=operation,
    )
    # A standing rate's nearest edition is the registry's own answer for a date
    # it has no edition for. Any other read that crosses an authored start or end
    # crossed a statutory bound, so that rate was not in force on the devengo date.
    if resolved.published_on_date and (
        (resolved.authored_valid_from is not None and on_date < resolved.authored_valid_from)
        or (resolved.authored_valid_to is not None and on_date > resolved.authored_valid_to)
    ):
        raise RegistryValidationError(
            f"IVA rate slot {rate.name} is outside its authored validity window on {on_date.isoformat()}"
        )
    return resolved


@remembered_registry_answer
def iva_rate_percentage(
    rate: IvaRate,
    on_date: date,
    *,
    authority: GovernedFactSource,
) -> Decimal | None:
    """Resolve ``rate`` to its fractional authority value at ``on_date``.

    The result is projected from the exact Spanish member-state, tier, role,
    and devengo-date fact. No rate is parsed from the persisted token. An ordinary
    slot always answers: a date the table has no edition for reads the nearest
    one, and :func:`iva_rate_slot_is_published` says whether that happened.

    Resolving through :func:`cadrumo.domain.iva.lookup.lookup_rate` instead would
    answer a different question and silently return a different number. That
    function deliberately skips ``supersedes_tier_default`` records, because a
    rate applying to only part of a tier's supplies cannot say what the tier
    means -- so a coexisting transitional line never computes from the ordinary
    tier default.
    :func:`cadrumo.domain.iva.lookup.rate_kinds_for_declared_rate` is the inverse
    authority built for this direction and does see those records.

    Args:
        rate: IVA rate slot.
        on_date: The explicit devengo date at which the slot is resolved.
        authority: Governed-fact source resolving the slot and rate tables.

    Returns:
        The slot's own percentage as a fractional Decimal; ``None`` for
        registry-declared nonnumeric slots, which carry no percentage.

    Raises:
        IvaRateNotFoundError: If a transitional slot is used outside its
            statutory window. Refusing is the point: substituting whatever the
            tier happens to mean that day would record a number the invoice never
            carried. When the rate table does not reach ``on_date`` FOR THAT TIER
            the refusal says so instead, because "not in force" would be a false
            claim about the law rather than a true one about our coverage.
            The registry-declared zero slot is never refused, because
            :func:`~cadrumo.domain.iva.lookup.rate_kinds_for_declared_rate` answers
            ZERO on every date -- Spain zero-rates on three permanent grounds
            the rate table cannot express, so its silence there is incomplete
            coverage rather than a statement that zero-rating was unlawful.
    """
    declarations = _iva_rate_slot_registry_declarations(rate, on_date, authority=authority)
    if declarations["numeric"] != "true":
        return None
    operation = _pinned_iva_rate_operation(authority)
    kind = _iva_rate_slot_kind(declarations, on_date, authority=authority)
    vocabulary_date = rate_vocabulary_date(on_date, operation)
    if kind == resolve_iva_rate_kind_catalogue(effective_date=vocabulary_date, authority=operation).zero_token:
        if kind not in rate_kinds_for_declared_rate(
            spanish_eu_member_state(effective_date=vocabulary_date, authority=operation),
            Decimal("0"),
            on_date,
            operation=operation,
        ):
            raise IvaRateNotFoundError("zero IVA slot is not accepted by the IVA authority")
        return Decimal("0")
    try:
        # The slot's declarations, operation and tier were read above; reading
        # them again for the fact would ask the registry the same questions.
        resolved = _resolve_numeric_iva_rate_slot_fact(rate, on_date, declarations, kind, operation)
        return rate_record_from_fact(resolved, authority=operation).pct / Decimal("100")
    except RegistryValidationError as exc:
        # Coverage and legality are different facts and must not share a
        # message. A line can fail on OUR reach while the table carries other
        # tiers that same day. Saying "not in force" there sends a filer to
        # correct a figure that was right, and invites widening the table with
        # a guessed value rather than an authored, corpus-backed one.
        if not rate_table_covers(
            spanish_eu_member_state(effective_date=vocabulary_date, authority=operation),
            on_date,
            kind,
            operation=operation,
        ):
            raise IvaRateNotFoundError(
                translated_message="errors.iva.rate_registry_coverage_gap",
                context={
                    "iva_rate_slot": rate.name,
                    "rate_kind": kind.value,
                    "member_state": spanish_eu_member_state(effective_date=vocabulary_date, authority=operation).value,
                    "on_date": on_date.isoformat(),
                    "rate_registry_covers_date": False,
                },
            ) from exc
        raise IvaRateNotFoundError(
            translated_message="errors.iva.rate_slot_not_in_force",
            context={
                "iva_rate_slot": rate.name,
                "rate_kind": kind.value,
                "member_state": spanish_eu_member_state(effective_date=vocabulary_date, authority=operation).value,
                "on_date": on_date.isoformat(),
                "rate_registry_covers_date": True,
                "rate_in_force": False,
            },
        ) from exc


def iva_rate_slot_is_published(
    rate: IvaRate,
    on_date: date,
    *,
    authority: GovernedFactSource,
) -> bool:
    """Return whether the slot's percentage on ``on_date`` is a published rate.

    ``False`` means :func:`iva_rate_percentage` read the nearest edition: the
    figure prices a line, but neither confirms nor refutes one a document stated.
    """
    return iva_rate_slot_projected_from(rate, on_date, authority=authority) is None


def iva_rate_slot_projected_from(
    rate: IvaRate,
    on_date: date,
    *,
    authority: GovernedFactSource,
) -> date | None:
    """Return the edition edge the slot's percentage on ``on_date`` was read from, or ``None`` for a published rate.

    A nonnumeric or zero slot has no edition to be missing.
    """
    declarations = _iva_rate_slot_registry_declarations(rate, on_date, authority=authority)
    if declarations["numeric"] != "true":
        return None
    operation = _pinned_iva_rate_operation(authority)
    kind = _iva_rate_slot_kind(declarations, on_date, authority=authority)
    if (
        kind
        == resolve_iva_rate_kind_catalogue(
            effective_date=rate_vocabulary_date(on_date, operation),
            authority=operation,
        ).zero_token
    ):
        return None
    resolved = resolve_iva_rate(
        spanish_eu_member_state(effective_date=rate_vocabulary_date(on_date, operation), authority=operation),
        kind,
        on_date,
        rate_role=declarations["rate_role"],
        operation=operation,
    )
    # A date below the support floor is projected as to filing grade only: inside its window the rate is the law's own.
    return None if resolved.published_on_date else resolved.projected_from_date


def iva_rate_kind(rate: IvaRate, on_date: date, *, authority: GovernedFactSource) -> IvaRateKind | None:
    """Return the substrate rate tier for an invoice line rate slot.

    The out-of-scope slot has no OSS/IOSS rate tier because it is outside the
    taxable-supply universe; callers that need a Modelo 369 candidate should
    skip or reject it explicitly. Numeric and exempt slots return their
    corresponding :class:`IvaRateKind`; a slot whose declared substrate kind is
    the catalogue's non-rate token returns ``None``.
    """
    declarations = _iva_rate_slot_registry_declarations(rate, on_date, authority=authority)
    non_rate = resolve_iva_rate_kind_catalogue(effective_date=on_date, authority=authority).non_rate_token
    if declarations.get("substrate_kind") == non_rate:
        return None
    return _iva_rate_slot_kind(declarations, on_date, authority=authority)


def resolve_iva_rate_slot(
    percentage: Decimal | None,
    on_date: date,
    *,
    authority: GovernedFactSource,
) -> IvaRate:
    """Resolve a printed percentage to its persisted slot at an explicit date.

    A printed percentage is a claim about the law, so only a published rate can
    admit it: a date with no edition for the tier leaves the claim unconfirmed.
    """
    if percentage is None:
        return _exempt_iva_rate_slot(on_date, authority=authority)
    resolved_rates: list[tuple[Decimal, IvaRate]] = []
    for rate in iva_rate_slots_on(on_date, authority=authority):
        try:
            resolved = iva_rate_percentage(rate, on_date, authority=authority)
        except IvaRateNotFoundError:
            continue
        if resolved is not None and iva_rate_slot_is_published(rate, on_date, authority=authority):
            resolved_rates.append((resolved, rate))
    matches = tuple(rate for resolved, rate in resolved_rates if resolved * Decimal("100") == percentage)
    if len(matches) == 1:
        return matches[0]
    accepted = ", ".join(format(resolved * Decimal("100"), "f") for resolved, _ in resolved_rates)
    raise IvaRateNotFoundError(
        "IVA percentage has no unique persisted rate slot at the supplied devengo date",
        context={"iva_rate": format(percentage, "f"), "on_date": on_date.isoformat(), "accepted": accepted},
    )


def _exempt_iva_rate_slot(on_date: date, *, authority: GovernedFactSource) -> IvaRate:
    for rate in iva_rate_slots_on(on_date, authority=authority):
        declarations = _iva_rate_slot_registry_declarations(rate, on_date, authority=authority)
        if (
            declarations["numeric"] != "true"
            and declarations["substrate_kind"]
            == resolve_iva_rate_kind_catalogue(
                effective_date=authority.supported_filing_years().date_envelope().clamp_coordinate(on_date),
                authority=authority,
            ).exempt_token.value
        ):
            return rate
    raise RegistryValidationError("IVA rate slot catalogue has no exempt slot")


__all__ = [
    "InvoiceClass",
    "InvoiceLegalMention",
    "InvoiceLegalMentionDeclaration",
    "InvoiceOperationDateRole",
    "IssuerIncreaseElection",
    "IssuerMinoracionElection",
    "IvaRate",
    "IvaRateNotFoundError",
    "PaymentStatus",
    "RectificationCause",
    "RectificationDirection",
    "RectificationFact",
    "RectificationMethod",
    "advance_payment_received_role",
    "default_invoice_class",
    "invoice_class_ordinaria",
    "invoice_class_rectificativa",
    "invoice_class_simplificada",
    "invoice_legal_mention_declarations",
    "iva_rate_kind",
    "iva_rate_percentage",
    "iva_rate_slot_is_published",
    "iva_rate_slot_projected_from",
    "operation_performed_role",
    "require_invoice_class",
    "require_invoice_operation_date_role",
    "require_issuer_increase_election",
    "require_issuer_minoracion_election",
    "require_rectification_cause",
    "require_rectification_direction",
    "require_rectification_method",
    "resolve_invoice_legal_mention",
    "resolve_iva_rate_slot",
    "resolve_iva_rate_token",
]
