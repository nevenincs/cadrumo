"""Errors raised while handling aggregation and source-mesh boundaries.

Raised by pure rollup modules such as :mod:`~.iva_ledger`,
:mod:`~.renta_ledger`, :mod:`~.retenciones`, :mod:`~.counterpart`, and
:mod:`~.foreign_assets`, and by source-mesh resolvers such as
:mod:`~.modelo_bindings` and :mod:`~.oss_ioss`, when aggregation constraints
or resolver ownership contracts are violated.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date

from ...core.errors.hierarchy import CadrumoError, CoreError, TerminalPreconditionErrorMixin
from ...core.i18n.translatable import Translatable as tr
from ..operations.next_step import OperationNextStepErrorMixin
from ..operator_actions.models import PreconditionVerdict


class AggregationConfigError(CoreError):
    """Raised when an aggregation service composition invariant is violated.

    Its canonical registered ancestry is :class:`CoreError`, so it participates
    in the central error registry and ``build_error_envelope``. Pydantic field
    and model validators translate it to ``ValueError`` at their narrow
    boundary.
    """


class AggregationError(TerminalPreconditionErrorMixin[PreconditionVerdict], CadrumoError):
    """Base class for financial transaction aggregation failures.

    The ``translated_message`` field is a translation key resolved by
    the internationalization system at runtime. The same key is also
    routed through the positional ``message=`` arg so ``str(exc)``
    returns the key (rather than the empty string) for diagnostic
    surfaces, structured logs, and operator error envelopes that
    render exceptions via ``str``. Without this routing, every
    operator-facing display of an aggregation error showed the empty
    string.
    """

    def __init__(
        self,
        message: tr,
        *,
        context: Mapping[str, object] | None = None,
        precondition_verdict: PreconditionVerdict | None = None,
    ) -> None:
        """Initialize this public contract."""
        super().__init__(
            str(message), translated_message=message, context=context, precondition_verdict=precondition_verdict
        )


class AggregationPeriodError(AggregationError):
    """Raised when a requested filing period cannot be parsed unambiguously."""


class AggregationUnsupportedModeloError(AggregationError):
    """Raised when no aggregation contract is available for the requested modelo."""


class AggregationMissingClassificationError(AggregationError):
    """Raised when in-period transactions still need business classification."""


class AggregationCategoryCoverageError(AggregationError):
    """Raised when a business transaction lacks category or profile coverage."""


class AggregationValidationError(AggregationError):
    """Raised on invalid aggregation payload or state.

    Its canonical registered ancestry is :class:`AggregationError` under the
    application error registry. Pydantic field validators translate this
    registered failure to ``ValueError`` at their narrow boundary.
    """


class RetencionesWindowEmptyError(OperationNextStepErrorMixin, AggregationError):
    """Raised when a withholding modelo's period holds no retención and none was declared absent.

    A refusal the filer can put right, not a failure: either a payment that bore
    a retención is missing from the records, or the period had none and the
    profile has not said so. Its words name the modelo and period and offer the
    profile detail that records a period without retenciones, where the modelo
    has one; they never name a command.
    """


class RetencionesWindowUnplacedError(OperationNextStepErrorMixin, AggregationError):
    """Raised when a withholding period's only retenciones are on records it cannot place.

    A received invoice states a retención, or the ledger pays a prize that bears
    one, and the record does not say enough to put it in a box. Calculating
    would leave every retenciones box unworked, and the caller cannot supply
    them, so nothing is calculated. Its words name the modelo and period and
    every record that needs putting right; they never name a command.
    """


class UnacceptedLedgerRegistryValueError(AggregationError):
    """Raised when a ledger row carries a registry value the operation's pinned authority does not accept.

    Write-time admission accepted the value under the authority current when the
    row was written. The operation consuming the row may pin an authority that
    does not declare it, and the value then has no meaning in that calculation.
    Reading it as the nearest ordinary meaning -- ordinary income, cash
    accounting, an exempt acquirer, a mixed-use input -- would put a figure no
    authority supports into a filing, so the consumer refuses instead.
    """

    def __init__(self, *, field: str, value: str, transaction_id: str, effective_date: date) -> None:
        """Name the field, the refused value, the ledger row and the date the authority was read for."""
        super().__init__(
            tr("errors.refused.canonical_ledger_registry_value_unaccepted"),
            context={
                "field": field,
                "value": value,
                "transaction_id": transaction_id,
                "effective_date": effective_date.isoformat(),
            },
        )


__all__ = [
    "AggregationCategoryCoverageError",
    "AggregationConfigError",
    "AggregationError",
    "AggregationMissingClassificationError",
    "AggregationPeriodError",
    "AggregationUnsupportedModeloError",
    "AggregationValidationError",
    "RetencionesWindowEmptyError",
    "RetencionesWindowUnplacedError",
    "UnacceptedLedgerRegistryValueError",
]
