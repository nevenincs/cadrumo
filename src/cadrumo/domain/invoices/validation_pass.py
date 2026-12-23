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
from inspect import Parameter, signature
from typing import cast
from weakref import WeakKeyDictionary

from ...core.errors.hierarchy import InternalInvariantError
from ..calculations.registry.governed_fact_boundary import (
    GovernedValidationMemo,
    require_explicit_authority,
)
from ..calculations.registry.governed_fact_scope import GovernedFactSource

_DISPATCHERS: WeakKeyDictionary[GovernedValidationMemo, Callable[..., object]] = WeakKeyDictionary()


def _dispatcher_for(memo: GovernedValidationMemo) -> Callable[..., object]:
    """Return the stable authority-bound dispatcher for ``memo``."""
    dispatcher = _DISPATCHERS.get(memo)
    if dispatcher is None:
        authority = memo.authority

        def _dispatch(projection: Callable[..., object], /, *args: object, **kwargs: object) -> object:
            return _invoke_projection(projection, authority, *args, **kwargs)

        _DISPATCHERS[memo] = _dispatch
        dispatcher = _dispatch
    return dispatcher


@contextmanager
def invoice_validation_pass(
    authority: GovernedFactSource,
    *,
    memo: GovernedValidationMemo | None = None,
) -> Generator[GovernedValidationMemo]:
    """Open an explicit-authority validation memo."""
    selected = require_explicit_authority(authority, subject="invoice_validation_pass")
    if memo is not None and memo.authority is not selected:
        raise InternalInvariantError("invoice_validation_pass memo authority does not match supplied authority")
    active_memo = memo if memo is not None else GovernedValidationMemo(selected)
    yield active_memo


#: The keyword each projection takes its authority by, read from its signature once per function.
_AUTHORITY_KEYWORDS: WeakKeyDictionary[Callable[..., object], str | None] = WeakKeyDictionary()


def _declared_authority_keyword(projection: Callable[..., object]) -> str | None:
    """Return the first of ``authority`` and ``operation`` that ``projection`` accepts by keyword."""
    try:
        parameters = signature(projection).parameters
    except (TypeError, ValueError):
        return None
    for name in ("authority", "operation"):
        parameter = parameters.get(name)
        if parameter is not None and parameter.kind in (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY):
            return name
    return None


def _authority_keyword(projection: Callable[..., object]) -> str | None:
    """Return :func:`_declared_authority_keyword` of ``projection``, kept per function object."""
    function = getattr(projection, "__func__", projection)
    try:
        return _AUTHORITY_KEYWORDS[function]
    except KeyError:
        keyword = _declared_authority_keyword(projection)
        _AUTHORITY_KEYWORDS[function] = keyword
        return keyword
    except TypeError:
        return _declared_authority_keyword(projection)


def _invoke_projection[R](
    projection: Callable[..., R],
    authority: GovernedFactSource,
    /,
    *args: object,
    **kwargs: object,
) -> R:
    """Pass the source to projections that declare an authority parameter."""
    keyword = _authority_keyword(projection)
    if keyword is not None and keyword not in kwargs:
        return projection(*args, **{**kwargs, keyword: authority})
    return projection(*args, **kwargs)


def answer_once[R](
    projection: Callable[..., R],
    /,
    *args: object,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
    **kwargs: object,
) -> R:
    """Return ``projection(*args, **kwargs)``, computed once per memo and authority.

    ``projection`` must be deterministic for its arguments, ``authority`` and
    the current civil date, and must return an immutable value. When the
    projection declares an ``authority`` or ``operation`` parameter, it receives
    the same source explicitly.
    Arguments must be hashable; an unhashable argument raises ``TypeError``
    when the memo key is looked up, rather than being answered unmemoised.

    Args:
        projection: Projection callable to invoke.
        *args: Positional arguments forwarded to ``projection``.
        authority: Explicit governed-fact source.
        memo: Optional per-pass :class:`GovernedValidationMemo`.
        **kwargs: Keyword arguments forwarded to ``projection``.

    Returns:
        The projection's answer, memoised when ``memo`` matches ``authority``.
    """
    selected = require_explicit_authority(authority, subject="answer_once")
    if memo is None or memo.authority is not selected:
        return _invoke_projection(projection, selected, *args, **kwargs)
    # Cast rationale: memo key includes the exact projection and arguments, preserving its result type.
    return cast(
        "R", memo.answer_once(_dispatcher_for(memo), projection, *args, **kwargs)
    )  # nosemgrep: no-cast-in-domain-application


def answer_once_per_edition[R](
    facts: tuple[str, ...],
    projection: Callable[..., R],
    /,
    *args: object,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
    **kwargs: object,
) -> R:
    """Return ``projection(*args, **kwargs)``, computed once per memo, authority and edition of ``facts``.

    Exactly one argument is a :class:`~datetime.date`, and ``projection`` reads it
    only to resolve the governed facts named by ``facts``. Its answer is then the
    same on every day of the edition span holding that date, so the span's first
    day stands for the date in the memo key; the projection itself still runs on
    the real date. Any other shape is memoised by the exact day, as
    :func:`answer_once` does.

    Args:
        facts: Governed fact identifiers whose edition span bounds the answer.
        projection: Projection callable to invoke.
        *args: Positional arguments forwarded to ``projection``.
        authority: Explicit governed-fact source.
        memo: Optional per-pass :class:`GovernedValidationMemo`.
        **kwargs: Keyword arguments forwarded to ``projection``.

    Returns:
        The projection's answer, memoised per edition span when ``memo`` matches ``authority``.
    """
    selected = require_explicit_authority(authority, subject="answer_once_per_edition")
    if memo is None or memo.authority is not selected:
        return _invoke_projection(projection, selected, *args, **kwargs)
    # Cast rationale: memo key includes the exact projection, its non-date arguments and the edition span.
    return cast(
        "R",
        memo.answer_once_per_edition(
            facts, _dispatcher_for(memo), projection, *args, **kwargs
        ),  # nosemgrep: no-cast-in-domain-application
    )


__all__ = ["GovernedValidationMemo", "answer_once", "answer_once_per_edition", "invoice_validation_pass"]
