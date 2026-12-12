"""Lookup helpers for IVA registry data.

:func:`lookup_rate` resolves :class:`EUMemberState` and :class:`IvaRateKind`
queries into :class:`IvaRateRecord` records projected from governed-fact
authority results, always answering for a tier the member state has; a read from
the nearest edition is marked :attr:`IvaRateRecord.published_on_date` ``False``.
:func:`lookup_published_rate` refuses such a read, for a caller that checks a
stated figure against the rate: a projected rate prices, it proves nothing.
:func:`rate_table_covers` answers whether a published rate reaches a date;
:func:`coexisting_tier_rates` and :func:`rate_kinds_for_declared_rate` report the
tiers a date carries.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from ..calculations.registry.errors import GovernedFactNotApplicableError
from ..calculations.registry.eu_member_state_catalogue import require_eu_member_state
from ..calculations.registry.facts.resolution import (
    MappingFactQuery,
    ResolvedMappingFact,
)
from ..calculations.registry.facts.variants import FactSelector
from ..calculations.registry.governed_fact_editions import answer_per_edition
from ..calculations.registry.iva_rate_kind_catalogue import (
    require_iva_rate_kind,
    resolve_iva_rate_kind_catalogue,
)
from ..calculations.registry.iva_rate_role_catalogue import (
    IvaRateRole,
    resolve_iva_rate_role_catalogue,
)
from ..calculations.registry.schema_base import DateAxis
from .errors import IvaRateNotFoundError
from .rates import IVA_RATE_FACT_ID, rate_record_from_fact
from .schema import EUMemberState, IvaRateKind, IvaRateRecord

if TYPE_CHECKING:
    from ..calculations.registry.authority import PinnedAuthorityOperation
    from ..calculations.registry.facts.variants import GovernedFactVariant


#: The governed facts a declared rate's tier is read from: the rate schedule,
#: the words naming its tiers and roles, and the member states it covers.
DECLARED_RATE_FACTS: tuple[str, ...] = ("eu-member-state-catalogue", IVA_RATE_FACT_ID, "iva-rate-slot-catalogue")


def rate_vocabulary_date(on_date: date, operation: PinnedAuthorityOperation) -> date:
    """Return the coordinate a date's rate vocabulary is read at.

    A rate can be asked for a date older than the filing years; the words naming
    it are read at the nearest supported edge, never at that date.
    """
    return operation.supported_filing_years().date_envelope().clamp_coordinate(on_date)


def resolve_iva_rate(
    member_state: EUMemberState,
    kind: IvaRateKind,
    on_date: date,
    *,
    rate_role: IvaRateRole | str | None = None,
    operation: PinnedAuthorityOperation,
) -> ResolvedMappingFact:
    """Resolve one dated IVA rate fact and retain the complete authority provenance."""
    vocabulary_date = rate_vocabulary_date(on_date, operation)
    resolved_member_state = require_eu_member_state(member_state, effective_date=vocabulary_date, authority=operation)
    resolved_kind = require_iva_rate_kind(kind, effective_date=vocabulary_date, authority=operation)
    resolved_role = resolve_iva_rate_role_catalogue(
        effective_date=vocabulary_date,
        authority=operation,
    ).require(rate_role)
    resolved = operation.resolve_governed_fact(
        MappingFactQuery(
            fact_id=IVA_RATE_FACT_ID,
            date_axis=DateAxis.DEVENGO_DATE,
            effective_date=on_date,
            selectors=(
                FactSelector(name="member_state", value=resolved_member_state.value),
                FactSelector(name="kind", value=resolved_kind.value),
                FactSelector(name="rate_role", value=resolved_role.value),
            ),
        ),
    )
    if not isinstance(resolved, ResolvedMappingFact):
        raise ValueError("IVA rate fact must resolve as a mapping fact")
    return resolved


def _member_state_is_registered(
    member_state: EUMemberState,
    *,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Return whether the rate fact declares any variant for ``member_state``."""
    fact = operation.governed_fact(IVA_RATE_FACT_ID)
    return any(
        {selector.name: selector.value for selector in variant.selectors}.get("member_state") == member_state.value
        for variant in fact.variants
    )


def _rate_candidate_exists(
    member_state: EUMemberState,
    kind: IvaRateKind,
    on_date: date,
    *,
    rate_role: IvaRateRole | str | None = None,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Separate a genuine absence from an ambiguous authority resolution."""
    role = resolve_iva_rate_role_catalogue(
        effective_date=rate_vocabulary_date(on_date, operation),
        authority=operation,
    ).require(rate_role)
    fact = operation.governed_fact(IVA_RATE_FACT_ID)
    expected = {
        "member_state": member_state.value,
        "kind": kind.value,
        "rate_role": role.value,
    }
    return any(
        variant.date_axis is DateAxis.DEVENGO_DATE
        and variant.valid_from is not None
        and variant.valid_from <= on_date
        and (variant.valid_to is None or on_date <= variant.valid_to)
        and {selector.name: selector.value for selector in variant.selectors} == expected
        for variant in fact.variants
    )


def _rate_track_exists(
    member_state: EUMemberState,
    kind: IvaRateKind,
    on_date: date,
    *,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Return whether the member state has this tier's ordinary rate at any date."""
    role = resolve_iva_rate_role_catalogue(
        effective_date=rate_vocabulary_date(on_date, operation),
        authority=operation,
    ).default_role
    expected = {"member_state": member_state.value, "kind": kind.value, "rate_role": role.value}
    return any(
        {selector.name: selector.value for selector in variant.selectors} == expected
        for variant in operation.governed_fact(IVA_RATE_FACT_ID).variants
    )


def _in_force_rate_facts(
    member_state: EUMemberState,
    on_date: date,
    *,
    operation: PinnedAuthorityOperation,
) -> tuple[ResolvedMappingFact, ...]:
    """Resolve every IVA fact variant in force for a member state at one devengo date."""
    fact = operation.governed_fact(IVA_RATE_FACT_ID)
    candidates = _in_force_rate_variants(fact.variants, member_state, on_date)
    return tuple(_resolved_rate_variant(variant, member_state, on_date, operation=operation) for variant in candidates)


def _in_force_rate_variants(
    variants: tuple[GovernedFactVariant, ...],
    member_state: EUMemberState,
    on_date: date,
) -> tuple[GovernedFactVariant, ...]:
    return tuple(
        variant
        for variant in variants
        if _rate_variant_is_in_force(variant, on_date) and _rate_variant_matches_member_state(variant, member_state)
    )


def _rate_variant_is_in_force(variant: GovernedFactVariant, on_date: date) -> bool:
    return (
        variant.date_axis is DateAxis.DEVENGO_DATE
        and variant.valid_from is not None
        and variant.valid_from <= on_date
        and (variant.valid_to is None or on_date <= variant.valid_to)
    )


def _rate_variant_matches_member_state(variant: GovernedFactVariant, member_state: EUMemberState) -> bool:
    selectors = {selector.name: selector.value for selector in variant.selectors}
    return selectors.get("member_state") == member_state.value


def _resolved_rate_variant(
    variant: GovernedFactVariant,
    member_state: EUMemberState,
    on_date: date,
    *,
    operation: PinnedAuthorityOperation,
) -> ResolvedMappingFact:
    selectors = {selector.name: selector.value for selector in variant.selectors}
    kind = require_iva_rate_kind(
        str(selectors["kind"]),
        effective_date=rate_vocabulary_date(on_date, operation),
        authority=operation,
    )
    return resolve_iva_rate(
        member_state,
        kind,
        on_date,
        rate_role=str(selectors["rate_role"]),
        operation=operation,
    )


def lookup_rate(
    member_state: EUMemberState,
    kind: IvaRateKind,
    on_date: date,
    *,
    operation: PinnedAuthorityOperation,
) -> IvaRateRecord:
    """Return the :class:`cadrumo.domain.iva.schema.IvaRateRecord` matching the supplied query.

    Resolves the ordinary governed-fact variant for the exact member-state,
    tier, and devengo-date coordinates, then projects it onto the established
    public record. A date no edition covers reads the nearest one, and the record
    says so through ``published_on_date`` and ``projected_from_date``.

    Args:
        member_state: The EU member state whose rate is requested.
        kind: The rate tier (general / reduced / ...).
        on_date: The effective date for the lookup.
        operation: Caller-owned pinned authority operation for the complete
            lookup.

    Returns:
        The matching :class:`cadrumo.domain.iva.schema.IvaRateRecord`.

    Raises:
        IvaRateNotFoundError: If the member state is unregistered or has no such
            tier at any date.
    """
    kind = require_iva_rate_kind(kind, effective_date=rate_vocabulary_date(on_date, operation), authority=operation)
    if not _member_state_is_registered(member_state, operation=operation):
        raise IvaRateNotFoundError(
            translated_message="errors.iva.rate_member_state_unregistered",
            context={
                "member_state": member_state.value,
                "member_state_registered": False,
                "rate_kind": kind.value,
                "on_date": on_date.isoformat(),
            },
        )
    if not _rate_track_exists(member_state, kind, on_date, operation=operation):
        raise IvaRateNotFoundError(
            translated_message="errors.error.error_financial_iva_rate_not_found",
            context={
                "member_state": member_state.value,
                "member_state_registered": True,
                "rate_kind": kind.value,
                "on_date": on_date.isoformat(),
            },
        )
    try:
        resolved = resolve_iva_rate(member_state, kind, on_date, operation=operation)
    except GovernedFactNotApplicableError as exc:
        # An authority published before the fact declared its standing rates.
        raise IvaRateNotFoundError(
            translated_message="errors.error.error_financial_iva_rate_not_found",
            context={
                "member_state": member_state.value,
                "member_state_registered": True,
                "rate_kind": kind.value,
                "on_date": on_date.isoformat(),
            },
        ) from exc
    return rate_record_from_fact(resolved, authority=operation)


def lookup_published_rate(
    member_state: EUMemberState,
    kind: IvaRateKind,
    on_date: date,
    *,
    operation: PinnedAuthorityOperation,
) -> IvaRateRecord:
    """Return the rate :func:`lookup_rate` answers, only when it is published for the date.

    For a caller that checks a stated figure against the rate. A projected rate
    could confirm a figure the law never allowed or refute one it did, so the
    answer stays a refusal on the registry's reach, not on the figure.

    Raises:
        IvaRateNotFoundError: If the rate is absent, or only projected, on ``on_date``.
    """
    record = lookup_rate(member_state, kind, on_date, operation=operation)
    if record.published_on_date:
        return record
    raise IvaRateNotFoundError(
        translated_message="errors.error.error_financial_iva_rate_not_found",
        context={
            "member_state": member_state.value,
            "member_state_registered": True,
            "rate_kind": record.kind.value,
            "on_date": on_date.isoformat(),
            "rate_registry_covers_date": False,
        },
    )


def rate_table_covers(
    member_state: EUMemberState,
    on_date: date,
    kind: IvaRateKind | None = None,
    *,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Return whether a published tier-defining rate for ``member_state`` reaches ``on_date``.

    Coverage is PER TIER, and asking "any tier" answers a different question.
    The registry can hold a zero-tier record for a date while the general tier
    has none -- which is exactly the 2023 state after the RDL 20/2022 food rows
    landed. A caller resolving a 21 % line on such a date would be told the
    table covers it, fall through to the legality branch, and be handed the
    false "was not in force" claim again. Pass ``kind`` whenever the caller
    knows which tier it is asking about; ``None`` keeps the broad "can anything
    classify here" reading the ledger preflight wants.

    Separates a rate the law had but the table only projects from one that was
    not in force. Asserting that a rate "was not in force" where the table simply
    has no edition for the tier would send a filer to correct a figure that was
    right, so a caller checking a stated figure asks this first.

    Reads only TIER-DEFINING records, skipping the coexisting temporary ones,
    because a date covered solely by a temporary window would misreport as
    uncovered. That cannot arise today -- every temporary window sits inside a
    year the tier-defining records already span -- and it is the safe direction
    regardless: the worse outcome is a refusal naming the rate rather than the
    year, not a line silently priced.

    Args:
        member_state: The member state whose table is queried.
        on_date: The date to test for coverage.
        kind: Restrict the question to one tier. ``None`` asks whether any
            tier-defining rate covers ``on_date``, which is a different and
            weaker claim -- see above.
        operation: Caller-owned pinned authority operation for the complete
            coverage query.

    Returns:
        ``True`` when a tier-defining rate for ``kind`` (or for any tier when
        ``kind`` is ``None``) covers ``on_date``.
    """
    if kind is not None:
        kind = require_iva_rate_kind(kind, effective_date=rate_vocabulary_date(on_date, operation), authority=operation)
    rates = tuple(
        rate_record_from_fact(item, authority=operation)
        for item in _in_force_rate_facts(member_state, on_date, operation=operation)
    )
    return any(
        not rate.supersedes_tier_default
        and (kind is None or rate.kind == kind)
        and rate.effective_from <= on_date
        and (rate.effective_until is None or on_date <= rate.effective_until)
        for rate in rates
    )


def rate_table_covers_any_positive_tier(
    member_state: EUMemberState,
    on_date: date,
    *,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Return whether any POSITIVE ordinary tier is priced for ``member_state`` on ``on_date``.

    The question a caller resolving a positive declared rate must ask. A
    declared zero always classifies through the zero-tier exemption, so the
    zero tier's own coverage says nothing about whether a positive rate could
    have been priced. Counting it made a 2023 date look covered the moment the
    RDL 20/2022 food rows landed -- restoring the "unsupported rate" message
    on exactly the dates the coverage wording was written for.

    Lives beside the table it reads so both the ledger aggregation and the
    invoice path ask one authority rather than two predicates that can drift
    into disagreeing about the same date.

    Args:
        member_state: The member state whose table is queried.
        on_date: The date to test for coverage.
        operation: Caller-owned pinned authority operation for the complete
            coverage query.

    Returns:
        ``True`` when a tier-defining rate for the general, reducido or
        super-reducido tier covers ``on_date``.
    """
    return any(
        rate_table_covers(member_state, on_date, kind, operation=operation)
        for kind in resolve_iva_rate_kind_catalogue(
            effective_date=rate_vocabulary_date(on_date, operation),
            authority=operation,
        ).positive_kinds
    )


def tier_rates_within(
    member_state: EUMemberState,
    kind: IvaRateKind,
    start: date,
    end: date,
    *,
    operation: PinnedAuthorityOperation,
) -> tuple[Decimal, ...]:
    """Return the distinct ordinary rates of a tier in force during an inclusive span.

    Asks what :func:`lookup_rate` answers, once for each date a variant starts
    inside the span. Days the table does not cover contribute nothing, so an
    empty result means no published rate rather than a rate of zero.

    Args:
        member_state: The member state whose rates are searched.
        kind: The rate tier being interrogated.
        start: First day of the span.
        end: Last day of the span.
        operation: Caller-owned pinned authority operation for the complete
            query.

    Returns:
        The percentages in the order they came into force.
    """
    resolved_kind = require_iva_rate_kind(
        kind, effective_date=rate_vocabulary_date(start, operation), authority=operation
    )
    starts = {
        variant.valid_from
        for variant in operation.governed_fact(IVA_RATE_FACT_ID).variants
        if variant.date_axis is DateAxis.DEVENGO_DATE
        and variant.valid_from is not None
        and start < variant.valid_from <= end
        and _rate_variant_matches_member_state(variant, member_state)
    }
    rates: list[Decimal] = []
    for on_date in sorted({start, *starts}):
        if not _rate_candidate_exists(member_state, resolved_kind, on_date, operation=operation):
            continue
        rate = lookup_rate(member_state, resolved_kind, on_date, operation=operation).pct
        if rate not in rates:
            rates.append(rate)
    return tuple(rates)


def coexisting_tier_rates(
    member_state: EUMemberState,
    kind: IvaRateKind,
    on_date: date,
    *,
    operation: PinnedAuthorityOperation,
) -> tuple[IvaRateRecord, ...]:
    """Return the rates coexisting with ``kind``'s ordinary rate on ``on_date``.

    Exactly the records :func:`lookup_rate` skips: those carrying
    :attr:`~cadrumo.domain.iva.schema.IvaRateRecord.supersedes_tier_default`, which a
    statute put on PART of a tier's supplies while the rest stayed on the
    ordinary rate. :func:`lookup_rate` is right to skip them -- it answers "what
    is this tier's rate" and must answer with one number -- but skipping them
    silently leaves its caller unable to tell a tier with one rate from a tier
    that momentarily has two.

    This is the question that makes that distinction askable, so a caller
    deriving a number FROM a tier can refuse instead of returning the ordinary
    rate as though it were unambiguous. A non-empty result means the tier is
    ambiguous on that date and no goods axis in the bundled AEAT surfaces can
    separate the two populations.

    Args:
        member_state: The member state whose rates are searched.
        kind: The rate tier being interrogated.
        on_date: The date the coexisting rate must be in force.
        operation: Caller-owned pinned authority operation for the complete
            query.

    Returns:
        The in-force coexisting records, in registry declaration order. Empty
        when the tier carries only its ordinary rate on that date.
    """
    kind = require_iva_rate_kind(kind, effective_date=rate_vocabulary_date(on_date, operation), authority=operation)
    records = tuple(
        rate_record_from_fact(rate, authority=operation)
        for rate in _in_force_rate_facts(member_state, on_date, operation=operation)
    )
    return tuple(rate for rate in records if rate.kind == kind and rate.supersedes_tier_default)


def rate_kinds_for_declared_rate(
    member_state: EUMemberState,
    declared_rate: Decimal,
    on_date: date,
    *,
    operation: PinnedAuthorityOperation,
) -> tuple[IvaRateKind, ...]:
    """Return every tier whose registered rate equals ``declared_rate`` on ``on_date``.

    The inverse of :func:`lookup_rate`, and a genuinely different question. That
    one asks "what does this tier mean now" and must answer with exactly one
    rate; this asks "is this declared rate a legitimate one, and for which
    tier", which can legitimately have more than one answer -- a statute may put
    a temporary rate on part of a tier's supplies while the rest stay on the
    ordinary one, so 2 % and 4 % were both correct super-reducido rates in late
    2024 (RDL 4/2024 art. 1).

    Callers previously simulated this by iterating the tiers and calling
    :func:`lookup_rate` once each, comparing percentages. That works only while
    the tier-to-rate mapping is one-to-one per date, and silently stops finding
    a legitimate rate the moment a statute breaks that -- which is how a
    correctly-declared 2 % row came to be refused as an unsupported rate.

    Args:
        member_state: The member state whose rates are searched.
        declared_rate: The rate as a FRACTION (``Decimal("0.21")`` for 21 %),
            matching how a transaction stores it rather than how the registry
            does.
        on_date: The date the rate must have been in force.
        operation: Caller-owned pinned authority operation for the complete
            query.

    Returns:
        Matching tiers, ordered by their declaration in the registry. Empty when
        the rate was not a registered Spanish rate on that date -- which is a
        real refusal, not a lookup failure.
    """
    # Read once per edition span: thousands of ledger rows share a handful of editions.
    return answer_per_edition(
        DECLARED_RATE_FACTS,
        _declared_rate_kinds,
        member_state,
        declared_rate,
        effective_date=on_date,
        authority=operation,
    )


def _declared_rate_kinds(
    member_state: EUMemberState,
    declared_rate: Decimal,
    *,
    effective_date: date,
    authority: PinnedAuthorityOperation,
) -> tuple[IvaRateKind, ...]:
    on_date = effective_date
    operation = authority
    if not _member_state_is_registered(member_state, operation=operation):
        return ()
    matched: list[IvaRateKind] = []
    if declared_rate == Decimal("0"):
        # Zero is date-independent, and this is the one tier where the rate
        # table cannot answer the legality question at all.
        #
        # Spain zero-rates on FOUR distinct grounds, three of them permanent:
        # exports to a third country (LIVA art. 21), intra-community supplies
        # (art. 25), entregas of donativos to Ley 49/2002 entities
        # (art. 91.Cuatro), and the temporary RD-ley 4/2024 basic-foods window.
        # The authored rate schedule records only the last -- a flat ``kind =
        # "zero"`` record cannot be bounded to a class of supply, so an
        # open one would zero-rate everything. Reading that partial table as
        # exhaustive made every export and intra-EU supply unclassifiable
        # outside one 2024 quarter.
        #
        # So the honest answer is that 0 % is ALWAYS a legitimate Spanish
        # declared rate belonging to the ZERO tier, and whether THIS supply was
        # entitled to it is a question about the supply, not the rate. That
        # question lives on the category axis, which distinguishes
        # ``DOMESTIC_ZERO`` from ``EXPORT_THIRD_COUNTRY_ZERO_RATED`` and the
        # rest; the rate axis structurally cannot express it.
        matched.append(
            resolve_iva_rate_kind_catalogue(
                effective_date=rate_vocabulary_date(on_date, operation),
                authority=operation,
            ).zero_token,
        )
    for rate in (
        rate_record_from_fact(item, authority=operation)
        for item in _in_force_rate_facts(member_state, on_date, operation=operation)
    ):
        if rate.pct / Decimal("100") != declared_rate:
            continue
        if rate.kind not in matched:
            matched.append(rate.kind)
    return tuple(matched)


def select_unique_rate_kind(matches: tuple[IvaRateKind, ...]) -> IvaRateKind | None:
    """Keep the single-match rule pure so every caller shares one cardinality decision."""
    return matches[0] if len(matches) == 1 else None


def unique_rate_kind_for_declared_rate(
    member_state: EUMemberState,
    declared_rate: Decimal,
    on_date: date,
    *,
    operation: PinnedAuthorityOperation,
) -> IvaRateKind | None:
    """Return a declared rate's tier only when the dated authority selects exactly one.

    ``rate_kinds_for_declared_rate`` retains all matches because callers may
    need to inspect every legally applicable tier. Callers that must persist or
    derive one tier use this stricter projection: no match and more than one
    distinct tier both refuse as ``None`` rather than choosing by declaration
    order. The supplied pinned operation and devengo date are passed through
    unchanged to the canonical resolver.
    """
    matches = rate_kinds_for_declared_rate(member_state, declared_rate, on_date, operation=operation)
    return select_unique_rate_kind(matches)


__all__ = [
    "coexisting_tier_rates",
    "lookup_published_rate",
    "lookup_rate",
    "rate_kinds_for_declared_rate",
    "rate_vocabulary_date",
    "resolve_iva_rate",
    "tier_rates_within",
    "unique_rate_kind_for_declared_rate",
]
