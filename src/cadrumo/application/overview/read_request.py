"""Canonical query input and command vocabulary for overview reads."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Self
from uuid import UUID

from pydantic import model_validator

from ...core.external_constants import OutputLanguage
from ...core.filing_year import FilingYear
from ...core.request_faults import FieldsOfAnotherOperationError
from ...domain.modelos.codes import ModeloCodeText
from ..operations.models import CredentialFreeOperationRequest
from ..operations.public_period import PublicPeriod


class OverviewReadKind(StrEnum):
    """Installed read leaves sharing the same authenticated capture seam."""

    STATUS = "status"
    CALENDAR = "calendar"
    AGENDA = "agenda"
    BACKLOG = "backlog"
    EXPLAIN = "explain"
    PREPARE = "prepare"


OVERVIEW_READ_DEFINITION_IDS = {kind: f"overview.{kind.value}" for kind in OverviewReadKind}


class OverviewReadRequest(CredentialFreeOperationRequest):
    """One immutable query, with irrelevant fields structurally refused."""

    profile_id: UUID
    kind: OverviewReadKind
    output_language: OutputLanguage
    period: PublicPeriod | None = None
    from_date: date | None = None
    to_date: date | None = None
    as_of: date | None = None
    horizon_days: int | None = None
    modelo: ModeloCodeText | None = None
    year: FilingYear | None = None
    verbose: bool | None = None
    show_suppressed: bool | None = None
    all_profiles: bool | None = None

    @model_validator(mode="after")
    def _query(self) -> Self:
        _reject_irrelevant_query_fields(self)
        _validate_query_date_window(self)
        _validate_query_scope(self)
        _validate_query_horizon(self)
        return self


_QUERY_FIELDS: Final[Mapping[OverviewReadKind, frozenset[str]]] = MappingProxyType(
    {
        OverviewReadKind.STATUS: frozenset({"period", "verbose"}),
        OverviewReadKind.CALENDAR: frozenset({"from_date", "to_date", "show_suppressed", "all_profiles"}),
        OverviewReadKind.AGENDA: frozenset({"as_of", "horizon_days"}),
        OverviewReadKind.BACKLOG: frozenset({"from_date", "to_date"}),
        OverviewReadKind.EXPLAIN: frozenset({"modelo", "year"}),
        OverviewReadKind.PREPARE: frozenset({"modelo", "period"}),
    }
)
"""The query fields each read takes, beside :data:`_COMMON_FIELDS`."""

_COMMON_FIELDS: Final = frozenset({"profile_id", "kind", "output_language"})
"""The fields every read takes."""


def _reject_irrelevant_query_fields(request: OverviewReadRequest) -> None:
    taken = _COMMON_FIELDS | _QUERY_FIELDS[request.kind]
    irrelevant = {
        field: tuple(OVERVIEW_READ_DEFINITION_IDS[kind] for kind, fields in _QUERY_FIELDS.items() if field in fields)
        for field in type(request).model_fields
        if field not in taken and getattr(request, field) is not None
    }
    if irrelevant:
        raise FieldsOfAnotherOperationError(OVERVIEW_READ_DEFINITION_IDS[request.kind], irrelevant)


def _validate_query_date_window(request: OverviewReadRequest) -> None:
    if request.kind is OverviewReadKind.CALENDAR and (request.from_date is None or request.to_date is None):
        raise ValueError("calendar query requires a date window")
    if request.from_date is not None and request.to_date is not None and request.from_date > request.to_date:
        raise ValueError("overview date window is reversed")


def _validate_query_scope(request: OverviewReadRequest) -> None:
    if request.kind in {OverviewReadKind.EXPLAIN, OverviewReadKind.PREPARE} and not (
        request.modelo is not None and request.modelo
    ):
        raise ValueError("overview query requires a modelo")
    if request.kind is OverviewReadKind.PREPARE and request.period is None:
        raise ValueError("preparation query requires an exact period")


def _validate_query_horizon(request: OverviewReadRequest) -> None:
    if request.horizon_days is not None and not 1 <= request.horizon_days <= 365:
        raise ValueError("agenda horizon must be between one and 365 days")


__all__ = ["OVERVIEW_READ_DEFINITION_IDS", "OverviewReadKind", "OverviewReadRequest"]
