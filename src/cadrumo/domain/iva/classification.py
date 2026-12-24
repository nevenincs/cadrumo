"""Generic IVA classification mechanics (issuer / customer / kind / direction).

Layered on top of the :mod:`cadrumo.domain.iva` substrate (the
:class:`cadrumo.domain.iva.schema.IvaCategory` enum, :class:`cadrumo.domain.iva.schema.IvaRateRecord`
records, and :func:`cadrumo.domain.iva.lookup.lookup_rate`), this module adds the
classification axes needed to tag a transaction deterministically based on
the parties' tax residency, the customer's IVA status, the transaction kind,
and the invoice direction.

The legal decision table is registry-owned. This module supplies only the
typed criteria/result records and the first-match evaluator that consumes a
registry-projected sequence of rule definitions. No legal rows, labels,
priorities, or fallback treatment are authored here.

Examples:
    >>> from datetime import date
    >>> from . import (
    ...     EUMemberState,
    ...     InvoiceKind,
    ...     TransactionKind,
    ...     IvaRateKind,
    ...     IvaInvoiceClassificationCriteria,
    ...     customer_tax_status_alias,
    ...     territorial_scope_alias,
    ...     require_eu_member_state,
    ...     classify_iva,
    ... )
    >>> criteria = IvaInvoiceClassificationCriteria(
    ...     transaction_date=date(2025, 6, 15),
    ...     issuer_residency=territorial_scope_alias("mainland"),
    ...     customer_residency=territorial_scope_alias("eu_member"),
    ...     customer_identification_state=require_eu_member_state("DE"),
    ...     customer_tax_status=customer_tax_status_alias("b2b_registered"),
    ...     kind=registry_transaction_kind,
    ...     direction=InvoiceKind.ISSUED,
    ... )
    >>> classify_iva(criteria, rules=registry_rules).category
    'intra_community_supply'
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, NamedTuple

from pydantic import Field, model_validator
from pydantic_core import core_schema

from cadrumo.domain.calculations.registry.governed_fact_scope import require_governed_fact_authority

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.registry_token import StrictRegistryToken
from ..calculations.registry.errors import RegistryValidationError
from ..calculations.registry.facts.resolution import unique_mapping_tokens
from .classification_engine import (
    fallback_classification,
    first_matching_classification,
    registry_iva_classification_catalogue,
    resolve_classification_rules,
    resolve_rate_category_mapping,
    resolve_rate_territories,
)
from .errors import IvaValidationError
from .fact_mapping_entries import mapping_entries
from .place_of_supply import IvaPlaceOfSupplyRule
from .schema import (
    EUMemberState,
    InvoiceKind,
    IvaArt69DosService,
    IvaCategory,
    IvaExemptionArticle,
    IvaRateKind,
    IvaRateRecord,
    IvaStrictFrozen,
    IvaTerritorialScope,
)

if TYPE_CHECKING:
    from ..calculations.registry.authority import PinnedAuthorityOperation
    from ..calculations.registry.governed_fact_scope import GovernedFactSource
    from ..calculations.registry.iva_category_catalogue import IvaCategoryCatalogue
    from ..calculations.registry.iva_rate_kind_catalogue import IvaRateKindCatalogue


# -- Registry-projected classification vocabulary ------------------------


class _RegistryProjectedToken(StrictRegistryToken):
    """Opaque token whose membership is established by a facts projection."""

    __slots__ = ()

    _refusal_error = IvaValidationError


class PartyFact(StrEnum):
    """The two legally distinct facts a rule may need about a party.

    They were one output before they were two, and the conflation had a
    direction. A printed foreign IVA prefix was read as decisive EVIDENCE OF
    PLACE, so a German-identified entity actually established in Spain resolved
    silently to a registry-projected EU-member token and fed the table as
    settled fact — while the mirror case, a non-resident holding a Spanish
    registration, was correctly refused. Every Member State registers
    non-residents on the same terms Spain does, so the two are one situation seen
    from two sides; splitting the fact restores the symmetry at the principle
    instead of patching it at one rung.

    Naming them lets a branch DECLARE which it consumes, so an operator is asked
    only for what the branch it lands on actually turns on. The domestic and
    territorial rules need the place and not the identification. The
    intra-community families need the identification, and need the place only
    narrowly beside it — not to say which Member State a party belongs to, which
    is the conflation, but to place the supply in the peninsula and keep the
    Spanish territories out of "otro Estado miembro". A row that reads a
    residency is not thereby reading it as a registration.

    Attributes:
        IVA_IDENTIFICATION_STATE: The Member State under whose IVA
            identification the party operates, carried as
            :class:`cadrumo.domain.iva.schema.EUMemberState`. Registration evidence
            settles it decisively, because registration is precisely what it
            asserts.
        TERRITORIAL_ESTABLISHMENT: Where the party has its *sede de actividad
            económica* or an *establecimiento permanente* (Ley 37/1992
            arts. 69-70), carried as :class:`IvaTerritorialScope`. NO
            registration evidences it, foreign or Spanish.
    """

    IVA_IDENTIFICATION_STATE = "iva_identification_state"
    TERRITORIAL_ESTABLISHMENT = "territorial_establishment"


class DistanceSalePlace(StrEnum):
    """Where LIVA art. 68 locates an intra-community distance sale dispatched from Spain.

    A seller established only in the TAI that dispatches goods from here to a
    consumer in another Member State supplies them here while it has neither
    exceeded the art. 73 limit nor opted to tax at destination
    (art. 68.Tres.b); once either holds, the sale is located in the Member State
    of arrival (art. 68.Cuatro). Two places, because the statute names two.
    Which applies turns on two facts about the seller on the sale's date, read
    from the taxpayer's profile, and on one fact of the sale itself: the
    Member State the goods were dispatched from.

    Attributes:
        IN_SPAIN: Located in the TAI and taxed at the Spanish rate.
        AT_DESTINATION: Located in the Member State of arrival, not subject here.
    """

    IN_SPAIN = "in_spain"
    AT_DESTINATION = "at_destination"


def distance_sale_place(
    *,
    dispatched_from_spain: bool | None,
    threshold_exceeded: bool | None,
    destination_option: bool | None,
) -> DistanceSalePlace | None:
    """Place a distance sale from where it was dispatched and the two LIVA art. 73 facts.

    Art. 68.Tres.b) keeps a sale in the TAI only where ALL of these hold: it
    was dispatched from the TAI, the art. 73 limit was not exceeded, and the
    option to tax at destination was not exercised. So any one of them failing
    places it at destination once dispatch is stated: a sale dispatched from
    another Member State goes there with no regard to the limit, which art. 73
    says outright ("no será de aplicación cuando las ventas a distancia
    intracomunitarias de bienes sean efectuadas, total o parcialmente, desde un
    Estado miembro distinto del de establecimiento"). Only all three stated in
    Spain's favour place it in Spain. An unstated dispatch holds the sale even
    when the profile elects destination. Anything else is not yet known, and
    ``None`` is returned rather than either answer.
    """
    if dispatched_from_spain is None:
        return None
    if dispatched_from_spain is False or threshold_exceeded is True or destination_option is True:
        return DistanceSalePlace.AT_DESTINATION
    if threshold_exceeded is False and destination_option is False:
        return DistanceSalePlace.IN_SPAIN
    return None


class CustomerTaxStatus(_RegistryProjectedToken):
    """Registry-projected customer IVA-status token."""


@dataclass(frozen=True, slots=True)
class IvaClassificationCatalogue:
    """Typed projection of the 0083 territorial/status vocabularies."""

    territorial_scopes: tuple[IvaTerritorialScope, ...]
    customer_tax_statuses: tuple[CustomerTaxStatus, ...]
    territorial_aliases: Mapping[str, IvaTerritorialScope]
    customer_status_aliases: Mapping[str, CustomerTaxStatus]

    @property
    def territorial_scope_set(self) -> frozenset[IvaTerritorialScope]:
        """Return all territorial tokens declared by the selected fact."""
        return frozenset(self.territorial_scopes)

    @property
    def customer_tax_status_set(self) -> frozenset[CustomerTaxStatus]:
        """Return all customer-status tokens declared by the selected fact."""
        return frozenset(self.customer_tax_statuses)

    def require_territorial_scope(self, value: object) -> IvaTerritorialScope:
        """Validate and return one registry-projected territorial token."""
        if isinstance(value, IvaTerritorialScope):
            token = value
        elif isinstance(value, str):
            raw = value.strip()
            if not raw:
                raise IvaValidationError("IVA territorial scope token must not be blank")
            if raw not in {str(item) for item in self.territorial_scopes}:
                raise IvaValidationError(f"IVA territorial scope {raw!r} is not registry-declared")
            token = IvaTerritorialScope(raw, _registry_validated=True)
        else:
            raise IvaValidationError("IVA territorial scope must be a string token")
        if token not in self.territorial_scope_set:
            raise IvaValidationError(f"IVA territorial scope {str(token)!r} is not registry-declared")
        return token

    def require_customer_tax_status(self, value: object) -> CustomerTaxStatus:
        """Validate and return one registry-projected customer-status token."""
        if isinstance(value, CustomerTaxStatus):
            token = value
        elif isinstance(value, str):
            raw = value.strip()
            if not raw:
                raise IvaValidationError("customer tax status token must not be blank")
            if raw not in {str(item) for item in self.customer_tax_statuses}:
                raise IvaValidationError(f"customer tax status {raw!r} is not registry-declared")
            token = CustomerTaxStatus(raw, _registry_validated=True)
        else:
            raise IvaValidationError("customer tax status must be a string token")
        if token not in self.customer_tax_status_set:
            raise IvaValidationError(f"customer tax status {str(token)!r} is not registry-declared")
        return token

    def territorial_scope_alias(self, alias: str) -> IvaTerritorialScope:
        """Return a named territorial alias from the selected fact."""
        try:
            return self.territorial_aliases[alias]
        except KeyError as exc:
            raise IvaValidationError(f"IVA territorial scope alias {alias!r} is not registry-declared") from exc

    def customer_tax_status_alias(self, alias: str) -> CustomerTaxStatus:
        """Return a named customer-status alias from the selected fact."""
        try:
            return self.customer_status_aliases[alias]
        except KeyError as exc:
            raise IvaValidationError(f"customer tax status alias {alias!r} is not registry-declared") from exc


class TransactionKind(str):
    """Opaque registry-projected kind-of-supply token."""

    __slots__ = ()

    @classmethod
    def __get_pydantic_core_schema__(cls, _source_type: object, _handler: object) -> object:
        """Expose the opaque token as a string to Pydantic without a catalogue."""
        return core_schema.no_info_after_validator_function(cls, core_schema.str_schema())

    @property
    def value(self) -> str:
        """Return the opaque token for string-oriented serialization."""
        return str(self)


@dataclass(frozen=True, slots=True)
class TransactionKindDefinition:
    """One registry-declared transaction-kind token and its semantics."""

    token: TransactionKind
    description: str
    legal_refs: str | None = None
    supply_nature: str | None = None
    oss_regime: str | None = None
    default_rate_kind: str | None = None


@dataclass(frozen=True, slots=True)
class TransactionKindCatalogue:
    """Typed projection of the dated IVA classification kind vocabulary."""

    definitions: tuple[TransactionKindDefinition, ...]
    common_semantics: str
    union_scheme_semantics: str

    @property
    def all_kinds(self) -> frozenset[TransactionKind]:
        """Return every registry-declared transaction-kind token."""
        return frozenset(definition.token for definition in self.definitions)

    def require(self, value: object) -> TransactionKind:
        """Validate one opaque token against this registry projection."""
        if isinstance(value, TransactionKind):
            token = value
        elif isinstance(value, str):
            token = TransactionKind(value.strip())
        else:
            raise IvaValidationError("transaction kind must be a string token")
        if not str(token):
            raise IvaValidationError("transaction kind token must not be blank")
        if token not in self.all_kinds:
            raise IvaValidationError(f"transaction kind {str(token)!r} is not registry-declared")
        return token

    def for_supply_nature(self, supply_nature: str) -> TransactionKind:
        """Return the unique kind projection for a registry supply-nature token."""
        matches = tuple(
            definition.token for definition in self.definitions if definition.supply_nature == supply_nature
        )
        if len(matches) != 1:
            raise IvaValidationError(
                f"supply nature {supply_nature!r} must map to exactly one transaction kind",
            )
        return matches[0]


def required_classification_entry(entries: Mapping[str, str], key: str) -> str:
    value = entries.get(key)
    if value is None or not value.strip():
        raise IvaValidationError(f"IVA classification mapping is missing {key!r}")
    return value.strip()


def classification_csv(entries: Mapping[str, str], key: str) -> tuple[str, ...]:
    try:
        tokens = unique_mapping_tokens(
            entries, key, subject="IVA classification mapping", requirement="must declare unique tokens"
        )
    except RegistryValidationError as error:
        message = str(error)
    else:
        return tokens
    raise IvaValidationError(message)


_TERRITORIAL_SCOPE_ALIAS_NAMES = frozenset({"mainland", "canarias", "ceuta_melilla", "eu_member", "third_country"})
_CUSTOMER_STATUS_ALIAS_NAMES = frozenset(
    {"b2b_registered", "b2b_not_registered", "b2c_consumer", "public_administration", "unknown"},
)


def _classification_vocabulary_group[T: StrictRegistryToken](
    entries: Mapping[str, str],
    *,
    prefix: str,
    order_key: str,
    token_type: type[T],
    alias_names: frozenset[str],
) -> tuple[tuple[T, ...], Mapping[str, T]]:
    """Project one membership order and its named aliases from fact 0083."""
    raw_tokens = classification_csv(entries, order_key)
    tokens: list[T] = []
    for raw_token in raw_tokens:
        declared = required_classification_entry(entries, f"{prefix}.{raw_token}.value")
        if declared != raw_token:
            raise IvaValidationError(
                f"IVA classification mapping {prefix}.{raw_token!s}.value declares {declared!r}, not {raw_token!r}",
            )
        tokens.append(token_type(raw_token, _registry_validated=True))
    declared_set = frozenset(str(token) for token in tokens)
    aliases: dict[str, T] = {}
    alias_prefix = f"{prefix}.alias."
    for key, value in entries.items():
        if not key.startswith(alias_prefix):
            continue
        alias = key.removeprefix(alias_prefix)
        if not alias or alias in aliases:
            raise IvaValidationError(f"duplicate IVA classification alias {alias!r}")
        raw_value = value.strip()
        if raw_value not in declared_set:
            raise IvaValidationError(
                f"IVA classification alias {key!r} names undeclared token {raw_value!r}",
            )
        aliases[alias] = token_type(raw_value, _registry_validated=True)
    if aliases.keys() != alias_names:
        missing = sorted(alias_names - aliases.keys())
        extra = sorted(aliases.keys() - alias_names)
        raise IvaValidationError(
            f"IVA classification aliases for {prefix!r} do not match the required projection "
            f"(missing={missing!r}, extra={extra!r})",
        )
    return tuple(tokens), MappingProxyType(aliases)


def resolve_iva_classification_catalogue(
    effective_date: date,
    *,
    operation: PinnedAuthorityOperation,
) -> IvaClassificationCatalogue:
    """Resolve the territorial and customer-status vocabulary from fact 0083."""
    resolved = registry_iva_classification_catalogue(effective_date, operation=operation)
    entries = mapping_entries(resolved, subject="IVA classification mapping")
    territorial_scopes, territorial_aliases = _classification_vocabulary_group(
        entries,
        prefix="territorial_scope",
        order_key="territorial_scope.order",
        token_type=IvaTerritorialScope,
        alias_names=_TERRITORIAL_SCOPE_ALIAS_NAMES,
    )
    customer_statuses, customer_status_aliases = _classification_vocabulary_group(
        entries,
        prefix="customer_tax_status",
        order_key="customer_tax_status.order",
        token_type=CustomerTaxStatus,
        alias_names=_CUSTOMER_STATUS_ALIAS_NAMES,
    )
    return IvaClassificationCatalogue(
        territorial_scopes=territorial_scopes,
        customer_tax_statuses=customer_statuses,
        territorial_aliases=territorial_aliases,
        customer_status_aliases=customer_status_aliases,
    )


def require_iva_territorial_scope(
    value: object,
    *,
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> IvaTerritorialScope:
    """Return a territorial scope only when 0083 declares it."""
    return resolve_iva_classification_catalogue(effective_date, operation=operation).require_territorial_scope(value)


def require_customer_tax_status(
    value: object,
    *,
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> CustomerTaxStatus:
    """Return a customer status only when 0083 declares it."""
    return resolve_iva_classification_catalogue(effective_date, operation=operation).require_customer_tax_status(value)


def territorial_scope_alias(
    alias: str,
    *,
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> IvaTerritorialScope:
    """Return one named territorial projection from fact 0083."""
    return resolve_iva_classification_catalogue(effective_date, operation=operation).territorial_scope_alias(alias)


def customer_tax_status_alias(
    alias: str,
    *,
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> CustomerTaxStatus:
    """Return one named customer-status projection from fact 0083."""
    return resolve_iva_classification_catalogue(effective_date, operation=operation).customer_tax_status_alias(alias)


def resolve_transaction_kind_catalogue(
    effective_date: date,
    *,
    operation: GovernedFactSource,
) -> TransactionKindCatalogue:
    """Resolve all transaction-kind membership through the 0083 fact query."""
    resolved = registry_iva_classification_catalogue(effective_date, operation=operation)
    entries = mapping_entries(resolved, subject="IVA classification mapping")
    definitions: list[TransactionKindDefinition] = []
    for token in classification_csv(entries, "transaction_kind.order"):
        prefix = f"transaction_kind.{token}"
        declared_token = required_classification_entry(entries, f"{prefix}.value")
        if declared_token != token:
            raise IvaValidationError(
                f"IVA classification mapping {prefix!r} declares value {declared_token!r}, not {token!r}",
            )
        definitions.append(
            TransactionKindDefinition(
                token=TransactionKind(token),
                description=required_classification_entry(entries, f"{prefix}.description"),
                legal_refs=entries.get(f"{prefix}.legal_refs"),
                supply_nature=entries.get(f"{prefix}.supply_nature"),
                oss_regime=entries.get(f"{prefix}.oss_regime"),
                default_rate_kind=entries.get(f"{prefix}.default_rate_kind"),
            ),
        )
    return TransactionKindCatalogue(
        definitions=tuple(definitions),
        common_semantics=required_classification_entry(entries, "transaction_kind.common_semantics"),
        union_scheme_semantics=required_classification_entry(entries, "transaction_kind.union_scheme_semantics"),
    )


def require_transaction_kind(
    value: object,
    *,
    effective_date: date,
    operation: GovernedFactSource,
) -> TransactionKind:
    """Return one registry-declared transaction-kind token or refuse it."""
    return resolve_transaction_kind_catalogue(effective_date, operation=operation).require(value)


# -- Criteria and classification records ----------------------------------


def domestic_rate_tier_is_required(
    *,
    issuer_residency: IvaTerritorialScope,
    customer_residency: IvaTerritorialScope,
    kind: TransactionKind,
    transaction_date: date,
    customer_tax_status: CustomerTaxStatus | None = None,
    art_69_dos_service: IvaArt69DosService | None = None,
    distance_sale_place: DistanceSalePlace | None = None,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Return whether any registry row this operation can reach derives its category from a rate tier.

    Asked of the registry-projected rows themselves rather than of a second
    list of exempt kinds or territories: the operation needs a tier exactly when
    its first matching row is a ``rate_categories[rate_tier]`` row. A still-open
    customer status is a union over every status, so an open status demands
    the tier rather than excusing it, and the direction is unioned the same
    way. Identification is probed absent: a row that needs one cannot then
    preempt a later rate-tier row, which errs toward asking. An unstated
    distance-sale place is likewise a union over every place it could become,
    so a sale that may yet prove taxable here is asked for its tier.
    """
    vocabulary = resolve_iva_classification_catalogue(transaction_date, operation=operation)
    rules = resolve_iva_classification_inputs(effective_date=transaction_date, operation=operation).rules
    statuses = (customer_tax_status,) if customer_tax_status is not None else vocabulary.customer_tax_statuses
    places = (distance_sale_place,) if distance_sale_place is not None else (None, *DistanceSalePlace)
    for status in statuses:
        for direction in InvoiceKind:
            for place in places:
                criteria = IvaInvoiceClassificationCriteria(
                    transaction_date=transaction_date,
                    issuer_residency=issuer_residency,
                    customer_residency=customer_residency,
                    customer_tax_status=status,
                    kind=kind,
                    direction=direction,
                    art_69_dos_service=art_69_dos_service,
                    distance_sale_place=place,
                )
                matched = next((rule for rule in rules if rule.predicate(criteria)), None)
                if matched is not None and matched.category is None:
                    return True
    return False


class IvaInvoiceClassificationCriteria(IvaStrictFrozen):
    """Input record for :func:`classify_iva`.

    Carries every axis the closed decision table inspects. The record is
    strict and frozen so it can be used as a dict key in upstream caches.

    **The two party facts are carried separately and are never derived from each
    other** (:class:`PartyFact`). The residency fields are the TERRITORIAL
    ESTABLISHMENT fact; the identification-state fields are the IVA
    IDENTIFICATION STATE fact. A party may hold a German identification while
    being established in Spain, or a Spanish one while established abroad — both
    are ordinary, and a model that could not express them forced the reader to
    pick one meaning for a value that had two.

    Attributes:
        transaction_date: When the supply takes place.
        issuer_residency: Where the issuer is ESTABLISHED — its sede or
            establecimiento permanente under Ley 37/1992 arts. 69-70. Never a
            statement about where it is registered. The field name keeps the
            role label; the type carries the territorial framing.
        customer_residency: The same for the customer.
        customer_tax_status: Customer's IVA status.
        kind: Kind of supply.
        direction: ``ISSUED`` or ``RECEIVED``.
        issuer_identification_state: The
            :class:`cadrumo.domain.iva.schema.EUMemberState` under whose IVA
            identification the issuer operates, where established. Optional
            independently of :attr:`issuer_residency`: an EU establishment does
            not supply an identification and an identification does not supply
            an establishment, so demanding one because of the other would be the
            conflation :class:`PartyFact` exists to end. Branches that need it
            declare so, and the producer demands it only for those.
        customer_identification_state: The same for the customer.
        distance_sale_place: Where an intra-community distance sale dispatched
            from Spain is located (:class:`DistanceSalePlace`), from the seller's
            LIVA art. 73 facts. ``None`` when they are unstated.
        rate_tier: Explicit rate-tier axis for ES-to-ES domestic rules.
    """

    transaction_date: date = Field(description="When the supply takes place.")
    issuer_residency: IvaTerritorialScope = Field(description="Where the issuer is established (LIVA arts. 69-70).")
    customer_residency: IvaTerritorialScope = Field(
        description="Where the customer is established (LIVA arts. 69-70).",
    )
    customer_tax_status: CustomerTaxStatus = Field(description="Customer's IVA status.")
    kind: TransactionKind = Field(description="Kind of supply.")
    direction: InvoiceKind = Field(description="ISSUED or RECEIVED.")
    issuer_identification_state: EUMemberState | None = Field(
        default=None,
        description="Member State of the issuer's IVA identification; independent of its establishment.",
    )
    customer_identification_state: EUMemberState | None = Field(
        default=None,
        description="Member State of the customer's IVA identification; independent of its establishment.",
    )
    art_69_dos_service: IvaArt69DosService | None = Field(
        default=None,
        description=(
            "The lettered item of Ley 37/1992 art. 69.Dos this service is, "
            "stated by the operator. Absent by default, and absence is not "
            "evidence that no item applies: an unstated service stays taxed in "
            "the TAI rather than being lifted out of it on a fact nobody gave."
        ),
    )
    distance_sale_place: DistanceSalePlace | None = Field(
        default=None,
        description=(
            "Where LIVA art. 68 locates an intra-community distance sale "
            "dispatched from Spain, read from the seller's art. 73 facts on the "
            "sale's date. Absent means unstated, never either place: such a "
            "sale is held until the facts are declared."
        ),
    )
    rate_tier: IvaRateKind | None = Field(
        default=None,
        description=(
            "Explicit rate-tier axis the caller resolves at invoice "
            "generation time. The classifier consults the registry-resolved "
            "rate/category mapping for ES-to-ES domestic rules. Ignored for "
            "non-domestic rules."
        ),
    )

    @model_validator(mode="after")
    def _validate_member_state_consistency(self) -> IvaInvoiceClassificationCriteria:
        """Keep criteria construction free of ambient registry access.

        Governed membership is checked by :func:`classify_iva`, where the
        caller-owned operation is available.  Pydantic model validators do not
        receive that operation, so validating through an ambient scope here
        would violate the composition boundary.
        """
        return self


class IvaClassificationResult(IvaStrictFrozen):
    """Output record returned by :func:`classify_iva`.

    Exposes the matched :class:`cadrumo.domain.iva.schema.IvaCategory`, the resolved
    :class:`cadrumo.domain.iva.schema.IvaRateRecord` (or ``None`` for rate-irrelevant
    categories), a reverse-charge flag, the matched rule identifier, and any
    free-form note the resolver emits (typically used for fall-through
    documentation).

    Attributes:
        category: Resolved IVA category.
        rate: Applicable :class:`cadrumo.domain.iva.schema.IvaRateRecord`, when relevant.
        requires_reverse_charge: ``True`` when the rule triggers
            *inversión del sujeto pasivo*.
        matched_rule_id: Stable rule identifier (e.g.
            supplied by the selected registry revision.
        notes: Free-form explanatory note.
        effective_date: Operation date whose catalogues the classification was resolved under.
        consumes_party_facts: Which :class:`PartyFact` values the matched branch
            actually turns on. This is how a producer assembling the criteria
            learns what to demand without holding a second copy of the law: it
            asks the table which facts the branch consumes rather than
            hand-writing a rule about the territorial scopes, which is the
            duplication the lazy-requirement mechanism already refuses
            elsewhere. Defaults to BOTH facts, so a row or result that forgets
            to declare demands everything — the fail-toward-asking direction,
            and the one where forgetting costs a question rather than a silent
            classification on a fact nobody supplied.
        place_of_supply: The registry row that grounds the matched rule's
            placement in the operation's filing year — which provision locates
            the operation, and whether that provision fixes the nature of the
            supply. :func:`classify_iva` always stamps it; ``None`` survives
            only on a result assembled by hand, and therefore means "no
            placement was resolved", never "the resolution failed". A lookup
            that fails raises out of :func:`classify_iva` instead of arriving
            here as an absence.

            Read the nature off
            :attr:`~cadrumo.domain.iva.place_of_supply.IvaPlaceOfSupplyRule.supply_nature`:
            a ``None`` there is the third state, and it is a statement about
            the statute — the cited provisions are silent on whether goods or
            services were supplied. It is never an unfilled row.

            What this carries is registry-declared authority for the rule the
            table matched. It is not an AEAT ruling on the specific operation,
            and a consumer must not present it as one.
    """

    category: IvaCategory = Field(description="Resolved IVA category.")
    rate: IvaRateRecord | None = Field(default=None, description="Applicable :class:`IvaRateRecord`, when relevant.")
    requires_reverse_charge: bool = Field(default=False, description="True ⇒ inversión del sujeto pasivo.")
    matched_rule_id: str = Field(description="Stable rule id supplied by registry authority.")
    notes: str = Field(default="", description="Free-form explanatory note.")
    consumes_party_facts: frozenset[PartyFact] = Field(
        default=frozenset(PartyFact),
        description="Which :class:`PartyFact` values the matched branch turns on.",
    )
    exemption_article: IvaExemptionArticle | None = Field(
        default=None,
        description=(
            "Optional Ley 37/1992 Art. 20 sub-article discriminator. Stamped"
            " only when ``category`` is the registry-declared domestic-exempt token"
            " and the classification chain (or operator) has determined the"
            " specific sub-article. It adds classification context without"
            " creating a separate Modelo 303 route."
        ),
    )
    effective_date: date = Field(description="Operation date whose catalogues the classification was resolved under.")
    place_of_supply: IvaPlaceOfSupplyRule | None = Field(
        default=None,
        description=(
            "Registry-declared grounding of the matched rule's placement:"
            " which provision locates the operation, and whether that"
            " provision fixes the supply's nature. Stamped by"
            " :func:`classify_iva`; ``None`` means no placement was resolved,"
            " not that resolving one failed. A ``supply_nature`` of ``None``"
            " inside the row means the cited articles are silent on the"
            " nature. Registry authority, not an AEAT ruling on the"
            " operation."
        ),
    )

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _exemption_article_consistent_with_category(self) -> IvaClassificationResult:
        """Keep the Art. 20 discriminator coupled to a domestic-exempt result."""
        from ..calculations.registry.iva_category_catalogue import require_iva_category

        if self.exemption_article is not None and self.category != require_iva_category(
            "domestic_exempt",
            effective_date=self.effective_date,
            authority=require_governed_fact_authority(None, subject="require iva category"),
        ):
            raise IvaValidationError(
                f"exemption_article {self.exemption_article.value!r} is only valid when "
                f"category is DOMESTIC_EXEMPT; got category {self.category.value!r}",
            )
        return self


def domestic_categories_by_rate_kind(
    mapping: Mapping[IvaRateKind, IvaCategory] | None = None,
) -> Mapping[IvaRateKind, IvaCategory]:
    """Expose a registry-projected rate/category mapping as a read-only view."""
    if mapping is None:
        raise IvaValidationError("IVA rate/category mapping must be supplied by registry authority")
    return MappingProxyType(dict(mapping))


def rate_kind_for_domestic_category(
    category: IvaCategory,
    mapping: Mapping[IvaRateKind, IvaCategory] | None = None,
) -> IvaRateKind | None:
    """Resolve a domestic category through a caller-supplied registry mapping."""
    if mapping is None:
        raise IvaValidationError("IVA rate/category mapping must be supplied by registry authority")
    return next((tier for tier, mapped_category in mapping.items() if mapped_category == category), None)


class IvaClassificationRule(NamedTuple):
    """One registry-projected classification row consumed by the evaluator."""

    rule_id: str
    predicate: Callable[[IvaInvoiceClassificationCriteria], bool]
    category: IvaCategory | None = None
    description: str = ""
    consumes: frozenset[PartyFact] = frozenset[PartyFact]()
    requires_reverse_charge: bool = False


@dataclass(frozen=True, slots=True)
class IvaClassificationInputs:
    """Complete typed projection consumed by the IVA classifier.

    The fact registry stores rule predicates as a small declarative language.
    This record is the only boundary that turns that language into executable
    predicates and rate/category mappings; the evaluator itself remains a
    generic first-match consumer.
    """

    rules: tuple[IvaClassificationRule, ...]
    rate_categories: Mapping[IvaRateKind, IvaCategory]
    rate_territories: frozenset[IvaTerritorialScope]


@dataclass(frozen=True, slots=True)
class _ClassificationInputsKey:
    """The date a shared classification projection is resolved for, besides the generation."""

    effective_date: date


def resolve_iva_classification_inputs(
    *,
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> IvaClassificationInputs:
    """Project the dated classification fact into typed evaluator inputs.

    The projection reads only the published registry of ``operation``'s pinned
    generation, so its predicates are compiled once per generation and date and
    shared by every later read; a reader of another generation compiles afresh.
    """
    return operation.retained_projection(
        _ClassificationInputsKey(effective_date=effective_date),
        kind=IvaClassificationInputs,
        build=lambda: _build_iva_classification_inputs(effective_date=effective_date, operation=operation),
    )


def _build_iva_classification_inputs(
    *,
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> IvaClassificationInputs:
    from ..calculations.registry.iva_category_catalogue import resolve_iva_category_catalogue
    from ..calculations.registry.iva_rate_kind_catalogue import resolve_iva_rate_kind_catalogue

    resolved = registry_iva_classification_catalogue(effective_date, operation=operation)
    entries = mapping_entries(resolved, subject="IVA classification mapping")
    vocabulary = resolve_iva_classification_catalogue(effective_date, operation=operation)
    kind_catalogue = resolve_transaction_kind_catalogue(effective_date, operation=operation)
    category_catalogue: IvaCategoryCatalogue = resolve_iva_category_catalogue(
        effective_date=effective_date,
        authority=operation,
    )
    rate_catalogue: IvaRateKindCatalogue = resolve_iva_rate_kind_catalogue(
        effective_date=effective_date,
        authority=operation,
    )

    rate_categories = resolve_rate_category_mapping(entries, rate_catalogue, category_catalogue)
    rate_territories = resolve_rate_territories(entries, vocabulary)
    rules = resolve_classification_rules(
        entries,
        vocabulary=vocabulary,
        kind_catalogue=kind_catalogue,
        category_catalogue=category_catalogue,
        effective_date=effective_date,
        operation=operation,
    )
    return IvaClassificationInputs(
        rules=rules,
        rate_categories=MappingProxyType(rate_categories),
        rate_territories=rate_territories,
    )


# -- Public resolver ------------------------------------------------------


def classify_iva(
    criteria: IvaInvoiceClassificationCriteria,
    *,
    rules: Iterable[IvaClassificationRule] | None = None,
    rate_categories: Mapping[IvaRateKind, IvaCategory] | None = None,
    rate_territories: frozenset[IvaTerritorialScope] | None = None,
    operation: PinnedAuthorityOperation,
) -> IvaClassificationResult:
    """Evaluate registry-projected rows in their supplied order.

    This function intentionally has no module-owned table or fallthrough row.
    ``rules`` and the ``rate_categories`` / ``rate_territories`` mappings are
    registry projections; when omitted they are projected from ``operation``
    for the criteria's transaction date.
    """
    from ..calculations.registry.iva_category_catalogue import resolve_iva_category_catalogue
    from ..calculations.registry.iva_legal_vocabulary import resolve_iva_art69_dos_service_catalogue
    from ..calculations.registry.iva_rate_kind_catalogue import resolve_iva_rate_kind_catalogue

    registry_iva_classification_catalogue(criteria.transaction_date, operation=operation)
    vocabulary = resolve_iva_classification_catalogue(criteria.transaction_date, operation=operation)
    category_catalogue = resolve_iva_category_catalogue(
        effective_date=criteria.transaction_date,
        authority=operation,
    )
    rate_catalogue = resolve_iva_rate_kind_catalogue(
        effective_date=criteria.transaction_date,
        authority=operation,
    )
    vocabulary.require_territorial_scope(criteria.issuer_residency)
    vocabulary.require_territorial_scope(criteria.customer_residency)
    vocabulary.require_customer_tax_status(criteria.customer_tax_status)
    if criteria.art_69_dos_service is not None:
        resolve_iva_art69_dos_service_catalogue(
            effective_date=criteria.transaction_date,
            authority=operation,
        ).require(criteria.art_69_dos_service)
    resolve_transaction_kind_catalogue(
        criteria.transaction_date,
        operation=operation,
    ).require(criteria.kind)
    if criteria.rate_tier is not None:
        rate_catalogue.require(criteria.rate_tier)
    if rules is None:
        # The rows come from the same pinned authority the vocabulary did.
        registry_inputs = resolve_iva_classification_inputs(
            effective_date=criteria.transaction_date,
            operation=operation,
        )
        rules = registry_inputs.rules
        if rate_categories is None:
            rate_categories = registry_inputs.rate_categories
        if rate_territories is None:
            rate_territories = registry_inputs.rate_territories
    projected_rules = tuple(rules)
    result = first_matching_classification(
        projected_rules,
        criteria,
        category_catalogue=category_catalogue,
        rate_catalogue=rate_catalogue,
        rate_categories=rate_categories,
        rate_territories=rate_territories,
        operation=operation,
    )
    if result is not None:
        return result
    return fallback_classification(projected_rules, criteria, category_catalogue, operation)


__all__ = [
    "CustomerTaxStatus",
    "DistanceSalePlace",
    "IvaClassificationCatalogue",
    "IvaClassificationInputs",
    "IvaClassificationResult",
    "IvaClassificationRule",
    "IvaInvoiceClassificationCriteria",
    "PartyFact",
    "TransactionKind",
    "TransactionKindCatalogue",
    "TransactionKindDefinition",
    "classify_iva",
    "customer_tax_status_alias",
    "distance_sale_place",
    "domestic_categories_by_rate_kind",
    "rate_kind_for_domestic_category",
    "require_customer_tax_status",
    "require_iva_territorial_scope",
    "require_transaction_kind",
    "resolve_iva_classification_catalogue",
    "resolve_iva_classification_inputs",
    "resolve_transaction_kind_catalogue",
    "territorial_scope_alias",
]
