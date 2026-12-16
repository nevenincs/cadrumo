"""Modelo 210 annual grouped-renta boundary and verification contract.

The registry formula continues to calculate M210 from its declared casillas.
This module owns only the legal evidence gate for the annual grouped-renta
period (``0A``): it accepts the persisted typed rows, never sums them into an
input or computed casilla, and converts any persisted-data drift into an
ordinary verification finding.

See Also:
    :func:`cadrumo.domain.modelos.row_models.validate_m210_agrupacion_renta_rows`:
        Domain-owned Article 2 compatibility validation for the row set.
    :func:`cadrumo.application.modelo.calculation_bucket_actions.calculate_modelo_revision_from_bucket_aggregation_with_diagnostics`:
        Calculation boundary that refuses an invalid row set before formula
        execution and revision persistence.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from ...core.modelo import Modelo
from ...core.period import StandardPeriodCode
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.errors import ModeloError
from ...domain.modelos.row_models import (
    Modelo210AgrupacionRentaRow,
    Modelo210AgrupacionRentaRowsError,
    ModeloDetailRow,
    validate_m210_agrupacion_renta_rows,
)
from ...domain.modelos.verification_report import (
    ModeloVerificationFinding,
    ModeloVerificationFindingKind,
    ModeloVerificationFindingSeverity,
)
from ...domain.modelos.work_unit import WorkUnit
from .refusal_door_verdicts import operator_choice_verdict, registry_defect_verdict

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation


_M210_AGRUPACION_LOCALE_KEYS = {
    "empty_group": "application.modelo.errors.m210_agrupacion_empty_group",
    "duplicate_source_id": "application.modelo.errors.m210_agrupacion_duplicate_source_id",
    "mixed_tipo_renta_code": "application.modelo.errors.m210_agrupacion_mixed_tipo_renta_code",
    "annual_code_not_lease_or_sublease": "application.modelo.errors.m210_agrupacion_annual_code_not_lease_or_sublease",
    "mixed_tipo_gravamen": "application.modelo.errors.m210_agrupacion_mixed_tipo_gravamen",
    "missing_bien_derecho": "application.modelo.errors.m210_agrupacion_missing_bien_derecho",
    "mixed_bien_derecho": "application.modelo.errors.m210_agrupacion_mixed_bien_derecho",
    "payer_mode_not_declared": "application.modelo.errors.m210_agrupacion_payer_mode_not_declared",
    "mixed_pagador": "application.modelo.errors.m210_agrupacion_mixed_pagador",
}


def validate_m210_agrupacion_renta_rows_for_calculation(
    *,
    work_unit: WorkUnit,
    detail_rows: tuple[ModeloDetailRow, ...],
    m210_official_tipo_renta_code: str | None,
    authority: GovernedFactSource,
) -> None:
    """Require a complete, homogeneous row set for M210's annual ``0A`` mode.

    No other modelo can carry an M210 grouped-renta row, and non-annual M210
    work remains on the established scalar manual path. The 0A path is strict:
    an empty or mixed row set is refused before formula evaluation, while the
    domain validator checks the statutory component compatibility.
    """
    m210_rows = tuple(row for row in detail_rows if isinstance(row, Modelo210AgrupacionRentaRow))
    is_m210_annual_group = (
        str(work_unit.modelo) == str(Modelo("210")) and work_unit.period.standard_code is StandardPeriodCode.ANNUAL
    )

    if not is_m210_annual_group:
        if m210_rows:
            raise ModeloError(
                translated_message="errors.error.error_modelos",
                precondition_verdict=operator_choice_verdict("m210_rows_outside_annual_group"),
                context={
                    "modelo": str(work_unit.modelo),
                    "period": work_unit.period.registry_token,
                    "m210_row_count": str(len(m210_rows)),
                },
            )
        return

    if len(m210_rows) != len(detail_rows):
        raise ModeloError(
            translated_message="errors.error.error_modelos",
            precondition_verdict=operator_choice_verdict("m210_rows_mixed_with_other_rows"),
            context={
                "detail_row_count": str(len(detail_rows)),
                "m210_row_count": str(len(m210_rows)),
            },
        )
    try:
        validate_m210_agrupacion_renta_rows(
            m210_rows, effective_date=date(work_unit.filing_year, 12, 31), authority=authority
        )
    except Modelo210AgrupacionRentaRowsError as exc:
        raise ModeloError(
            str(exc),
            translated_message=_M210_AGRUPACION_LOCALE_KEYS.get(
                exc.reason, "application.modelo.errors.m210_agrupacion_rows_invalid"
            ),
            context={"reason": exc.reason, "detail": exc.detail},
            precondition_verdict=operator_choice_verdict("m210_agrupacion_rows"),
        ) from exc

    if m210_official_tipo_renta_code is None:
        raise ModeloError(
            translated_message="errors.error.error_modelos",
            context={"m210_row_count": str(len(m210_rows))},
            precondition_verdict=registry_defect_verdict("m210_official_tipo_renta_code"),
        )
    row_code = m210_rows[0].tipo_renta_code
    if row_code != m210_official_tipo_renta_code:
        raise ModeloError(
            translated_message="errors.error.error_modelos",
            precondition_verdict=operator_choice_verdict("m210_row_tipo_renta_code"),
            context={
                "selected_tipo_renta_code": m210_official_tipo_renta_code,
                "row_tipo_renta_code": row_code,
            },
        )


def m210_agrupacion_renta_verification_findings(
    *,
    work_unit: WorkUnit,
    revision: CalculationRevision,
    operation: PinnedAuthorityOperation,
) -> tuple[ModeloVerificationFinding, ...]:
    """Return a blocking finding when persisted annual-group evidence is invalid.

    ``revision`` is the :class:`CalculationRevision` under verification.

    Normal calculation cannot persist this state because the calculate boundary
    above rejects it. Verify repeats the domain rule as an integrity check over
    stored revisions, preventing an old or malformed persisted record from
    becoming ``VERIFICADO_COMPLETO`` through a future import or storage path.
    """
    if str(work_unit.modelo) != str(Modelo("210")) or work_unit.period.standard_code is not StandardPeriodCode.ANNUAL:
        return ()
    try:
        validate_m210_agrupacion_renta_rows_for_calculation(
            work_unit=work_unit,
            detail_rows=revision.detail_rows,
            m210_official_tipo_renta_code=revision.m210_official_tipo_renta_code,
            authority=operation,
        )
    except ModeloError as exc:
        selected_revision = operation.revision_for_context(
            Modelo("210").value,
            filing_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
        )
        return (
            ModeloVerificationFinding(
                kind=ModeloVerificationFindingKind.BLOCKING_RULE,
                severity=ModeloVerificationFindingSeverity.BLOCKING,
                message_locale_key="application.modelo.findings.m210_agrupacion_renta_invalid",
                message_facts={
                    "error_type": type(exc).__name__,
                    "modelo_id": str(work_unit.modelo),
                    "period_code": work_unit.period.registry_token,
                },
                legal_refs=tuple(selected_revision.legal_refs),
                source_refs=tuple(selected_revision.source_refs),
            ),
        )
    return ()


__all__ = [
    "m210_agrupacion_renta_verification_findings",
    "validate_m210_agrupacion_renta_rows_for_calculation",
]
