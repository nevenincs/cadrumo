"""The date spans over which a governed fact's resolution cannot change.

A date-addressed read resolves a governed fact through the canonical temporal
resolver, which picks the edition whose window holds the date. Many reads ask
the same fact for thousands of different days, and every day inside one span
between two of the fact's declared edges receives the same edition. An
:class:`EditionSpan` names such a span, so a caller can keep the answer it
derived from one resolution for every other day of the span instead of
resolving each day again.

The span never selects an edition itself: the answer is still the resolver's,
computed on a real date of the span. It only bounds where the resolver's
inputs are constant, and it is cut wide of every point where they can change:

- every declared ``valid_from`` and the day after every declared ``valid_to``
  of every variant of the fact, whatever its selectors or period, so a change
  of the containing or winning variant on any track falls on an edge;
- for a track declared a standing rate, the first day on which a later edition
  becomes nearer than an earlier one across a gap, because such a track
  answers a date no window holds from its nearest edition;
- every 1 January, so the support envelope's floor, horizon and hard ceiling,
  its year admission, the clamp of a coordinate into it and the forward
  projection of a year beyond the horizon never vary inside one span.

A span answers only for a caller whose answer depends on the date solely
through the named facts' resolution. A caller that compares the date with
anything else must not use it.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Hashable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from functools import wraps
from threading import Lock
from typing import TYPE_CHECKING, Final, TypeIs, cast
from weakref import ReferenceType, ref

from ....core.errors.hierarchy import InternalInvariantError

if TYPE_CHECKING:
    from .authority import PinnedAuthorityOperation
    from .facts.schema import GovernedFact
    from .governed_fact_scope import CandidateFactAuthority, GovernedFactSource


@dataclass(frozen=True, slots=True)
class EditionSpan:
    """An inclusive run of days over which the named facts resolve to the same editions."""

    first: date
    last: date

    def holds(self, coordinate: date) -> bool:
        """Return whether ``coordinate`` falls inside the span."""
        return self.first <= coordinate <= self.last


_EDGES_LIMIT: Final = 256

#: Declared edges by generation for published authorities, whose fact
#: definitions are fixed by their logical generation.
_EDGES_BY_GENERATION: dict[tuple[str, tuple[str, ...]], tuple[date, ...]] = {}

#: Declared edges of any other authority incarnation, held weakly.
_EDGES_BY_SOURCE: dict[tuple[int, tuple[str, ...]], tuple[ReferenceType[GovernedFactSource], tuple[date, ...]]] = {}

_EDGES_LOCK = Lock()


def _is_pinned(authority: object) -> TypeIs[PinnedAuthorityOperation]:
    """Whether ``authority`` is a published authority, whose class loads only once a fact is asked for.

    A profile worker imports this module before it is ready, and the person
    signing in waits for whatever its import loads.
    """
    from .authority import PinnedAuthorityOperation

    return isinstance(authority, PinnedAuthorityOperation)


def governed_fact_edition_span(
    authority: GovernedFactSource,
    fact_ids: Iterable[str],
    coordinate: date,
) -> EditionSpan | None:
    """Return the span around ``coordinate`` over which every fact of ``fact_ids`` keeps its edition.

    ``None`` when the authority does not expose its fact definitions, so the
    caller resolves ``coordinate`` itself, exactly as before.
    """
    if _is_pinned(authority):
        named = fact_ids if isinstance(fact_ids, tuple) else tuple(fact_ids)
        return authority.remembered_answer(
            (governed_fact_edition_span, named, coordinate),
            lambda: _edition_span(authority, named, coordinate),
        )
    return _edition_span(authority, fact_ids, coordinate)


def _edition_span(authority: GovernedFactSource, fact_ids: Iterable[str], coordinate: date) -> EditionSpan | None:
    edges = _declared_edges(authority, tuple(sorted(set(fact_ids))))
    if edges is None:
        return None
    first = date(coordinate.year, 1, 1)
    last = date(coordinate.year, 12, 31)
    position = bisect_right(edges, coordinate)
    if position > 0:
        first = max(first, edges[position - 1])
    if position < len(edges):
        last = min(last, edges[position] - timedelta(days=1))
    return EditionSpan(first=first, last=last)


def _declared_edges(authority: GovernedFactSource, fact_ids: tuple[str, ...]) -> tuple[date, ...] | None:
    if _is_pinned(authority):
        generation_key = (authority.generation.logical_generation, fact_ids)
        with _EDGES_LOCK:
            cached = _EDGES_BY_GENERATION.get(generation_key)
        if cached is not None:
            return cached
        edges = _edges_of(authority, (authority.governed_fact(fact_id) for fact_id in fact_ids))
        with _EDGES_LOCK:
            if len(_EDGES_BY_GENERATION) >= _EDGES_LIMIT:
                _EDGES_BY_GENERATION.pop(next(iter(_EDGES_BY_GENERATION)))
            _EDGES_BY_GENERATION[generation_key] = edges
        return edges
    from .governed_fact_scope import CandidateFactAuthority

    if isinstance(authority, CandidateFactAuthority):
        return _candidate_edges(authority, fact_ids)
    return None


def _candidate_edges(authority: CandidateFactAuthority, fact_ids: tuple[str, ...]) -> tuple[date, ...] | None:
    source_key = (id(authority), fact_ids)
    with _EDGES_LOCK:
        cached = _EDGES_BY_SOURCE.get(source_key)
        if cached is not None and cached[0]() is authority:
            return cached[1]
    facts = [authority.catalogue.facts.get(fact_id) for fact_id in fact_ids]
    if any(fact is None for fact in facts):
        # An unregistered fact is refused by the resolver; let it say so on its own date.
        return None
    edges = _edges_of(authority, (fact for fact in facts if fact is not None))

    def forget(dead: ReferenceType[GovernedFactSource]) -> None:
        with _EDGES_LOCK:
            current = _EDGES_BY_SOURCE.get(source_key)
            if current is not None and current[0] is dead:
                del _EDGES_BY_SOURCE[source_key]

    with _EDGES_LOCK:
        if len(_EDGES_BY_SOURCE) >= _EDGES_LIMIT:
            _EDGES_BY_SOURCE.pop(next(iter(_EDGES_BY_SOURCE)))
        _EDGES_BY_SOURCE[source_key] = (ref(authority, forget), edges)
    return edges


def _edges_of(authority: GovernedFactSource, facts: Iterable[GovernedFact]) -> tuple[date, ...]:
    support = authority.supported_filing_years().date_envelope()
    edges: set[date] = {support.floor}
    for fact in facts:
        edges.update(_fact_edges(fact, support.floor))
    return tuple(sorted(edges))


def _fact_edges(fact: GovernedFact, floor: date) -> set[date]:
    edges: set[date] = set()
    tracks: dict[tuple[object, ...], list[tuple[date, date | None]]] = {}
    for variant in fact.variants:
        valid_from = floor if variant.valid_from is None else variant.valid_from
        edges.add(valid_from)
        if variant.valid_to is not None and variant.valid_to < date.max:
            edges.add(variant.valid_to + timedelta(days=1))
        if fact.stands_for(variant.selectors):
            window = (date.min if variant.valid_from is None else valid_from, variant.valid_to)
            tracks.setdefault(fact.track_key(variant), []).append(window)
    for windows in tracks.values():
        edges.update(_nearest_edition_turns(windows))
    return edges


def _nearest_edition_turns(windows: list[tuple[date, date | None]]) -> set[date]:
    """Return each day a later edition becomes the nearer one across a gap of a standing track.

    The resolver gives a date no window holds to the earlier edition while it is
    no farther than the later one, so the later edition first answers on the
    day after the midpoint of every pair of an earlier end and a later start.
    """
    turns: set[date] = set()
    ends = [valid_to for _valid_from, valid_to in windows if valid_to is not None]
    starts = [valid_from for valid_from, _valid_to in windows]
    for end in ends:
        for start in starts:
            if start > end:
                turns.add(date.fromordinal((end.toordinal() + start.toordinal()) // 2 + 1))
    return turns


_ANSWERS_LIMIT: Final = 4096

#: Public registry answers by generation and edition span, for the published
#: authority alone: the same generation always holds the same facts, so an
#: answer derived on one day of a span is the answer for every day of it.
_ANSWERS: dict[Hashable, object] = {}
_ANSWERS_LOCK = Lock()


def answer_per_edition[T](
    fact_ids: tuple[str, ...],
    projection: Callable[..., T],
    *args: Hashable,
    effective_date: date | None,
    authority: GovernedFactSource,
) -> T:
    """Return ``projection(*args, effective_date=..., authority=authority)`` once per edition span and generation.

    The projection must read the date only through the governed facts
    ``fact_ids`` names, from ``authority``, and its answer must not carry the
    date itself. An undated read takes
    every edition inside the support envelope, never the run date, so it is
    kept per generation alone. With any authority but a published one it is
    computed on the date itself. A refusal is never kept, so it is raised
    again on each read. A published authority also keeps each answer under
    the exact date it was asked for, so a repeated read skips the span.
    """
    selected = authority
    if _is_pinned(selected):
        return selected.remembered_answer(
            (answer_per_edition, fact_ids, projection, args, effective_date),
            lambda: _answer_per_span(fact_ids, projection, args, effective_date=effective_date, authority=selected),
        )
    if not callable(getattr(selected, "resolve_governed_fact", None)) or not callable(
        getattr(selected, "supported_filing_years", None)
    ):
        raise InternalInvariantError("answer_per_edition requires an explicit GovernedFactSource")
    return projection(*args, effective_date=effective_date, authority=selected)


def _answer_per_span[T](
    fact_ids: tuple[str, ...],
    projection: Callable[..., T],
    args: tuple[Hashable, ...],
    *,
    effective_date: date | None,
    authority: PinnedAuthorityOperation,
) -> T:
    selected = authority
    span = None if effective_date is None else governed_fact_edition_span(selected, fact_ids, effective_date)
    if effective_date is not None and span is None:
        return projection(*args, effective_date=effective_date, authority=selected)
    key = (
        selected.generation.logical_generation,
        fact_ids,
        projection,
        args,
        None if span is None else span.first,
    )
    with _ANSWERS_LOCK:
        if key in _ANSWERS:
            return cast("T", _ANSWERS[key])
    answer = projection(*args, effective_date=None if span is None else span.first, authority=selected)
    with _ANSWERS_LOCK:
        if len(_ANSWERS) >= _ANSWERS_LIMIT:
            _ANSWERS.pop(next(iter(_ANSWERS)))
        _ANSWERS[key] = answer
    return answer


def answer_per_generation[T](
    projection: Callable[..., T],
    *args: Hashable,
    authority: PinnedAuthorityOperation,
) -> T:
    """Return ``projection(*args, authority=authority)``, computed once per generation.

    The answer must depend only on ``args`` and the published facts, so every
    authority of one generation shares it. A refusal is never kept.
    """
    return authority.remembered_answer(
        (answer_per_generation, projection, args),
        lambda: _answer_per_generation(projection, args, authority=authority),
    )


def _answer_per_generation[T](
    projection: Callable[..., T],
    args: tuple[Hashable, ...],
    *,
    authority: PinnedAuthorityOperation,
) -> T:
    key = (authority.generation.logical_generation, projection, args)
    with _ANSWERS_LOCK:
        if key in _ANSWERS:
            return cast("T", _ANSWERS[key])
    answer = projection(*args, authority=authority)
    with _ANSWERS_LOCK:
        if len(_ANSWERS) >= _ANSWERS_LIMIT:
            _ANSWERS.pop(next(iter(_ANSWERS)))
        _ANSWERS[key] = answer
    return answer


def remembered_registry_answer[**P, R](question: Callable[P, R]) -> Callable[P, R]:
    """Keep each answer of ``question`` on the published authority it was asked of.

    ``question`` names its authority as the keyword ``authority`` or
    ``operation``, takes every other argument as a hashable public registry
    coordinate (a date, a modelo or a closed registry token, never a
    taxpayer value), and reads nothing but those arguments and that
    authority: no run date, no profile. An answer is then the same for as
    long as the authority lives, so it is computed once per distinct
    question and released with the authority. Asked of any other source, or
    with the authority passed positionally, ``question`` runs every time. A
    refusal is never kept.
    """

    @wraps(question)
    def remembered(*args: P.args, **kwargs: P.kwargs) -> R:
        authority = kwargs.get("authority", kwargs.get("operation"))
        if not _is_pinned(authority):
            return question(*args, **kwargs)
        key = (question, args, tuple(item for item in kwargs.items() if item[1] is not authority))
        return authority.remembered_answer(key, lambda: question(*args, **kwargs))

    return remembered


__all__ = [
    "EditionSpan",
    "answer_per_edition",
    "answer_per_generation",
    "governed_fact_edition_span",
    "remembered_registry_answer",
]
