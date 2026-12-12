"""Authority-resolved entry projection and cache for IVA schema vocabularies."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from threading import Lock
from typing import TYPE_CHECKING, Final
from weakref import ReferenceType, ref

from .facts.resolution import MappingFactQuery, ResolvedMappingFact, dated_facts_read_below_support
from .facts.string_mapping import (
    MappingValueWhitespace,
    StringMappingFact,
    StringMappingPolicy,
    require_resolved_mapping_fact,
    string_mapping_entries,
)
from .governed_fact_editions import governed_fact_edition_span
from .governed_fact_scope import GovernedFactSource, require_governed_fact_authority
from .schema_base import DateAxis

if TYPE_CHECKING:
    from .iva_cash_accounting_vocabulary import IvaCashAccountingTreatmentCatalogue

SCHEMA_VOCABULARY_SUBJECT: Final = "IVA schema vocabulary"

UNIQUE_TOKENS_REQUIREMENT: Final = "must contain unique non-empty tokens"

_FACT_ID = "iva-statutory-schema-vocabulary"

_ENTRIES_POLICY = StringMappingPolicy(
    subject=SCHEMA_VOCABULARY_SUBJECT, value_whitespace=MappingValueWhitespace.PRESERVE
)

_ENVELOPE_FACT = StringMappingFact(fact_id=_FACT_ID, date_axis=DateAxis.FILING_PERIOD, policy=_ENTRIES_POLICY)


@dataclass(frozen=True, slots=True)
class SchemaVocabularyProjections:
    """The flattened entries of one resolved fact, and projections derived from them."""

    owner: ReferenceType[ResolvedMappingFact] | None
    entries: Mapping[str, str]
    cash_accounting: list[IvaCashAccountingTreatmentCatalogue]


PROJECTIONS: dict[int, SchemaVocabularyProjections] = {}

_PROJECTIONS_LOCK = Lock()


def _entry_projections(resolved: ResolvedMappingFact) -> SchemaVocabularyProjections:
    key = id(resolved)
    with _PROJECTIONS_LOCK:
        cached = PROJECTIONS.get(key)
        if cached is not None and cached.owner is not None and cached.owner() is resolved:
            return cached
    entries = string_mapping_entries(resolved, policy=_ENTRIES_POLICY)

    def forget(dead: ReferenceType[ResolvedMappingFact]) -> None:
        with _PROJECTIONS_LOCK:
            current = PROJECTIONS.get(key)
            if current is not None and current.owner is dead:
                del PROJECTIONS[key]

    projections = SchemaVocabularyProjections(owner=ref(resolved, forget), entries=entries, cash_accounting=[])
    with _PROJECTIONS_LOCK:
        PROJECTIONS[key] = projections
    return projections


#: Projections by authority incarnation, below-support reach and the first day
#: of the edition span the read date falls in (``None`` for the undated
#: envelope read). Every day of a span resolves to the same edition, so a ledger
#: of thousands of dated rows resolves the vocabulary once per edition rather
#: than once per day.
BY_AUTHORITY: dict[
    tuple[int, bool, date | None], tuple[ReferenceType[GovernedFactSource], SchemaVocabularyProjections]
] = {}

_BY_AUTHORITY_LIMIT = 1024


def _resolve_projections(
    *,
    effective_date: date | None,
    authority: GovernedFactSource,
) -> SchemaVocabularyProjections:
    key = (id(authority), dated_facts_read_below_support(), _edition_key(effective_date, authority))
    with _PROJECTIONS_LOCK:
        cached = BY_AUTHORITY.get(key)
        if cached is not None and cached[0]() is authority:
            return cached[1]
    projections = _resolve_projections_uncached(effective_date=effective_date, authority=authority)

    def forget(dead: ReferenceType[GovernedFactSource]) -> None:
        with _PROJECTIONS_LOCK:
            for stale in [held for held, (owner, _) in BY_AUTHORITY.items() if owner is dead]:
                del BY_AUTHORITY[stale]

    try:
        owner = ref(authority, forget)
    except TypeError:
        return projections
    with _PROJECTIONS_LOCK:
        if len(BY_AUTHORITY) >= _BY_AUTHORITY_LIMIT:
            BY_AUTHORITY.pop(next(iter(BY_AUTHORITY)))
        BY_AUTHORITY[key] = (owner, projections)
    return projections


def _edition_key(effective_date: date | None, authority: GovernedFactSource) -> date | None:
    if effective_date is None:
        return None
    span = governed_fact_edition_span(authority, (_FACT_ID,), effective_date)
    return effective_date if span is None else span.first


def _resolve_projections_uncached(
    *,
    effective_date: date | None,
    authority: GovernedFactSource,
) -> SchemaVocabularyProjections:
    if effective_date is None:
        entries = _ENVELOPE_FACT.resolve_support_envelope_entries(authority)
        return SchemaVocabularyProjections(owner=None, entries=entries, cash_accounting=[])
    resolved = require_resolved_mapping_fact(
        authority,
        MappingFactQuery(fact_id=_FACT_ID, date_axis=DateAxis.FILING_PERIOD, effective_date=effective_date),
        subject=_ENTRIES_POLICY.subject,
    )
    return _entry_projections(resolved)


def resolve_scoped_schema_projections(
    *,
    effective_date: date | None,
    authority: GovernedFactSource | None,
) -> SchemaVocabularyProjections:
    """Resolve the shared schema-vocabulary projections from the explicit authority or the scope.

    A dated read takes the edition in force on ``effective_date``. Without a date
    the run date is never substituted: the entries are those of every edition
    inside the supported filing years, the newest spelling standing where
    editions differ.

    Raises:
        InternalInvariantError: When no authority is supplied and no validation scope is active.
    """
    selected_date = effective_date
    selected = require_governed_fact_authority(authority, subject=SCHEMA_VOCABULARY_SUBJECT)
    return _resolve_projections(effective_date=selected_date, authority=selected)


def resolve_scoped_schema_entries(
    *,
    effective_date: date | None,
    authority: GovernedFactSource | None,
) -> Mapping[str, str]:
    """Return the shared schema-vocabulary entries, resolved as the projections are."""
    return resolve_scoped_schema_projections(effective_date=effective_date, authority=authority).entries
