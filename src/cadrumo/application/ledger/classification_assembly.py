"""Assemble the criteria the IVA rule table consumes, or refuse and say what is missing.

The rule table in :mod:`domain.iva` has always been complete and has never been
reachable: its criteria record was constructed nowhere in production — only in
its own docstring example and in tests — so no real document ever met it. This
module is the missing producer.

**It refuses far more often than it answers, and that is the deliverable.** An
unreachable classifier replaced by one that answers on incomplete evidence
would be a worse product, not a better one: the gap stops being visible and
starts being a number on a filing. So every input the table needs is either
established or named as missing, and a refusal lists exactly which authority
would settle it.

Two of those authorities are absent by design rather than by omission:

**Registration status needs VIES.** A printed IVA identifier establishes that
someone is acting as a taxable person, not that their number is registered and
valid — and the registered status is what triggers the intra-community supply
exemption. Inferring it from a printed number would zero-rate a taxable sale on
evidence nobody verified.

That refusal is real, and it is also **lazy**: it is only raised where the
answer could change the verdict. The domestic rule consults the customer's
status ONLY to route the three reverse-charge kinds and the exempt immovable
supply, none of which a printed goods-or-services reading can produce — so on an
ordinary domestic invoice every status reaches the identical category, and
demanding one asked the operator a question with no consequence on the commonest
document there is. The same table that judges the supply nature judges this,
by the same means and under the same fail-toward-asking rule.

**Spanish territorial scope needs sub-national evidence.** A country code names
the State while the IVA territory inside it stays undetermined, and Spain holds
three that the law treats differently. The printed postal code is that
sub-national evidence — its first two digits are the province — so a Spanish
party is now resolved from the country and postal codes together.

Two limits on that join, both deliberate. It is gated on Spain having been
NAMED, never on the country resolver merely returning nothing, because
five-digit postal codes are not unique to Spain. And an absent or unreadable
postal code refuses rather than resolving to the mainland: the peninsula is the
majority population, so that default would be invisible in testing while placing
Canarian and Ceutan parties inside a territory their operations are not subject
to.

**What still does not resolve is an ordinary domestic invoice**, and the reason
is upstream of this module. Establishment evidence reaches it as a printed
country code, and a domestic Spanish invoice frequently prints no country at all
while its bare tax identifier carries no country prefix. A valid Spanish tax
identifier cannot stand in for one: the non-resident CIF leader, the K/L/M
identifiers issued to Spaniards abroad and to non-residents, and the NIE series
all belong to parties who are not established in Spain — and establishment for
IVA is the sede de actividad, not tax registration. So that population refuses
here, correctly, until the evidence question is settled.

**A party's IVA identification is a THIRD thing, asked separately and demanded
rarely.** Where a party is established and which Member State identifies it are
two facts (:class:`~domain.iva.classification.PartyFact`), and this module resolves them from
different evidence on purpose: the identification from the party's own printed
IVA number, which settles it decisively because registration is precisely what
it asserts; the establishment from the country and postal evidence, which no
registration can supply on either side. The identification is then demanded only
where the branch the operation reaches declares it consumed — the
intra-community families, whose treatment is reported against a NIF-IVA — so the
foreign goods population resolves with no operator question while a domestic
invoice is never asked for a number its treatment does not turn on.

Both are settleable by an explicit operator assertion, which is the sanctioned
path until those authorities exist. An assertion is the operator's claim, made
knowingly; a default would be ours, made silently.

See Also:
    :func:`~domain.iva.classification.classify_iva`
        The single rule table. This module produces its input and never
        duplicates its decisions.
    :class:`~application.ledger.classifier_inputs.ClassifierInputs`
        The evidence-and-profile facts this assembly draws on.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, NamedTuple

from pydantic import BaseModel, Field

from ...core.classifier_input_source import ClassifierInputSource, CounterpartyTaxablePersonStatus
from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.iva.classification import (
    CustomerTaxStatus,
    DistanceSalePlace,
    IvaClassificationRule,
    IvaInvoiceClassificationCriteria,
    PartyFact,
    TransactionKind,
    classify_iva,
    customer_tax_status_alias,
    resolve_iva_classification_catalogue,
    resolve_iva_classification_inputs,
)
from ...domain.iva.establishment import (
    SPAIN_COUNTRY_CODE,
    StatedCountryCodeStatus,
    stated_country_code_status,
    territorial_scope_for_country,
    territorial_scope_for_spanish_postal_code,
)
from ...domain.iva.identification import identification_state_for_printed_tax_identifier
from ...domain.iva.schema import EUMemberState, InvoiceKind, IvaCategory, IvaRateKind, IvaTerritorialScope
from ...domain.iva.supply_nature import SupplyNature
from . import classification_assembly_rules

if TYPE_CHECKING:
    from ...domain.iva.classification import IvaClassificationResult
    from .classifier_inputs import ClassifierInputs

__all__ = [
    "ClassificationAssembly",
    "DeclaredFact",
    "DeclaredFacts",
    "MissingClassifierInput",
    "assemble_classification_criteria",
    "classify_from_assembled_criteria",
]


class MissingClassifierInput(BaseModel):
    """One input the table needs that the evidence did not establish.

    Attributes:
        field: The criteria field that could not be filled.
        reason: What was tried and why it did not settle the question.
        settled_by: The authority or assertion that would settle it. Never
            empty — a refusal an operator cannot act on is a dead end.
    """

    model_config = STRICT_FROZEN_CONFIG

    field: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    settled_by: str = Field(min_length=1)


class ClassificationAssembly(BaseModel):
    """Either the assembled criteria, or every input that stopped it.

    Attributes:
        criteria: The record the rule table consumes, when every input was
            established. ``None`` otherwise.
        missing: What stopped it. Empty exactly when ``criteria`` is present.
        transaction_date: The date the dated vocabularies were read on, when the
            document established one. ``None`` exactly when the date itself is
            among ``missing``; consumers then have no coordinate to read a dated
            catalogue on and leave their question unresolved.
    """

    model_config = STRICT_FROZEN_CONFIG

    criteria: IvaInvoiceClassificationCriteria | None = None
    missing: tuple[MissingClassifierInput, ...] = ()
    transaction_date: date | None = None

    @property
    def assembled(self) -> bool:
        """Return whether the criteria were fully established."""
        return self.criteria is not None


class _InitialClassificationState(NamedTuple):
    missing: tuple[MissingClassifierInput, ...]
    supply_nature: SupplyNature | None
    status: CustomerTaxStatus | None
    issuer_scope: IvaTerritorialScope | None
    customer_scope: IvaTerritorialScope | None
    issuer_state: EUMemberState | None
    customer_state: EUMemberState | None


#: Every status the customer could actually turn out to have.
#:
#: The probe ranges over the WHOLE enum rather than a curated subset, because a
#: subset would be a second judgement about which statuses are plausible — and
#: the point of the probe is to decide indifference without judging the customer
#: at all. Deriving it from the registry projection also means a new status joins
#: the sweep when the selected fact revision declares it.
def _status_candidates(*, effective_date: date, operation: PinnedAuthorityOperation) -> tuple[CustomerTaxStatus, ...]:
    """Return every status the 0083 classification fact projects on ``effective_date``."""
    return resolve_iva_classification_catalogue(effective_date, operation=operation).customer_tax_statuses


#: The status supplied on a branch whose treatment cannot turn on it.
#:
#: The unresolved status is not a substantive member, and this is the safety
#: asymmetry rather than a naming preference. Every status predicate in the
#: rule table tests for a substantive member, so the unresolved status
#: satisfies none of them and cannot trigger a rule on evidence nobody supplied
#: — where a substantive
#: placeholder would rest entirely on the probe having been right. It is also
#: simply true: the registry documents this projection as counterparty status
#: unresolved, which is exactly what happened.
def _undetermined_status(*, effective_date: date, operation: PinnedAuthorityOperation) -> CustomerTaxStatus:
    """Return the registry-declared unresolved-status projection on ``effective_date``."""
    return customer_tax_status_alias("unknown", effective_date=effective_date, operation=operation)


def _customer_tax_status_gap(inputs: ClassifierInputs) -> MissingClassifierInput:
    """Say why the evidence could not settle the customer's IVA status.

    The printed identifier is deliberately NOT consulted as a source of the
    registered status. It establishes a taxable person; the registry's
    registered-status projection asserts a *valid* registration and is the trigger for the intra-community
    supply exemption, so bridging the two would let an unverified number
    zero-rate a taxable sale.
    """
    established = inputs.counterparty_taxable_person
    reason = (
        "the document printed a counterparty tax identifier, which establishes a taxable person "
        "but not a valid registration"
        if established is CounterpartyTaxablePersonStatus.TAXABLE_PERSON
        else "the document printed no counterparty tax identifier, so nothing was established"
    )
    return MissingClassifierInput(
        field="customer_tax_status",
        reason=reason,
        settled_by="a VIES verification, or an explicit operator assertion of the customer's IVA status",
    )


def names_spain(country_code: str | None) -> bool:
    """Whether the printed country evidence POSITIVELY names Spain.

    Asked instead of reading the country resolver's ``None`` as "Spanish",
    because that return collapses three different situations: an absent code, a
    code too malformed to be one, and Spain. Measured against the live resolver,
    every one of ``None``, ``''``, ``'ESP'``, ``'E1'`` and ``'ES'`` yields
    ``None``, so a caller branching on it cannot tell "the operator must supply a
    country" from "the operator must supply a postal code".

    That distinction is load-bearing here rather than cosmetic: a postal code is
    consulted only when Spain was named, so reading absence as Spain would feed
    a foreign five-digit code to the Spanish province lookup.

    Compares against the shipped ``SPAIN_COUNTRY_CODE`` after the same trim and
    case fold the resolver applies, and deliberately re-derives no shape check —
    only ``ES`` can equal the constant, so the well-formedness question never
    arises and there is no second copy of it to drift.
    """
    return (country_code or "").strip().upper() == SPAIN_COUNTRY_CODE


def _unresolved_country_reason(
    country_code: str | None,
    *,
    operation: PinnedAuthorityOperation,
) -> str:
    """Say why a stated country code established nothing, in the operator's terms.

    Three outcomes, and they need different things done to them. A code in an
    ISO user-assigned range names no country by construction, so the document is
    wrong and the operator corrects it. A well-formed code the bundled
    vocabulary does not carry may name a real jurisdiction, so the gap is ours
    and re-reading the document settles nothing. Anything that is not a
    two-letter code at all is a reading failure.

    Which one applies is asked of
    :func:`~domain.iva.establishment.stated_country_code_status` rather than re-derived, so
    the boundary that narrowed the rung and the sentence explaining the refusal
    cannot drift apart.
    """
    status = stated_country_code_status(country_code, operation=operation)
    if status is StatedCountryCodeStatus.UNASSIGNED:
        return (
            f"the printed country code {country_code!r} is reserved by ISO 3166-1 to name no country, "
            "so it established nothing about where this party is"
        )
    if status is StatedCountryCodeStatus.UNCATALOGUED:
        return (
            f"the printed country code {country_code!r} is not carried by this system's country "
            "vocabulary, so nothing can yet be said about where this party is established"
        )
    return (
        f"the printed country code {country_code!r} is not a well-formed two-letter country code, "
        "so it established nothing about where this party is"
    )


def _scope(
    country_code: str | None,
    postal_code: str | None,
    *,
    field: str,
    asserted: IvaTerritorialScope | None,
    effective_date: date | None,
    operation: PinnedAuthorityOperation,
) -> tuple[IvaTerritorialScope | None, MissingClassifierInput | None]:
    """Resolve one party's territorial scope from its printed establishment evidence.

    Two halves, asked in order. The country code answers for a foreign party and
    stops at the border for a Spanish one, because Spain holds three IVA
    territories the law treats differently and a country code cannot separate
    them. The postal code answers the sub-national half: its first two digits are
    the province.

    **The postal half is gated on Spain having been NAMED**, never on the country
    half merely having returned nothing. Five-digit postal codes are not unique to
    Spain, so consulting the Spanish province lookup without country evidence
    would read a French or German code as a Spanish province — the restrictive
    default one level below the country axis that already refuses it.

    **An unreadable postal code refuses rather than resolving to the mainland.**
    The peninsula is the majority population, so that default would be invisible
    in testing while placing Canarian and Ceutan parties inside a territory their
    operations are not subject to. The resolver already refuses it; the refusal is
    repeated here because a caller is free to substitute its own default for the
    resolver's ``None``, and this is the caller.
    """
    if asserted is not None:
        return asserted, None
    if effective_date is None:
        # The territorial vocabulary is read on the operation's date, never on the
        # day the program runs. Evidence that is present waits for that date, which
        # the caller records as its own gap; a party stating no country at all is
        # reported here as it is with a date.
        if (country_code or "").strip():
            return None, None
        return None, MissingClassifierInput(
            field=field,
            reason="no country code was established for this party",
            settled_by="a printed country code for this party, or an explicit operator assertion of the territory",
        )
    resolved = territorial_scope_for_country(country_code, effective_date=effective_date, operation=operation)
    if resolved is not None:
        return resolved, None

    if names_spain(country_code):
        territory = territorial_scope_for_spanish_postal_code(
            postal_code, effective_date=effective_date, operation=operation
        )
        if territory is not None:
            return territory, None
        reason = (
            "the printed country code names Spain, whose three IVA territories are treated "
            "differently by law, and no readable postal code established which one"
        )
        settled_by = "a printed postal code for this party, or an explicit operator assertion of the territory"
    elif (country_code or "").strip():
        # Two different failures reach here and the operator's next move differs
        # between them, so the reason must not flatten them. A code the closed
        # vocabulary does not carry IS well-formed -- saying it is malformed
        # would send the operator to re-read a field that reads perfectly. The
        # status axis owns the distinction; nothing about it is re-derived here.
        reason = _unresolved_country_reason(country_code, operation=operation)
        settled_by = "a printed two-letter country code for this party, or an explicit operator assertion"
    else:
        reason = "no country code was established for this party"
        settled_by = "a printed country code for this party, or an explicit operator assertion of the territory"

    return None, MissingClassifierInput(field=field, reason=reason, settled_by=settled_by)


def _identification_state(
    printed_identifier: str | None,
    *,
    asserted: EUMemberState | None,
    operation: PinnedAuthorityOperation,
) -> EUMemberState | None:
    """Resolve which Member State IVA-identifies a party, from registration evidence.

    **The printed IVA number is decisive here and is not corroborated**, which
    inverts how the same evidence is treated one axis over. The identification
    state asks which State registered the party, and a number the party printed
    under that State's own VIES structure is exactly that answer — there is no
    further inference between the evidence and the fact for a second rung to
    confirm. The establishment axis refuses the identical evidence for the
    opposite reason: there the inference is the whole distance, and every Member
    State registers non-residents on the same terms Spain does.

    **The printed address country is deliberately NOT consulted.** It was, and
    that was the conflation reappearing on the axis that names it: an address is
    a statement about where a party IS, and reading a registration off it
    manufactured a German identification from a German address for a party that
    might be identified anywhere. A party's own printed number, or an explicit
    assertion, are the two things that can settle this.

    Returns:
        The Member State, or ``None`` when nothing established it. ``None`` is
        not a refusal: whether it must be settled is the consuming branch's
        question, asked in :func:`assemble_classification_criteria` against the
        table's own declaration.
    """
    if asserted is not None:
        return asserted
    return identification_state_for_printed_tax_identifier(printed_identifier, operation=operation)


def _identification_gap(field: str) -> MissingClassifierInput:
    """Say why the evidence could not settle a party's IVA identification state."""
    return MissingClassifierInput(
        field=field,
        reason=(
            "this operation's treatment is reported against the party's NIF-IVA, and no printed "
            "IVA number established which Member State identifies it"
        ),
        settled_by=(
            "a printed intra-community IVA number for this party, or an explicit operator assertion "
            "of the Member State that identifies it"
        ),
    )


class DeclaredFact[T](BaseModel):
    """One fact supplied to the criteria, beside who established it.

    The value and its attribution travel together because they are one claim.
    Passing the value alone -- which the flat ``asserted_*`` parameters this
    replaces did -- loses WHO said it at the boundary, and the provenance stamp
    then has to guess or stay silent about a fact the classification stood on.

    Attributes:
        value: The fact itself, in its own closed type.
        source: Who established it. Reuses the shipped
            :class:`~core.classifier_input_source.ClassifierInputSource` rather than declaring a second
            source vocabulary: the audit envelope already speaks it, so one
            spelling flows from this channel through
            :class:`~application.ledger.classifier_inputs.ClassifierInputFact` to the stamp. A
            private enum here would have been a second authority on the one
            question "who says so".
    """

    model_config = STRICT_FROZEN_CONFIG

    value: T
    source: ClassifierInputSource


class DeclaredFacts(BaseModel):
    """Every fact supplied into one classification, whoever established it.

    **Extended by adding a FIELD, never a second route.** This is the whole
    reason it is a model rather than more keyword parameters: a later stage with
    a new fact to contribute adds an attribute here and the assembly, the
    envelope and the stamp carry it without a new channel. A second supply route
    would fork the attribution the same way the four flat parameters forked it,
    and the fork is invisible until an auditor asks who said what.

    Every field is optional. An absent fact is not a supplied ``None``: it means
    nobody established it, which is exactly what the assembly reports as a
    missing input rather than papering over.

    Attributes:
        supply_nature: What the operation supplies, where established.
        customer_tax_status: The customer's IVA status -- the sanctioned way to
            supply what a VIES consultation would otherwise settle.
        issuer_scope: Where the issuer is ESTABLISHED, where a country code
            cannot settle it. Never supplies the identification state: they are
            two facts (:class:`~domain.iva.classification.PartyFact`), and an operator
            asserting where a party operates from has not thereby said which
            State registered it.
        customer_scope: The customer's establishment, on the same terms.
        issuer_identification_state: Which Member State IVA-identifies the
            issuer, where no IVA number was printed to establish it. Never
            supplies the establishment, symmetrically.
        customer_identification_state: The same for the customer.
        distance_sale_place: Where LIVA art. 68 locates an intra-community
            distance sale the filer dispatches from Spain, derived from the
            filer's dated art. 73 profile facts. A fact about the seller, so it
            is the profile's to state and never the document's.
        stated_category: The IVA treatment the document's own machine-readable
            record declares. Supplied as a FACT rather than used as a category
            in its own right: it is evidence about the operation on the same
            footing as the country codes beside it, and
            :func:`resolve_ingestion_iva_category` is the one place it is
            weighed against what the rule table reaches.
    """

    model_config = STRICT_FROZEN_CONFIG

    supply_nature: DeclaredFact[SupplyNature] | None = None
    customer_tax_status: DeclaredFact[CustomerTaxStatus] | None = None
    issuer_scope: DeclaredFact[IvaTerritorialScope] | None = None
    customer_scope: DeclaredFact[IvaTerritorialScope] | None = None
    issuer_identification_state: DeclaredFact[EUMemberState] | None = None
    customer_identification_state: DeclaredFact[EUMemberState] | None = None
    distance_sale_place: DeclaredFact[DistanceSalePlace] | None = None
    stated_category: DeclaredFact[IvaCategory] | None = None


def _value_of[T](fact: DeclaredFact[T] | None) -> T | None:
    """Return a declared fact's value, or ``None`` when nobody declared it."""
    return None if fact is None else fact.value


def _scope_or_recorded_gap(
    missing: list[MissingClassifierInput],
    country_code: str | None,
    postal_code: str | None,
    *,
    field: str,
    asserted: IvaTerritorialScope | None,
    effective_date: date | None,
    operation: PinnedAuthorityOperation,
) -> IvaTerritorialScope | None:
    """Resolve one party's scope, recording rather than raising what stopped it.

    Asked of each party independently and accumulated into one list, so an
    operator missing both parties' evidence learns both at once.
    """
    scope, gap = _scope(
        country_code, postal_code, field=field, asserted=asserted, effective_date=effective_date, operation=operation
    )
    if gap is not None:
        missing.append(gap)
    return scope


def _gaps_reportable_before_placement(
    status: CustomerTaxStatus | None,
    supply_nature: SupplyNature | None,
    inputs: ClassifierInputs,
) -> list[MissingClassifierInput]:
    """Name the axes an incompletely-placed operation can still be asked about.

    Reported without consulting the table, because the table cannot be asked
    before the scopes resolve. The wording says so: each gap states that the
    operation is too incompletely placed to tell whether its treatment turns on
    the answer, rather than asserting that it does.
    """
    gaps: list[MissingClassifierInput] = []
    if status is None:
        gaps.append(_customer_tax_status_gap(inputs))
    if supply_nature is None:
        gaps.append(
            MissingClassifierInput(
                field="kind",
                reason=(
                    "no statutory citation on the document established whether it supplies goods "
                    "or services, and this operation is too incompletely placed to tell whether "
                    "its treatment turns on the answer"
                ),
                settled_by=(
                    "a printed statutory citation, or an explicit operator assertion of the supply "
                    "nature; resolving the other gaps may also settle it"
                ),
            ),
        )
    return gaps


def _status_axis_gap(
    probe: Callable[[CustomerTaxStatus, TransactionKind], IvaCategory],
    *,
    status: CustomerTaxStatus | None,
    kind_candidates: tuple[TransactionKind, ...],
    inputs: ClassifierInputs,
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> MissingClassifierInput | None:
    """Demand the customer's IVA status only where the table's verdict turns on it."""
    if status is not None:
        return None
    if not classification_assembly_rules.axis_forks_the_law(
        probe,
        slices=[
            (_status_candidates(effective_date=effective_date, operation=operation), (kind,))
            for kind in kind_candidates
        ],
        effective_date=effective_date,
        operation=operation,
    ):
        return None
    return _customer_tax_status_gap(inputs)


def _supply_nature_axis_gap(
    probe: Callable[[CustomerTaxStatus, TransactionKind], IvaCategory],
    *,
    supply_nature: SupplyNature | None,
    status_candidates: tuple[CustomerTaxStatus, ...],
    kind_candidates: tuple[TransactionKind, ...],
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> MissingClassifierInput | None:
    """Demand the supply nature only where the table's verdict turns on it."""
    if supply_nature is not None:
        return None
    if not classification_assembly_rules.axis_forks_the_law(
        probe,
        slices=[((candidate,), kind_candidates) for candidate in status_candidates],
        effective_date=effective_date,
        operation=operation,
    ):
        return None
    return MissingClassifierInput(
        field="kind",
        reason=(
            "no statutory citation on the document established whether it supplies goods "
            "or services, and this operation's treatment differs between them"
        ),
        settled_by="a printed statutory citation, or an explicit operator assertion of the supply nature",
    )


def _identification_axis_gap(
    consumption_probe: Callable[[CustomerTaxStatus, TransactionKind], frozenset[PartyFact]],
    *,
    counterparty_field: str,
    counterparty_state: EUMemberState | None,
    status_candidates: tuple[CustomerTaxStatus, ...],
    kind_candidates: tuple[TransactionKind, ...],
) -> MissingClassifierInput | None:
    """Demand the counterparty's NIF-IVA only where a reachable branch consumes it."""
    if counterparty_state is not None:
        return None
    if PartyFact.IVA_IDENTIFICATION_STATE not in classification_assembly_rules.facts_consumed(
        consumption_probe,
        status_candidates=status_candidates,
        kind_candidates=kind_candidates,
    ):
        return None
    return _identification_gap(counterparty_field)


def _unresolved_axis_gaps(
    criteria_for: Callable[[CustomerTaxStatus, TransactionKind], IvaInvoiceClassificationCriteria],
    *,
    transaction_date: date,
    status: CustomerTaxStatus | None,
    supply_nature: SupplyNature | None,
    counterparty_field: str,
    counterparty_state: EUMemberState | None,
    inputs: ClassifierInputs,
    operation: PinnedAuthorityOperation,
    rules: tuple[IvaClassificationRule, ...],
    rate_categories: Mapping[IvaRateKind, IvaCategory],
    rate_territories: frozenset[IvaTerritorialScope],
) -> list[MissingClassifierInput]:
    """Ask the rule table which still-undetermined axes could change THIS verdict.

    Each axis is asked lazily, in the order the assembler reports them: an axis
    the table treats identically across every value it could still take is not a
    gap, and demanding it would put a question to the operator that no branch
    this operation can reach would consult.
    """

    def _probe(status_candidate: CustomerTaxStatus, kind: TransactionKind) -> IvaCategory:
        return classify_iva(
            criteria_for(status_candidate, kind),
            operation=operation,
            rules=rules,
            rate_categories=rate_categories,
            rate_territories=rate_territories,
        ).category

    def _consumption_probe(
        status_candidate: CustomerTaxStatus,
        kind: TransactionKind,
    ) -> frozenset[PartyFact]:
        return classify_iva(
            criteria_for(status_candidate, kind),
            operation=operation,
            rules=rules,
            rate_categories=rate_categories,
            rate_territories=rate_territories,
        ).consumes_party_facts

    # What each axis could still be. An established axis contributes its one
    # value, so it holds genuinely fixed while the other is judged.
    status_candidates = (
        (status,) if status is not None else _status_candidates(effective_date=transaction_date, operation=operation)
    )
    kind_candidates = (
        (
            classification_assembly_rules.transaction_kind_for_nature(
                supply_nature, effective_date=transaction_date, operation=operation
            ),
        )
        if supply_nature is not None
        else classification_assembly_rules.transaction_kind_candidates(
            effective_date=transaction_date, operation=operation
        )
    )
    gaps = (
        _status_axis_gap(
            _probe,
            status=status,
            kind_candidates=kind_candidates,
            inputs=inputs,
            effective_date=transaction_date,
            operation=operation,
        ),
        _supply_nature_axis_gap(
            _probe,
            supply_nature=supply_nature,
            status_candidates=status_candidates,
            kind_candidates=kind_candidates,
            effective_date=transaction_date,
            operation=operation,
        ),
        _identification_axis_gap(
            _consumption_probe,
            counterparty_field=counterparty_field,
            counterparty_state=counterparty_state,
            status_candidates=status_candidates,
            kind_candidates=kind_candidates,
        ),
    )
    return [gap for gap in gaps if gap is not None]


def _initial_classification_state(
    *,
    transaction_date: date | None,
    declared: DeclaredFacts,
    issuer_country_code: str | None,
    customer_country_code: str | None,
    issuer_postal_code: str | None,
    customer_postal_code: str | None,
    issuer_identifier: str | None,
    customer_identifier: str | None,
    rate_tier: IvaRateKind | None,
    operation: PinnedAuthorityOperation,
) -> _InitialClassificationState:
    missing: list[MissingClassifierInput] = []
    supply_nature = _value_of(declared.supply_nature)
    status = _value_of(declared.customer_tax_status)
    issuer_scope = _scope_or_recorded_gap(
        missing,
        issuer_country_code,
        issuer_postal_code,
        field="issuer_residency",
        asserted=_value_of(declared.issuer_scope),
        effective_date=transaction_date,
        operation=operation,
    )
    customer_scope = _scope_or_recorded_gap(
        missing,
        customer_country_code,
        customer_postal_code,
        field="customer_residency",
        asserted=_value_of(declared.customer_scope),
        effective_date=transaction_date,
        operation=operation,
    )

    issuer_state = _identification_state(
        issuer_identifier,
        asserted=_value_of(declared.issuer_identification_state),
        operation=operation,
    )
    customer_state = _identification_state(
        customer_identifier,
        asserted=_value_of(declared.customer_identification_state),
        operation=operation,
    )

    if transaction_date is None:
        missing.append(
            MissingClassifierInput(
                field="transaction_date",
                reason="no invoice date was established",
                settled_by="the printed invoice date, or an explicit operator assertion",
            ),
        )

    # An undetermined status is passed as an OPEN axis rather than as a value,
    # so the tier is demanded alongside it instead of one round-trip later.
    # Which branches the law forks on is read on the transaction's date, so with
    # no date the tier demand cannot be decided; the missing date recorded above
    # is the gap the operator is asked for, never today's date.
    if (
        rate_tier is None
        and transaction_date is not None
        and classification_assembly_rules.domestic_rate_tier_is_reachable(
            issuer_scope,
            customer_scope,
            supply_nature,
            None if status == _undetermined_status(effective_date=transaction_date, operation=operation) else status,
            effective_date=transaction_date,
            operation=operation,
        )
    ):
        missing.append(
            MissingClassifierInput(
                field="rate_tier",
                reason=(
                    "the operation is domestic and no IVA rate tier was read from the document, "
                    "so the classifier cannot tell which domestic category applies"
                ),
                settled_by="the rate printed on the invoice lines, or an explicit operator assertion",
            ),
        )

    return _InitialClassificationState(
        missing=tuple(missing),
        supply_nature=supply_nature,
        status=status,
        issuer_scope=issuer_scope,
        customer_scope=customer_scope,
        issuer_state=issuer_state,
        customer_state=customer_state,
    )


def _transaction_kind_for(
    supply_nature: SupplyNature | None,
    *,
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> TransactionKind:
    """The transaction kind the supply nature selects, or the nature-indifferent one when none is settled."""
    if supply_nature is None:
        return classification_assembly_rules.transaction_kind_indifferent(
            effective_date=effective_date, operation=operation
        )
    return classification_assembly_rules.transaction_kind_for_nature(
        supply_nature,
        effective_date=effective_date,
        operation=operation,
    )


def assemble_classification_criteria(
    *,
    operation: PinnedAuthorityOperation,
    transaction_date: date | None,
    direction: InvoiceKind,
    inputs: ClassifierInputs,
    declared: DeclaredFacts,
    issuer_country_code: str | None = None,
    customer_country_code: str | None = None,
    issuer_postal_code: str | None = None,
    customer_postal_code: str | None = None,
    issuer_identifier: str | None = None,
    customer_identifier: str | None = None,
    rate_tier: IvaRateKind | None = None,
) -> ClassificationAssembly:
    """Assemble the rule table's criteria, or return every input that stopped it.

    Args:
        operation: Caller-owned pinned authority operation used for every
            dated classification and vocabulary projection.
        transaction_date: When the supply took place.
        direction: Issued or received, as the operator settled it at confirm.
        inputs: The evidence-and-profile facts collected for this document.
        declared: The facts supplied into this classification, each carrying who
            established it. Replaces the flat ``asserted_*`` parameters, which
            could carry a value but not its attribution.
        issuer_country_code: The issuer's printed country code, if any.
        customer_country_code: The customer's printed country code, if any.
        issuer_postal_code: The issuer's printed postal code, if any. Consulted
            only when the country evidence names Spain, to separate the three
            Spanish IVA territories a country code cannot tell apart.
        customer_postal_code: The same for the customer. Asked of each party
            independently, because an issuer in Las Palmas invoicing a customer
            in Madrid crosses a territorial boundary one shared code could not
            express.
        issuer_identifier: The issuer's printed tax identifier, if any. Read
            for the IVA IDENTIFICATION state only — a separate axis from the
            postal and country evidence above, which answer where the party is.
        customer_identifier: The same for the customer.
        rate_tier: The rate tier, required by the criteria model for ES-to-ES
            domestic operations.

    Returns:
        :class:`ClassificationAssembly`: the criteria, or the missing inputs.
    """
    initial = _initial_classification_state(
        transaction_date=transaction_date,
        declared=declared,
        issuer_country_code=issuer_country_code,
        customer_country_code=customer_country_code,
        issuer_postal_code=issuer_postal_code,
        customer_postal_code=customer_postal_code,
        issuer_identifier=issuer_identifier,
        customer_identifier=customer_identifier,
        rate_tier=rate_tier,
        operation=operation,
    )
    missing = list(initial.missing)
    supply_nature = initial.supply_nature
    status = initial.status
    issuer_scope = initial.issuer_scope
    customer_scope = initial.customer_scope

    issuer_state = initial.issuer_state
    customer_state = initial.customer_state

    if missing:
        # The probe needs otherwise-complete criteria, and this operation does
        # not have them -- so neither lazy question can be decided here. Both are
        # still REPORTED, because failing toward asking is the rule and because
        # dropping them would cost the accumulate-at-once property: an operator
        # resolving the other gaps would re-run only to meet a new one.
        missing.extend(_gaps_reportable_before_placement(status, supply_nature, inputs))
        # The identification is deliberately NOT reported here, and it is the one
        # place this function does not accumulate. The status and the nature are
        # reported because the table can be asked about them the moment the
        # scopes resolve, so naming them early costs nothing. Whether an
        # identification is needed is decided by the BRANCH, and no branch is
        # known yet -- so reporting it would put a NIF-IVA question on every
        # domestic invoice that merely lacks a country code, which is the exact
        # noise the per-branch demand exists to remove. The cost is one extra
        # round for the intra-community population, whose paper carries the
        # printed number that settles it anyway.
        return ClassificationAssembly(missing=tuple(missing), transaction_date=transaction_date)

    if issuer_scope is None or customer_scope is None or transaction_date is None:
        raise ValueError(
            "classification assembly recorded no missing input yet resolved no issuer scope, "
            "customer scope or transaction date",
        )
    projected = resolve_iva_classification_inputs(effective_date=transaction_date, operation=operation)

    def _criteria_for(
        status_candidate: CustomerTaxStatus,
        kind: TransactionKind,
    ) -> IvaInvoiceClassificationCriteria:
        return IvaInvoiceClassificationCriteria(
            transaction_date=transaction_date,
            issuer_residency=issuer_scope,
            customer_residency=customer_scope,
            customer_tax_status=status_candidate,
            kind=kind,
            direction=direction,
            issuer_identification_state=issuer_state,
            customer_identification_state=customer_state,
            distance_sale_place=_value_of(declared.distance_sale_place),
            rate_tier=rate_tier,
        )

    counterparty_field = classification_assembly_rules.counterparty_identification_field(direction)
    missing.extend(
        _unresolved_axis_gaps(
            _criteria_for,
            transaction_date=transaction_date,
            status=status,
            supply_nature=supply_nature,
            counterparty_field=counterparty_field,
            counterparty_state=classification_assembly_rules.state_for_field(
                counterparty_field,
                issuer=issuer_state,
                customer=customer_state,
            ),
            inputs=inputs,
            operation=operation,
            rules=projected.rules,
            rate_categories=projected.rate_categories,
            rate_territories=projected.rate_territories,
        ),
    )

    if missing:
        return ClassificationAssembly(missing=tuple(missing), transaction_date=transaction_date)

    criteria = _criteria_for(
        status if status is not None else _undetermined_status(effective_date=transaction_date, operation=operation),
        _transaction_kind_for(supply_nature, effective_date=transaction_date, operation=operation),
    )
    if _distance_sale_place_decides(criteria, projected.rules):
        return ClassificationAssembly(
            missing=(_distance_sale_place_gap(transaction_date, operation=operation),),
            transaction_date=transaction_date,
        )
    return ClassificationAssembly(transaction_date=transaction_date, criteria=criteria)


def _distance_sale_place_decides(
    criteria: IvaInvoiceClassificationCriteria,
    rules: tuple[IvaClassificationRule, ...],
) -> bool:
    """Return whether an unstated distance-sale place would change which row these criteria reach.

    Asked of the table's own rows rather than of a second statement of which
    operations are distance sales: only where the first matching row differs
    between the places the sale could be in does the place need to be stated.
    """
    if criteria.distance_sale_place is not None:
        return False
    reached = {
        next((rule.rule_id for rule in rules if rule.predicate(candidate)), None)
        for candidate in (
            criteria,
            *(criteria.model_copy(update={"distance_sale_place": place}) for place in DistanceSalePlace),
        )
    }
    return len(reached) > 1


def _distance_sale_place_gap(on: date, *, operation: PinnedAuthorityOperation) -> MissingClassifierInput:
    """Name the two profile facts a distance sale is held on, with the dated art. 73 limit."""
    from ...core.decimal.formatting import format_decimal
    from ...core.i18n.render import tr

    threshold = format_decimal(distance_sales_threshold(on=on, operation=operation), normalize=True)
    return MissingClassifierInput(
        field="distance_sale_place",
        reason=tr("ledger.classification.distance_sale_place.reason", threshold=threshold),
        settled_by=tr("ledger.classification.distance_sale_place.settled_by"),
    )


_DISTANCE_SALES_THRESHOLD_FACT_ID = "liva-art-73-distance-sales-threshold"


def distance_sales_threshold(*, on: date, operation: PinnedAuthorityOperation) -> Decimal:
    """Return the LIVA art. 73 limit on intra-community distance sales in force on ``on``."""
    from ...domain.calculations.registry.facts.resolution import ResolvedScalarFact, ScalarFactQuery
    from ...domain.calculations.registry.schema_base import DateAxis

    resolved = operation.resolve_governed_fact(
        ScalarFactQuery(
            fact_id=_DISTANCE_SALES_THRESHOLD_FACT_ID,
            date_axis=DateAxis.TRANSACTION_DATE,
            effective_date=on,
        )
    )
    if not isinstance(resolved, ResolvedScalarFact) or not isinstance(resolved.payload.value, Decimal):
        raise RegistryValidationError(f"{_DISTANCE_SALES_THRESHOLD_FACT_ID} must resolve to one decimal amount")
    return resolved.payload.value


def classify_from_assembled_criteria(
    assembly: ClassificationAssembly,
    *,
    operation: PinnedAuthorityOperation,
) -> IvaClassificationResult | None:
    """Run the single rule table over assembled criteria, or return ``None``.

    A thin call rather than a second decision surface. Every classification
    judgement stays in :func:`~domain.iva.classification.classify_iva`; this module's whole
    contribution is deciding whether the table may be consulted at all.
    """
    from ...domain.iva.classification import classify_iva

    if assembly.criteria is None:
        return None
    projected = resolve_iva_classification_inputs(
        effective_date=assembly.criteria.transaction_date,
        operation=operation,
    )
    return classify_iva(
        assembly.criteria,
        operation=operation,
        rules=projected.rules,
        rate_categories=projected.rate_categories,
        rate_territories=projected.rate_territories,
    )
