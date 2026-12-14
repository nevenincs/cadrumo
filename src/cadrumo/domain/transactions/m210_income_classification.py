"""Typed Modelo 210 income-classification boundary.

The selected Modelo 210 registry revision owns the income-code catalogue,
labels, and payer applicability. This module retains only the transaction
validation/type shell while that registry declaration is consumed by the
calculation path.

Core types: :class:`~cadrumo.domain.calculations.registry.schema.ModeloRevision`.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Self

from pydantic import BaseModel, Field, field_validator

from ...core.errors.hierarchy import CoreValidationError, pydantic_validation_boundary
from ...core.irnr import M210PayerMode
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.time.clock import today_madrid
from ...core.unit_proportion import UnitProportion
from ..calculations.registry.errors import RegistryValidationError
from ..calculations.registry.form_codes import resolve_form_codes
from ..calculations.registry.governed_fact_boundary import (
    load_governed_model,
    require_explicit_authority,
    validate_governed_model,
)
from .errors import TransactionValidationError

if TYPE_CHECKING:
    from ..calculations.registry.authority import PinnedAuthorityOperation
    from ..calculations.registry.governed_fact_scope import GovernedFactSource
    from ..calculations.registry.schema import ModeloRevision


def _retained_m210_operation(
    operation: GovernedFactSource | PinnedAuthorityOperation | None,
) -> PinnedAuthorityOperation:
    """Resolve the pinned authority operation from ``operation`` or the ambient scope."""
    from ..calculations.registry.authority import PinnedAuthorityOperation
    from ..calculations.registry.governed_fact_scope import require_governed_fact_authority

    selected = require_governed_fact_authority(operation, subject="M210 classification")
    if not isinstance(selected, PinnedAuthorityOperation):
        raise TransactionValidationError("M210 classification requires a published generation-pinned authority")
    return selected


def _require_explicit_pinned_m210_operation(authority: GovernedFactSource) -> PinnedAuthorityOperation:
    """Require an explicit generation-pinned authority without reading any ambient scope."""
    from ..calculations.registry.authority import PinnedAuthorityOperation

    selected = require_explicit_authority(authority, subject="M210IncomeClassification")
    if not isinstance(selected, PinnedAuthorityOperation):
        raise TransactionValidationError("M210 classification requires a published generation-pinned authority")
    return selected


def _resolved_m210_detail_declarations(
    effective_date: date,
    *,
    operation: GovernedFactSource | PinnedAuthorityOperation | None = None,
) -> Mapping[str, str]:
    """Resolve the selected detail catalogue as string declarations."""
    from ..calculations.registry.facts.resolution import MappingFactQuery, ResolvedMappingFact
    from ..calculations.registry.schema_base import DateAxis

    query = MappingFactQuery(
        fact_id="detail-m349-m210-catalogues",
        date_axis=DateAxis.FILING_PERIOD,
        effective_date=effective_date,
    )
    operation = _retained_m210_operation(operation)
    resolved = operation.resolve_governed_fact(query)
    if not isinstance(resolved, ResolvedMappingFact):
        raise TransactionValidationError("detail M349/M210 catalogue must resolve as a mapping fact")
    return {str(entry.key): str(entry.value) for entry in resolved.payload.entries}


def _registry_m210_payer_mode_declarations(
    effective_date: date | None = None,
    *,
    operation: GovernedFactSource | PinnedAuthorityOperation | None = None,
) -> tuple[frozenset[str], str, Mapping[str, str]]:
    """Resolve payer-mode membership, default, and model applicability."""
    as_of = effective_date or today_madrid()
    declarations = _resolved_m210_detail_declarations(as_of, operation=operation)
    modes, default_mode = _payer_mode_membership(declarations)
    _validate_m210_payer_mode_declarations(modes, declarations)
    if default_mode not in modes:
        raise TransactionValidationError("detail M349/M210 catalogue declares an unknown payer-mode default")
    return frozenset(modes), default_mode, declarations


def _payer_mode_membership(declarations: Mapping[str, str]) -> tuple[tuple[str, ...], str]:
    order_text = declarations.get("m210.payer_mode_order")
    default_mode = declarations.get("m210.payer_mode.default")
    if order_text is None or default_mode is None:
        raise TransactionValidationError("detail M349/M210 catalogue lacks payer-mode membership")
    modes = tuple(token.strip() for token in order_text.split(",") if token.strip())
    if not modes or len(modes) != len(set(modes)):
        raise TransactionValidationError("detail M349/M210 catalogue has invalid payer-mode membership")
    return modes, default_mode


def _validate_m210_payer_mode_declarations(modes: tuple[str, ...], declarations: Mapping[str, str]) -> None:
    for mode in modes:
        if declarations.get(f"m210.payer_mode.{mode}.value") != mode:
            raise TransactionValidationError(f"payer-mode declaration is missing canonical value for {mode!r}")
        applicable_modelos = tuple(
            token.strip()
            for token in declarations.get(f"m210.payer_mode.{mode}.modelos", "").split(",")
            if token.strip()
        )
        if not applicable_modelos:
            raise TransactionValidationError(f"payer-mode declaration is missing model applicability for {mode!r}")


def resolve_m210_payer_mode(
    value: object | None = None,
    *,
    effective_date: date | None = None,
    operation: GovernedFactSource | PinnedAuthorityOperation | None = None,
    authority: GovernedFactSource | None = None,
) -> M210PayerMode:
    """Project an operator or stored payer-mode token from the detail fact."""
    source = authority if authority is not None else operation
    modes, default_mode, _ = _registry_m210_payer_mode_declarations(effective_date, operation=source)
    if value is None:
        return M210PayerMode.from_registry(default_mode)
    if isinstance(value, M210PayerMode):
        if value.value not in modes:
            raise TransactionValidationError("payer-mode token is not declared by the selected registry")
        return value
    if not isinstance(value, str) or value not in modes:
        raise TransactionValidationError("payer-mode token is not declared by the selected registry")
    return M210PayerMode.from_registry(value)


def m210_payer_modes(
    *,
    effective_date: date | None = None,
    operation: GovernedFactSource | PinnedAuthorityOperation | None = None,
    authority: GovernedFactSource | None = None,
) -> tuple[M210PayerMode, ...]:
    """Return every payer mode the detail fact declares, in its declared order."""
    source = authority if authority is not None else operation
    _, _, declarations = _registry_m210_payer_mode_declarations(effective_date, operation=source)
    modes, _ = _payer_mode_membership(declarations)
    return tuple(M210PayerMode.from_registry(mode) for mode in modes)


def required_m210_payer_mode_for_code(
    code: object,
    *,
    effective_date: date | None = None,
    operation: GovernedFactSource | PinnedAuthorityOperation | None = None,
    authority: GovernedFactSource | None = None,
) -> M210PayerMode | None:
    """Return the payer mode required for one registry-declared income code."""
    source = authority if authority is not None else operation
    normalized_code = code.strip() if isinstance(code, str) else ""
    modes, _, declarations = _registry_m210_payer_mode_declarations(effective_date, operation=source)
    required_mode = declarations.get(f"m210.code{normalized_code}.payer_mode")
    if required_mode is None:
        return None
    if required_mode not in modes:
        raise TransactionValidationError("detail M349/M210 catalogue declares an unknown required payer mode")
    return M210PayerMode.from_registry(required_mode)


def _registry_m210_declarations(
    *,
    operation: GovernedFactSource | PinnedAuthorityOperation | None = None,
) -> tuple[frozenset[str], frozenset[str], M210PayerMode]:
    """Resolve the selected M210 code and payer-applicability declarations."""
    effective_date = today_madrid()
    pinned = _retained_m210_operation(operation)
    revision = _selected_m210_revision(pinned, effective_date)
    code_catalogue, multiple_payer_codes = _m210_code_and_payer_sets(revision)

    required_mode = required_m210_payer_mode_for_code(
        resolve_form_codes("form-row-codes", authority=pinned).code("m210.payer_mode_reference_code"),
        effective_date=effective_date,
        operation=pinned,
    )
    if required_mode is None:
        raise TransactionValidationError("detail M349/M210 catalogue lacks code-35 payer-mode declaration")
    return code_catalogue, multiple_payer_codes, required_mode


def _selected_m210_revision(operation: PinnedAuthorityOperation, effective_date: date) -> ModeloRevision:
    from ..calculations.registry.temporal import select_revision_metadata_for_year

    directory = operation.modelo_directory("210")
    selected = select_revision_metadata_for_year(
        directory,
        filing_year=effective_date.year,
        on=effective_date,
    )
    return operation.revision("210", selected.id)


def _m210_code_and_payer_sets(
    revision: ModeloRevision,
) -> tuple[frozenset[str], frozenset[str]]:
    code_parameter = next(
        (parameter for parameter in revision.parameters if "tipo-renta-code" in parameter.id),
        None,
    )
    payer_parameter = next(
        (parameter for parameter in revision.parameters if "multiple-payers" in parameter.id),
        None,
    )
    if code_parameter is None or payer_parameter is None:
        raise TransactionValidationError("selected M210 registry revision lacks income-code declarations")
    return (
        frozenset(entry.key for entry in code_parameter.keyed_brackets),
        frozenset(entry.key for entry in payer_parameter.keyed_brackets),
    )


def default_m210_payer_mode(*, authority: GovernedFactSource) -> M210PayerMode:
    """Return the registry-declared payer mode for a classification that names none."""
    pinned = _require_explicit_pinned_m210_operation(authority)
    return resolve_m210_payer_mode(authority=pinned)


class M210IncomeClassification(BaseModel):
    """One operator-supplied M210 income classification."""

    model_config = STRICT_FROZEN_CONFIG

    official_tipo_renta_code: str = Field(min_length=1, max_length=16)
    gross_income_amount: Decimal = Field(ge=Decimal("0"))
    applicable_rate: UnitProportion
    payer_mode: M210PayerMode
    payer_id: str | None = Field(default=None, min_length=1, max_length=128)
    asset_or_right_id: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("official_tipo_renta_code")
    @classmethod
    @pydantic_validation_boundary
    def _validate_official_tipo_renta_code(cls, value: str) -> str:
        code = value.strip()
        if not code.isdecimal():
            raise TransactionValidationError(
                "official_tipo_renta_code must be a two-character numeric code",
            )
        return code

    @field_validator("payer_mode", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _coerce_payer_mode(cls, value: object) -> object:
        if isinstance(value, M210PayerMode):
            return value
        if isinstance(value, str):
            try:
                return M210PayerMode.from_registry(value)
            except (RegistryValidationError, ValueError) as exc:
                raise TransactionValidationError("payer-mode token must be a non-empty string") from exc
        raise TransactionValidationError("payer-mode token must be a non-empty string")

    @field_validator("payer_id", "asset_or_right_id")
    @classmethod
    def _trim_optional_identity(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        return trimmed or None

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate official income code, width, payer mode, and applicability against ``authority``."""
        pinned = _require_explicit_pinned_m210_operation(authority)
        codes = resolve_form_codes("form-row-codes", authority=pinned)
        if str(len(self.official_tipo_renta_code)) not in codes.codes("m210.tipo_renta_digits"):
            raise CoreValidationError("a value does not have the width the form declares for m210.tipo_renta_digits")
        code_catalogue, multiple_payer_codes, required_mode = _registry_m210_declarations(operation=pinned)
        if self.official_tipo_renta_code not in code_catalogue:
            raise TransactionValidationError("official_tipo_renta_code is not declared by the selected registry")
        resolve_m210_payer_mode(self.payer_mode, authority=pinned)
        if self.official_tipo_renta_code in multiple_payer_codes and self.payer_mode != required_mode:
            raise TransactionValidationError(
                "official_tipo_renta_code requires the registry-declared payer mode",
            )
        return self


def _m210_governed_defaults(authority: GovernedFactSource) -> dict[str, object]:
    return {"payer_mode": default_m210_payer_mode(authority=authority)}


def create_m210_income_classification(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> M210IncomeClassification:
    """Construct and govern-validate one :class:`M210IncomeClassification` against ``authority``."""
    return load_m210_income_classification(fields, authority=authority)


def load_m210_income_classification(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> M210IncomeClassification:
    """Hydrate and govern-validate one :class:`M210IncomeClassification` against ``authority``."""
    return load_governed_model(
        M210IncomeClassification,
        data,
        authority=authority,
        defaults=_m210_governed_defaults,
        strict=strict,
    )


def validate_m210_income_classification(
    classification: M210IncomeClassification,
    *,
    authority: GovernedFactSource,
) -> M210IncomeClassification:
    """Govern-validate one :class:`M210IncomeClassification` against ``authority``."""
    return validate_governed_model(classification, authority=authority)


__all__ = [
    "M210IncomeClassification",
    "create_m210_income_classification",
    "default_m210_payer_mode",
    "load_m210_income_classification",
    "m210_payer_modes",
    "required_m210_payer_mode_for_code",
    "resolve_m210_payer_mode",
    "validate_m210_income_classification",
]
