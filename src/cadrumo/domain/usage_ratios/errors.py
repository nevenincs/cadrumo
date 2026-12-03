"""Domain exceptions for :mod:`domain.usage_ratios`.

The hierarchy roots at :class:`core.errors.hierarchy.CadrumoError` so callers may catch
the project-wide base class when treating the substrate as opaque, or the
specific subclass when they need to distinguish persistence faults from
upcoming domain-level failure modes.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from ...core.errors.hierarchy import CadrumoError
from ..categories.spending_category import SpendingCategory

__all__ = [
    "CensoRatioDisagreement",
    "CensoRatioMismatchError",
    "UsageRatioError",
    "UsageRatioPersistenceError",
    "UsageRatioValidationError",
]


class UsageRatioError(CadrumoError):
    """Base error for every :mod:`domain.usage_ratios` failure mode.

    Subclassed by every concrete error raised by the package so callers can
    catch the broad family with a single ``except`` clause.
    """


class UsageRatioPersistenceError(UsageRatioError):
    """Raised when the usage-ratio profile cannot be read or written.

    Surfaced by :func:`adapters.persistence.profile.usage_ratios.load_usage_ratios` and
    :func:`adapters.persistence.profile.usage_ratios.save_usage_ratios_with_secure_object_writes` for OS-level I/O
    failures and for envelope payloads that fail strict validation.
    """


class UsageRatioValidationError(UsageRatioError):
    """Raised when usage-ratio profiles violate domain invariants.

    Pydantic validators translate this registered failure to ``ValueError``
    at their narrow protocol boundary.
    """


class CensoRatioMismatchError(UsageRatioError):
    """Raised when a persisted HOME_OFFICE ratio disagrees with the censo.

    Surfaced by
    :func:`adapters.persistence.profile.usage_ratios.load_usage_ratios_with_censo_guard`
    when a pre-existing per-category override for a HOME_OFFICE category
    deviates from the legally-binding censo-derived value, or when the
    operator has not yet captured a censo snapshot at all. The
    AEAT is the binding legal source of truth for censo-derived values:
    a profile in conflict with the censo must be refused at the load
    boundary so the calculation surface never silently consumes a stale
    ratio.

    The fix is operator-driven: either update the censo vivienda_office
    data via ``aeat config profile edit``, or unset the
    diverging override via ``aeat app ledger ratios unset``. No
    automatic migration; no shim.

    ``disagreements`` holds each stored share beside the one the censo gives,
    so a reader can show both; it is empty when no censo is applied yet.
    """

    def __init__(
        self,
        message: str | None = None,
        *,
        disagreements: tuple[CensoRatioDisagreement, ...] = (),
        context: Mapping[str, object] | None = None,
        translated_message: str | None = None,
    ) -> None:
        """Keep the typed disagreements alongside the developer message."""
        super().__init__(message, context=context, translated_message=translated_message)
        self.disagreements = disagreements


@dataclass(frozen=True, slots=True)
class CensoRatioDisagreement:
    """One HOME_OFFICE category whose stored usage share differs from the one the censo gives, both fractions."""

    category: SpendingCategory
    stored: Decimal
    censo: Decimal
