"""IRNR / Modelo 210 formula-op evaluators for the registry runtime.

Extracted from :mod:`~domain.calculations.registry.formula_runtime` to
keep that module under its size budget (`aeat-architecture-boundaries`,
`aeat-architecture-boundaries`). Holds the two IRNR-specific formula
ops -- ``irnr_resolve_tipo_gravamen`` and ``m210_resolve_base_imponible`` --
and their private argument-resolution and rate-computation helpers. Dispatch
still lives in :func:`~domain.calculations.registry.formula_expression.evaluate_with_context`,
which imports this module at package level and calls
:func:`evaluate_irnr_resolve_tipo_gravamen` /
:func:`evaluate_m210_resolve_base_imponible` exactly as it calls the sibling
:mod:`~domain.calculations.registry.formula_runtime_ops` helpers. The
shared error types, the unresolved-outcome reason enum, and the generic
numeric-casilla-value accessor live in ``_formula_runtime_ops`` (not in
``_formula_runtime`` itself) so this module can depend on them without a
runtime import cycle back into the dispatcher module.

See Also:
    :mod:`~domain.calculations.registry.formula_runtime`
        Owns the dispatcher and :class:`~domain.calculations.registry.formula_expression.EvalContext`.
    :mod:`~domain.calculations.registry.formula_runtime_ops`
        Owns the shared unresolved-formula error types,
        :class:`RegistryUnresolvedOutcomeReason`, and
        :func:`~domain.calculations.registry.formula_runtime_ops.numeric_casilla_value`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, NoReturn

from ....core.casilla_id import CasillaId
from ....core.decimal.constants import ZERO
from ....core.irnr import TipoRentaIrnr
from .convenio import ResolvedConvenioOverride, resolve_convenio_override
from .errors import RegistryValidationError
from .formula_runtime_ops import (
    RegistryUnresolvedOutcomeReason,
    UnresolvedFormulaOutcomeError,
    numeric_casilla_value,
    require_casilla_leaf,
    require_parameter_leaf,
    resolve_bracket,
    resolve_keyed_bracket,
    resolve_scalar_parameter,
)
from .governed_fact_scope import GovernedFactSource
from .ids import BindingId, ParameterId
from .irnr_tipo_renta import (
    require_tipo_renta_irnr,
    tipo_renta_inmobiliaria_token,
    tipo_renta_pension_token,
    tipo_renta_ue_residente_token,
)
from .renta_codes_catalogue import is_ue_eea_country_code
from .schema_formula import FormulaExpression

if TYPE_CHECKING:
    from .formula_expression import EvalContext

    _EvalContext = EvalContext


@dataclass(frozen=True, slots=True)
class _IrnrResolveTipoGravamenArgs:
    """Resolved registry ids for the M210 IRNR rate dispatcher."""

    tipo_casilla_id: CasillaId
    baseline_parameter: ParameterId
    country_binding: BindingId
    base_casilla_id: CasillaId
    pension_tariff_parameter: ParameterId


@dataclass(frozen=True, slots=True)
class _M210ResolveBaseArgs:
    """Resolved registry ids for the M210 base-imponible dispatcher."""

    tipo_casilla_id: CasillaId
    gross_casilla_id: CasillaId
    deductible_expenses_casilla_id: CasillaId
    country_binding: BindingId
    catastral_value_casilla_id: CasillaId
    imputation_coefficient_casilla_id: CasillaId
    imputation_days_casilla_id: CasillaId
    acquisition_value_casilla_id: CasillaId
    administrative_value_casilla_id: CasillaId
    recent_rate_parameter: ParameterId
    old_rate_parameter: ParameterId
    no_catastral_fraction_parameter: ParameterId


def evaluate_irnr_resolve_tipo_gravamen(expression: FormulaExpression, ctx: _EvalContext) -> Decimal:
    """Resolve the IRNR tipo de gravamen rate, applying any treaty override.

    The single tipo-de-gravamen resolution path for every IRNR consumer
    (Modelo 210 today, the retenciones-a-no-residentes modelos when they
    land). It resolves the TRLIRNR domestic baseline and, when the profile
    declares a fiscal-residence country, consults the cross-cutting
    ``irnr.convenio.override`` governed fact at the explicit filing-period
    devengo date. On a
    matched override it branches on the typed
    :class:`~core.irnr.ConvenioOverrideKind`:

    * ``flat`` replaces the domestic rate outright,
    * ``ceiling`` applies ``min(domestic, treaty)`` so "más favorable" is
      computed rather than assumed,
    * ``allocation_domestic_tariff`` delegates the amount to the domestic
      tariff (the Art. 25.1.b progressive pension tariff for ``pension``, the
      baseline rate otherwise),
    * ``exempt`` drives the source-state rate to zero.

    A declared treaty country with no override row yields a typed unresolved
    outcome (``no-silent-under-declaration``); the modelo verification workflow
    converts it into a finding post-engine.
    """
    args = irnr_resolve_tipo_gravamen_args(expression)
    tipo_renta = ctx.text_values.get(args.tipo_casilla_id, "")
    ctx.operand_refs.append(args.tipo_casilla_id)
    ctx.operand_casilla_refs.append(args.tipo_casilla_id)
    if not tipo_renta:
        _raise_m210_unresolved_outcome(
            RegistryUnresolvedOutcomeReason.M210_BASELINE_TIPO_DEFERRED,
            ctx=ctx,
            args=args,
            tipo_renta=tipo_renta,
            country="",
        )
    tipo_renta_token = require_tipo_renta_irnr(tipo_renta, authority=ctx.operation)

    baseline_param = ctx.parameters.get(args.baseline_parameter)
    ctx.operand_refs.extend((args.baseline_parameter, args.country_binding))
    baseline_rate = resolve_keyed_bracket(baseline_param, key=tipo_renta, filing_year=ctx.filing_year)
    country = ctx.enum_binding_values.get(args.country_binding) or ""
    override = _resolve_convenio_override(ctx, country=country, tipo_renta=tipo_renta)

    if tipo_renta_token == tipo_renta_pension_token(authority=ctx.operation):
        rate = _irnr_pension_effective_rate(args, ctx, override=override, country=country)
        if rate is None:
            _raise_m210_unresolved_outcome(
                RegistryUnresolvedOutcomeReason.M210_CONVENIO_RATE_MISSING,
                ctx=ctx,
                args=args,
                tipo_renta=tipo_renta,
                country=country,
            )
        ctx.operand_values.append(rate)
        return rate

    if not country:
        if baseline_rate is None:
            _raise_m210_unresolved_outcome(
                RegistryUnresolvedOutcomeReason.M210_BASELINE_TIPO_DEFERRED,
                ctx=ctx,
                args=args,
                tipo_renta=tipo_renta,
                country=country,
            )
        ctx.operand_values.append(baseline_rate)
        return baseline_rate

    if override is None:
        _raise_m210_unresolved_outcome(
            RegistryUnresolvedOutcomeReason.M210_CONVENIO_RATE_MISSING,
            ctx=ctx,
            args=args,
            tipo_renta=tipo_renta,
            country=country,
        )
    rate = _apply_convenio_override(override, baseline_rate=baseline_rate)
    if rate is None:
        _raise_m210_unresolved_outcome(
            RegistryUnresolvedOutcomeReason.M210_CONVENIO_RATE_MISSING,
            ctx=ctx,
            args=args,
            tipo_renta=tipo_renta,
            country=country,
        )
    ctx.operand_values.append(rate)
    return rate


def _raise_m210_unresolved_outcome(
    reason: RegistryUnresolvedOutcomeReason,
    *,
    ctx: _EvalContext,
    args: _IrnrResolveTipoGravamenArgs,
    tipo_renta: str,
    country: str,
) -> NoReturn:
    raise UnresolvedFormulaOutcomeError(
        reason,
        context={
            "tipo_renta": tipo_renta,
            "country": country,
            "filing_year": str(ctx.filing_year),
            "baseline_parameter": args.baseline_parameter,
            "country_binding": args.country_binding,
        },
    )


def irnr_resolve_tipo_gravamen_args(expression: FormulaExpression) -> _IrnrResolveTipoGravamenArgs:
    """Validate and unpack the five arguments of the IRNR tipo de gravamen formula operation."""
    op = "irnr_resolve_tipo_gravamen"
    if len(expression.args) != 5:
        raise RegistryValidationError(f"formula op {op!r} expects 5 args, got {len(expression.args)}")
    tipo_arg, base_arg, baseline_arg, pension_tariff_arg, country_arg = expression.args
    if tipo_arg.casilla_id is None:
        raise RegistryValidationError(f"formula op {op!r} requires args[0] to be a casilla leaf")
    if base_arg.casilla_id is None:
        raise RegistryValidationError(f"formula op {op!r} requires args[1] to be a casilla leaf")
    if baseline_arg.parameter is None:
        raise RegistryValidationError(f"formula op {op!r} requires args[2] to be a parameter leaf")
    if pension_tariff_arg.parameter is None:
        raise RegistryValidationError(f"formula op {op!r} requires args[3] to be a parameter leaf")
    if country_arg.binding is None:
        raise RegistryValidationError(f"formula op {op!r} requires args[4] to be a binding leaf")
    return _IrnrResolveTipoGravamenArgs(
        tipo_casilla_id=tipo_arg.casilla_id,
        baseline_parameter=baseline_arg.parameter,
        country_binding=country_arg.binding,
        base_casilla_id=base_arg.casilla_id,
        pension_tariff_parameter=pension_tariff_arg.parameter,
    )


def _resolve_convenio_override(
    ctx: _EvalContext,
    *,
    country: str,
    tipo_renta: str,
) -> ResolvedConvenioOverride | None:
    """Resolve the treaty override for the declared country + income type, or None.

    Hydrates the free-text ``tipo_renta`` casilla value through the dated
    ``detail-m349-m210-catalogues`` fact at this boundary; an unrecognised
    value is refused by the typed resolver.
    """
    if not country:
        return None
    tipo_enum = require_tipo_renta_irnr(tipo_renta, authority=ctx.operation)
    devengo_date = ctx.date_context.get("filing_period")
    if not isinstance(devengo_date, date):
        raise RegistryValidationError("IRNR convenio override requires a filing_period devengo date")
    resolved = resolve_convenio_override(
        country_code=country,
        tipo_renta=tipo_enum,
        devengo_date=devengo_date,
        operation=ctx.operation,
    )
    if resolved is None:
        return None
    ctx.operand_refs.append(f"{resolved.fact.fact_id}:{resolved.fact.variant_id}")
    return resolved


def _apply_convenio_override(override: ResolvedConvenioOverride, *, baseline_rate: Decimal | None) -> Decimal | None:
    """Apply a non-pension treaty override to the domestic baseline rate."""
    if override.is_exempt:
        return ZERO
    if override.delegates_to_domestic_tariff:
        return baseline_rate
    if override.has_flat_rate:
        if override.rate is None:
            return None
        return override.rate
    if override.has_ceiling_rate:
        # CEILING: min(domestic, treaty) — "más favorable" computed, not assumed.
        if override.rate is None:
            return None
        if baseline_rate is None:
            return None
        return min(baseline_rate, override.rate)
    raise RegistryValidationError(f"unsupported convenio override kind {override.kind.value!r}")


def _irnr_pension_effective_rate(
    args: _IrnrResolveTipoGravamenArgs,
    ctx: _EvalContext,
    *,
    override: ResolvedConvenioOverride | None,
    country: str,
) -> Decimal | None:
    if country:
        if override is None:
            return None
        if override.is_exempt:
            return ZERO
        if override.has_flat_rate and override.rate is not None:
            return override.rate
        if override.has_ceiling_rate and override.rate is not None:
            effective = _m210_effective_rate_from_tariff(args.base_casilla_id, args.pension_tariff_parameter, ctx)
            return min(effective, override.rate)
        if not override.delegates_to_domestic_tariff:
            raise RegistryValidationError(f"unsupported convenio override kind {override.kind.value!r}")
        # ALLOCATION_DOMESTIC_TARIFF delegates the amount to the domestic tariff.
    return _m210_effective_rate_from_tariff(args.base_casilla_id, args.pension_tariff_parameter, ctx)


def _m210_effective_rate_from_tariff(
    base_casilla_id: CasillaId,
    tariff_parameter_id: ParameterId,
    ctx: _EvalContext,
) -> Decimal:
    base = numeric_casilla_value(base_casilla_id, ctx)
    tariff_parameter = ctx.parameters.get(tariff_parameter_id)
    if tariff_parameter is None:
        raise RegistryValidationError(
            f"parameter {tariff_parameter_id!r} not registered",
            translated_message="errors.calc.parameter_unknown",
            context={"parameter_id": tariff_parameter_id},
        )
    if tariff_parameter.data_type != "bracket_table":
        raise RegistryValidationError(
            f"parameter {tariff_parameter_id!r} must declare data_type='bracket_table' "
            "to be used by M210 pension tariff resolution",
            translated_message="errors.calc.dispatch_parameter_kind",
            context={"parameter_id": tariff_parameter_id, "op": "irnr_resolve_tipo_gravamen"},
        )
    ctx.operand_refs.append(tariff_parameter_id)
    cuota = resolve_bracket(tariff_parameter, base, ctx.date_context)
    ctx.operand_values.append(cuota)
    if base == ZERO:
        return ZERO
    return cuota / base


def evaluate_m210_resolve_base_imponible(expression: FormulaExpression, ctx: _EvalContext) -> Decimal:
    """Resolve M210 base imponible, including Art. 24.6 and Art. 13.1.h branches.

    Non-imputed Art. 24.1 tipos start from ``rendimientos_integros``. Art.
    24.6 permits deducting linked expenses when the filer is in the EU/EEA
    path, represented by ``tipo_renta='ue_residente'`` or an EU/EEA
    ``country_of_fiscal_residence`` binding. For ``inmobiliaria``, the
    operator applies the LIRPF Art. 85 imputation mechanics reached through
    TRLIRNR Arts. 13.1.h and 24.5; own-use imputation admits no expenses.
    """
    args = _m210_resolve_base_args(expression)
    tipo_renta = ctx.text_values.get(args.tipo_casilla_id, "")
    ctx.operand_refs.append(args.tipo_casilla_id)
    ctx.operand_casilla_refs.append(args.tipo_casilla_id)
    filing_period = _m210_devengo_date(ctx)
    tipo_renta_token = require_tipo_renta_irnr(tipo_renta, effective_date=filing_period, authority=ctx.operation)
    country = (ctx.enum_binding_values.get(args.country_binding) or "").upper()
    ctx.operand_refs.append(args.country_binding)
    deductible_expenses = numeric_casilla_value(args.deductible_expenses_casilla_id, ctx)
    if deductible_expenses < ZERO:
        raise RegistryValidationError(
            "M210 gastos_deducibles must be non-negative",
            translated_message="errors.calc.m210_gastos_deducibles_negative",
            context={"casilla_id": args.deductible_expenses_casilla_id, "value": str(deductible_expenses)},
        )
    if tipo_renta_token != tipo_renta_inmobiliaria_token(effective_date=filing_period, authority=ctx.operation):
        gross = numeric_casilla_value(args.gross_casilla_id, ctx)
        if deductible_expenses == ZERO:
            return gross
        if not m210_allows_art_24_6_expenses(
            tipo_renta=tipo_renta_token, country_code=country, effective_date=filing_period, authority=ctx.operation
        ):
            raise RegistryValidationError(
                "M210 gastos_deducibles require the EU/EEA Art. 24.6 path",
                translated_message="errors.calc.m210_gastos_deducibles_not_allowed",
                context={
                    "casilla_id": args.deductible_expenses_casilla_id,
                    "tipo_renta": tipo_renta,
                    "country_of_fiscal_residence": country,
                },
            )
        return gross - deductible_expenses
    if deductible_expenses != ZERO:
        raise RegistryValidationError(
            "M210 imputed real-estate own-use base cannot deduct gastos_deducibles",
            translated_message="errors.calc.m210_gastos_deducibles_not_allowed",
            context={
                "casilla_id": args.deductible_expenses_casilla_id,
                "tipo_renta": tipo_renta,
                "country_of_fiscal_residence": country,
            },
        )

    days = _m210_imputation_days(args.imputation_days_casilla_id, ctx)
    days_fraction = days / Decimal(_m210_days_in_filing_year(ctx.filing_year))
    catastral_value = numeric_casilla_value(args.catastral_value_casilla_id, ctx)
    if catastral_value > ZERO:
        recent_rate = resolve_scalar_parameter(
            args.recent_rate_parameter,
            ctx,
            op="m210_resolve_base_imponible",
        )
        old_rate = resolve_scalar_parameter(
            args.old_rate_parameter,
            ctx,
            op="m210_resolve_base_imponible",
        )
        coefficient = numeric_casilla_value(args.imputation_coefficient_casilla_id, ctx)
        if coefficient not in {recent_rate, old_rate}:
            raise RegistryValidationError(
                "M210 inmobiliaria coefficient must be one of the registry-authored "
                f"LIRPF art.85 rates ({recent_rate} or {old_rate}); got {coefficient}",
                translated_message="errors.calc.m210_imputation_coefficient_invalid",
                context={
                    "casilla_id": args.imputation_coefficient_casilla_id,
                    "value": str(coefficient),
                    "allowed_values": f"{recent_rate},{old_rate}",
                },
            )
        return catastral_value * coefficient * days_fraction

    acquisition_value = numeric_casilla_value(args.acquisition_value_casilla_id, ctx)
    administrative_value = numeric_casilla_value(args.administrative_value_casilla_id, ctx)
    substitute_value = max(acquisition_value, administrative_value)
    if substitute_value <= ZERO:
        raise RegistryValidationError(
            "M210 inmobiliaria without cadastral value requires a positive acquisition or administrative checked value",
            translated_message="errors.calc.m210_imputation_no_catastral_value_missing",
            context={
                "acquisition_casilla_id": args.acquisition_value_casilla_id,
                "administrative_casilla_id": args.administrative_value_casilla_id,
            },
        )
    no_catastral_fraction = resolve_scalar_parameter(
        args.no_catastral_fraction_parameter,
        ctx,
        op="m210_resolve_base_imponible",
    )
    recent_rate = resolve_scalar_parameter(
        args.recent_rate_parameter,
        ctx,
        op="m210_resolve_base_imponible",
    )
    return substitute_value * no_catastral_fraction * recent_rate * days_fraction


def _m210_devengo_date(ctx: _EvalContext) -> date:
    """Return the devengo the M210 income belongs to, refusing a context that carries none.

    TRLIRNR art. 24.6 admits the expense deduction by the taxpayer's EU/EEA
    residence at devengo, so the membership read takes that date and never the
    date the program runs.
    """
    devengo = ctx.date_context.get("filing_period")
    if not isinstance(devengo, date):
        raise RegistryValidationError("M210 base imponible requires a filing_period devengo date")
    return devengo


def _m210_resolve_base_args(expression: FormulaExpression) -> _M210ResolveBaseArgs:
    op = "m210_resolve_base_imponible"
    if len(expression.args) != 12:
        raise RegistryValidationError(f"formula op {op!r} expects 12 args, got {len(expression.args)}")
    (
        tipo_arg,
        gross_arg,
        deductible_expenses_arg,
        country_arg,
        catastral_value_arg,
        imputation_coefficient_arg,
        imputation_days_arg,
        acquisition_value_arg,
        administrative_value_arg,
        recent_rate_arg,
        old_rate_arg,
        no_catastral_fraction_arg,
    ) = expression.args
    return _M210ResolveBaseArgs(
        tipo_casilla_id=require_casilla_leaf(tipo_arg, op=op, position=0),
        gross_casilla_id=require_casilla_leaf(gross_arg, op=op, position=1),
        deductible_expenses_casilla_id=require_casilla_leaf(deductible_expenses_arg, op=op, position=2),
        country_binding=_required_binding_leaf(country_arg, op=op, index=3),
        catastral_value_casilla_id=require_casilla_leaf(catastral_value_arg, op=op, position=4),
        imputation_coefficient_casilla_id=require_casilla_leaf(imputation_coefficient_arg, op=op, position=5),
        imputation_days_casilla_id=require_casilla_leaf(imputation_days_arg, op=op, position=6),
        acquisition_value_casilla_id=require_casilla_leaf(acquisition_value_arg, op=op, position=7),
        administrative_value_casilla_id=require_casilla_leaf(administrative_value_arg, op=op, position=8),
        recent_rate_parameter=require_parameter_leaf(recent_rate_arg, op=op, position=9),
        old_rate_parameter=require_parameter_leaf(old_rate_arg, op=op, position=10),
        no_catastral_fraction_parameter=require_parameter_leaf(no_catastral_fraction_arg, op=op, position=11),
    )


def _required_binding_leaf(expression: FormulaExpression, *, op: str, index: int) -> BindingId:
    """Resolve one statutory argument that must reference a binding leaf."""
    if expression.binding is None:
        raise RegistryValidationError(f"formula op {op!r} requires args[{index}] to be a binding leaf")
    return expression.binding


def m210_allows_art_24_6_expenses(
    *, tipo_renta: TipoRentaIrnr, country_code: str, effective_date: date, authority: GovernedFactSource
) -> bool:
    """Return whether a modelo 210 income allows the article 24.6 expense deduction.

    ``effective_date`` is the devengo the income belongs to: EU/EEA membership
    is read as it stood then, so a state that joined or left later is judged by
    the date of the income, not the date the program runs.
    """
    return tipo_renta == tipo_renta_ue_residente_token(
        effective_date=effective_date, authority=authority
    ) or is_ue_eea_country_code(
        country_code,
        effective_date=effective_date,
    )


def _m210_imputation_days(casilla_id: CasillaId, ctx: _EvalContext) -> Decimal:
    days = numeric_casilla_value(casilla_id, ctx)
    year_days = Decimal(_m210_days_in_filing_year(ctx.filing_year))
    if days != days.to_integral_value() or days <= ZERO or days > year_days:
        raise RegistryValidationError(
            f"M210 inmobiliaria imputation days must be an integer in [1, {year_days}]",
            translated_message="errors.calc.m210_imputation_days_invalid",
            context={"casilla_id": casilla_id, "value": str(days), "max_days": str(year_days)},
        )
    return days


def _m210_days_in_filing_year(year: int) -> int:
    if year <= 0:
        raise RegistryValidationError(
            "m210_resolve_base_imponible requires a non-zero filing_year in evaluation context",
            translated_message="errors.calc.m210_imputation_no_filing_year",
        )
    return (date(year, 12, 31) - date(year, 1, 1)).days + 1
