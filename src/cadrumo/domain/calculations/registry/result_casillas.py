"""Each modelo's result casillas, which the registry declares.

The casilla ids are form data, so a governed fact holds them. The disposition codes
those amounts map to stay in :mod:`cadrumo.core.result_disposition`. A modelo lists
more than one id when its revisions name the result differently, or when its
result casillas are mutually exclusive.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.casilla_value_absence import AbsentCasillaReading
from ....core.errors.hierarchy import CoreValidationError
from ....core.period import Period
from ....core.result_disposition import (
    ResultDisposition,
    fixed_result_disposition,
    has_result_disposition_spec,
    result_disposition_for_amount,
)
from .errors import RegistryValidationError
from .form_codes import resolve_form_codes
from .governed_fact_scope import GovernedFactSource

_RESULT_CASILLAS_FACT = "modelo-result-casillas"


def result_disposition_casilla_ids(modelo: str, *, authority: GovernedFactSource) -> tuple[CasillaId, ...] | None:
    """Return the canonical result ``casilla.id`` values for ``modelo``.

    These are the only keys :func:`derive_result_disposition` accepts in its
    ``casilla_values`` mapping. A caller holding a full calculation revision must
    validate and filter the revision to this tuple first; passing unrelated
    result metadata raises :class:`~core.errors.hierarchy.CoreValidationError`.
    """
    if not has_result_disposition_spec(modelo):
        return None
    tokens = resolve_form_codes(_RESULT_CASILLAS_FACT, authority=authority).ordered_codes(f"casillas.{modelo}")
    return tuple(validated_casilla_id(token, surface=_RESULT_CASILLAS_FACT) for token in tokens)


def settlement_casilla_role(modelo: str, *, authority: GovernedFactSource) -> str | None:
    """Return the ``semantic_role`` of the box ``modelo`` states its amount to pay or refund in.

    ``None`` when the modelo's record states no such box apart from its result,
    so its result is the amount it settles.
    """
    if not has_result_disposition_spec(modelo):
        return None
    return resolve_form_codes(_RESULT_CASILLAS_FACT, authority=authority).entries.get(f"settlement_roles.{modelo}")


def _declared_result_part_casilla_id(modelo: str, key: str, *, authority: GovernedFactSource) -> CasillaId | None:
    if not has_result_disposition_spec(modelo):
        return None
    token = resolve_form_codes(_RESULT_CASILLAS_FACT, authority=authority).entries.get(f"{key}.{modelo}")
    return None if token is None else validated_casilla_id(token, surface=_RESULT_CASILLAS_FACT)


def settlement_remainder_casilla_ids(modelo: str, *, authority: GovernedFactSource) -> tuple[CasillaId, ...]:
    """Return the boxes where ``modelo``'s record states a part of its result that is not settled as the result.

    The record lets the part of an amount to pay whose payment is suspended
    (``settlement_suspensions``) and the part of a refund the filer waives
    (``settlement_waivers``) be stated apart from the result. A positive part in
    either leaves a remainder that only a revision computing the settlement box
    works out. Empty when the modelo's result cannot be divided.
    """
    declared = (
        _declared_result_part_casilla_id(modelo, "settlement_suspensions", authority=authority),
        _declared_result_part_casilla_id(modelo, "settlement_waivers", authority=authority),
    )
    return tuple(casilla_id for casilla_id in declared if casilla_id is not None)


def negative_receipt_result_casilla_id(modelo: str, *, authority: GovernedFactSource) -> CasillaId | None:
    """Return the result box a negative ``modelo`` receipt states as a printed zero.

    ``None`` when the registry ties no negative return of ``modelo`` to a zero
    in one result box, so a negative receipt without a payment block states no
    amount. A declared box must be one of the modelo's result boxes.
    """
    if not has_result_disposition_spec(modelo):
        return None
    token = negative_receipt_result_declarations(authority=authority).get(modelo)
    return None if token is None else negative_receipt_result(modelo, token, authority=authority)


def negative_receipt_result_declarations(*, authority: GovernedFactSource) -> Mapping[str, str]:
    """Return the box each modelo's negative receipt is declared to print its zero in, keyed by modelo."""
    return resolve_form_codes(_RESULT_CASILLAS_FACT, authority=authority).under("negative_receipt_results")


def negative_receipt_result(modelo: str, token: str, *, authority: GovernedFactSource) -> CasillaId:
    """Return ``token`` as ``modelo``'s negative receipt result box, refusing a box that is not one of its results.

    The registry build applies this to every declaration, so a parse never meets a malformed one.
    """
    result_ids = result_disposition_casilla_ids(modelo, authority=authority)
    if result_ids is None:
        raise RegistryValidationError(
            f"fact {_RESULT_CASILLAS_FACT!r} names a negative receipt result for modelo {modelo!r}, "
            "which declares no result boxes"
        )
    casilla_id = validated_casilla_id(token, surface=_RESULT_CASILLAS_FACT)
    if casilla_id not in result_ids:
        raise RegistryValidationError(
            f"fact {_RESULT_CASILLAS_FACT!r} names {casilla_id!r} as the negative receipt result of "
            f"modelo {modelo!r}, which is not one of its result boxes"
        )
    return casilla_id


def canonical_result_amount(
    modelo: str, casilla_values: Mapping[CasillaId, Decimal], *, authority: GovernedFactSource
) -> Decimal | None:
    """Return the canonical final-result sum after rejecting unrelated casillas.

    The caller supplies only the modelo's result-casilla subset. A missing
    declared result casilla is represented as zero for disposition derivation;
    filing-time consumers that require an observed value enforce its presence
    before calling this shared owner.
    """
    result_ids = result_disposition_casilla_ids(modelo, authority=authority)
    if result_ids is None:
        return None
    _reject_non_result_casilla_values(modelo, result_ids, casilla_values)
    return sum(
        (AbsentCasillaReading.RESULT_CASILLA_ALTERNATIVE.read(casilla_values, casilla_id) for casilla_id in result_ids),
        Decimal("0"),
    )


def derive_result_disposition(
    modelo: str, casilla_values: Mapping[CasillaId, Decimal], *, period: Period, authority: GovernedFactSource
) -> ResultDisposition | None:
    """Derive the fichero result disposition for ``modelo`` from its computed result in ``period``.

    Sums the modelo's final-result casilla(s) from ``casilla_values`` and maps the
    sign to the modelo's code. ``casilla_values`` must contain only the result
    casilla ids returned by :func:`result_disposition_casilla_ids`; callers with a
    full revision value map must first validate it against the selected registry
    revision, then filter to those ids.

    A modelo whose design fixes its disposition returns that code whatever the
    values. Returns ``None`` for a modelo without a codified spec, so the caller
    refuses or records no disposition rather than guessing one.
    """
    fixed = fixed_result_disposition(modelo)
    if fixed is not None:
        return fixed
    result = canonical_result_amount(modelo, casilla_values, authority=authority)
    if result is None:
        return None
    return result_disposition_for_amount(modelo, result, period=period)


def _reject_non_result_casilla_values(
    modelo: str,
    result_ids: tuple[CasillaId, ...],
    casilla_values: Mapping[CasillaId, Decimal],
) -> None:
    allowed = frozenset(result_ids)
    non_result_ids = tuple(sorted(casilla_id for casilla_id in casilla_values if casilla_id not in allowed))
    if not non_result_ids:
        return
    accepted = ", ".join(repr(casilla_id) for casilla_id in result_ids)
    received = ", ".join(repr(casilla_id) for casilla_id in non_result_ids)
    raise CoreValidationError(
        f"result disposition for modelo {modelo!r} received non-result casilla.id values "
        f"{received}; pass only result casilla.id values {accepted}",
        context={
            "modelo": modelo,
            "casilla_ids": received,
            "result_casilla_ids": accepted,
        },
    )


__all__ = [
    "canonical_result_amount",
    "derive_result_disposition",
    "negative_receipt_result",
    "negative_receipt_result_casilla_id",
    "negative_receipt_result_declarations",
    "result_disposition_casilla_ids",
    "settlement_casilla_role",
    "settlement_remainder_casilla_ids",
]
