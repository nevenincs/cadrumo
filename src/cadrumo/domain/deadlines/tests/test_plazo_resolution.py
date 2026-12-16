"""Canonical qualified filing-window resolution tests."""

from __future__ import annotations

from datetime import date
from typing import cast

import pytest
from pydantic import TypeAdapter, ValidationError

from ....core.period import Period
from ....core.result_disposition import ResultDisposition
from ...calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...calculations.registry.irnr_tipo_renta import m210_tipo_renta_code_projection
from ...calculations.registry.schema_deadlines import DeadlineWindowDefinition
from ...calculations.registry.temporal import RevisionSelectionMetadata
from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ..errors import DeadlineValidationError
from ..plazo import resolve_filing_window, resolve_projected_filing_window

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]

_YEAR = filing_year_envelope().horizon - 1
_PERIOD = Period.from_year_and_code(_YEAR, "0A")
_PROVENANCE = cast(RevisionSelectionMetadata, object())


def _window(
    identifier: str,
    *,
    period: Period = _PERIOD,
    **qualifiers: object,
) -> DeadlineWindowDefinition:
    return DeadlineWindowDefinition.model_validate(
        {
            "id": identifier,
            "filing_year": period.filing_year,
            "period": period,
            "period_kind": "annual",
            "opens_on": date(_YEAR + 1, 1, 1),
            "closes_on": date(_YEAR + 1, 1, 20),
            "legal_refs": ("legal.test",),
            "source_refs": ("source-test",),
            **qualifiers,
        },
    )


def _projection(
    *windows: DeadlineWindowDefinition,
) -> tuple[tuple[str, RevisionSelectionMetadata, DeadlineWindowDefinition], ...]:
    return tuple(("210", _PROVENANCE, window) for window in windows)


def test_qualified_resolution_reuses_atomic_coordinate_scope_expansion(operation: PinnedAuthorityOperation) -> None:
    ingreso_rent = _window(
        "ingreso-rent",
        resultado_scope=ResultDisposition.INGRESO,
        tipo_renta_scope=("01", "35"),
    )
    devolucion = _window("devolucion", resultado_scope=ResultDisposition.DEVOLUCION)

    resolved = resolve_projected_filing_window(
        _projection(ingreso_rent, devolucion),
        modelo="210",
        filing_year=_YEAR,
        period=_PERIOD,
        resultado=ResultDisposition.INGRESO,
        tipo_renta_code="35",
        authority=operation,
    )

    assert resolved is ingreso_rent


def test_official_codes_with_a_shared_rate_concept_remain_distinct_coordinates(
    operation: PinnedAuthorityOperation,
) -> None:
    projection = m210_tipo_renta_code_projection(authority=operation)
    assert projection["01"] == projection["35"]

    arrendamiento = _window(
        "arrendamiento",
        resultado_scope=ResultDisposition.INGRESO,
        tipo_renta_scope=("01",),
    )
    arrendamiento_alternativo = _window(
        "arrendamiento-alternativo",
        resultado_scope=ResultDisposition.INGRESO,
        tipo_renta_scope=("35",),
    )
    projection = _projection(arrendamiento, arrendamiento_alternativo)

    assert (
        resolve_projected_filing_window(
            projection,
            modelo="210",
            filing_year=_YEAR,
            period=_PERIOD,
            resultado=ResultDisposition.INGRESO,
            tipo_renta_code="01",
            authority=operation,
        )
        is arrendamiento
    )
    assert (
        resolve_projected_filing_window(
            projection,
            modelo="210",
            filing_year=_YEAR,
            period=_PERIOD,
            resultado=ResultDisposition.INGRESO,
            tipo_renta_code="35",
            authority=operation,
        )
        is arrendamiento_alternativo
    )


def test_unqualified_window_is_the_canonical_wildcard_for_a_typed_request(operation: PinnedAuthorityOperation) -> None:
    wildcard = _window("wildcard")

    resolved = resolve_projected_filing_window(
        _projection(wildcard),
        modelo="210",
        filing_year=_YEAR,
        period=_PERIOD,
        resultado=ResultDisposition.NEGATIVA,
        tipo_renta_code="02",
        authority=operation,
    )

    assert resolved is wildcard


def test_ambiguous_atomic_resolution_refuses_instead_of_returning_first(operation: PinnedAuthorityOperation) -> None:
    wildcard = _window("wildcard")
    exact = _window("exact", resultado_scope=ResultDisposition.INGRESO, tipo_renta_scope=("01",))

    with pytest.raises(DeadlineValidationError, match=r"ambiguous.*wildcard.*exact"):
        resolve_projected_filing_window(
            _projection(wildcard, exact),
            modelo="210",
            filing_year=_YEAR,
            period=_PERIOD,
            resultado=ResultDisposition.INGRESO,
            tipo_renta_code="01",
            authority=operation,
        )


def test_qualified_m210_event_work_resolves_the_annual_window_without_synthesizing_a_period(
    operation: PinnedAuthorityOperation,
) -> None:
    event_period = Period.from_year_and_code(_YEAR, "EVENT-1")
    annual = _window("imputadas", tipo_renta_scope=("02",))

    assert (
        resolve_projected_filing_window(
            _projection(annual),
            modelo="210",
            filing_year=_YEAR,
            period=event_period,
            resultado=ResultDisposition.INGRESO,
            tipo_renta_code="02",
            authority=operation,
        )
        is annual
    )


def test_qualified_m210_event_to_annual_resolution_refuses_ambiguity(operation: PinnedAuthorityOperation) -> None:
    event_period = Period.from_year_and_code(_YEAR, "EVENT-1")
    first = _window("first", tipo_renta_scope=("02",))
    second = _window("second", resultado_scope=ResultDisposition.INGRESO, tipo_renta_scope=("02",))

    with pytest.raises(DeadlineValidationError, match=r"ambiguous.*first.*second"):
        resolve_projected_filing_window(
            _projection(first, second),
            modelo="210",
            filing_year=_YEAR,
            period=event_period,
            resultado=ResultDisposition.INGRESO,
            tipo_renta_code="02",
            authority=operation,
        )


def test_unqualified_m210_event_resolution_does_not_borrow_an_annual_window(
    operation: PinnedAuthorityOperation,
) -> None:
    event_period = Period.from_year_and_code(_YEAR, "EVENT-1")

    assert (
        resolve_projected_filing_window(
            _projection(_window("annual")),
            modelo="210",
            filing_year=_YEAR,
            period=event_period,
            resultado=None,
            tipo_renta_code=None,
            authority=operation,
        )
        is None
    )


def test_none_is_reserved_for_an_exact_absence_without_year_borrowing(operation: PinnedAuthorityOperation) -> None:
    exact = _window("exact", resultado_scope=ResultDisposition.INGRESO, tipo_renta_scope=("01",))

    assert (
        resolve_projected_filing_window(
            _projection(exact),
            modelo="210",
            filing_year=_YEAR + 1,
            period=_PERIOD,
            resultado=ResultDisposition.INGRESO,
            tipo_renta_code="01",
            authority=operation,
        )
        is None
    )
    assert (
        resolve_projected_filing_window(
            _projection(exact),
            modelo="210",
            filing_year=_YEAR,
            period=_PERIOD,
            resultado=ResultDisposition.INGRESO,
            tipo_renta_code="03",
            authority=operation,
        )
        is None
    )


def test_resolution_never_borrows_a_following_or_future_filing_year_window(operation: PinnedAuthorityOperation) -> None:
    following_period = Period.from_year_and_code(_YEAR + 1, "0A")
    future_period = Period.from_year_and_code(_YEAR + 2, "0A")
    following = _window("following", period=following_period)
    future = _window("future", period=future_period)

    assert (
        resolve_projected_filing_window(
            _projection(following, future),
            modelo="210",
            filing_year=_YEAR,
            period=_PERIOD,
            resultado=None,
            tipo_renta_code=None,
            authority=operation,
        )
        is None
    )


def test_strict_result_disposition_boundary_refuses_a_raw_code_string() -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(ResultDisposition).validate_python("I", strict=True)


def test_public_resolver_refuses_invalid_tipo_renta_code_before_authority_lookup() -> None:
    with (
        bundled_indexed_authority().operation() as operation,
        pytest.raises(DeadlineValidationError, match="canonical official"),
    ):
        resolve_filing_window(
            "210", _YEAR, _PERIOD, resultado=ResultDisposition.INGRESO, tipo_renta_code="99", authority=operation
        )
