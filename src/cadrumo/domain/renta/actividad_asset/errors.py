"""Errors raised by the IRPF activity-asset domain."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from ....core.errors.hierarchy import CadrumoError, TerminalPreconditionErrorMixin


class PercentFact(Decimal):
    """A rate stated as a fraction, carried in an error's context so a reader knows to show it as a percent."""


class ActividadAssetError(CadrumoError):
    """Base error for IRPF activity-asset contracts."""


class ActividadAssetValidationError(ActividadAssetError):
    """Raised when a lifecycle fact violates its typed contract."""


class ActividadAssetCombinedRefusalError(ActividadAssetValidationError):
    """One validation refusal that names several faults of the same request, kept in order."""

    def __init__(
        self,
        *,
        faults: tuple[ActividadAssetError, ...],
        context: Mapping[str, object] | None = None,
        translated_message: str | None = None,
    ) -> None:
        """Retain the faults beside the combined facts that word them."""
        super().__init__(context=context, translated_message=translated_message)
        self.faults = faults


class ActividadAssetUnsupportedError(ActividadAssetError):
    """Raised when a requested asset shape has no enrolled authority."""


class ActividadAssetPeriodElapsedError(ActividadAssetUnsupportedError):
    """Raised when an interval lies past the element's maximum amortization period.

    The element counts as fully amortized from that day (V3655-16), so the
    accrual and the plan read this as nothing left rather than as a failure.
    """


class ActividadAssetAcceleratedDa18DepreciationError(ActividadAssetUnsupportedError):
    """Raised when LIS DA 18 grants the tax period accelerated rather than free depreciation.

    For new electric vehicles and charging points, LIS DA 18 has granted a
    coefficient of twice the maximum linear coefficient in some tax periods
    and free depreciation in others.  Only the free regime is an amortization
    method; the accelerated one stays outside the method set, so a claim that
    falls under it is refused with this identity instead of the generic
    unenrolled-method refusal, and nothing is charged.
    """


@dataclass(frozen=True, slots=True)
class VehicleAffectationRecovery:
    """The asset revision an operator must correct with a vehicle declaration."""

    asset_id: str
    revision_id: str
    class_key: str


class ActividadAssetIncompleteError(TerminalPreconditionErrorMixin[object], ActividadAssetError):
    """Raised when a filing-grade schedule lacks required history or facts.

    A missing vehicle affectation declaration also names the revision to
    correct, so the application boundary can attach its recovery action.
    """

    def __init__(
        self,
        message: str | None = None,
        *,
        context: Mapping[str, object] | None = None,
        translated_message: str | None = None,
        precondition_verdict: object | None = None,
        vehicle_affectation_recovery: VehicleAffectationRecovery | None = None,
    ) -> None:
        """Retain the optional correctable revision beside the error facts."""
        super().__init__(
            message,
            context=context,
            translated_message=translated_message,
            precondition_verdict=precondition_verdict,
        )
        self.vehicle_affectation_recovery = vehicle_affectation_recovery


class ActividadAssetClaimConflictError(ActividadAssetError):
    """Raised when a replay or covered interval conflicts with claim history."""


REQUEST_FACTS_REFUSED_KEY: Final = "ledger.actividad_asset.errors.request_facts_refused"
"""The reason of one refusal that names several faults of the same request."""

FAULT_FACT_PREFIX: Final = "fault_"
"""Each fault of a combined refusal is the fact ``fault_NN`` (its reason key) and its own facts ``fault_NN__name``."""

FAULT_FACT_SEPARATOR: Final = "__"


def fault_fact_key(index: int) -> str:
    """Name the fact holding the reason key of the ``index``-th fault, numbered so the facts sort in order."""
    return f"{FAULT_FACT_PREFIX}{index:02d}"


def _fault_field(fault: ActividadAssetError) -> str:
    field = (fault.context or {}).get("field")
    return str(field) if field else (fault.translated_message or "").rsplit(".", 1)[-1]


def combined_refusal(faults: Sequence[ActividadAssetError]) -> ActividadAssetError | None:
    """Return the one refusal a request answers with when it breaks ``faults``; ``None`` when it breaks none.

    A single fault is its own refusal.  Several are one validation refusal that names each in
    order, with the facts each one is worded by, so a caller corrects every fact in one pass.
    """
    faults = [
        part
        for fault in faults
        for part in (fault.faults if isinstance(fault, ActividadAssetCombinedRefusalError) else (fault,))
    ]
    if not faults:
        return None
    if len(faults) == 1:
        return faults[0]
    context: dict[str, object] = {
        "count": len(faults),
        "fields": ", ".join(_fault_field(fault) for fault in faults),
    }
    for index, fault in enumerate(faults, start=1):
        key = fault_fact_key(index)
        context[key] = fault.translated_message or ""
        for name, value in (fault.context or {}).items():
            context[f"{key}{FAULT_FACT_SEPARATOR}{name}"] = value
    return ActividadAssetCombinedRefusalError(
        faults=tuple(faults),
        context=context,
        translated_message=REQUEST_FACTS_REFUSED_KEY,
    )


def collect_faults(*checks: Callable[[], object]) -> list[ActividadAssetError]:
    """Run every check and keep each refusal it raises, so no fault hides another."""
    faults: list[ActividadAssetError] = []
    for check in checks:
        try:
            check()
        except ActividadAssetError as fault:
            faults.append(fault)
    return faults


def raise_combined(faults: Sequence[ActividadAssetError]) -> None:
    """Raise the one refusal ``faults`` combine into, or return when there is none."""
    refusal = combined_refusal(faults)
    if refusal is not None:
        raise refusal


__all__ = [
    "FAULT_FACT_PREFIX",
    "FAULT_FACT_SEPARATOR",
    "REQUEST_FACTS_REFUSED_KEY",
    "ActividadAssetAcceleratedDa18DepreciationError",
    "ActividadAssetClaimConflictError",
    "ActividadAssetCombinedRefusalError",
    "ActividadAssetError",
    "ActividadAssetIncompleteError",
    "ActividadAssetPeriodElapsedError",
    "ActividadAssetUnsupportedError",
    "ActividadAssetValidationError",
    "PercentFact",
    "VehicleAffectationRecovery",
    "collect_faults",
    "combined_refusal",
    "fault_fact_key",
    "raise_combined",
]
