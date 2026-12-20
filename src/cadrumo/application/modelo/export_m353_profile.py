"""Resolve the grupo de entidades facts a Modelo 353 export declares, or refuse naming what is unstated.

Modelo 353 is the autoliquidación agregada of the régimen especial del grupo de
entidades (LIVA art. 163 sexies; Orden EHA/3434/2007 art. 8). Its identification
block carries:

- the número de grupo (design 2026, position 109, ten positions), stated as
  ``iva.group_numero_grupo``;
- "Tipo régimen especial aplicable, art. 163 sexies.cinco" (position 119,
  "1 Sí, 2 No", obligatorio), stated as ``iva.group_regimen_especial_avanzado``;
- "¿Está inscrito en el Registro de devolución mensual (art. 30 RIVA)?"
  (position 120, "1 Sí, 2 No", obligatorio), which is the filer's existing
  ``iva.redeme_enrolled`` fact: the dominant entity files the 353 and its
  inscription is the group's;
- "Grupo sometido a normativa foral" ("X o blanco"), stated as
  ``iva.group_normativa_foral``; a stated no writes the blank.

An obligatorio mark has no blank, so an unstated one is refused rather than
written as "2". "Sin actividad" ("X o blanco") is a fact of the period, not of
the profile: the operator enters it by hand on the work unit's own box, as on
Modelo 322, and the export writes what was entered. Two entries cannot be
written. A mark beside a nonzero [01] (resultado total de las entidades)
contradicts the period's own figures. No mark beside a zero or uncalculated
[01] proves neither answer, since zero figures do not prove inactivity.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from decimal import Decimal
from typing import Final

from ...core.filing_producer_key import FilingProducerKey
from ...core.parsing.utils import parse_bool
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.work_unit import WorkUnit
from ..filing.errors import FilingPreconditionCondition, filing_no_recovery_verdict
from ..filing.producer_snapshot import FilingProducerSnapshotError, Modelo353ProfileFacts
from ..operator_actions.preconditions import profile_required_facts_missing_verdict
from .semantic_role_resolution import casilla_id_for_unique_revision_semantic_role

NUMERO_GRUPO_PATH: Final = "iva.group_numero_grupo"
REGIMEN_AVANZADO_PATH: Final = "iva.group_regimen_especial_avanzado"
REDEME_PATH: Final = "iva.redeme_enrolled"
NORMATIVA_FORAL_PATH: Final = "iva.group_normativa_foral"

#: The design's "1 -Sí, 2 -No" codes of the two obligatorio régimen marks.
_SI: Final = "1"
_NO: Final = "2"
_X_MARK: Final = "X"
#: The registry role of [01], the sum of the members' results.
_MEMBER_RESULTS_ROLE: Final = "m353_resultado_total_entidades"
#: The registry role of the hand-entered "Sin actividad" box.
_SIN_ACTIVIDAD_ROLE: Final = "m353_sin_actividad"

_PRODUCER_FACT_REQUIRED_MESSAGE: Final = "application.filing.export.errors.producer_fact_required"
_FACTS_MISSING_REASON: Final = "m353_profile_facts_missing"
_ACTIVITY_UNPROVEN_REASON: Final = "m353_sin_actividad_unproven"
_ACTIVITY_CONTRADICTED_MESSAGE: Final = "application.filing.export.errors.m353_sin_actividad_contradicts_result"
_ACTIVITY_CONTRADICTED_REASON: Final = "m353_sin_actividad_contradicts_result"


def modelo_353_producer_profile(
    *,
    work_unit: WorkUnit,
    revision: CalculationRevision,
    profile_values: Mapping[str, str],
    cited_producer_keys: Collection[FilingProducerKey],
    operation: PinnedAuthorityOperation,
) -> Modelo353ProfileFacts:
    """Return the Modelo 353 group facts, or refuse naming every unstated profile fact.

    Args:
        work_unit: The :class:`WorkUnit` exported; its edition declares the member-results box.
        revision: The saved :class:`CalculationRevision` whose figures prove the period's activity.
        profile_values: The profile facts in force for the period, keyed by path.
        cited_producer_keys: Every producer key the selected edition's layout cites.
        operation: The pinned authority the edition is read from.

    Raises:
        FilingProducerSnapshotError: A required group fact is unstated (the refusal
            opens the first one), or the entered "sin actividad" mark and [01]
            contradict each other or leave the period's activity unproven.
    """
    cited = frozenset(cited_producer_keys)
    missing: list[str] = []
    numero_grupo = (profile_values.get(NUMERO_GRUPO_PATH) or "").strip()
    if not numero_grupo:
        missing.append(NUMERO_GRUPO_PATH)
    avanzado = _stated_mark(profile_values, REGIMEN_AVANZADO_PATH, missing)
    redeme = _stated_mark(profile_values, REDEME_PATH, missing)
    foral = (
        _stated_mark(profile_values, NORMATIVA_FORAL_PATH, missing)
        if FilingProducerKey.M353_GRUPO_NORMATIVA_FORAL in cited
        else None
    )
    if missing:
        raise _profile_facts_missing(tuple(missing))
    _check_sin_actividad(work_unit, revision, operation)
    return Modelo353ProfileFacts(
        numero_grupo=numero_grupo,
        regimen_especial_avanzado_elected=_SI if avanzado is True else _NO,
        regimen_especial_inscrito_redeme=_SI if redeme is True else _NO,
        grupo_normativa_foral=_X_MARK if foral is True else None,
    )


def _stated_mark(values: Mapping[str, str], path: str, missing: list[str]) -> bool | None:
    stated = parse_bool(values.get(path))
    if stated is None:
        missing.append(path)
    return stated


def _check_sin_actividad(
    work_unit: WorkUnit, revision: CalculationRevision, operation: PinnedAuthorityOperation
) -> None:
    """Refuse an entered "sin actividad" mark that [01] contradicts, or a period neither proves.

    An edition without the box carries no mark to check.
    """
    modelo_id = str(work_unit.modelo)
    edition = operation.revision_for_context(
        modelo_id,
        filing_year=work_unit.filing_year,
        period=work_unit.period.registry_token,
    )
    mark_box = casilla_id_for_unique_revision_semantic_role(edition, _SIN_ACTIVIDAD_ROLE, modelo_id=modelo_id)
    if mark_box is None:
        return
    marked = (revision.input_values_by_casilla_id.get(mark_box) or "").strip().upper() == _X_MARK
    results_box = casilla_id_for_unique_revision_semantic_role(edition, _MEMBER_RESULTS_ROLE, modelo_id=modelo_id)
    result = revision.casilla_values.get(results_box) if results_box is not None else None
    had_a_result = result is not None and result != Decimal(0)
    if marked and had_a_result:
        raise _activity_contradicted(mark_box)
    if not marked and not had_a_result:
        raise _activity_unproven(mark_box)


def _profile_facts_missing(paths: tuple[str, ...]) -> FilingProducerSnapshotError:
    listed = ", ".join(paths)
    return FilingProducerSnapshotError(
        f"Modelo 353 export needs profile facts that are not stated: {listed}",
        translated_message=_PRODUCER_FACT_REQUIRED_MESSAGE,
        context={
            "fact": listed,
            "missing_profile_paths": listed,
            "profile_path": paths[0],
            "reason": _FACTS_MISSING_REASON,
        },
        precondition_verdict=profile_required_facts_missing_verdict(modelo="353", field_paths=paths),
    )


def _activity_unproven(mark_box: str) -> FilingProducerSnapshotError:
    """Refuse a period whose figures prove neither activity nor its absence.

    A zero or uncalculated [01] is not proof that the group had no activity, so
    the blank is not written until the operator states the mark.
    """
    return FilingProducerSnapshotError(
        "the Modelo 353 sin actividad mark is not stated and the saved calculation does not prove activity",
        translated_message=_PRODUCER_FACT_REQUIRED_MESSAGE,
        context={"fact": mark_box, "reason": _ACTIVITY_UNPROVEN_REASON},
        precondition_verdict=filing_no_recovery_verdict(
            FilingPreconditionCondition.OPERATION_ADMISSIBLE,
            facts={"reason": _ACTIVITY_UNPROVEN_REASON},
        ),
    )


def _activity_contradicted(mark_box: str) -> FilingProducerSnapshotError:
    """Refuse an entered "sin actividad" mark beside a nonzero [01]."""
    return FilingProducerSnapshotError(
        "the Modelo 353 sin actividad mark contradicts the nonzero result of the group's members",
        translated_message=_ACTIVITY_CONTRADICTED_MESSAGE,
        context={"fact": mark_box, "reason": _ACTIVITY_CONTRADICTED_REASON},
        precondition_verdict=filing_no_recovery_verdict(
            FilingPreconditionCondition.OPERATION_ADMISSIBLE,
            facts={"reason": _ACTIVITY_CONTRADICTED_REASON},
        ),
    )


__all__ = [
    "NORMATIVA_FORAL_PATH",
    "NUMERO_GRUPO_PATH",
    "REDEME_PATH",
    "REGIMEN_AVANZADO_PATH",
    "modelo_353_producer_profile",
]
