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
the profile: its blank is written only when the saved calculation shows the
group's members had a result ([01], resultado total de las entidades); when it
does not, nothing proves either answer and the export is refused.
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

_PRODUCER_FACT_REQUIRED_MESSAGE: Final = "application.filing.export.errors.producer_fact_required"
_FACTS_MISSING_REASON: Final = "m353_profile_facts_missing"
_ACTIVITY_UNPROVEN_REASON: Final = "m353_sin_actividad_unproven"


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
            opens the first one), or the layout cites "sin actividad" and the
            calculation does not show the group's members had a result.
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
    if FilingProducerKey.M353_SIN_ACTIVIDAD in cited and not _members_had_a_result(work_unit, revision, operation):
        raise _activity_unproven()
    return Modelo353ProfileFacts(
        numero_grupo=numero_grupo,
        regimen_especial_avanzado_elected=_SI if avanzado is True else _NO,
        regimen_especial_inscrito_redeme=_SI if redeme is True else _NO,
        sin_actividad=None,
        grupo_normativa_foral=_X_MARK if foral is True else None,
    )


def _stated_mark(values: Mapping[str, str], path: str, missing: list[str]) -> bool | None:
    stated = parse_bool(values.get(path))
    if stated is None:
        missing.append(path)
    return stated


def _members_had_a_result(
    work_unit: WorkUnit, revision: CalculationRevision, operation: PinnedAuthorityOperation
) -> bool:
    """Whether the saved calculation's [01] shows a nonzero result of the group's members."""
    edition = operation.revision_for_context(
        str(work_unit.modelo),
        filing_year=work_unit.filing_year,
        period=work_unit.period.registry_token,
    )
    casilla_id = casilla_id_for_unique_revision_semantic_role(
        edition, _MEMBER_RESULTS_ROLE, modelo_id=str(work_unit.modelo)
    )
    if casilla_id is None:
        return False
    value = revision.casilla_values.get(casilla_id)
    return value is not None and value != Decimal(0)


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


def _activity_unproven() -> FilingProducerSnapshotError:
    """Refuse a period whose figures prove neither activity nor its absence.

    A zero or uncalculated [01] is not proof that the group had no activity, so
    neither the "X" nor the blank is written; no profile fact states it.
    """
    fact = FilingProducerKey.M353_SIN_ACTIVIDAD.value
    return FilingProducerSnapshotError(
        "the Modelo 353 sin actividad mark is not proven by the saved calculation",
        translated_message=_PRODUCER_FACT_REQUIRED_MESSAGE,
        context={"fact": fact, "reason": _ACTIVITY_UNPROVEN_REASON},
        precondition_verdict=filing_no_recovery_verdict(
            FilingPreconditionCondition.OPERATION_ADMISSIBLE,
            facts={"reason": _ACTIVITY_UNPROVEN_REASON},
        ),
    )


__all__ = [
    "NORMATIVA_FORAL_PATH",
    "NUMERO_GRUPO_PATH",
    "REDEME_PATH",
    "REGIMEN_AVANZADO_PATH",
    "modelo_353_producer_profile",
]
