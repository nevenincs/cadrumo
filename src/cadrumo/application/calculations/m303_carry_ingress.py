"""Canonical Modelo 303 carry ingress for authoritative filing evidence.

The declaration's ``Tipo de declaración`` is evidence in the submitted-file
header, not a registry casilla.  This module is the only place that turns that
evidence (or the local filing boundary's already-resolved equivalent) into the
typed envelope disposition used to normalize the carry pair.  It intentionally
does not make any annual, history, or wallet decision: those later consumers
must read this persisted contract rather than recover an election themselves.

Core types:
:class:`~cadrumo.domain.calculations.registry.bindings.CasillaObservation`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from ...core.casilla_id import CasillaId, validated_casilla_id
from ...core.decimal.constants import ZERO
from ...core.errors.hierarchy import CoreValidationError, TerminalPreconditionErrorMixin
from ...core.period import Period
from ...core.result_disposition import ResultDisposition, result_disposition_is_refund
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.authority_artifact import AuthorityComponentCodecError
from ...domain.calculations.registry.bindings import CasillaObservation, RegistryModeloObservation
from ...domain.calculations.registry.casilla_membership import casillas_by_id
from ...domain.calculations.registry.facts.resolution import MappingFactQuery, ResolvedMappingFact
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.runtime_graph import expression_casilla_refs
from ...domain.calculations.registry.schema import ModeloRevision
from ...domain.calculations.registry.schema_base import DateAxis
from ...domain.iva.refund_eligibility import (
    RedemeEnrolmentState,
    RefundEligibilityOutcome,
    refund_eligibility_for_period,
)
from ...domain.iva_compensation.filed_derivation import (
    CompensationCasillaDeclarations,
    M303CompensationAvailableDerivation,
    derive_m303_compensation_available_from_casillas,
)
from ...domain.period import period_end_date

if TYPE_CHECKING:
    from ..operator_actions.models import PreconditionVerdict

    _M303CarryIngressErrorMixin = TerminalPreconditionErrorMixin[PreconditionVerdict]
else:
    _M303CarryIngressErrorMixin = TerminalPreconditionErrorMixin
from .errors import (
    CalculationRefusalPrecondition,
    calculation_no_recovery_verdict,
)
from .observations_repository import ObservationEnvelopePayload, ObservationSourceKind, ResultDispositionProjection
from .revision_carry_gate import observed_edition


def _runtime_object(value: object) -> object:
    """Capture registry input before retaining its defensive runtime check."""
    return value


def _required_registry_value(entries: Mapping[str, str], key: str) -> str:
    value = entries.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"M303 carry mapping is missing {key!r}")
    return value


def m303_declaration_type_header_key(*, filing_year: int, period: str, operation: PinnedAuthorityOperation) -> str:
    """Resolve the declaration-type header key for one governed M303 filing scope."""
    entries = selected_registry_mapping(
        modelo="303",
        filing_year=filing_year,
        period=period,
        operation=operation,
    )
    return _required_registry_value(entries, "disposition.header_key")


def _require_carry_mapping_coordinate(resolved: object, effective_date: date) -> ResolvedMappingFact:
    """Require the exact carry fact, date axis and effective date before reading entries."""
    if not isinstance(resolved, ResolvedMappingFact):
        raise TypeError("M303 carry declarations must resolve as a mapping fact")
    if (
        resolved.fact_id != "modelo-303-carry-disposition-verification-mapping"
        or resolved.date_axis is not DateAxis.FILING_PERIOD
        or resolved.effective_date != effective_date
    ):
        raise ValueError("M303 carry fact resolution does not match the selected query coordinate")
    return resolved


def _validated_carry_mapping_entries(
    resolved: ResolvedMappingFact, normalized_modelo: str, revision: ModeloRevision
) -> dict[str, str]:
    """Retain duplicate, completeness, scope and disposition-policy validation order."""
    entries: dict[str, str] = {}
    for entry in resolved.payload.entries:
        if not isinstance(entry.key, str) or not isinstance(entry.value, str):
            raise TypeError("M303 carry declaration entries must be string-to-string")
        if entry.key in entries:
            raise ValueError(f"duplicate M303 carry declaration key {entry.key!r}")
        entries[entry.key] = entry.value
    for key in (
        "modelo",
        "revision",
        "disposition.header_key",
        "disposition.admissible",
        "sign.negative",
        "sign.positive",
        "sign.zero",
        "casilla.posterior",
        "casilla.generated",
        "casilla.available",
        "casilla.result",
    ):
        _required_registry_value(entries, key)
    if _required_registry_value(entries, "modelo") != normalized_modelo:
        raise ValueError("M303 carry mapping does not match the selected modelo")
    if _required_registry_value(entries, "revision") != revision.id:
        raise ValueError("M303 carry mapping does not match the selected modelo revision")
    _validate_disposition_code_mapping(entries)
    return entries


def selected_registry_mapping(
    *, modelo: str, filing_year: int, period: str, operation: PinnedAuthorityOperation
) -> dict[str, str]:
    """Resolve the dated carry declaration through the validated registry."""
    raw_modelo = _runtime_object(modelo)
    raw_period = _runtime_object(period)
    normalized_modelo = raw_modelo.strip() if isinstance(raw_modelo, str) else ""
    normalized_period = raw_period.strip() if isinstance(raw_period, str) else ""
    if not normalized_modelo or not normalized_period:
        raise M303CarryIngressError(
            translated_message=_translated_error("registry_scope_invalid"),
            context={"modelo": raw_modelo, "filing_year": filing_year, "period": raw_period},
        )
    try:
        effective_date = period_end_date(filing_year, normalized_period, authority=operation)
        revision = operation.revision_for_context(
            normalized_modelo,
            filing_year=filing_year,
            period=normalized_period,
            on=effective_date,
        )
        if revision.id.strip() == "":
            raise ValueError("selected M303 modelo revision does not match the filing scope")

        # Monthly and quarterly periods can share an end date while selecting
        # different revisions, so resolve the fact at the full filing scope.
        resolved = operation.resolve_governed_fact(
            MappingFactQuery(
                fact_id="modelo-303-carry-disposition-verification-mapping",
                date_axis=DateAxis.FILING_PERIOD,
                effective_date=effective_date,
                filing_year=filing_year,
                period=normalized_period,
            ),
        )
        resolved = _require_carry_mapping_coordinate(resolved, effective_date)
        return _validated_carry_mapping_entries(resolved, normalized_modelo, revision)
    except (AuthorityComponentCodecError, AttributeError, TypeError, ValueError) as exc:
        raise M303CarryIngressError(
            translated_message=_translated_error("registry_resolution_unavailable"),
            context={
                "modelo": normalized_modelo,
                "filing_year": filing_year,
                "period": normalized_period,
            },
        ) from exc


M303_CARRY_ERROR_NAMESPACE = "application.calculations.m303_carry.errors"
"""The one namespace every M303 carry ingress refusal is keyed under."""


def _translated_error(key: str) -> str:
    return f"{M303_CARRY_ERROR_NAMESPACE}.{key}"


def _mapping_tokens(entries: Mapping[str, str], key: str) -> frozenset[str]:
    tokens = frozenset(token.strip() for token in _required_registry_value(entries, key).split(",") if token.strip())
    if not tokens:
        raise ValueError(f"M303 carry mapping {key!r} has no values")
    return tokens


def _require_disposition_semantic(code: str, key: str, value: object) -> str:
    """Require an uppercase ASCII code and a present semantic string."""
    if len(code) != 1 or not code.isascii() or not code.isalpha() or not code.isupper():
        raise ValueError(f"M303 carry disposition code key {key!r} is invalid")
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"M303 carry disposition code {code!r} has no semantic name")
    return value


def _validate_disposition_code_mapping(entries: Mapping[str, str]) -> None:
    """Require an explicit registry code-to-semantic projection for M303."""
    admissible = _mapping_tokens(entries, "disposition.admissible")
    prefix = "disposition.code."
    code_to_semantic: dict[str, str] = {}
    for raw_key, raw_value in entries.items():
        key = _runtime_object(raw_key)
        value = _runtime_object(raw_value)
        if not isinstance(key, str) or not key.startswith(prefix):
            continue
        code = key.removeprefix(prefix)
        code_to_semantic[code] = _require_disposition_semantic(code, key, value)
    if not code_to_semantic:
        raise ValueError("M303 carry mapping has no explicit disposition code mapping")
    mapped_semantics = frozenset(code_to_semantic.values())
    if mapped_semantics != admissible:
        raise ValueError("M303 carry disposition code mapping does not cover admissible semantics")
    if len(code_to_semantic) != len(mapped_semantics):
        raise ValueError("M303 carry disposition code mapping contains duplicate semantic names")
    for sign_key in ("sign.negative", "sign.positive", "sign.zero"):
        if not _mapping_tokens(entries, sign_key).issubset(admissible):
            raise ValueError(f"M303 carry mapping {sign_key!r} contains an undeclared disposition")


def _selected_casilla_ids(entries: Mapping[str, str]) -> dict[str, CasillaId]:
    selected: dict[str, CasillaId] = {}
    for name in ("posterior", "generated", "available", "result"):
        key = f"casilla.{name}"
        try:
            selected[name] = validated_casilla_id(
                _required_registry_value(entries, key),
                surface=f"M303 carry registry {key}",
            )
        except ValueError as exc:
            raise M303CarryIngressError(
                translated_message=_translated_error("casilla_id_invalid"),
                context={"mapping_key": key},
            ) from exc
    return selected


def _disposition_token(disposition: ResultDisposition, *, entries: Mapping[str, str]) -> str:
    """Translate an enum code through the registry-owned semantic projection."""
    raw_code = getattr(disposition, "value", disposition)
    if not isinstance(raw_code, str) or not raw_code.strip():
        raise M303CarryIngressError(
            translated_message=_translated_error("disposition_code_undeclared"),
            context={"disposition": str(disposition)},
        )
    code = raw_code.strip()
    try:
        semantic = _required_registry_value(entries, f"disposition.code.{code}")
        admissible = _mapping_tokens(entries, "disposition.admissible")
    except (TypeError, ValueError) as exc:
        raise M303CarryIngressError(
            translated_message=_translated_error("disposition_code_undeclared"),
            context={"code": code},
        ) from exc
    if semantic not in admissible:
        raise M303CarryIngressError(
            translated_message=_translated_error("disposition_code_not_admitted"),
            context={"code": code, "semantic": semantic},
        )
    return semantic


def _coerce_registry_disposition(
    value: str,
    *,
    entries: Mapping[str, str],
    source_locator: str,
) -> ResultDisposition:
    try:
        return ResultDisposition(value)
    except (TypeError, ValueError) as exc:
        raise M303CarryIngressError(
            translated_message=_translated_error("header_code_invalid"),
            context={"value": value, "source_locator": source_locator},
        ) from exc


class M303CarryIngressError(_M303CarryIngressErrorMixin, CoreValidationError):
    """Modelo 303 carry evidence was insufficient or internally contradictory.

    A refusal reporting two sources of the same declared amount that disagree
    attaches a SAFETY :class:`~application.operator_actions.models.PreconditionVerdict`,
    because choosing either side silently changes the compensación the taxpayer
    carries forward. An evidence-incomplete refusal carries no verdict: the
    operator fixes it by supplying the missing evidence.
    """


def normalize_m303_carry_observation_envelope(
    envelope: ObservationEnvelopePayload,
    *,
    operation: PinnedAuthorityOperation,
) -> ObservationEnvelopePayload:
    """Resolve and persist the sole disposition-aware M303 carry projection.

    Official AEAT evidence must contain exactly one registry-selected header.
    Local app evidence must carry the typed result determined at the filing
    boundary, and an operator's hand record the disposition its own casillas
    decided (:func:`operator_attested_m303_disposition`).  Every path converges
    here, where the result sign, supplied typed projection, and the normalized
    available/generated pair are checked before a later reader can treat the
    observation as carry evidence.
    """
    if envelope.observation.modelo != form_for_role("iva.periodic", authority=operation):
        return envelope

    registry_mapping = selected_registry_mapping(
        modelo=envelope.observation.modelo,
        filing_year=envelope.observation.filing_year,
        period=envelope.observation.period,
        operation=operation,
    )
    disposition_projection = _resolve_result_disposition(envelope, registry_mapping)
    _validate_disposition_result_sign(envelope, disposition_projection.disposition, registry_mapping)
    normalized_observation, basis = _normalize_carry_observation(
        envelope.observation,
        disposition_projection.disposition,
        prior_basis=envelope.m303_compensation_basis,
        registry_mapping=registry_mapping,
        edition=observed_edition(envelope.registry_snapshot_ref, operation=operation),
    )
    return envelope.model_copy(
        update={
            "observation": normalized_observation,
            "result_disposition": disposition_projection,
            "m303_compensation_basis": basis,
        },
    )


def validate_normalized_m303_carry_observation_envelope(
    envelope: ObservationEnvelopePayload,
    *,
    operation: PinnedAuthorityOperation,
) -> ObservationEnvelopePayload:
    """Require an envelope to already carry the canonical M303 pair.

    History consumes persisted evidence rather than performing a second
    normalization. Re-running the ingress independently establishes what the
    canonical projection would be; requiring it to equal the supplied envelope
    prevents a caller from selecting either semantic amount after validation.
    Every supported Modelo 303 writer produces this canonical shape; an
    unnormalized payload is invalid persisted state, not a compatibility form.
    """
    if envelope.observation.modelo != form_for_role("iva.periodic", authority=operation):
        raise M303CarryIngressError(
            translated_message=_translated_error("non_target_modelo_envelope"),
            context={"modelo": envelope.observation.modelo},
        )
    normalized = normalize_m303_carry_observation_envelope(envelope, operation=operation)
    if normalized != envelope:
        raise M303CarryIngressError(
            translated_message=_translated_error("envelope_not_normalized"),
            context={
                "has_result_disposition": envelope.result_disposition is not None,
                "m303_compensation_basis": envelope.m303_compensation_basis,
            },
        )
    return envelope


def _require_local_filing_disposition(
    envelope: ObservationEnvelopePayload,
    supplied: ResultDispositionProjection | None,
    header_projection: ResultDispositionProjection | None,
    registry_mapping: Mapping[str, str],
) -> ResultDispositionProjection:
    """Require local provenance and agreement with any supplied header."""
    if supplied is None:
        raise M303CarryIngressError(
            translated_message=_translated_error("local_filing_disposition_required"),
            context={"source_kind": envelope.source_kind},
        )
    if supplied.provenance_kind != "app_filing":
        raise M303CarryIngressError(
            translated_message=_translated_error("local_filing_provenance_required"),
            context={"provenance_kind": supplied.provenance_kind},
        )
    if header_projection is not None and _disposition_token(
        supplied.disposition,
        entries=registry_mapping,
    ) != _disposition_token(header_projection.disposition, entries=registry_mapping):
        raise M303CarryIngressError(
            translated_message=_translated_error("local_disposition_header_disagreement"),
            context={
                "typed_disposition": supplied.disposition,
                "header_disposition": header_projection.disposition,
            },
            precondition_verdict=calculation_no_recovery_verdict(
                CalculationRefusalPrecondition.M303_CARRY_DISPOSITION_CONSISTENT,
                facts={
                    "source_kind": str(envelope.source_kind),
                    "typed_disposition": str(supplied.disposition),
                    "header_disposition": str(header_projection.disposition),
                },
            ),
        )
    return supplied


def _resolve_result_disposition(
    envelope: ObservationEnvelopePayload,
    registry_mapping: Mapping[str, str],
) -> ResultDispositionProjection:
    """Recover one valid disposition without selecting a convenient default."""
    header_projection = _project_disposition_header(envelope, registry_mapping)
    supplied = envelope.result_disposition
    if supplied is not None and _disposition_token(
        supplied.disposition,
        entries=registry_mapping,
    ) not in _mapping_tokens(
        registry_mapping,
        "disposition.admissible",
    ):
        raise M303CarryIngressError(
            translated_message=_translated_error("supplied_disposition_not_admitted"),
            context={"disposition": supplied.disposition},
        )

    if envelope.source_kind.is_official_aeat:
        if header_projection is None:
            raise M303CarryIngressError(
                translated_message=_translated_error("official_header_required"),
                context={
                    "source_kind": envelope.source_kind,
                    "header_key": _required_registry_value(registry_mapping, "disposition.header_key"),
                },
            )
        if supplied is not None and _disposition_token(
            supplied.disposition,
            entries=registry_mapping,
        ) != _disposition_token(header_projection.disposition, entries=registry_mapping):
            raise M303CarryIngressError(
                translated_message=_translated_error("official_disposition_header_disagreement"),
                context={
                    "typed_disposition": supplied.disposition,
                    "header_disposition": header_projection.disposition,
                },
                precondition_verdict=calculation_no_recovery_verdict(
                    CalculationRefusalPrecondition.M303_CARRY_DISPOSITION_CONSISTENT,
                    facts={
                        "source_kind": str(envelope.source_kind),
                        "typed_disposition": str(supplied.disposition),
                        "header_disposition": str(header_projection.disposition),
                    },
                ),
            )
        return header_projection

    if envelope.source_kind is ObservationSourceKind.APP_FILING:
        return _require_local_filing_disposition(envelope, supplied, header_projection, registry_mapping)

    if envelope.source_kind is ObservationSourceKind.OPERATOR_MANUAL:
        if supplied is None or supplied.provenance_kind != "operator_attested":
            raise M303CarryIngressError(
                translated_message=_translated_error("operator_disposition_required"),
                context={"source_kind": envelope.source_kind},
            )
        return supplied

    raise M303CarryIngressError(
        translated_message=_translated_error("unsupported_provenance"),
        context={"source_kind": envelope.source_kind},
    )


def _project_disposition_header(
    envelope: ObservationEnvelopePayload,
    registry_mapping: Mapping[str, str],
) -> ResultDispositionProjection | None:
    """Return the one registry-selected header projection, refusing ambiguity."""
    header_key = _required_registry_value(registry_mapping, "disposition.header_key")
    # Historical observations retain the header spelling used at capture time.
    # Only the registry-declared predecessor is admitted; two facts still refuse
    # as ambiguous rather than choosing a convenient disposition.
    legacy_header_key = registry_mapping.get("disposition.legacy_header_key")
    accepted_keys = {header_key}
    if legacy_header_key is not None and legacy_header_key:
        accepted_keys.add(legacy_header_key)
    facts = tuple(item for item in envelope.source_headers if item.header_key in accepted_keys)
    if not facts:
        return None
    if len(facts) != 1:
        raise M303CarryIngressError(
            translated_message=_translated_error("duplicate_header_facts"),
            context={"header_count": len(facts), "header_key": header_key},
        )
    fact = facts[0]
    disposition = _coerce_registry_disposition(
        fact.value,
        entries=registry_mapping,
        source_locator=fact.source_locator,
    )
    if _disposition_token(disposition, entries=registry_mapping) not in _mapping_tokens(
        registry_mapping,
        "disposition.admissible",
    ):
        raise M303CarryIngressError(
            translated_message=_translated_error("header_code_not_admitted"),
            context={"value": fact.value, "source_locator": fact.source_locator},
        )
    return ResultDispositionProjection(
        disposition=disposition,
        provenance_kind="source_header",
        provenance_locator=fact.source_locator,
    )


def _validate_disposition_result_sign(
    envelope: ObservationEnvelopePayload,
    disposition: ResultDisposition,
    registry_mapping: Mapping[str, str],
) -> None:
    """Reject a selected disposition whose result sign cannot support it."""
    casilla_ids = _selected_casilla_ids(registry_mapping)
    resultado = envelope.observation.casilla_values.get(casilla_ids["result"])
    if resultado is None:
        raise M303CarryIngressError(
            translated_message=_translated_error("result_casilla_required"),
            context={"casilla_id": casilla_ids["result"]},
        )
    if not _disposition_fits_result_sign(disposition, resultado, registry_mapping):
        raise M303CarryIngressError(
            translated_message=_translated_error("disposition_result_sign_incompatible"),
            context={"disposition": disposition, "resultado": str(resultado)},
            precondition_verdict=calculation_no_recovery_verdict(
                CalculationRefusalPrecondition.M303_CARRY_DISPOSITION_CONSISTENT,
                facts={
                    "disposition": str(disposition),
                    "resultado": str(resultado),
                    "casilla_id": str(casilla_ids["result"]),
                },
            ),
        )


def _disposition_fits_result_sign(
    disposition: ResultDisposition,
    resultado: Decimal,
    registry_mapping: Mapping[str, str],
) -> bool:
    """Whether the registry admits ``disposition`` for a result of ``resultado``'s sign."""
    token = _disposition_token(disposition, entries=registry_mapping)
    return (
        (token in _mapping_tokens(registry_mapping, "sign.negative") and resultado < ZERO)
        or (token in _mapping_tokens(registry_mapping, "sign.positive") and resultado > ZERO)
        or (token in _mapping_tokens(registry_mapping, "sign.zero") and resultado == ZERO)
    )


@dataclass(frozen=True, slots=True)
class OperatorDispositionGap:
    """The casilla a hand-recorded Modelo 303 must state before its disposition can be decided."""

    casilla_id: CasillaId


def _is_carry_forward_only_quarter(observation: RegistryModeloObservation) -> bool:
    """Whether the law leaves a negative result of this quarter nothing but compensación.

    A quarterly filer is not inscribed in the Registro de devolución mensual,
    whose members settle by the calendar month (RIVA art. 71.3), so outside the
    year's last period LIVA art. 115 admits no refund and the credit carries.
    """
    period = Period.from_year_and_code(observation.filing_year, observation.period)
    if not period.is_quarterly:
        return False
    eligibility = refund_eligibility_for_period(period=period, redeme=RedemeEnrolmentState.NOT_ENROLLED)
    return eligibility.outcome is RefundEligibilityOutcome.CARRY_FORWARD_ONLY


def operator_attested_m303_disposition(
    observation: RegistryModeloObservation,
    *,
    replaced: ResultDispositionProjection | None,
    operation: PinnedAuthorityOperation,
) -> ResultDispositionProjection | OperatorDispositionGap:
    """Decide a hand-recorded Modelo 303's disposition from its own casillas.

    A hand record of a filed return is the operator's attestation of it, so it
    carries the disposition the carry needs, marked ``operator_attested`` and
    never promoted to header or filing evidence. The result casilla's sign
    decides it: positive is an ingreso, zero a negativa. A negative result is a
    compensación when the stated generated (or available) compensation shows the
    credit carried, and a devolución when it shows none. Otherwise the
    disposition of the record it replaces stands when its sign still fits, and
    a non-final quarter can only carry. Anything else returns the one casilla
    whose figure would decide it.

    Core types:
    :class:`~cadrumo.domain.calculations.registry.bindings.RegistryModeloObservation`.
    """
    registry_mapping = selected_registry_mapping(
        modelo=observation.modelo,
        filing_year=observation.filing_year,
        period=observation.period,
        operation=operation,
    )
    casilla_ids = _selected_casilla_ids(registry_mapping)
    values = observation.casilla_values
    resultado = values.get(casilla_ids["result"])
    if resultado is None:
        return OperatorDispositionGap(casilla_id=casilla_ids["result"])
    locator = f"operator-observation:{observation.modelo}:{observation.filing_year}:{observation.period}"

    def attested(disposition: ResultDisposition, basis: str) -> ResultDispositionProjection:
        return ResultDispositionProjection(
            disposition=disposition,
            provenance_kind="operator_attested",
            provenance_locator=f"{locator}:{basis}",
        )

    replaced_fits = replaced is not None and _disposition_fits_result_sign(
        replaced.disposition, resultado, registry_mapping
    )
    if resultado >= ZERO:
        if replaced is not None and replaced_fits:
            return attested(replaced.disposition, "replaced_disposition")
        return attested(ResultDisposition.INGRESO if resultado > ZERO else ResultDisposition.NEGATIVA, "result_sign")
    generated = values.get(casilla_ids["generated"])
    if generated is not None:
        carried = generated > ZERO
        return attested(ResultDisposition.COMPENSACION if carried else ResultDisposition.DEVOLUCION, "generated")
    available = values.get(casilla_ids["available"])
    if available is not None:
        carried = available > values.get(casilla_ids["posterior"], ZERO)
        return attested(ResultDisposition.COMPENSACION if carried else ResultDisposition.DEVOLUCION, "available")
    if replaced is not None and replaced_fits:
        return attested(replaced.disposition, "replaced_disposition")
    if _is_carry_forward_only_quarter(observation):
        return attested(ResultDisposition.COMPENSACION, "non_final_quarter")
    return OperatorDispositionGap(casilla_id=casilla_ids["generated"])


def m303_carry_derived_casilla_ids(
    *, filing_year: int, period: str, operation: PinnedAuthorityOperation
) -> frozenset[CasillaId]:
    """The carry pair casillas the ingress derives itself for one M303 filing scope."""
    casilla_ids = _selected_casilla_ids(
        selected_registry_mapping(
            modelo=form_for_role("iva.periodic", authority=operation),
            filing_year=filing_year,
            period=period,
            operation=operation,
        )
    )
    return frozenset((casilla_ids["available"], casilla_ids["generated"]))


def _normalize_carry_observation(
    observation: RegistryModeloObservation,
    disposition: ResultDisposition,
    *,
    prior_basis: str | None,
    registry_mapping: Mapping[str, str],
    edition: ModeloRevision,
) -> tuple[RegistryModeloObservation, str]:
    """Normalize the available/generated pair while preserving casilla-only storage.

    The carry is read through the boxes ``edition``, the design the return was
    written in, itself declares. One it does not declare leaves the carry
    unresolved and is named.
    """
    if not isinstance(observation, RegistryModeloObservation):
        raise M303CarryIngressError(
            translated_message=_translated_error("invalid_registry_observation"),
            context={"observed_type": type(observation).__name__},
        )

    casilla_ids = _selected_casilla_ids(registry_mapping)
    casillas = casillas_by_id(edition)
    undeclared = sorted(casilla_id for casilla_id in casilla_ids.values() if casilla_id not in casillas)
    if undeclared:
        raise M303CarryIngressError(
            translated_message=_translated_error("casilla_id_invalid"),
            context={"revision_id": edition.id, "casilla_ids": undeclared},
        )
    values = dict(observation.casilla_values)
    values.setdefault(casilla_ids["posterior"], ZERO)
    # A resultado-basis normalization materializes the generated casilla so
    # every persisted envelope carries the full pair. On revalidation that
    # materialized row is evidence of the already selected result basis, not a
    # fresh independently-filed generated operand that may flip the basis.
    if prior_basis == "resultado":
        values.pop(casilla_ids["generated"], None)
    derivation = derive_m303_compensation_available_from_casillas(
        values,
        declarations=CompensationCasillaDeclarations(
            posterior=casilla_ids["posterior"],
            generated=casilla_ids["generated"],
            result=casilla_ids["result"],
        ),
        refunded=result_disposition_is_refund(ResultDisposition(str(getattr(disposition, "value", disposition)))),
    )
    if derivation is None:
        raise M303CarryIngressError(
            translated_message=_translated_error("incomplete_supported_operands"),
            context={"casilla_ids": sorted(values)},
        )

    supplied_rows = {item.casilla_id: item for item in observation.observations}
    current_available = values.get(casilla_ids["available"])
    available_was_calculated = (
        supplied_rows.get(casilla_ids["available"]) is not None
        and supplied_rows[casilla_ids["available"]].formula_id is not None
    )
    current_generated = values.get(casilla_ids["generated"])
    _require_supplied_pair_matches_derivation(
        derivation,
        current_available=current_available,
        current_generated=current_generated,
        available_was_calculated=available_was_calculated,
        registry_mapping=registry_mapping,
    )

    formula_id = resolve_available_compensation_formula_id(
        edition,
        derivation,
        registry_mapping=registry_mapping,
    )

    available = CasillaObservation(
        casilla_id=casilla_ids["available"],
        value=derivation.available,
        formula_id=formula_id,
        operand_refs=derivation.operand_refs,
        operand_casilla_refs=derivation.operand_refs,
        operand_values=derivation.operand_values,
        legal_refs=tuple(casillas[casilla_ids["available"]].legal_refs),
        source_refs=tuple(casillas[casilla_ids["available"]].source_refs),
    )
    generated = CasillaObservation(
        casilla_id=casilla_ids["generated"],
        value=derivation.generated,
        legal_refs=tuple(casillas[casilla_ids["generated"]].legal_refs),
        source_refs=tuple(casillas[casilla_ids["generated"]].source_refs),
    )

    normalized = _spliced_carry_observations(
        observation.observations,
        available,
        generated,
        available_casilla_id=casilla_ids["available"],
        generated_casilla_id=casilla_ids["generated"],
    )
    return observation.model_copy(update={"observations": normalized}), derivation.basis


def _require_supplied_pair_matches_derivation(
    derivation: M303CompensationAvailableDerivation,
    *,
    current_available: Decimal | None,
    current_generated: Decimal | None,
    available_was_calculated: bool,
    registry_mapping: Mapping[str, str],
) -> None:
    """Refuse a supplied carry pair that contradicts the disposition-aware derivation.

    A supplied row that the filer's own engine calculated is not a contradiction:
    it is the same derivation arriving pre-computed, so it never blocks ingress.
    """
    if current_available is not None and current_available != derivation.available and not available_was_calculated:
        raise M303CarryIngressError(
            translated_message=_translated_error("supplied_available_contradicts_derivation"),
            context={
                "supplied_available": str(current_available),
                "derived_available": str(derivation.available),
                "basis": derivation.basis,
            },
            precondition_verdict=calculation_no_recovery_verdict(
                CalculationRefusalPrecondition.M303_CARRY_DERIVATION_CONSISTENT,
                facts={
                    "supplied_available": str(current_available),
                    "derived_available": str(derivation.available),
                    "basis": str(derivation.basis),
                },
            ),
        )
    if (
        current_available is not None
        and current_generated is not None
        and current_generated != derivation.generated
        and not available_was_calculated
    ):
        raise M303CarryIngressError(
            translated_message=_translated_error("supplied_pair_contradicts_derivation"),
            context={
                "supplied_available": str(current_available),
                "supplied_generated": str(current_generated),
                "derived_generated": str(derivation.generated),
                "basis": derivation.basis,
            },
            precondition_verdict=calculation_no_recovery_verdict(
                CalculationRefusalPrecondition.M303_CARRY_DERIVATION_CONSISTENT,
                facts={
                    "supplied_available": str(current_available),
                    "supplied_generated": str(current_generated),
                    "derived_generated": str(derivation.generated),
                    "basis": str(derivation.basis),
                },
            ),
        )


def resolve_available_compensation_formula_id(
    revision: ModeloRevision,
    derivation: M303CompensationAvailableDerivation,
    *,
    registry_mapping: Mapping[str, str] | None = None,
) -> str | None:
    """Return the registry formula id backing a generated-basis available projection.

    A resultado-basis derivation carries no operands and so cites no formula.

    Core types:
    :class:`~cadrumo.domain.calculations.registry.schema.ModeloRevision`.
    """
    if not derivation.operand_refs:
        return None
    if registry_mapping is None:
        raise M303CarryIngressError(
            translated_message=_translated_error("formula_mapping_required"),
            context={"revision_id": revision.id},
        )
    available_casilla_id = _selected_casilla_ids(registry_mapping)["available"]
    formula = next(
        (item for item in revision.formulas if item.target_casilla_id == available_casilla_id),
        None,
    )
    if formula is None:
        raise M303CarryIngressError(
            translated_message=_translated_error("available_compensation_formula_missing"),
            context={
                "revision_id": revision.id,
                "target_casilla_id": available_casilla_id,
            },
        )
    expected_operands = expression_casilla_refs(formula.expression)
    if derivation.operand_refs != expected_operands:
        raise M303CarryIngressError(
            translated_message=_translated_error("carry_operands_disagree_with_formula"),
            context={
                "derivation_operands": derivation.operand_refs,
                "registry_operands": expected_operands,
            },
            precondition_verdict=calculation_no_recovery_verdict(
                CalculationRefusalPrecondition.M303_CARRY_MATCHES_REGISTRY_FORMULA,
                facts={
                    "formula_id": str(formula.id),
                    "derivation_operands": ",".join(str(item) for item in derivation.operand_refs),
                    "registry_operands": ",".join(str(item) for item in expected_operands),
                },
            ),
        )
    return formula.id


def _spliced_carry_observations(
    supplied: tuple[CasillaObservation, ...],
    available: CasillaObservation,
    generated: CasillaObservation,
    *,
    available_casilla_id: CasillaId,
    generated_casilla_id: CasillaId,
) -> tuple[CasillaObservation, ...]:
    """Replace the carry pair in place, appending whichever row the envelope lacked."""
    normalized: list[CasillaObservation] = []
    seen_available = False
    seen_generated = False
    for item in supplied:
        if item.casilla_id == available_casilla_id:
            normalized.append(available)
            seen_available = True
        elif item.casilla_id == generated_casilla_id:
            normalized.append(generated)
            seen_generated = True
        else:
            normalized.append(item)
    if not seen_available:
        normalized.append(available)
    if not seen_generated:
        normalized.append(generated)
    return tuple(normalized)


__all__ = [
    "M303CarryIngressError",
    "OperatorDispositionGap",
    "m303_carry_derived_casilla_ids",
    "m303_declaration_type_header_key",
    "normalize_m303_carry_observation_envelope",
    "operator_attested_m303_disposition",
    "resolve_available_compensation_formula_id",
    "validate_normalized_m303_carry_observation_envelope",
]
