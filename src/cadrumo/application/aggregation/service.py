"""Central per-modelo aggregation service contracts.

This module owns the non-CLI service boundary for the aggregate command
surface. It routes a strict :class:`PerModeloAggregationCommand` to the
provider family that owns the requested modelo and returns a typed
:class:`PerModeloAggregationResult` without requiring CLI-local conversion
logic.

The service is distinct from the live calculate source mesh. Retenciones,
counterpart, and foreign-assets providers return per-modelo aggregation
payloads for operator-facing aggregation/reporting flows; source-derived
values that feed calculation use :class:`~application.aggregation.source_mesh.CalculationSourceResolution`
from :mod:`application.aggregation.source_mesh`.

Providers: ``retenciones`` (the modelos its resolver dispatches),
``counterpart`` and ``foreign_assets`` (the forms the registry's role routing
names for the roles their aggregators build).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, NonNegativeInt, field_validator, model_validator

from ...core.aggregation import BindingSourceKind
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.i18n.translatable import Translatable as tr
from ...core.log_extra import LogExtra
from ...core.logging import get_logger
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.governed_fact_editions import answer_per_generation
from ...domain.calculations.registry.withholding_bindings import WithholdingObservation
from ...domain.modelos.codes import ModeloCode
from .counterpart import (
    CounterpartAggregation,
    CounterpartObservation,
    aggregate_counterpart_347,
    aggregate_counterpart_349,
)
from .errors import AggregationConfigError, AggregationUnsupportedModeloError
from .foreign_assets import ForeignAssetIngestObservation, ForeignAssetsAggregation, aggregate_foreign_assets_720
from .modelo_bindings_retenciones import RetencionesAggregationSourceResolver
from .preconditions import AggregationPreconditionCondition, aggregation_no_recovery_verdict
from .retenciones import RetencionesAggregation, RetencionObservation
from .withholding_source import WithholdingSourceResolver

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ..invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts
    from .percepciones_observations_repository import PercepcionObservationPorts
    from .received_invoice_withholding import ReceivedInvoiceWithholdingFinding
    from .retencion_observations_repository import RetencionObservationPorts
    from .withholding_filing_cadence import WithholdingFilerCadence

LOGGER = get_logger(__name__)


class PerModeloAggregationContributor(StrEnum):
    """Implemented aggregation-contributor families owned by ``cadrumo.application.aggregation``.

    Names the contributor-role axis (which backend family aggregates a
    modelo's ledger evidence), distinct from the settled
    :class:`ModeloSourceResolver` calculate-mesh port. The member string
    values (``retenciones`` / ``counterpart`` / ``foreign_assets``) are
    unchanged.
    """

    RETENCIONES = "retenciones"
    COUNTERPART = "counterpart"
    FOREIGN_ASSETS = "foreign_assets"


class PerModeloAggregationLogFields(BaseModel):
    """Stable, non-secret log fields emitted by the aggregation service."""

    model_config = STRICT_FROZEN_CONFIG

    service_name: str = "per_modelo_aggregation"
    modelo: ModeloCode
    period: Period
    provider: PerModeloAggregationContributor
    observation_count: NonNegativeInt
    source_kind_count: NonNegativeInt
    result_row_count: NonNegativeInt

    def as_extra(self) -> LogExtra:
        """Return a typed logging ``extra`` payload with stable field names."""
        return LogExtra(
            {
                "service_name": self.service_name,
                "modelo": self.modelo,
                "period": self.period.registry_token,
                "provider": self.provider.value,
                "observation_count": self.observation_count,
                "source_kind_count": self.source_kind_count,
                "result_row_count": self.result_row_count,
            }
        )


class PerModeloAggregationCommand(BaseModel):
    """Command payload for a per-modelo aggregation run.

    ``modelo`` is deliberately NOT :class:`ModeloCode` here, though the result
    and contract models beside it are. Which modelos this service supports is
    registry-driven, and the CLI contract allows a late refusal for exactly that
    reason provided it names the accepted set. Typing the field would refuse a
    malformed code at construction with a generic shape error instead, losing
    the listing the operator needs.
    """

    model_config = STRICT_FROZEN_CONFIG

    modelo: str = Field(min_length=1, max_length=16)
    period: Period
    retencion_observations: tuple[RetencionObservation, ...] = Field(default_factory=tuple)
    counterpart_observations: tuple[CounterpartObservation, ...] = Field(default_factory=tuple)
    foreign_asset_observations: tuple[ForeignAssetIngestObservation, ...] = Field(default_factory=tuple)


PerModeloAggregationPayload = RetencionesAggregation | CounterpartAggregation | ForeignAssetsAggregation


class PerModeloAggregationResult(BaseModel):
    """Result envelope returned by the central per-modelo aggregation service."""

    model_config = STRICT_FROZEN_CONFIG

    modelo: ModeloCode
    period: Period
    provider: PerModeloAggregationContributor
    aggregation: PerModeloAggregationPayload
    source_kinds: tuple[BindingSourceKind, ...]
    log_fields: PerModeloAggregationLogFields

    @field_validator("source_kinds")
    @classmethod
    @pydantic_validation_boundary
    def _source_kinds_are_unique(cls, value: tuple[BindingSourceKind, ...]) -> tuple[BindingSourceKind, ...]:
        if len(value) != len(set(value)):
            raise AggregationConfigError(
                translated_message="aggregation.service.errors.result_source_kinds_not_unique",
            )
        return value

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _envelope_matches_payload(self) -> PerModeloAggregationResult:
        if self.aggregation.modelo != self.modelo:
            raise AggregationConfigError(
                translated_message="aggregation.service.errors.envelope_modelo_mismatch",
                context={"aggregation_modelo": self.aggregation.modelo, "result_modelo": self.modelo},
            )
        if self.aggregation.period != self.period:
            raise AggregationConfigError(
                translated_message="aggregation.service.errors.envelope_period_mismatch",
                context={"aggregation_period": self.aggregation.period, "result_period": self.period},
            )
        provider_matches_payload = (
            (
                self.provider is PerModeloAggregationContributor.RETENCIONES
                and isinstance(self.aggregation, RetencionesAggregation)
            )
            or (
                self.provider is PerModeloAggregationContributor.COUNTERPART
                and isinstance(self.aggregation, CounterpartAggregation)
            )
            or (
                self.provider is PerModeloAggregationContributor.FOREIGN_ASSETS
                and isinstance(self.aggregation, ForeignAssetsAggregation)
            )
        )
        if not provider_matches_payload:
            raise AggregationConfigError(
                translated_message="aggregation.service.errors.envelope_provider_payload_mismatch",
                context={
                    "provider": self.provider.value,
                    "payload_type": type(self.aggregation).__name__,
                },
            )
        return self


_FAMILY_ROLES: Mapping[PerModeloAggregationContributor, tuple[str, ...]] = {
    PerModeloAggregationContributor.COUNTERPART: ("third_party.annual_operations", "iva.intracommunity_summary"),
    PerModeloAggregationContributor.FOREIGN_ASSETS: ("foreign_assets.informative",),
}
"""The registry roles whose forms each non-retenciones family aggregates.

The counterpart and foreign-assets aggregators each build one role's form, so the
registry's role routing names the modelos they serve. Retenciones has no such
role: its resolver's typed dispatch is the registration.
"""


def registered_per_modelo_provider_modelos(
    *,
    operation: PinnedAuthorityOperation,
) -> Mapping[PerModeloAggregationContributor, tuple[str, ...]]:
    """Return the registered modelos each aggregation family serves, without decoding any revision.

    The retenciones resolver is itself the canonical retenciones registration:
    some annual forms consume ``withholding`` or relation-prefill bindings rather
    than a direct ``retenciones_aggregation`` binding, so binding shape alone
    would drop M123 and M190. The other families serve the forms the registry's
    role routing names for the roles their aggregators build. Both answers are
    read without decoding a revision, so a refusal costs no more than a lookup.
    """
    registered = operation.modelo_ids()
    grouped: dict[PerModeloAggregationContributor, tuple[str, ...]] = {
        PerModeloAggregationContributor.RETENCIONES: tuple(
            modelo for modelo in registered if RetencionesAggregationSourceResolver.supports_modelo(modelo)
        ),
    }
    for contributor, roles in _FAMILY_ROLES.items():
        forms = {form_for_role(role, authority=operation) for role in roles}
        grouped[contributor] = tuple(modelo for modelo in registered if modelo in forms)
    owners: dict[str, list[PerModeloAggregationContributor]] = {}
    for contributor, modelos in grouped.items():
        for modelo in modelos:
            owners.setdefault(modelo, []).append(contributor)
    for modelo, contributors in owners.items():
        if len(contributors) > 1:
            raise AggregationConfigError(
                translated_message="aggregation.service.errors.per_modelo_modelos_not_unique",
                context={"modelo": modelo, "providers": ",".join(sorted(provider.value for provider in contributors))},
            )
    return {contributor: tuple(sorted(grouped[contributor])) for contributor in PerModeloAggregationContributor}


def supported_per_modelo_modelos(
    *,
    operation: PinnedAuthorityOperation,
) -> tuple[str, ...]:
    """Return the exact accepted modelo ids in canonical registry order, kept once per authority generation."""
    return answer_per_generation(_supported_per_modelo_modelos, authority=operation)


def _supported_per_modelo_modelos(*, authority: PinnedAuthorityOperation) -> tuple[str, ...]:
    grouped = registered_per_modelo_provider_modelos(operation=authority)
    return tuple(sorted(modelo for modelos in grouped.values() for modelo in modelos))


def provider_for_modelo(
    modelo: str,
    *,
    operation: PinnedAuthorityOperation,
) -> PerModeloAggregationContributor:
    """Return the provider family for a supported modelo.

    Returns a :class:`PerModeloAggregationContributor` member identifying
    the aggregation family that owns the given modelo number. A modelo no
    family serves is refused with the supported set named, and neither answer
    decodes a revision.
    """
    for contributor, modelos in registered_per_modelo_provider_modelos(operation=operation).items():
        if modelo in modelos:
            return contributor
    supported = supported_per_modelo_modelos(operation=operation)
    raise AggregationUnsupportedModeloError(
        tr("aggregation.per_modelo.errors.unsupported_modelo"),
        context={"modelo": modelo},
        precondition_verdict=aggregation_no_recovery_verdict(
            AggregationPreconditionCondition.PER_MODELO_MODELO_SUPPORTED,
            facts={"modelo": modelo, "supported_modelos": "|".join(supported)},
        ),
    )


def aggregate_per_modelo(
    command: PerModeloAggregationCommand,
    *,
    operation: PinnedAuthorityOperation,
) -> PerModeloAggregationResult:
    """Run the central application aggregation service for one modelo.

    Returns a :class:`PerModeloAggregationResult`.
    """
    provider = provider_for_modelo(command.modelo, operation=operation)
    populated = {
        PerModeloAggregationContributor.RETENCIONES: bool(command.retencion_observations),
        PerModeloAggregationContributor.COUNTERPART: bool(command.counterpart_observations),
        PerModeloAggregationContributor.FOREIGN_ASSETS: bool(command.foreign_asset_observations),
    }
    invalid = tuple(candidate for candidate, has_rows in populated.items() if candidate is not provider and has_rows)
    if invalid:
        names = ", ".join(candidate.value for candidate in invalid)
        raise AggregationConfigError(
            translated_message="aggregation.service.errors.observations_mismatch",
            context={"names": names, "modelo": command.modelo},
        )
    # `command.modelo` is deliberately a loose `str` so an unsupported code earns
    # the late refusal above, which names the accepted set. `provider_for_modelo`
    # has now proven the code is one of those supported members, so this is the
    # boundary where the loose input becomes the typed identity the result and
    # log fields declare. `ModeloCode` re-validates the three-digit shape rather
    # than asserting it.
    modelo = ModeloCode(command.modelo)
    if provider is PerModeloAggregationContributor.RETENCIONES:
        aggregation = _aggregate_retenciones(
            command.modelo,
            command.period,
            command.retencion_observations,
            operation=operation,
        )
    elif provider is PerModeloAggregationContributor.COUNTERPART:
        aggregation = _aggregate_counterpart(
            command.modelo,
            command.period,
            command.counterpart_observations,
            operation=operation,
        )
    else:
        aggregation = aggregate_foreign_assets_720(command.foreign_asset_observations, period=command.period)

    result = PerModeloAggregationResult(
        modelo=modelo,
        period=command.period,
        provider=provider,
        aggregation=aggregation,
        source_kinds=_source_kinds_for_payload(aggregation),
        log_fields=PerModeloAggregationLogFields(
            modelo=modelo,
            period=command.period,
            provider=provider,
            observation_count=_observation_count_for_command(command, provider),
            source_kind_count=len(_source_kinds_for_payload(aggregation)),
            result_row_count=len(aggregation.rollups),
        ),
    )
    LOGGER.debug("ran per-modelo aggregation", extra=result.log_fields.as_extra().for_logging())
    return result


@dataclass(frozen=True, slots=True)
class CalculationWithholdingRows:
    """The withholding rows one modelo's calculation reads, by source family.

    A family is ``None`` when the selected revision's calculation reads nothing
    from that store, and an empty tuple when it reads the store and finds no
    row. The second is missing data, never a proven zero, so
    :attr:`absent_source_families` names it for the report to surface; a stored
    row whose amounts are zero is present and counts as a row.
    """

    revision_id: str
    retenciones: tuple[RetencionObservation, ...] | None
    percepciones: tuple[WithholdingObservation, ...] | None
    invoice_findings: tuple[ReceivedInvoiceWithholdingFinding, ...] = ()
    """What the received invoices the calculation reads leave undeclared, wholly or in part."""

    @property
    def absent_source_families(self) -> tuple[BindingSourceKind, ...]:
        """Return each source family the calculation reads for which no row is stored."""
        read = (
            (BindingSourceKind.RETENCIONES_AGGREGATION, self.retenciones),
            (BindingSourceKind.WITHHOLDING, self.percepciones),
        )
        return tuple(family for family, rows in read if rows is not None and not rows)


def load_calculation_withholding_rows(
    modelo: str,
    period: Period,
    *,
    operation: PinnedAuthorityOperation,
    retencion_ports: RetencionObservationPorts,
    percepcion_ports: PercepcionObservationPorts,
    invoice_catalogue: InvoiceCatalogueReadPorts,
    bucket_id: str,
    cadence: Callable[[], WithholdingFilerCadence],
) -> CalculationWithholdingRows:
    """Read the withholding rows the calculation of ``modelo`` reads for ``period``.

    The revision is selected for the period's coordinates, and each store is
    read through the calculation resolver that owns it, so an annual summary
    reports the windows its calculation composes rather than a window chosen
    here. ``cadence`` is consulted only when a composition reads periodic
    windows; the per-perceptor-clave read refuses a filer who does not file
    that periodic modelo quarterly all year, exactly as the calculation does.
    """
    revision = operation.revision_for_context(
        modelo,
        filing_year=period.filing_year,
        period=period.registry_token,
    )
    retenciones = RetencionesAggregationSourceResolver(ports=retencion_ports).load_calculation_observations(
        modelo=modelo,
        period=period,
        revision=revision,
        authority=operation,
    )
    detail = WithholdingSourceResolver(
        ports=percepcion_ports,
        retencion_ports=retencion_ports,
        invoice_catalogue=invoice_catalogue,
    ).load_calculation_detail(
        bucket_id=bucket_id,
        modelo=modelo,
        period=period,
        revision=revision,
        cadence=cadence,
        operation=operation,
    )
    return CalculationWithholdingRows(
        revision_id=revision.id,
        retenciones=retenciones,
        percepciones=None if detail is None else detail.observations,
        invoice_findings=() if detail is None else detail.invoices.findings,
    )


def _aggregate_retenciones(
    modelo: str,
    period: Period,
    observations: tuple[RetencionObservation, ...],
    *,
    operation: PinnedAuthorityOperation,
) -> RetencionesAggregation:
    # Delegate to the ONE canonical mesh resolver aggregation entry point so the
    # per-modelo service (CLI aggregate / pull) and the live calculate mesh share
    # a single retenciones dispatch and cannot drift
    # (aeat-calculation-aggregation). ``provider_for_modelo`` has
    # already confirmed ``modelo`` is one of the retenciones modelos.
    return RetencionesAggregationSourceResolver.aggregate(modelo, observations, period=period, operation=operation)


def _aggregate_counterpart(
    modelo: str,
    period: Period,
    observations: tuple[CounterpartObservation, ...],
    *,
    operation: PinnedAuthorityOperation,
) -> CounterpartAggregation:
    revision = operation.revision_for_context(
        modelo,
        filing_year=period.filing_year,
        period=period.registry_token,
    )
    if any(binding.source is BindingSourceKind.M347_THIRD_PARTY_OPERATION for binding in revision.bindings):
        return aggregate_counterpart_347(observations, period=period, operation=operation)
    return aggregate_counterpart_349(observations, period=period, operation=operation)


def _source_kinds_for_payload(payload: PerModeloAggregationPayload) -> tuple[BindingSourceKind, ...]:
    source_kind_values = sorted({row.source_kind for row in payload.rollups})
    return tuple(BindingSourceKind(value) for value in source_kind_values)


def _observation_count_for_command(
    command: PerModeloAggregationCommand,
    provider: PerModeloAggregationContributor,
) -> int:
    if provider is PerModeloAggregationContributor.RETENCIONES:
        return len(command.retencion_observations)
    if provider is PerModeloAggregationContributor.COUNTERPART:
        return len(command.counterpart_observations)
    return len(command.foreign_asset_observations)


__all__ = [
    "CalculationWithholdingRows",
    "PerModeloAggregationCommand",
    "PerModeloAggregationContributor",
    "PerModeloAggregationLogFields",
    "PerModeloAggregationPayload",
    "PerModeloAggregationResult",
    "aggregate_per_modelo",
    "load_calculation_withholding_rows",
    "provider_for_modelo",
]
