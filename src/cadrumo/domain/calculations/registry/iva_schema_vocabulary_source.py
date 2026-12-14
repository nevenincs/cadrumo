"""Authority-resolved entry projection and cache for IVA schema vocabularies."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from threading import Lock
from typing import TYPE_CHECKING, Final
from weakref import ReferenceType, ref

from .facts.resolution import MappingFactQuery, ResolvedMappingFact
from .facts.string_mapping import (
    MappingValueWhitespace,
    StringMappingFact,
    StringMappingPolicy,
    require_resolved_mapping_fact,
    string_mapping_entries,
)
from .governed_fact_boundary import GovernedProjectionCache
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


_BY_AUTHORITY_LIMIT = 1024

#: Projections partitioned by explicit authority, below-support reach, and the
#: first day of the edition span the read date falls in (``None`` for the
#: undated envelope read). Every day of a span resolves to the same edition, so
#: a ledger of thousands of dated rows resolves the vocabulary once per edition
#: rather than once per day.
BY_AUTHORITY: GovernedProjectionCache[date | None, SchemaVocabularyProjections] = GovernedProjectionCache(
    maxsize=_BY_AUTHORITY_LIMIT,
)


def _resolve_projections(
    *,
    effective_date: date | None,
    authority: GovernedFactSource,
) -> SchemaVocabularyProjections:
    return BY_AUTHORITY.get_or_compute(
        authority,
        _edition_key(effective_date, authority),
        lambda: _resolve_projections_uncached(effective_date=effective_date, authority=authority),
    )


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
