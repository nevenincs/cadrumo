"""Answer each registry question once per invoice validation pass.

Validating an invoice asks the governed-fact authority the same questions for
every invoice and line: which rate slot a persisted token names, which rate a
slot carried on a devengo date, which invoice classes and categories exist
today. Decoding a catalogue of thousands of invoices asked them thousands of
times, and every answer was rebuilt from the registry each time.

A pass is one outermost :class:`~cadrumo.domain.invoices.models.Invoice` or
:class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue` validation. Inside it,
:func:`answer_once` returns the first successful answer to an identical
question instead of recomputing it. The memo is bounded by these invariants:

- It lives only as long as the pass. Nothing is retained after the outermost
  validation returns or raises, so no answer outlives the decode that asked it.
- An answer is keyed by the identity of the governed-fact authority passed
  when it was asked, and the pass holds that authority strongly, so its
  identity cannot be reused by another generation while the pass runs. A
  question asked under a different authority is a different question.
- The key carries every argument, explicit dates included, and the current
  Europe/Madrid civil date, because several projections default their
  effective date to today. A pass straddling midnight asks again.
- Only successful answers are kept. A refusal is recomputed and raised afresh
  each time, so every invoice reports its own failure exactly as before.
- Answers are shared between invoices, so only immutable values are memoised.
- With no pass the projection runs against the required authority unchanged.
- :func:`answer_once_per_edition` keys a dated question by the edition span
  its date falls in rather than by the day, for a projection whose answer
  depends on the date only through the governed facts it names: every day of
  one span resolves those facts to the same editions, so a catalogue spread
  over years asks once per edition instead of once per day.

A pass also reads an invoice as the dated record it is: one older than the
filing years still validates, against facts marked as a backward projection,
because a catalogue holding one must stay readable. No filing reads through a
pass, so this reach never reaches a filing-grade answer.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date
from inspect import Parameter, signature
from typing import cast

from ...core.time.clock import today_madrid
from ..calculations.registry.facts.resolution import reading_dated_facts_below_support
from ..calculations.registry.governed_fact_editions import governed_fact_edition_span
from ..calculations.registry.governed_fact_scope import GovernedFactSource


@dataclass(slots=True)
class _ValidationPass:
    """The authorities seen by one pass and the answers given under each."""

    authorities: dict[int, GovernedFactSource] = field(default_factory=dict)
    answers: dict[tuple[object, ...], object] = field(default_factory=dict)


_ACTIVE_PASS: ContextVar[_ValidationPass | None] = ContextVar("invoice_validation_pass", default=None)


@contextmanager
def invoice_validation_pass() -> Generator[None]:
    """Open a pass unless one is already open; nested validations share it."""
    if _ACTIVE_PASS.get() is not None:
        yield
        return
    token = _ACTIVE_PASS.set(_ValidationPass())
    try:
        with reading_dated_facts_below_support():
            yield
    finally:
        _ACTIVE_PASS.reset(token)


def _invoke_projection[R](
    projection: Callable[..., R],
    authority: GovernedFactSource,
    /,
    *args: object,
    **kwargs: object,
) -> R:
    """Pass the source to projections that declare an authority parameter."""
    try:
        parameters = signature(projection).parameters
    except (TypeError, ValueError):
        return projection(*args, **kwargs)
    for name in ("authority", "operation"):
        parameter = parameters.get(name)
        if parameter is not None and parameter.kind in (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY):
            if name not in kwargs:
                projection_kwargs = {**kwargs, name: authority}
                return projection(*args, **projection_kwargs)
            break
    return projection(*args, **kwargs)


def answer_once[R](
    projection: Callable[..., R], /, *args: object, authority: GovernedFactSource, **kwargs: object
) -> R:
    """Return ``projection(*args, **kwargs)``, computed once per pass and authority.

    ``projection`` must be deterministic for its arguments, ``authority`` and
    the current civil date, and must return an immutable value. When the
    projection declares an ``authority`` or ``operation`` parameter, it receives
    the same source explicitly.
    Arguments must be hashable; an unhashable argument raises ``TypeError``
    when the memo key is looked up, rather than being answered unmemoised.
    """
    active = _ACTIVE_PASS.get()
    if active is None:
        return _invoke_projection(projection, authority, *args, **kwargs)
    authority_key = id(authority)
    active.authorities.setdefault(authority_key, authority)
    key: tuple[object, ...] = (
        authority_key,
        projection,
        today_madrid(),
        args,
        tuple(sorted(kwargs.items())),
    )
    if key in active.answers:
        # Cast rationale: memo key includes the exact projection and arguments, preserving its result type.
        return cast("R", active.answers[key])  # nosemgrep: no-cast-in-domain-application
    answer = _invoke_projection(projection, authority, *args, **kwargs)
    active.answers[key] = answer
    return answer


def answer_once_per_edition[R](
    facts: tuple[str, ...],
    projection: Callable[..., R],
    /,
    *args: object,
    authority: GovernedFactSource,
    **kwargs: object,
) -> R:
    """Return ``projection(*args, **kwargs)``, computed once per pass, authority and edition of ``facts``.

    Exactly one argument is a :class:`~datetime.date`, and ``projection`` reads it
    only to resolve the governed facts named by ``facts``. Its answer is then the
    same on every day of the edition span holding that date, so the span's first
    day stands for the date in the memo key; the projection itself still runs on
    the real date. Any other shape is memoised by the exact day, as
    :func:`answer_once` does.
    """
    active = _ACTIVE_PASS.get()
    if active is None:
        return _invoke_projection(projection, authority, *args, **kwargs)
    dated = [value for value in (*args, *kwargs.values()) if isinstance(value, date)]
    span = governed_fact_edition_span(authority, facts, dated[0]) if len(dated) == 1 else None
    if span is None:
        return answer_once(projection, *args, authority=authority, **kwargs)
    authority_key = id(authority)
    active.authorities.setdefault(authority_key, authority)
    key: tuple[object, ...] = (
        authority_key,
        projection,
        today_madrid(),
        facts,
        span.first,
        tuple(span.first if isinstance(value, date) else value for value in args),
        tuple(sorted((name, span.first if isinstance(value, date) else value) for name, value in kwargs.items())),
    )
    if key in active.answers:
        # Cast rationale: memo key includes the exact projection, its non-date arguments and the edition span.
        return cast("R", active.answers[key])  # nosemgrep: no-cast-in-domain-application
    answer = _invoke_projection(projection, authority, *args, **kwargs)
    active.answers[key] = answer
    return answer


__all__ = ["answer_once", "answer_once_per_edition", "invoice_validation_pass"]
