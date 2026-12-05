"""Compile bounded calculation changes for forward-projected editions."""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from itertools import combinations
from pathlib import Path

from pydantic import Field, TypeAdapter, ValidationError

from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.core.casilla_id import CasillaId
from cadrumo.core.filing_year import FourDigitYear
from cadrumo.core.hashing import content_hash_hex
from cadrumo.core.period import Period, RegistrySelectorPeriodCode
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.formula_runtime_ops import (
    RegistryUnresolvedOutcomeReason,
    resolve_parameter,
)
from cadrumo.domain.calculations.registry.ids import BindingId, FormulaId, LegalRefId, RevisionId
from cadrumo.domain.calculations.registry.period_selector_match import registry_period_for_request
from cadrumo.domain.calculations.registry.schema import FormulaDefinition, ModeloDefinition, ModeloRevision
from cadrumo.domain.calculations.registry.schema_base import PublishingAuthority, RegistryModel
from cadrumo.domain.calculations.registry.schema_catalogues import RegistryCatalogues
from cadrumo.domain.calculations.registry.schema_formula import (
    FormulaExpression,
    ProjectedCalculationDelta,
    ProjectedCalculationEvidence,
)
from cadrumo.domain.calculations.registry.schema_references import TemporalProjectionDirection
from cadrumo.domain.calculations.registry.temporal import revision_temporal_resolution, select_revision

from .calculation_projection_evidence import ProvisionReference, pin_provision
from .legal_grounding import legal_reference_quotes_corpus
from .loader_materialisation import load_modelo_manifest


class _SimplifiedProvisionDelta(RegistryModel):
    id: str
    base_revision_id: RevisionId
    first_tax_year: FourDigitYear
    last_tax_year: FourDigitYear
    period: RegistrySelectorPeriodCode
    formula_id: FormulaId
    target_casilla_id: CasillaId
    evidence_casilla_id: CasillaId
    evidence_binding_id: BindingId
    evidence_label_key: str
    ordinary_legal_ref: LegalRefId
    ordinary_rate: int = Field(gt=0, lt=100)
    ceuta_base_rate: int = Field(gt=0, lt=100)
    rate_increase: int = Field(gt=0, lt=100)
    annual_cap: int = Field(gt=0)
    increase: ProvisionReference
    ceuta: ProvisionReference


_DECLARATIONS = TypeAdapter(tuple[_SimplifiedProvisionDelta, ...])


def compile_calculation_deltas(
    registry_root: Path,
    source_root: Path,
    modelos: Iterable[ModeloDefinition],
    catalogues: RegistryCatalogues,
) -> tuple[ProjectedCalculationDelta, ...]:
    """Resolve declarations against the canonical selection and the official corpus."""
    compiled: list[ProjectedCalculationDelta] = []
    for modelo in modelos:
        directory = registry_root / "modelos" / modelo.id
        raw = load_modelo_manifest(directory).get("simplified_provision_projection_deltas", ())
        try:
            declarations = _DECLARATIONS.validate_python(raw, strict=False)
        except ValidationError as exc:
            raise RegistryValidationError(f"{directory}: invalid calculation delta: {exc}") from exc
        compiled.extend(_compile_delta(item, modelo, source_root, catalogues) for item in declarations)
    if len({(delta.modelo_id, delta.id) for delta in compiled}) != len(compiled):
        raise RegistryValidationError("duplicate projected calculation delta id")
    for left, right in combinations(compiled, 2):
        if _deltas_overlap(left, right):
            raise RegistryValidationError(f"overlapping projected calculation deltas {left.id!r} and {right.id!r}")
    return tuple(compiled)


def _deltas_overlap(left: ProjectedCalculationDelta, right: ProjectedCalculationDelta) -> bool:
    return (
        (left.modelo_id, left.period) == (right.modelo_id, right.period)
        and left.first_tax_year <= right.last_tax_year
        and right.first_tax_year <= left.last_tax_year
    )


def _compile_delta(
    declaration: _SimplifiedProvisionDelta,
    modelo: ModeloDefinition,
    source_root: Path,
    catalogues: RegistryCatalogues,
) -> ProjectedCalculationDelta:
    if declaration.last_tax_year < declaration.first_tax_year:
        raise RegistryValidationError(f"calculation delta {declaration.id!r} has an inverted tax-year span")
    base = modelo.revisions.get(declaration.base_revision_id)
    if base is None or base.effective_authority_grade is RegistryAuthorityGrade.APPLICABILITY:
        raise RegistryValidationError(f"calculation delta {declaration.id!r} requires a calculation-capable base")
    period = registry_period_for_request(base.period_selector.declared_periods, declaration.period)
    if period is None:
        raise RegistryValidationError(f"calculation delta {declaration.id!r} has no declared base period")
    formula = _existing_formula(declaration, base)
    evidence = _provision_evidence(declaration, catalogues, source_root)
    _require_projected_span(declaration, modelo, period, evidence, catalogues)
    prior_net, rate_id = _base_operands(formula)
    _require_ordinary_rate(declaration, base, formula, rate_id, catalogues, source_root)
    return ProjectedCalculationDelta(
        id=declaration.id,
        modelo_id=modelo.id,
        base_revision_id=base.id,
        first_tax_year=declaration.first_tax_year,
        last_tax_year=declaration.last_tax_year,
        period=period,
        formula_id=formula.id,
        target_casilla_id=formula.target_casilla_id,
        base_formula_digest=content_hash_hex(formula.model_dump(mode="json")),
        expression=_provision_expression(declaration, prior_net),
        evidence_casilla_id=declaration.evidence_casilla_id,
        evidence_binding_id=declaration.evidence_binding_id,
        evidence_label_key=declaration.evidence_label_key,
        evidence=evidence,
    )


def _existing_formula(declaration: _SimplifiedProvisionDelta, base: ModeloRevision) -> FormulaDefinition:
    matches = tuple(formula for formula in base.formulas if formula.id == declaration.formula_id)
    if len(matches) != 1 or matches[0].target_casilla_id != declaration.target_casilla_id:
        raise RegistryValidationError(f"calculation delta {declaration.id!r} requires one existing formula")
    if any(casilla.id == declaration.evidence_casilla_id for casilla in base.casillas) or any(
        binding.id == declaration.evidence_binding_id for binding in base.bindings
    ):
        raise RegistryValidationError(f"calculation delta {declaration.id!r} evidence input collides with its base")
    return matches[0]


def _require_projected_span(
    declaration: _SimplifiedProvisionDelta,
    modelo: ModeloDefinition,
    period: RegistrySelectorPeriodCode,
    evidence: tuple[ProjectedCalculationEvidence, ...],
    catalogues: RegistryCatalogues,
) -> None:
    support = catalogues.require_supported_filing_years()
    for tax_year in range(declaration.first_tax_year, declaration.last_tax_year + 1):
        selected = select_revision(modelo, filing_year=tax_year, period=period, support=support)
        resolution = revision_temporal_resolution(selected, filing_year=tax_year, period=period, support=support)
        if resolution.projection_direction is TemporalProjectionDirection.AUTHORED:
            raise RegistryValidationError(f"calculation delta {declaration.id!r} requires retirement for {tax_year}")
        if (
            resolution.projection_direction is not TemporalProjectionDirection.FORWARD
            or selected.id != declaration.base_revision_id
        ):
            raise RegistryValidationError(f"calculation delta {declaration.id!r} must select its exact forward base")
        window = Period.from_year_and_code(tax_year, period)
        if not all(item.covers(window) for item in evidence):
            raise RegistryValidationError(f"calculation delta {declaration.id!r} exceeds its legal or source window")


def _require_ordinary_rate(
    declaration: _SimplifiedProvisionDelta,
    base: ModeloRevision,
    formula: FormulaDefinition,
    rate_id: str,
    catalogues: RegistryCatalogues,
    source_root: Path,
) -> None:
    rate = next((parameter for parameter in base.parameters if parameter.id == rate_id), None)
    ordinary_law = catalogues.legal.get(declaration.ordinary_legal_ref)
    if (
        rate is None
        or ordinary_law is None
        or ordinary_law.authority is not PublishingAuthority.BOE
        or ordinary_law.id not in formula.legal_refs
        or resolve_parameter(rate, {"filing_period": base.valid_from}) != declaration.ordinary_rate
        or not legal_reference_quotes_corpus(
            ordinary_law, f"{declaration.ordinary_rate} por ciento", source_root=source_root
        )
    ):
        raise RegistryValidationError(f"calculation delta {declaration.id!r} lacks the ordinary base rate")


def _base_operands(formula: FormulaDefinition) -> tuple[FormulaExpression, str]:
    cap = formula.expression
    if cap.op == "min" and cap.args[1].parameter is not None:
        positive = cap.args[0]
        if positive.op == "max" and positive.args[1].literal == 0:
            rate = positive.args[0]
            if rate.op == "percent" and (rate_parameter := rate.args[1].parameter) is not None:
                return rate.args[0], rate_parameter
    raise RegistryValidationError(f"calculation delta cannot replace unfamiliar provision formula {formula.id!r}")


def _provision_expression(declaration: _SimplifiedProvisionDelta, prior_net: FormulaExpression) -> FormulaExpression:
    def amount(base_rate: int) -> FormulaExpression:
        percent = FormulaExpression(
            op="percent", args=(prior_net, FormulaExpression(literal=Decimal(base_rate + declaration.rate_increase)))
        )
        positive = FormulaExpression(op="max", args=(percent, FormulaExpression(literal=Decimal(0))))
        return FormulaExpression(op="min", args=(positive, FormulaExpression(literal=Decimal(declaration.annual_cap))))

    def has_evidence(statement: str) -> FormulaExpression:
        return FormulaExpression(
            op="unless_unresolved",
            args=(
                FormulaExpression(
                    op="text_equal",
                    args=(
                        FormulaExpression(binding=declaration.evidence_binding_id),
                        FormulaExpression(text_literal=statement),
                    ),
                ),
                FormulaExpression(literal=Decimal(0)),
            ),
        )

    unresolved = FormulaExpression(
        op="unresolved_outcome",
        args=(
            FormulaExpression(text_literal=RegistryUnresolvedOutcomeReason.M100_PROVISION_ACTIVITY_EVIDENCE_UNRESOLVED),
            FormulaExpression(casilla_id=declaration.evidence_casilla_id),
        ),
    )
    ceuta = FormulaExpression(
        op="if_then_else",
        args=(has_evidence("single-activity-ceuta-art-68-4"), amount(declaration.ceuta_base_rate), unresolved),
    )
    provision = FormulaExpression(
        op="if_then_else",
        args=(has_evidence("single-activity-general"), amount(declaration.ordinary_rate), ceuta),
    )
    return _require_simplified_direct_activity(provision)


def _require_simplified_direct_activity(provision: FormulaExpression) -> FormulaExpression:
    """Use the same profile facts as the direct-estimation net-income branch."""
    inapplicable = FormulaExpression(literal=Decimal(0))
    for binding, expected in (
        ("renta-modelo-100-estimacion-directa-es-normal", 0),
        ("renta-profile-estimacion-directa", 1),
        ("renta-profile-has-economic-activity", 1),
    ):
        predicate = FormulaExpression(
            op="equal", args=(FormulaExpression(binding=binding), FormulaExpression(literal=Decimal(expected)))
        )
        provision = FormulaExpression(op="if_then_else", args=(predicate, provision, inapplicable))
    return provision


def _provision_evidence(
    declaration: _SimplifiedProvisionDelta,
    catalogues: RegistryCatalogues,
    source_root: Path,
) -> tuple[ProjectedCalculationEvidence, ...]:
    increase_text = (
        "artículo 30 del Reglamento",
        "apartado 1 de la disposición adicional sexagésima cuarta",
        f"en {declaration.rate_increase} puntos porcentuales",
        f"{declaration.annual_cap:,}".replace(",", ".") + " euros anuales",
        *(
            f"para el ejercicio {year} a que se refieren"
            for year in range(declaration.first_tax_year, declaration.last_tax_year + 1)
        ),
    )
    ceuta_text = (
        "modalidad simplificada del método de estimación directa",
        "actividades económicas desarrolladas en Ceuta",
        "deducción prevista en el apartado 4 del artículo 68",
        f"del {declaration.ceuta_base_rate} por ciento",
        *(
            f"durante el período impositivo {year}"
            for year in range(declaration.first_tax_year, declaration.last_tax_year + 1)
        ),
    )
    return (
        pin_provision(declaration.increase, increase_text, catalogues, source_root),
        pin_provision(declaration.ceuta, ceuta_text, catalogues, source_root),
    )
