"""Resolve the grupo fiscal facts a Modelo 222 export declares, or refuse naming what is missing.

Modelo 222 is the pago fraccionado of a grupo fiscal (LIS art. 40; Orden HFP/227/2017).
Its page 01 identifies the group and states the group's régimen. The facts the
operator states are profile facts of the ``grupo_fiscal`` section:

- the número de grupo (design Nota 8) and whether the filer is the representante
  ("1") or the dominante included in the group ("2", Nota 11);
- the normativa foral the contribuyente is subject to (Nota 10: blank for territorio
  común, "1" Navarra, "2" Guipúzcoa, "3" Vizcaya, "4" Álava);
- the entidad dominante's identification number, country or territorio foral code
  (Nota 13) and razón social;
- the "X o blanco" régimen marks of the datos adicionales, each a stated yes or no.

The start of the período impositivo is read from facts the profile already holds:
the stated closing date and constitution date.

The text does not settle the group's rate, its "dos tipos" marks or its C.N.A.E., so
the operator states each of them in the ``grupo_fiscal`` section and they are never
derived or borrowed from the filer:

- the C.N.A.E. "que corresponda a la actividad con mayor volumen de operaciones" in
  the classification the ejercicio requires (Nota 16);
- the tipo de gravamen as Nota 14 writes it, one two-digit percentage or several
  separated by "/", within the slot the design declares;
- the 2025 design's "otros grupos fiscales con posibilidad de aplicar dos tipos" mark,
  and the earlier designs' coded slot "0" no consta, "1" grupo de cooperativas,
  "2" otros grupos fiscales.

The group's turnover is a figure of the group fiscal, never the filer's own, so the
operator states it in the same section: the twelve months before the período starts
and the período inmediato anterior. From them the datos adicionales marks follow, as
the design labels and the Modelo 222 instructions word them:

- "superior a 6.000.000 euros" against the governed LIS art. 40.3 threshold;
- the band "0" no consta, "1" from 10 M, "2" from 20 M, "3" from 60 M;
- the group "con importe neto de la cifra de negocios del período impositivo inmediato
  anterior inferior a 1 millón de euros", against the governed LIS art. 29.1 threshold.

"Liquidación de modalidad A ó B" (Nota 15): the instructions make the art. 40.3
modality (B) compulsory above that threshold and for a group in the régimen de
entidades navieras en función del tonelaje; otherwise it is the group's own option in
the declaración censal, so the stated election decides it and an unstated one refuses.

The comunicaciones of the Información adicional belong to one filing, not to the
group, so the operator enters them on the work unit's own boxes: each "X o blanco"
comunicación, and the Número de Referencia de Sociedades of a comunicación marked X.
Nothing derives them; until each is entered the export refuses naming the box, after
every stated profile fact has been asked for.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from datetime import date
from typing import Final

from ...core.filing_producer_key import FilingProducerKey
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.cnae_classification import (
    cnae_classification_names,
    required_cnae_classification,
)
from ...domain.calculations.registry.schema_exports import ExportLayoutDefinition
from ...domain.filing.errors import FilingExportValidationError
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.work_unit import WorkUnit
from ..filing.errors import FilingPreconditionCondition, filing_no_recovery_verdict
from ..filing.export_refusal_doors import ExportRefusalReason, export_design_terminal
from ..filing.producer_snapshot import FilingProducerSnapshotError, Modelo222ProfileFacts
from ..operator_actions.preconditions import profile_required_facts_missing_verdict
from .export_m202_profile import StatedFactReader, above_art_40_3_threshold, turnover_band
from .export_m202_tipo_gravamen import governed_rates
from .export_periodo_impositivo import PeriodoImpositivo
from .semantic_role_resolution import casilla_id_for_unique_revision_semantic_role

_K = FilingProducerKey

NUMERO_GRUPO_PATH: Final = "grupo_fiscal.numero_grupo"
REPRESENTANTE_O_DOMINANTE_PATH: Final = "grupo_fiscal.representante_o_dominante"
NORMATIVA_FORAL_PATH: Final = "grupo_fiscal.normativa_territorio_foral"
DOMINANTE_IDENTIFICACION_PATH: Final = "grupo_fiscal.entidad_dominante_identificacion"
DOMINANTE_PAIS_PATH: Final = "grupo_fiscal.entidad_dominante_pais_territorio_foral"
DOMINANTE_RAZON_SOCIAL_PATH: Final = "grupo_fiscal.entidad_dominante_razon_social"
INCN_DOCE_MESES_PATH: Final = "grupo_fiscal.incn_doce_meses_anteriores"
INCN_PERIODO_ANTERIOR_PATH: Final = "grupo_fiscal.incn_periodo_anterior"
ART_40_3_ELECTION_PATH: Final = "grupo_fiscal.pago_fraccionado_art_40_3_elected"
_NAVIERAS_PATH: Final = "grupo_fiscal.regimen_entidades_navieras_tonelaje"
CNAE_PATH: Final = "grupo_fiscal.cnae_actividad_principal"
CNAE_CLASSIFICATION_PATH: Final = "grupo_fiscal.cnae_actividad_principal_classification"
TIPO_GRAVAMEN_PATH: Final = "grupo_fiscal.tipo_gravamen_impuesto_sociedades"
MULTIPLES_TIPOS_PATH: Final = "grupo_fiscal.multiples_tipos_impositivos"
COOPERATIVA_O_MULTIPLES_TIPOS_PATH: Final = "grupo_fiscal.cooperativa_o_multiples_tipos"

#: Nota 14: two-digit percentages, several separated by "/" ("25", "00/25", "25/30").
_TIPO_GRAVAMEN_SHAPE: Final = re.compile(r"^\d{2}(/\d{2})*$")
#: 2019 and 2023 designs, position 220.
_COOPERATIVA_O_MULTIPLES_TIPOS_CODES: Final[Mapping[str, str | None]] = {
    "no_consta": "0",
    "grupo_cooperativas": "1",
    "otros_grupos_fiscales": "2",
}

#: Every stated "X o blanco" mark of the datos adicionales, with the profile fact that answers it.
MARK_FACT_BY_PRODUCER_KEY: Final[Mapping[FilingProducerKey, str]] = {
    _K.M222_REGIMEN_ENTIDADES_NAVIERAS_TONELAJE: "grupo_fiscal.regimen_entidades_navieras_tonelaje",
    _K.M222_REGIMEN_REDUCIDA_DIMENSION: "grupo_fiscal.regimen_reducida_dimension",
    _K.M222_COOPERATIVA_FISCALMENTE_PROTEGIDA: "grupo_fiscal.cooperativa_fiscalmente_protegida",
    _K.M222_REGIMEN_ENTIDADES_CAPITAL_RIESGO: "grupo_fiscal.regimen_entidades_capital_riesgo",
    _K.M222_CIRCUNSTANCIA_CONCURRENTE: "grupo_fiscal.circunstancia_concurrente",
}

_MARK_FIELD_BY_PRODUCER_KEY: Final[Mapping[FilingProducerKey, str]] = {
    _K.M222_REGIMEN_ENTIDADES_NAVIERAS_TONELAJE: "regimen_entidades_navieras_tonelaje",
    _K.M222_REGIMEN_REDUCIDA_DIMENSION: "regimen_reducida_dimension",
    _K.M222_COOPERATIVA_FISCALMENTE_PROTEGIDA: "cooperativa_fiscalmente_protegida",
    _K.M222_REGIMEN_ENTIDADES_CAPITAL_RIESGO: "regimen_entidades_capital_riesgo",
    _K.M222_CIRCUNSTANCIA_CONCURRENTE: "circunstancia_concurrente",
}

_TWELVE_MONTH_KEYS: Final = frozenset(
    {_K.M222_CIFRA_NEGOCIOS_GRUPO_DOCE_MESES, _K.M222_IMPORTE_NETO_CIFRA_NEGOCIOS_TRAMO, _K.M222_MODALIDAD_LIQUIDACION},
)
#: Nota 15: "A" the LIS art. 40.2 modality, "B" the art. 40.3 one.
_MODALIDAD_ART_40_2: Final = "A"
_MODALIDAD_ART_40_3: Final = "B"

#: Each comunicación's registry role, with the role of the NRS box a marked one needs.
_COMUNICACION_ROLES: Final = (
    ("m222_comunicacion_datos_adicionales", "m222_nrs_datos_adicionales"),
    ("m222_comunicacion_variacion_composicion_grupo", "m222_nrs_variacion_composicion_grupo"),
)

#: Design Nota 11.
_REPRESENTANTE_O_DOMINANTE_CODES: Final[Mapping[str, str]] = {"representante": "1", "dominante": "2"}
#: Design Nota 10; territorio común writes the blank.
_NORMATIVA_FORAL_CODES: Final[Mapping[str, str | None]] = {
    "comun": None,
    "navarra": "1",
    "guipuzcoa": "2",
    "vizcaya": "3",
    "alava": "4",
}
_X_MARK: Final = "X"

_PRODUCER_FACT_REQUIRED_MESSAGE: Final = "application.filing.export.errors.producer_fact_required"
_FACTS_MISSING_REASON: Final = "m222_profile_facts_missing"
_COMUNICACION_UNSTATED_REASON: Final = "m222_comunicacion_unstated"


def modelo_222_producer_profile(
    *,
    work_unit: WorkUnit,
    revision: CalculationRevision,
    profile_values: Mapping[str, str],
    cited_producer_keys: Collection[FilingProducerKey],
    effective_date: date,
    periodo: PeriodoImpositivo | None,
    operation: PinnedAuthorityOperation,
    export_layout: ExportLayoutDefinition | None,
) -> Modelo222ProfileFacts:
    """Return the Modelo 222 group facts, or refuse naming every fact the cited layout lacks.

    Args:
        work_unit: The :class:`WorkUnit` exported; its edition declares the comunicación boxes.
        revision: The saved :class:`CalculationRevision` holding the entered comunicaciones.
        profile_values: The profile facts in force for the period, keyed by path.
        cited_producer_keys: Every producer key the selected edition's layout cites.
        effective_date: The date the CNAE classification is resolved for.
        periodo: The período impositivo the instalment is on account of, resolved
            from the stated closing and constitution dates.
        operation: The pinned authority the CNAE classification is read from.
        export_layout: The layout the export renders, whose tipo de gravamen slot
            bounds the stated rate; without one the renderer's own width check applies.

    Raises:
        FilingProducerSnapshotError: A cited stated fact is unstated or not one the
            design admits, and the refusal opens the first such profile fact; or a
            comunicación, or the NRS of a marked one, is not entered on the work unit.
        FilingExportValidationError: The governed threshold the prior-período mark
            is read against is not published for the período.
    """
    cited = frozenset(cited_producer_keys)
    reader = StatedFactReader(profile_values)
    numero_grupo = reader.text(NUMERO_GRUPO_PATH)
    representante = (
        _coded(reader, REPRESENTANTE_O_DOMINANTE_PATH, _REPRESENTANTE_O_DOMINANTE_CODES)
        if _K.M222_REPRESENTANTE_O_DOMINANTE in cited
        else None
    )
    foral = (
        _coded(reader, NORMATIVA_FORAL_PATH, _NORMATIVA_FORAL_CODES)
        if _K.M222_NORMATIVA_TERRITORIO_FORAL in cited
        else None
    )
    dominante_identificacion = reader.text(DOMINANTE_IDENTIFICACION_PATH)
    dominante_pais = (
        reader.text(DOMINANTE_PAIS_PATH) if _K.M222_ENTIDAD_DOMINANTE_PAIS_TERRITORIO_FORAL in cited else None
    )
    dominante_razon_social = reader.text(DOMINANTE_RAZON_SOCIAL_PATH)
    principal_cnae = (
        _group_cnae(reader, effective_date=effective_date, operation=operation)
        if _K.M222_CNAE_ACTIVIDAD_PRINCIPAL in cited
        else None
    )
    rate_slots = _rate_slots(reader, cited, export_layout)
    marks = {
        _MARK_FIELD_BY_PRODUCER_KEY[key]: reader.mark(path)
        for key, path in MARK_FACT_BY_PRODUCER_KEY.items()
        if key in cited
    }
    turnover = _turnover_slots(
        reader,
        cited,
        effective_date=effective_date,
        periodo_start=periodo.start if periodo is not None else effective_date,
        operation=operation,
    )
    if reader.missing:
        raise _profile_facts_missing(tuple(reader.missing), reader.qualifiers)
    unentered = _unentered_comunicaciones(work_unit, revision, operation)
    if unentered:
        raise _comunicaciones_unstated(unentered)
    if numero_grupo is None or dominante_identificacion is None or dominante_razon_social is None:
        raise AssertionError("a stated group identity was not refused as missing")
    return Modelo222ProfileFacts(
        numero_grupo=numero_grupo,
        entidad_dominante_identificacion=dominante_identificacion,
        entidad_dominante_razon_social=dominante_razon_social,
        representante_o_dominante=representante,
        normativa_territorio_foral=foral,
        entidad_dominante_pais_territorio_foral=dominante_pais,
        fecha_inicio_periodo_impositivo=(
            periodo.start.strftime("%d%m%Y")
            if periodo is not None and _K.M222_FECHA_INICIO_PERIODO_IMPOSITIVO in cited
            else None
        ),
        cnae_actividad_principal=principal_cnae,
        **{field: (_X_MARK if stated is True else None) for field, stated in marks.items()},
        **turnover,
        **rate_slots,
    )


def _unentered_comunicaciones(
    work_unit: WorkUnit, revision: CalculationRevision, operation: PinnedAuthorityOperation
) -> tuple[str, ...]:
    """Every comunicación box, or NRS box of a marked one, the work unit has no entry for."""
    modelo_id = str(work_unit.modelo)
    edition = operation.revision_for_context(
        modelo_id, filing_year=work_unit.filing_year, period=work_unit.period.registry_token
    )
    entered = revision.input_values_by_casilla_id
    unentered: list[str] = []
    for mark_role, nrs_role in _COMUNICACION_ROLES:
        mark_box = casilla_id_for_unique_revision_semantic_role(edition, mark_role, modelo_id=modelo_id)
        if mark_box is None:
            continue
        if mark_box not in entered:
            unentered.append(mark_box)
            continue
        if entered[mark_box].strip().upper() != _X_MARK:
            continue
        nrs_box = casilla_id_for_unique_revision_semantic_role(edition, nrs_role, modelo_id=modelo_id)
        if nrs_box is not None and not (entered.get(nrs_box) or "").strip():
            unentered.append(nrs_box)
    return tuple(unentered)


def _comunicaciones_unstated(boxes: tuple[str, ...]) -> FilingProducerSnapshotError:
    listed = ", ".join(boxes)
    return FilingProducerSnapshotError(
        f"Modelo 222 export needs comunicación boxes that are not entered: {listed}",
        translated_message=_PRODUCER_FACT_REQUIRED_MESSAGE,
        context={"fact": listed, "reason": _COMUNICACION_UNSTATED_REASON},
        precondition_verdict=filing_no_recovery_verdict(
            FilingPreconditionCondition.OPERATION_ADMISSIBLE,
            facts={"reason": _COMUNICACION_UNSTATED_REASON},
        ),
    )


def _group_cnae(reader: StatedFactReader, *, effective_date: date, operation: PinnedAuthorityOperation) -> str | None:
    """The group's stated C.N.A.E. in the classification the registry requires for the instalment's ejercicio."""
    required = required_cnae_classification(effective_date=effective_date, authority=operation)
    return reader.classified_code(
        code_path=CNAE_PATH,
        classification_path=CNAE_CLASSIFICATION_PATH,
        required=required,
        name=cnae_classification_names(authority=operation)[required],
    )


def _rate_slots(
    reader: StatedFactReader, cited: frozenset[FilingProducerKey], export_layout: ExportLayoutDefinition | None
) -> dict[str, str | None]:
    """The cited rate and "dos tipos" slots, each read from the group's stated fact."""
    slots: dict[str, str | None] = {}
    if _K.M222_TIPO_GRAVAMEN_IMPUESTO_SOCIEDADES in cited:
        rate = reader.text(TIPO_GRAVAMEN_PATH, shape=_TIPO_GRAVAMEN_SHAPE)
        width = _slot_width(export_layout, _K.M222_TIPO_GRAVAMEN_IMPUESTO_SOCIEDADES)
        if rate is not None and width is not None and len(rate) > width:
            reader.need((TIPO_GRAVAMEN_PATH,))
            rate = None
        slots["tipo_gravamen_impuesto_sociedades"] = rate
    if _K.M222_MULTIPLES_TIPOS_IMPOSITIVOS in cited:
        slots["multiples_tipos_impositivos"] = _X_MARK if reader.mark(MULTIPLES_TIPOS_PATH) is True else None
    if _K.M222_COOPERATIVA_O_MULTIPLES_TIPOS in cited:
        slots["cooperativa_o_multiples_tipos"] = _coded(
            reader, COOPERATIVA_O_MULTIPLES_TIPOS_PATH, _COOPERATIVA_O_MULTIPLES_TIPOS_CODES
        )
    return slots


def _slot_width(export_layout: ExportLayoutDefinition | None, key: FilingProducerKey) -> int | None:
    if export_layout is None:
        return None
    widths = [
        field.length
        for record in export_layout.records
        for field in record.fields
        if field.producer_key is key and field.length is not None
    ]
    return min(widths) if widths else None


def _turnover_slots(
    reader: StatedFactReader,
    cited: frozenset[FilingProducerKey],
    *,
    effective_date: date,
    periodo_start: date,
    operation: PinnedAuthorityOperation,
) -> dict[str, str | None]:
    """The cited turnover marks, band and modality, read from the group's stated figures and election."""
    slots: dict[str, str | None] = {}
    twelve_months = reader.figure(INCN_DOCE_MESES_PATH) if cited & _TWELVE_MONTH_KEYS else None
    above = (
        above_art_40_3_threshold(twelve_months, effective_date, authority=operation)
        if twelve_months is not None
        else None
    )
    if above is not None and _K.M222_CIFRA_NEGOCIOS_GRUPO_DOCE_MESES in cited:
        slots["cifra_negocios_grupo_doce_meses"] = _X_MARK if above else None
    if twelve_months is not None and _K.M222_IMPORTE_NETO_CIFRA_NEGOCIOS_TRAMO in cited:
        slots["importe_neto_cifra_negocios_tramo"] = turnover_band(twelve_months)
    if _K.M222_MODALIDAD_LIQUIDACION in cited:
        modalidad = _modalidad(reader, above_threshold=above)
        if modalidad is not None:
            slots["modalidad_liquidacion"] = modalidad
    if _K.M222_CIFRA_NEGOCIOS_PERIODO_ANTERIOR_TRAMO in cited:
        prior = reader.figure(INCN_PERIODO_ANTERIOR_PATH)
        if prior is not None:
            threshold = governed_rates(periodo_start=periodo_start, operation=operation).microempresa_threshold()
            if threshold is None:
                raise _derived_slots_unsupplied([_K.M222_CIFRA_NEGOCIOS_PERIODO_ANTERIOR_TRAMO.value])
            slots["cifra_negocios_periodo_anterior_tramo"] = _X_MARK if prior < threshold else None
    return slots


def _modalidad(reader: StatedFactReader, *, above_threshold: bool | None) -> str | None:
    """B where the instructions make art. 40.3 compulsory, else the group's stated censal option."""
    if above_threshold is None:
        return None
    if above_threshold:
        return _MODALIDAD_ART_40_3
    navieras = reader.mark(_NAVIERAS_PATH)
    if navieras is None:
        return None
    if navieras:
        return _MODALIDAD_ART_40_3
    elected = reader.mark(ART_40_3_ELECTION_PATH)
    if elected is None:
        return None
    return _MODALIDAD_ART_40_3 if elected else _MODALIDAD_ART_40_2


def _coded(reader: StatedFactReader, path: str, codes: Mapping[str, str | None]) -> str | None:
    """The design code of a stated enumerated fact; an unstated or unknown answer is named missing."""
    stated = reader.choice(path, codes)
    return None if stated is None else codes[stated]


def _profile_facts_missing(paths: tuple[str, ...], qualifiers: Mapping[str, str]) -> FilingProducerSnapshotError:
    listed = ", ".join(paths)
    named = ", ".join(f"{path} ({qualifiers[path]})" if path in qualifiers else path for path in paths)
    return FilingProducerSnapshotError(
        f"Modelo 222 export needs profile facts that are not stated: {named}",
        translated_message=_PRODUCER_FACT_REQUIRED_MESSAGE,
        context={
            "fact": named,
            "missing_profile_paths": listed,
            "profile_path": paths[0],
            "reason": _FACTS_MISSING_REASON,
            **({"required_cnae_classification": next(iter(qualifiers.values()))} if qualifiers else {}),
        },
        precondition_verdict=profile_required_facts_missing_verdict(modelo="222", field_paths=paths),
    )


def _derived_slots_unsupplied(keys: list[str]) -> FilingExportValidationError:
    listed = ", ".join(keys)
    return FilingExportValidationError(
        f"Modelo 222 layout cites slots nothing supplies for a grupo fiscal: {listed}",
        translated_message="application.filing.export.errors.producer_facts_unsupplied",
        context={"modelo": "222", "facts": listed, "unsupported_producer_keys": listed},
        precondition_verdict=export_design_terminal(ExportRefusalReason.PRODUCER_FACT_UNSUPPLIED),
    )


__all__ = [
    "ART_40_3_ELECTION_PATH",
    "CNAE_CLASSIFICATION_PATH",
    "CNAE_PATH",
    "COOPERATIVA_O_MULTIPLES_TIPOS_PATH",
    "DOMINANTE_IDENTIFICACION_PATH",
    "DOMINANTE_PAIS_PATH",
    "DOMINANTE_RAZON_SOCIAL_PATH",
    "INCN_DOCE_MESES_PATH",
    "INCN_PERIODO_ANTERIOR_PATH",
    "MARK_FACT_BY_PRODUCER_KEY",
    "MULTIPLES_TIPOS_PATH",
    "NORMATIVA_FORAL_PATH",
    "NUMERO_GRUPO_PATH",
    "REPRESENTANTE_O_DOMINANTE_PATH",
    "TIPO_GRAVAMEN_PATH",
    "modelo_222_producer_profile",
]
