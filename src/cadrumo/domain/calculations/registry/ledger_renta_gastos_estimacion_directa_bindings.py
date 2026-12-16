"""Canonical Renta estimacion directa ledger-gastos binding family."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Literal, Protocol

from pydantic import BaseModel, BeforeValidator, field_validator

from ....core.aggregation import BindingSourceKind
from ....core.casilla_id import CasillaId
from ....core.errors.hierarchy import pydantic_validation_boundary
from ....core.modelo import Modelo
from ....core.models import STRICT_FROZEN_CONFIG
from ...renta.actividad_asset.lifecycle import AssetKind
from .binding_selector_utils import provider_member
from .errors import RegistryError
from .form_codes import differs_from_role
from .ids import BindingId
from .ledger_binding_resolution import (
    deductible_amount_aggregate,
    resolve_ledger_family_binding_values,
    unsupported_ledger_family_observations,
)
from .ledger_binding_validation import (
    ledger_binding_build_diagnostics,
    ledger_binding_selector,
    ledger_target_casilla_failures,
    require_ledger_aggregation_op,
    require_ledger_fact,
)
from .schema_base import coerce_enum_member

if TYPE_CHECKING:
    from .governed_fact_scope import GovernedFactSource
    from .schema import BindingDefinition, ModeloRevision

_DEDUCTIBLE_AMOUNT_FACTS: frozenset[str] = frozenset({"deductible_amount_sum", "reduction_amount_sum"})


class RentaGastosEstimacionDirectaObservationProtocol(Protocol):
    """Structural protocol for first-slice Renta estimación directa gastos observations.

    The registry only needs these four attributes to resolve
    ``ledger_renta_gastos_estimacion_directa_aggregation`` bindings; the full
    :class:`~cadrumo.domain.renta.ledger_expenses.RentaDeductibleExpenseObservation` satisfies
    this protocol without any explicit declaration.

    Properties are declared read-only so that concrete attributes satisfy the
    protocol under strict covariant checking.
    """

    @property
    def modelo(self) -> str:
        """Return the Modelo series associated with the gasto observation."""
        ...

    @property
    def period(self) -> str:
        """Return the filing period associated with the gasto observation."""
        ...

    @property
    def target_casilla_id(self) -> CasillaId:
        """Return the declaration casilla receiving the deductible amount."""
        ...

    @property
    def deductible_amount(self) -> Decimal:
        """Return the deductible amount carried by the observation."""
        ...


class LedgerRentaGastosEstimacionDirectaProvider(BaseModel):
    """Validated form of a ledger_renta_gastos_estimacion_directa_aggregation binding selector."""

    model_config = STRICT_FROZEN_CONFIG

    kind: Literal[BindingSourceKind.LEDGER_RENTA_GASTOS_ESTIMACION_DIRECTA_AGGREGATION] = (
        BindingSourceKind.LEDGER_RENTA_GASTOS_ESTIMACION_DIRECTA_AGGREGATION
    )

    modelo: Modelo = Modelo("100")
    period: Literal["0A"] = "0A"
    target_casilla_id: CasillaId
    activity_asset_kind: Annotated[AssetKind, BeforeValidator(coerce_enum_member(AssetKind))] | None = None
    """The asset kind whose register amortization this box receives; ``None`` for a box of ledger categories."""
    fact: Literal["deductible_amount_sum", "reduction_amount_sum"] = "deductible_amount_sum"
    """``deductible_amount_sum`` adds the signed amounts; ``reduction_amount_sum`` states their reduction.

    A box the form enters as a positive amount and subtracts in its own formula
    (a refunded regularisation, Modelo 100 2025 box 0197) receives the negated
    sum of the refund observations routed to it, so the observation keeps its
    lowering sign and the box keeps its printed one.
    """

    @field_validator("modelo")
    @classmethod
    @pydantic_validation_boundary
    def _require_modelo_100(cls, value: Modelo) -> Modelo:
        if differs_from_role(value, "renta.annual"):
            raise ValueError("ledger_renta_gastos_estimacion_directa_aggregation modelo must be '100'")
        return value


def validate_ledger_renta_gastos_estimacion_directa_aggregation_binding_definition(
    binding: BindingDefinition,
) -> None:
    """Validate a ``ledger_renta_gastos_estimacion_directa_aggregation`` binding definition."""
    selector = ledger_binding_selector(
        binding,
        BindingSourceKind.LEDGER_RENTA_GASTOS_ESTIMACION_DIRECTA_AGGREGATION,
        LedgerRentaGastosEstimacionDirectaProvider,
    )
    require_ledger_aggregation_op(binding)
    require_ledger_fact(binding, selector.fact, _DEDUCTIBLE_AMOUNT_FACTS)


def ledger_renta_gastos_estimacion_directa_target_failures(revision: ModeloRevision) -> list[str]:
    """Refuse a gastos binding aimed at a box the edition does not bind to it.

    Args:
        revision: :class:`ModeloRevision` whose expense binding targets are checked.
    """
    return ledger_target_casilla_failures(
        revision,
        source_kind=BindingSourceKind.LEDGER_RENTA_GASTOS_ESTIMACION_DIRECTA_AGGREGATION,
        target_casilla_id=lambda binding: (
            provider_member(binding, LedgerRentaGastosEstimacionDirectaProvider).target_casilla_id
        ),
        reciprocal=True,
    )


def _renta_gastos_estimacion_directa_build_matcher(
    selector: LedgerRentaGastosEstimacionDirectaProvider,
) -> Callable[[RentaGastosEstimacionDirectaObservationProtocol], bool]:
    modelo, period, target_casilla_id = selector.modelo, selector.period, selector.target_casilla_id

    def matcher(observation: RentaGastosEstimacionDirectaObservationProtocol) -> bool:
        return (
            observation.modelo == modelo
            and observation.period == period
            and observation.target_casilla_id == target_casilla_id
        )

    return matcher


def resolve_ledger_renta_gastos_estimacion_directa_aggregation_binding_values(
    revision: ModeloRevision,
    observations: Iterable[RentaGastosEstimacionDirectaObservationProtocol],
) -> dict[BindingId, Decimal]:
    """Resolve every ``ledger_renta_gastos_estimacion_directa_aggregation`` binding on ``revision``.

    Delegates the filter/aggregate skeleton to
    :func:`resolve_ledger_family_binding_values`, shared by every ledger
    family resolver.

    Args:
        revision: The :class:`ModeloRevision` whose gastos bindings to resolve.
        observations: Typed gastos observations the bindings aggregate
            via their declared ``selector.fact`` and ``aggregation.op``.
    """
    return resolve_ledger_family_binding_values(
        revision,
        observations,
        source_kind=BindingSourceKind.LEDGER_RENTA_GASTOS_ESTIMACION_DIRECTA_AGGREGATION,
        provider_model=LedgerRentaGastosEstimacionDirectaProvider,
        build_matcher=_renta_gastos_estimacion_directa_build_matcher,
        aggregate=_renta_gastos_aggregate,
    )


def _renta_gastos_aggregate(
    matched: Sequence[RentaGastosEstimacionDirectaObservationProtocol], selector: object
) -> Decimal:
    total = deductible_amount_aggregate(matched, selector)
    if isinstance(selector, LedgerRentaGastosEstimacionDirectaProvider) and selector.fact == "reduction_amount_sum":
        return -total
    return total


def unsupported_ledger_renta_gastos_estimacion_directa_observations(
    revision: ModeloRevision,
    observations: Iterable[RentaGastosEstimacionDirectaObservationProtocol],
) -> tuple[RentaGastosEstimacionDirectaObservationProtocol, ...]:
    """Return the :class:`RentaGastosEstimacionDirectaObservationProtocol` rows no binding on ``revision`` can consume.

    Delegates the screen to :func:`unsupported_ledger_family_observations` —
    see that function for the shared fail-closed contract (why an unmatched
    observation is a modelling gap, not a legitimate zero). This family's
    own contribution is narrow: the (modelo, period, target_casilla_id)
    match predicate (reused from the resolver's
    ``_renta_gastos_estimacion_directa_build_matcher``) and a
    zero-``deductible_amount`` false-fire guard. No ``extra_exclusion``.

    Args:
        revision: The :class:`ModeloRevision` whose gastos bindings define
            the supported (modelo, period, target_casilla_id) triples.
        observations: First-slice gastos observations to screen.

    Returns:
        Tuple of observations whose non-zero deductible amount is selected by no
        ``ledger_renta_gastos_estimacion_directa_aggregation`` binding.
    """
    return unsupported_ledger_family_observations(
        revision,
        observations,
        source_kind=BindingSourceKind.LEDGER_RENTA_GASTOS_ESTIMACION_DIRECTA_AGGREGATION,
        provider_model=LedgerRentaGastosEstimacionDirectaProvider,
        build_matcher=_renta_gastos_estimacion_directa_build_matcher,
        is_declarable=lambda observation: observation.deductible_amount != Decimal("0"),
    )


def renta_first_slice_binding_target_casillas(revision: ModeloRevision) -> frozenset[CasillaId]:
    """Return the ``target_casilla_id`` set this revision's own bindings route to.

    Unlike the universal first-slice routing projection spanning supported
    filing years, this returns only the casillas a
    ``ledger_renta_gastos_estimacion_directa_aggregation`` binding on this revision
    actually targets. It includes asset-register-only targets as well as
    category-routing targets. A revision with no such bindings has an empty
    required set. The snapshot-time referential-integrity gate
    (:mod:`cadrumo.domain.renta.first_slice_routing_integrity`) uses this
    per-revision set rather than the universal table so it only fails when a
    binding THIS revision actually declares points at a casilla absent from
    that same revision -- the real defect class the gate exists to catch,
    not "does every filing year's estimación directa casilla exist on every
    other filing year's revision" (it does not, by BOE design: casillas are
    added, split, and renumbered across years).

    Args:
        revision: The :class:`ModeloRevision` whose own
            ``ledger_renta_gastos_estimacion_directa_aggregation`` binding selectors are
            inspected.
    """
    return frozenset(
        provider_member(binding, LedgerRentaGastosEstimacionDirectaProvider).target_casilla_id
        for binding in revision.bindings
        if binding.source == BindingSourceKind.LEDGER_RENTA_GASTOS_ESTIMACION_DIRECTA_AGGREGATION
    )


def activity_asset_amortization_casillas(revision: ModeloRevision) -> Mapping[AssetKind, CasillaId]:
    """Return the box a :class:`ModeloRevision` gives each asset kind's amortization; an unbound kind is absent.

    Raises:
        RegistryError: When two bindings of the revision claim one asset kind.
    """
    boxes: dict[AssetKind, CasillaId] = {}
    for binding in revision.bindings:
        if binding.source != BindingSourceKind.LEDGER_RENTA_GASTOS_ESTIMACION_DIRECTA_AGGREGATION:
            continue
        provider = provider_member(binding, LedgerRentaGastosEstimacionDirectaProvider)
        kind = provider.activity_asset_kind
        if kind is None:
            continue
        if kind in boxes:
            raise RegistryError(
                "selected revision binds one asset kind's amortization twice",
                context={"revision_id": revision.id, "asset_kind": kind.value},
            )
        boxes[kind] = provider.target_casilla_id
    return boxes


def validate_ledger_renta_gastos_estimacion_directa_aggregation_binding(
    binding: BindingDefinition, *, authority: GovernedFactSource
) -> list[str]:
    """Validate a ``ledger_renta_gastos_estimacion_directa_aggregation`` binding at registry-build time.

    Accumulating ``list[str]`` validator over :class:`LedgerRentaGastosEstimacionDirectaProvider`;
    runs the fact/aggregation-op invariant at build time through
    :func:`invariant_diagnostics`, whose raise-style body is
    :func:`validate_ledger_renta_gastos_estimacion_directa_aggregation_binding_definition`.
    """
    return ledger_binding_build_diagnostics(
        binding,
        LedgerRentaGastosEstimacionDirectaProvider,
        validate_ledger_renta_gastos_estimacion_directa_aggregation_binding_definition,
    )


LedgerRentaGastosEstimacionDirectaProvider = LedgerRentaGastosEstimacionDirectaProvider
