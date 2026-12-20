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

Two devengo facts are read from facts the profile already holds: the start of the
período impositivo comes from the stated closing date and constitution date, and the
C.N.A.E. actividad principal is the filer's ``taxpayer_type.principal_cnae`` in the
classification the ejercicio requires (Nota 16).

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

The tipo de gravamen and the "dos tipos" marks are the rate of the entidad
representante (LIS art. 69), whose lane the profile does not yet ground for a group,
and the comunicaciones are per filing. An edition that cites one is refused naming
each such slot, after every stated fact has been asked for.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import date
from typing import Final

from ...core.filing_producer_key import FilingProducerKey
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.filing.errors import FilingExportValidationError
from ..filing.export_refusal_doors import ExportRefusalReason, export_design_terminal
from ..filing.producer_snapshot import FilingProducerSnapshotError, Modelo222ProfileFacts
from ..operator_actions.preconditions import profile_required_facts_missing_verdict
from .export_m202_profile import StatedFactReader, above_art_40_3_threshold, read_principal_cnae, turnover_band
from .export_m202_tipo_gravamen import governed_rates
from .export_periodo_impositivo import PeriodoImpositivo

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

#: The rate slots of the entidad representante, and the per-filing comunicaciones.
UNSUPPLIED_PRODUCER_KEYS: Final = frozenset(
    {
        _K.M222_TIPO_GRAVAMEN_IMPUESTO_SOCIEDADES,
        _K.M222_MULTIPLES_TIPOS_IMPOSITIVOS,
        _K.M222_COOPERATIVA_O_MULTIPLES_TIPOS,
        _K.M222_COMUNICACION_DATOS_ADICIONALES,
        _K.M222_NUMERO_REFERENCIA_SOCIEDADES,
        _K.M222_COMUNICACION_VARIACION_COMPOSICION_GRUPO,
        _K.M222_NUMERO_REFERENCIA_SOCIEDADES_VARIACION,
    },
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


def modelo_222_producer_profile(
    *,
    profile_values: Mapping[str, str],
    cited_producer_keys: Collection[FilingProducerKey],
    effective_date: date,
    periodo: PeriodoImpositivo | None,
    operation: PinnedAuthorityOperation,
) -> Modelo222ProfileFacts:
    """Return the Modelo 222 group facts, or refuse naming every fact the cited layout lacks.

    Args:
        profile_values: The profile facts in force for the period, keyed by path.
        cited_producer_keys: Every producer key the selected edition's layout cites.
        effective_date: The date the CNAE classification is resolved for.
        periodo: The período impositivo the instalment is on account of, resolved
            from the stated closing and constitution dates.
        operation: The pinned authority the CNAE classification is read from.

    Raises:
        FilingProducerSnapshotError: A cited stated fact is unstated or not one the
            design admits; the refusal opens the first such profile fact.
        FilingExportValidationError: The layout cites a slot derived from the
            group's figures or a comunicación, which nothing supplies; it is named.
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
        read_principal_cnae(reader, effective_date=effective_date, operation=operation)
        if _K.M222_CNAE_ACTIVIDAD_PRINCIPAL in cited
        else None
    )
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
    unsupplied = sorted(key.value for key in cited & UNSUPPLIED_PRODUCER_KEYS)
    if unsupplied:
        raise _derived_slots_unsupplied(unsupplied)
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
    )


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
    "DOMINANTE_IDENTIFICACION_PATH",
    "DOMINANTE_PAIS_PATH",
    "DOMINANTE_RAZON_SOCIAL_PATH",
    "INCN_DOCE_MESES_PATH",
    "INCN_PERIODO_ANTERIOR_PATH",
    "MARK_FACT_BY_PRODUCER_KEY",
    "NORMATIVA_FORAL_PATH",
    "NUMERO_GRUPO_PATH",
    "REPRESENTANTE_O_DOMINANTE_PATH",
    "UNSUPPLIED_PRODUCER_KEYS",
    "modelo_222_producer_profile",
]
