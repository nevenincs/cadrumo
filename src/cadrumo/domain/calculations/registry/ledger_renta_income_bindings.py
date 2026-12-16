"""Canonical Renta income ledger aggregation binding family."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from decimal import Decimal
from functools import partial
from typing import TYPE_CHECKING, Literal, NamedTuple, Protocol

from pydantic import BaseModel, model_validator

from ....core.aggregation import (
    BindingSourceKind,
    BindingValueOutcome,
    LedgerIncomeGrounding,
    LedgerWithholdingDerivation,
)
from ....core.casilla_id import CasillaId
from ....core.errors.hierarchy import pydantic_validation_boundary
from ....core.modelo import Modelo
from ....core.models import STRICT_FROZEN_CONFIG
from .binding_selector_utils import provider_member
from .errors import RegistryError, RegistryValidationError
from .form_codes import forms_for_role
from .ids import BindingId
from .ledger_binding_resolution import (
    UnroutedLedgerQuantity,
    cash_received_total,
    casilla_target_matcher,
    income_amount_is_declarable,
    ingresos_integros_total,
    resolve_ledger_family_binding_values,
    unrouted_ledger_family_quantities,
    unsupported_ledger_family_observations,
)
from .ledger_binding_selector_support import (
    LEDGER_INCOME_FACTS,
    LedgerIncomeFact,
    LedgerIncomeFactValue,
    mapping_lacks_fact,
)
from .ledger_binding_validation import (
    ledger_binding_build_diagnostics,
    ledger_binding_selector,
    ledger_target_casilla_failures,
    require_ledger_aggregation_op,
    require_ledger_fact,
)
from .quantity_screen_enrolment import assert_quantity_readers_cover_independent_facts, independent_quantity_facts

if TYPE_CHECKING:
    from .governed_fact_scope import GovernedFactSource
    from .schema import BindingDefinition, ModeloRevision


class LedgerRentaIncomeProvider(BaseModel):
    """Validated form of a ledger_renta_income_aggregation binding selector.

    ``modelo`` names the declaration series the aggregation feeds: M130's
    cumulative quarter, M100's annual ejercicio, or M131's agrarian quarterly
    volumen de ingresos. ``target_casilla_id`` is the casilla that receives the
    total. The M131 leg is NOT cumulative -- art. 110.1.c) fixes its payment on
    *el volumen de ingresos del trimestre* -- and its projection applies two
    filters the others do not: the art. 110.1.c) activity set, and the exclusion
    of subvenciones de capital and indemnizaciones. Both live in the projection
    rather than in this selector because they decide which rows EXIST as
    observations, not which observations a binding claims.

    ``fact`` is REQUIRED and carries no default. Each accepted value names a
    different legal measure of the same rows, so a default would silently pick
    a legal claim on the taxpayer's behalf: ``cash_received_sum`` is the raw
    bank-credited amount — net of any retención practicada and possibly
    IVA-inclusive — while ``ingresos_integros_sum`` is the ingresos íntegros
    the M130 instructions actually ask for. An omitting binding fails registry
    validation naming the accepted set rather than inheriting the weakest
    measure.

    ``fact`` controls which aggregation path is applied:

    - ``"ingresos_integros_sum"`` sums the fiscally computable ingreso per
      observation: ``taxable_base_amount`` (the IVA-exclusive base
      imponible) when the transaction carries an explicit IVA tagging,
      falling back to ``gross_amount`` when no base is declared — the
      canonical ingresos-íntegros path feeding casilla ``"01"``. The AEAT
      M130 instructions define casilla 01 as the "ingresos íntegros
      fiscalmente computables"; IVA repercutido is collected on behalf of
      Hacienda and is not computable income, so a tagged invoice
      contributes its base, never its IVA-inclusive gross.
    - ``"cash_received_sum"`` sums ``RentaIncomeObservation.gross_amount``
      (``raw.amount`` or its business fraction) across the window,
      ignoring any declared taxable base. Named for what it computes: the
      cash the bank credited, which is neither gross of retención nor
      IVA-exclusive and is therefore NOT the ingresos-íntegros measure.
    - ``"taxable_base_sum"`` sums ``RentaIncomeObservation.taxable_base_amount``
      (the IVA-exclusive base imponible).  Observations whose
      ``taxable_base_amount`` is ``None`` declare no base and contribute
      nothing to this sum;
      :func:`ungrounded_ledger_renta_income_observations` surfaces every such
      row so the omission is visible rather than silent.
    - ``"declared_withheld_amount_sum"`` sums the IRPF retención soportada of
      the rows whose linked sales invoice DECLARES it. A ledger row records no
      retención of its own, so every other figure on that surface is
      reconstructed from invoice gross minus cash received; a reconstruction is
      not a recorded fact and may not enter a credit against the cuota. The
      excluded rows keep their derivation marker, so
      :func:`ledger_renta_withholding_derivation_partition` can report them
      instead of letting them read as zeroes.
    """

    model_config = STRICT_FROZEN_CONFIG

    kind: Literal[BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION] = BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION

    modelo: Modelo = Modelo("130")
    target_casilla_id: CasillaId
    fact: LedgerIncomeFactValue
    agrarian_quarter: bool = False
    """The binding reads the art. 110.1.c activities' own quarter, which then leave the other bindings' rows."""

    @model_validator(mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _require_explicit_fact(cls, value: object) -> object:
        """Refuse an omitted ``fact``, naming the accepted set in the message.

        Pydantic's own "Field required" names the field but not its accepted
        values; a wrong value already enumerates the ``Literal`` members. This
        closes the missing-value half so a binding author reads the choice
        instead of guessing it.
        """
        if mapping_lacks_fact(value):
            raise ValueError(
                "ledger_renta_income_aggregation selector requires an explicit 'fact'; "
                f"accepted facts are {sorted(LEDGER_INCOME_FACTS)!r}",
            )
        return value


# The declaration series this aggregation feeds. The boxes it may target come from
# each edition's own bindings: see ``ledger_renta_income_target_failures``.
_RENTA_INCOME_ROLE = "renta_income_ledger.modelos"


def validate_ledger_renta_income_aggregation_binding_definition(
    binding: BindingDefinition, *, authority: GovernedFactSource
) -> None:
    """Validate a ``ledger_renta_income_aggregation`` binding definition."""
    selector = ledger_binding_selector(
        binding,
        BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION,
        LedgerRentaIncomeProvider,
    )
    allowed = forms_for_role(_RENTA_INCOME_ROLE, authority=authority)
    if selector.modelo not in allowed:
        raise RegistryValidationError(
            f"binding {binding.id!r}: ledger_renta_income_aggregation modelo must be one of {sorted(allowed)!r}",
        )
    require_ledger_aggregation_op(binding)
    require_ledger_fact(binding, selector.fact, LEDGER_INCOME_FACTS)


def ledger_renta_income_target_failures(revision: ModeloRevision) -> list[str]:
    """Refuse an income binding aimed at a box the edition does not give this family.

    The retención binding of a revision shares its observation key with the income
    binding, so the target must belong to the family without naming the binding.
    A modulos-computed box has no ledger owner and is refused by the same rule.

    Args:
        revision: :class:`ModeloRevision` whose income binding targets are checked.
    """
    return ledger_target_casilla_failures(
        revision,
        source_kind=BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION,
        target_casilla_id=lambda binding: provider_member(binding, LedgerRentaIncomeProvider).target_casilla_id,
        reciprocal=False,
    )


class RentaIncomeObservationProtocol(Protocol):
    """Structural protocol for actividad-económica income observations.

    The registry only needs these attributes to resolve
    ``ledger_renta_income_aggregation`` bindings; the full
    :class:`~cadrumo.application.aggregation.renta_income_models.RentaIncomeObservation`
    satisfies this protocol without any explicit declaration.
    """

    @property
    def transaction_id(self) -> str:
        """Return the ledger row this observation was projected from.

        Declared because a consumer samples these ids to name the offending
        rows in an ungrounded-income diagnostic. Leaving it off the protocol
        let a conforming implementation omit it and fail there at runtime.
        """
        ...

    @property
    def target_casilla_id(self) -> CasillaId:
        """Return the declaration casilla receiving the income aggregate."""
        ...

    @property
    def gross_amount(self) -> Decimal:
        """Return the observation's gross or cash-received amount."""
        ...

    @property
    def taxable_base_amount(self) -> Decimal | None:
        """Return the declared IVA-exclusive taxable base, when available."""
        ...

    @property
    def withheld_amount(self) -> Decimal:
        """Return the IRPF amount withheld at source for the observation."""
        ...

    @property
    def withheld_derivation(self) -> LedgerWithholdingDerivation:
        """Return how the row's retención figure was arrived at.

        Declared on the protocol because the retención facts read it: a figure
        the linked invoice states and one reconstructed from cash received are
        both ``Decimal`` and carry different legal weight, so the resolver
        cannot total them together.
        """
        ...

    @property
    def grounding(self) -> LedgerIncomeGrounding:
        """Return the substrate-grounding marker for the income observation."""
        ...


def _renta_income_aggregate(
    matched: Sequence[RentaIncomeObservationProtocol],
    selector: LedgerRentaIncomeProvider,
) -> Decimal:
    if selector.fact == LedgerIncomeFact.INGRESOS_INTEGROS_SUM:
        return ingresos_integros_total(matched)
    if selector.fact == LedgerIncomeFact.TAXABLE_BASE_SUM:
        return _taxable_base_total(matched)
    if selector.fact == LedgerIncomeFact.DECLARED_WITHHELD_AMOUNT_SUM:
        return _declared_withholding_total(matched)
    # ``fact`` is a required closed Literal, so this is cash_received_sum alone.
    return cash_received_total(matched)


def _taxable_base_total(matched: Sequence[RentaIncomeObservationProtocol]) -> Decimal:
    # Sum DECLARED bases; inventing one from cash would fabricate a legal figure.
    # Keep is-not-None so a genuinely-zero base remains distinct from absence.
    return sum(
        (observation.taxable_base_amount for observation in matched if observation.taxable_base_amount is not None),
        Decimal("0"),
    )


def _declared_withholding_total(matched: Sequence[RentaIncomeObservationProtocol]) -> Decimal:
    # Inferred and unresolved amounts are reported separately, never folded into this total.
    return sum(
        (
            observation.withheld_amount
            for observation in matched
            if observation.withheld_derivation is LedgerWithholdingDerivation.DECLARED_ON_LINKED_INVOICE
        ),
        Decimal("0"),
    )


def resolve_ledger_renta_income_aggregation_binding_values(
    revision: ModeloRevision,
    observations: Iterable[RentaIncomeObservationProtocol],
) -> dict[BindingId, Decimal]:
    """Resolve every ``ledger_renta_income_aggregation`` binding on ``revision``.

    The ``fact`` declared in the binding selector controls which field is
    summed: ``"ingresos_integros_sum"`` → ``observation.taxable_base_amount``
    when declared, else ``observation.gross_amount`` (per-observation
    fallback); ``"cash_received_sum"`` → ``observation.gross_amount``;
    ``"taxable_base_sum"`` → ``observation.taxable_base_amount`` (a base-less
    row contributes nothing); ``"declared_withheld_amount_sum"`` →
    ``observation.withheld_amount`` for the rows whose retención their linked
    sales invoice declares. Delegates the filter/aggregate skeleton to
    :func:`resolve_ledger_family_binding_values`, shared by every ledger
    family resolver.

    Args:
        revision: The :class:`ModeloRevision` whose bindings are resolved.
        observations: Renta income ledger lines to aggregate over.
    """
    return resolve_ledger_family_binding_values(
        revision,
        observations,
        source_kind=BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION,
        provider_model=LedgerRentaIncomeProvider,
        build_matcher=casilla_target_matcher,
        aggregate=_renta_income_aggregate,
    )


def unsupported_ledger_renta_income_observations(
    revision: ModeloRevision,
    observations: Iterable[RentaIncomeObservationProtocol],
) -> tuple[RentaIncomeObservationProtocol, ...]:
    """Return the :class:`RentaIncomeObservationProtocol` rows no binding on ``revision`` can consume.

    Delegates the screen to :func:`unsupported_ledger_family_observations` —
    see that function for the shared fail-closed contract (why an unmatched
    observation is a modelling gap, not a legitimate zero). This family's
    own contribution is narrow: the ``target_casilla_id`` match predicate
    (the shared casilla-keyed matcher the resolver also uses) and a
    false-fire guard that excludes an observation whose declarable amount —
    ``max(gross_amount, taxable_base_amount)`` when a base is declared,
    ``gross_amount`` otherwise — is zero. No ``extra_exclusion``.

    Args:
        revision: The :class:`ModeloRevision` whose renta-income bindings define
            the supported ``target_casilla_id`` set.
        observations: Actividad-económica income observations to screen.

    Returns:
        Tuple of observations whose non-zero income is selected by no
        ``ledger_renta_income_aggregation`` binding.
    """
    return unsupported_ledger_family_observations(
        revision,
        observations,
        source_kind=BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION,
        provider_model=LedgerRentaIncomeProvider,
        build_matcher=casilla_target_matcher,
        is_declarable=income_amount_is_declarable,
    )


# The facts that read a row's DECLARED taxable_base. Both mis-handle a row that
# declares none, in opposite directions, which is why one screen serves both:
# ``ingresos_integros_sum`` substitutes the raw bank cash (net of retención,
# possibly IVA-inclusive — wrong in a direction that depends on the invoice),
# and ``taxable_base_sum`` contributes nothing at all (always under-declares).
# ``cash_received_sum`` and ``declared_withheld_amount_sum`` never read the
# base, so a base-less row is not an ungrounded contribution for them.
_RENTA_INCOME_BASE_READING_FACTS: frozenset[str] = frozenset(
    {LedgerIncomeFact.INGRESOS_INTEGROS_SUM, LedgerIncomeFact.TAXABLE_BASE_SUM}
)


class UngroundedRentaIncome(NamedTuple):
    """Base-less income rows that a base-reading binding still consumes.

    ``facts`` is the set of base-reading facts the revision actually declares,
    so a caller can describe the consequence precisely rather than guessing:
    ``ingresos_integros_sum`` means the listed rows contributed bank cash in
    place of a base, ``taxable_base_sum`` means they contributed nothing.
    ``observations`` are the contributing rows, in input order.

    Empty ``observations`` means every consumed row declared its substrate;
    empty ``facts`` means the revision declares no base-reading income binding,
    in which case ``observations`` is empty too.
    """

    facts: frozenset[str]
    observations: tuple[RentaIncomeObservationProtocol, ...]


def ungrounded_ledger_renta_income_observations(
    revision: ModeloRevision,
    observations: Iterable[RentaIncomeObservationProtocol],
) -> UngroundedRentaIncome:
    """Return the base-less rows a base-reading income binding on ``revision`` consumes.

    The companion to :func:`unsupported_ledger_renta_income_observations`, for
    the opposite failure: that screen catches a row NO binding consumes, this
    one catches a row a binding DOES consume but without the substrate the
    binding's fact assumes. Both are ``no-silent-under-declaration`` screens;
    neither changes a value.

    A row reaches an income casilla through declared substrate or through the
    cash fallback, and only the row's :class:`LedgerIncomeGrounding` marker
    distinguishes them — this screen keys on that marker, never on
    ``taxable_base_amount is None``, so the grounding fact has exactly one
    definition. Rows are screened against the ``target_casilla_id`` of the
    base-reading bindings only, so a revision whose income bindings all read
    cash or withholdings reports nothing.

    The caller surfaces the result as a NON-BLOCKING advisory: the fallback is
    deliberately kept (dropping an untagged income row would under-declare by
    the whole row, strictly worse than mis-measuring it), so what this screen
    buys is visibility, not exclusion.

    Args:
        revision: The :class:`ModeloRevision` whose renta-income bindings
            decide which casillas and facts are in play.
        observations: Actividad-económica income observations to screen.

    Returns:
        An :class:`UngroundedRentaIncome` pairing the declared base-reading
        facts with the base-less rows those bindings consume.
    """
    matchers: list[Callable[[RentaIncomeObservationProtocol], bool]] = []
    facts: set[str] = set()
    for binding in revision.bindings:
        if binding.source != BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION:
            continue
        selector = provider_member(binding, LedgerRentaIncomeProvider)
        if selector.fact not in _RENTA_INCOME_BASE_READING_FACTS:
            continue
        facts.add(selector.fact)
        matchers.append(casilla_target_matcher(selector))
    if not matchers:
        return UngroundedRentaIncome(facts=frozenset(), observations=())
    ungrounded = tuple(
        observation
        for observation in observations
        if observation.grounding is LedgerIncomeGrounding.CASH_FALLBACK
        and any(matcher(observation) for matcher in matchers)
    )
    return UngroundedRentaIncome(facts=frozenset(facts), observations=ungrounded)


# The renta-income facts excluded from the quantity screen, each with the reason
# it re-measures a quantity another fact already carries. These are DECLARATIONS
# a reviewer can check against the form, not proofs: excluding a fact narrows the
# screen, so the claim is written at the site rather than inferred from an
# absence.
#
# ``declared_withheld_amount_sum`` is deliberately absent from this mapping,
# and that is the whole point: the retención a taxpayer suffered is an
# INDEPENDENT quantity carried on the same observation, not an alternative
# measure of its income. Nothing else can stand in for it.
RENTA_INCOME_ALTERNATIVE_MEASURE_FACTS: Mapping[str, str] = {
    LedgerIncomeFact.INGRESOS_INTEGROS_SUM: (
        "measures the row's income as its declared taxable base, falling back to bank cash; "
        "one of three income measures a revision picks between"
    ),
    LedgerIncomeFact.TAXABLE_BASE_SUM: (
        "measures the same income as the declared taxable base only, contributing nothing for a "
        "base-less row; the stricter sibling of ingresos_integros_sum"
    ),
    LedgerIncomeFact.CASH_RECEIVED_SUM: (
        "measures the same income as the raw bank credit, net of retención and possibly "
        "IVA-inclusive; the loosest of the three measures"
    ),
}

#: The independent quantities, DERIVED as the complement so the two sets cannot
#: drift apart. A new fact added to the closed set is screened by default and
#: must be classified deliberately as an alternative measure to be excluded --
#: the safe direction, since forgetting to classify one surfaces an advisory
#: rather than silently dropping a quantity.
RENTA_INCOME_INDEPENDENT_QUANTITY_FACTS: frozenset[str] = independent_quantity_facts(
    LEDGER_INCOME_FACTS,
    RENTA_INCOME_ALTERNATIVE_MEASURE_FACTS,
)


#: Per-fact readers for the independent quantities. Keyed on the same
#: selector-fact vocabulary the resolver dispatches on
#: (:func:`_renta_income_aggregate`), so a fact cannot be screened under one
#: reading and resolved under another.
# Reads the retención the row CARRIES, declared or inferred, not the narrower
# figure the fact totals. The screen asks whether the quantity reaches any
# binding at all; a revision that draws none loses the whole credit, and an
# inferred figure it would have lost is exactly as invisible as a declared one.
_RENTA_INDEPENDENT_QUANTITY_READERS: dict[str, Callable[[RentaIncomeObservationProtocol], Decimal]] = {
    LedgerIncomeFact.DECLARED_WITHHELD_AMOUNT_SUM: lambda observation: observation.withheld_amount,
}

assert_quantity_readers_cover_independent_facts(
    "renta-income",
    RENTA_INCOME_INDEPENDENT_QUANTITY_FACTS,
    _RENTA_INDEPENDENT_QUANTITY_READERS,
)


def unrouted_ledger_renta_income_quantities(
    revision: ModeloRevision,
    observations: Iterable[RentaIncomeObservationProtocol],
) -> tuple[UnroutedLedgerQuantity[RentaIncomeObservationProtocol], ...]:
    """Return independent quantities the rows carry that no binding on ``revision`` draws.

    The third renta-income screen, and it watches an axis the other two cannot
    see. :func:`unsupported_ledger_renta_income_observations` asks whether a ROW
    is selected by some binding; :func:`ungrounded_ledger_renta_income_observations`
    asks whether a consumed row carried the substrate its binding's fact assumes.
    Both key on the row. This one keys on the QUANTITY.

    The distinction is load-bearing because every ``RentaIncomeObservation`` is
    built with ``target_casilla_id = "01"`` regardless of which fact a binding
    reads off it (see the note in the M130 ``0003-m130-income-cumulative.toml``
    bindings fragment). A row therefore matches the income bindings on that key
    and counts as consumed — while a SECOND, independent quantity it carries,
    the retención suffered, reaches nothing at all. Drop the
    ``declared_withheld_amount_sum`` binding from a revision and the row-level screen
    stays silent: every row is still consumed, for its income. The taxpayer's
    whole retención credit disappears with a clean screen on both sides, which
    is precisely the silent under-declaration the screens exist to prevent.

    Alternative MEASURES of one quantity are excluded
    (:data:`RENTA_INCOME_ALTERNATIVE_MEASURE_FACTS`): a revision picks one
    income measure and omitting the other two is correct, so demanding all three
    would fire on every revision and train the operator to ignore the advisory.
    Only a genuinely independent quantity is screened.

    Reports nothing when the rows carry nothing: a taxpayer who suffered no
    retención has a zero total, which is a legitimate zero rather than a
    modelling gap, and this screen must not manufacture a finding from it.

    Args:
        revision: The :class:`ModeloRevision` whose renta-income bindings
            decide which facts are drawn.
        observations: Actividad-económica income observations to screen.

    Returns:
        One :class:`UnroutedLedgerQuantity` per uncovered non-zero quantity,
        ordered by fact name. Empty when every quantity the rows carry is drawn.
    """
    return unrouted_ledger_family_quantities(
        revision,
        observations,
        source_kind=BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION,
        provider_model=LedgerRentaIncomeProvider,
        build_matcher=casilla_target_matcher,
        read_fact=lambda selector: selector.fact,
        independent_facts=RENTA_INCOME_INDEPENDENT_QUANTITY_FACTS,
        readers=_RENTA_INDEPENDENT_QUANTITY_READERS,
    )


# The markers a reconstructed retención carries. Excluded from the declared-only
# fact and reported instead, because a figure derived from cash received is not
# the recorded fact a credit against the cuota rests on.
_INFERRED_WITHHOLDING_DERIVATIONS: frozenset[LedgerWithholdingDerivation] = frozenset(
    {
        LedgerWithholdingDerivation.ALLOCATED_ON_PART_PAYMENT,
        LedgerWithholdingDerivation.INFERRED_FROM_DECLARED_CUOTA,
        LedgerWithholdingDerivation.INFERRED_FROM_CATEGORY_ZERO_CUOTA,
    },
)
# The markers that leave the retención UNKNOWN rather than absent: no substrate
# to determine it from, and an inference the registry's maximum supported rate
# refused. Both are ``Decimal("0")`` on the row and neither is a proven nothing.
_UNRESOLVED_WITHHOLDING_DERIVATIONS: frozenset[LedgerWithholdingDerivation] = frozenset(
    {
        LedgerWithholdingDerivation.NO_SUBSTRATE,
        LedgerWithholdingDerivation.REFUSED_ABOVE_SUPPORTED_RATE,
    },
)


class WithholdingDerivationPartition(NamedTuple):
    """The retención rows a declared-only binding consumes, split by derivation.

    ``declared_total`` is the figure the binding resolves to, restated here so a
    caller can report the excluded amounts beside the credit they are missing
    from. ``inferred_observations`` carry a reconstructed figure and
    ``inferred_total`` its sum: the operator can turn each of them into a
    declared one by recording the retención on the invoice. ``unresolved_observations``
    carry no determinable figure at all and must never be read as a zero.

    Every tuple is empty when the revision declares no ``declared_withheld_amount_sum``
    binding, which is how a revision without the credit stays silent rather than
    reporting an absence it never claimed.
    """

    declared_total: Decimal
    inferred_total: Decimal
    inferred_observations: tuple[RentaIncomeObservationProtocol, ...]
    unresolved_observations: tuple[RentaIncomeObservationProtocol, ...]


def ledger_renta_withholding_derivation_partition(
    revision: ModeloRevision,
    observations: Iterable[RentaIncomeObservationProtocol],
) -> WithholdingDerivationPartition:
    """Partition the retención rows a declared-only binding on ``revision`` consumes.

    The fourth renta-income screen, and the only one that reads the withholding
    derivation. The three before it ask whether a row is consumed, whether it
    carried the substrate its fact assumes, and whether the quantity reaches any
    binding. None of them can see that a row IS consumed, by a binding that
    deliberately leaves its figure out.

    That exclusion is correct — a retención reconstructed from invoice gross
    minus cash received is not a recorded fact, and the credit against the cuota
    rests on one — but it is also invisible in the resolved value: an excluded
    row and a row that genuinely suffered nothing both contribute nothing. This
    screen carries the difference alongside the value, which is the whole of
    ``no-silent-under-declaration`` at this boundary.

    Changes no value. The caller surfaces the inferred rows as an advisory the
    operator can act on, and the unresolved rows as unresolved rather than zero.

    Args:
        revision: The :class:`ModeloRevision` whose declared-only retención
            bindings decide which rows are in play.
        observations: Actividad-económica income observations to partition.

    Returns:
        A :class:`WithholdingDerivationPartition`. Every member is empty or zero
        when the revision declares no declared-only retención binding.
    """
    matchers = _declared_withholding_matchers(revision)
    if not matchers:
        return _empty_withholding_partition()
    consumed = _observations_matching_any(observations, matchers)
    return _withholding_partition(consumed)


def _declared_withholding_matchers(
    revision: ModeloRevision,
) -> tuple[Callable[[RentaIncomeObservationProtocol], bool], ...]:
    matchers: list[Callable[[RentaIncomeObservationProtocol], bool]] = []
    for binding in revision.bindings:
        if binding.source != BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION:
            continue
        selector = provider_member(binding, LedgerRentaIncomeProvider)
        if selector.fact != LedgerIncomeFact.DECLARED_WITHHELD_AMOUNT_SUM:
            continue
        matchers.append(casilla_target_matcher(selector))
    return tuple(matchers)


def _observations_matching_any(
    observations: Iterable[RentaIncomeObservationProtocol],
    matchers: tuple[Callable[[RentaIncomeObservationProtocol], bool], ...],
) -> tuple[RentaIncomeObservationProtocol, ...]:
    return tuple(observation for observation in observations if any(matcher(observation) for matcher in matchers))


def _empty_withholding_partition() -> WithholdingDerivationPartition:
    return WithholdingDerivationPartition(
        declared_total=Decimal("0"),
        inferred_total=Decimal("0"),
        inferred_observations=(),
        unresolved_observations=(),
    )


def _withholding_partition(
    consumed: tuple[RentaIncomeObservationProtocol, ...],
) -> WithholdingDerivationPartition:
    inferred = tuple(
        observation for observation in consumed if observation.withheld_derivation in _INFERRED_WITHHOLDING_DERIVATIONS
    )
    unresolved = tuple(
        observation
        for observation in consumed
        if observation.withheld_derivation in _UNRESOLVED_WITHHOLDING_DERIVATIONS
    )
    declared_total = sum(
        (
            observation.withheld_amount
            for observation in consumed
            if observation.withheld_derivation is LedgerWithholdingDerivation.DECLARED_ON_LINKED_INVOICE
        ),
        Decimal("0"),
    )
    return WithholdingDerivationPartition(
        declared_total=declared_total,
        inferred_total=sum((observation.withheld_amount for observation in inferred), Decimal("0")),
        inferred_observations=inferred,
        unresolved_observations=unresolved,
    )


def _carries_withholding(observation: RentaIncomeObservationProtocol) -> bool:
    """Whether a consumed row bears a retención, or might: only a known nothing is not bearing."""
    derivation = observation.withheld_derivation
    if derivation in _INFERRED_WITHHOLDING_DERIVATIONS or derivation in _UNRESOLVED_WITHHOLDING_DERIVATIONS:
        return True
    if derivation is LedgerWithholdingDerivation.PAID_AFTER_CUT_OFF:
        return True
    if derivation is LedgerWithholdingDerivation.DECLARED_ON_LINKED_INVOICE:
        return observation.withheld_amount != 0
    return False


def declared_withholding_binding_ids(revision: ModeloRevision) -> frozenset[BindingId]:
    """Return the ``ledger_renta_income_aggregation`` bindings on ``revision`` that sum declared retención.

    ``revision`` is the :class:`ModeloRevision`, the registry revision a modelo is calculated against.
    """
    return frozenset(
        binding.id
        for binding in revision.bindings
        if binding.source == BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION
        and provider_member(binding, LedgerRentaIncomeProvider).fact == LedgerIncomeFact.DECLARED_WITHHELD_AMOUNT_SUM
    )


def ledger_renta_withholding_value_outcomes(
    revision: ModeloRevision,
    observations: Iterable[RentaIncomeObservationProtocol],
) -> dict[BindingId, BindingValueOutcome]:
    """State, for each declared-only retención binding on ``revision``, what its value rests on.

    A binding whose matched rows carry no retención, and could not carry an
    unknown one, has a proven zero: no row in its window raises the question of
    which period a retención belongs to. Any row with a declared, reconstructed
    or undeterminable retención makes the value rest on bearing rows, even when
    the declared-only sum is zero because those figures were left out.

    ``revision`` is the :class:`ModeloRevision`, the registry revision a modelo is calculated against.
    """
    observed = tuple(observations)
    outcomes: dict[BindingId, BindingValueOutcome] = {}
    for binding in revision.bindings:
        if binding.source != BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION:
            continue
        selector = provider_member(binding, LedgerRentaIncomeProvider)
        if selector.fact != LedgerIncomeFact.DECLARED_WITHHELD_AMOUNT_SUM:
            continue
        matcher = casilla_target_matcher(selector)
        bearing = any(_carries_withholding(observation) for observation in observed if matcher(observation))
        outcomes[binding.id] = BindingValueOutcome.FROM_BEARING_ROWS if bearing else BindingValueOutcome.PROVEN_ZERO
    return outcomes


def validate_ledger_renta_income_aggregation_binding(
    binding: BindingDefinition, *, authority: GovernedFactSource
) -> list[str]:
    """Validate a ``ledger_renta_income_aggregation`` binding at registry-build time.

    Accumulating ``list[str]`` validator over :class:`LedgerRentaIncomeProvider`;
    runs the fact/aggregation-op invariant at build time through
    :func:`invariant_diagnostics`, whose raise-style body is
    :func:`validate_ledger_renta_income_aggregation_binding_definition`.
    """
    return ledger_binding_build_diagnostics(
        binding,
        LedgerRentaIncomeProvider,
        partial(validate_ledger_renta_income_aggregation_binding_definition, authority=authority),
    )


LedgerRentaIncomeProvider = LedgerRentaIncomeProvider


def renta_income_target_casilla(revision: ModeloRevision, *, modelo: str) -> CasillaId:
    """Return the one box a :class:`ModeloRevision` gives a modelo's renta income.

    A revision that splits its agrarian activities' quarter out declares a second
    target for them; that box is not the modelo's renta income, so it is excluded.

    Raises:
        RegistryError: When the revision does not declare exactly one non-agrarian target.
    """
    targets = {
        binding.provider.target_casilla_id
        for binding in revision.bindings
        if isinstance(binding.provider, LedgerRentaIncomeProvider)
        and str(binding.provider.modelo) == modelo
        and not binding.provider.agrarian_quarter
    }
    if len(targets) != 1:
        raise RegistryError(
            "selected revision must declare exactly one renta-income aggregation target",
            context={"modelo": modelo, "target_count": len(targets)},
        )
    return next(iter(targets))
