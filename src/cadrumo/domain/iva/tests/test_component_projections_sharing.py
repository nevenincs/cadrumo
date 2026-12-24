"""The IVA component projections are made once per generation and edition span, and equal a fresh projection."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.governed_fact_editions import governed_fact_edition_span
from ...calculations.registry.iva_category_catalogue import resolve_iva_category_catalogue
from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ..component_fact_projection import (
    COMPONENT_CATALOGUE_FACT_ID,
    component_vocabulary_from_entries,
    resolve_component_catalogue_entries,
)
from ..component_row_projection import category_projection_from_entries, project_component_catalogue
from ..components import (
    registry_category_projection,
    registry_component_catalogue,
    registry_component_vocabulary,
)
from ..schema import InvoiceKind

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]

_ON = date(filing_year_envelope().horizon, 3, 1)


def _two_days_of_one_span(operation: PinnedAuthorityOperation) -> tuple[date, date]:
    span = governed_fact_edition_span(operation, (COMPONENT_CATALOGUE_FACT_ID,), _ON)
    assert span is not None
    assert span.first < span.last
    return span.first, span.first + timedelta(days=1)


def test_the_component_catalogue_is_projected_once_for_every_day_of_a_span(
    operation: PinnedAuthorityOperation,
) -> None:
    first_day, second_day = _two_days_of_one_span(operation)

    shared = registry_component_catalogue(effective_date=first_day, authority=operation)

    assert registry_component_catalogue(effective_date=second_day, authority=operation) is shared
    assert dict(shared) == dict(project_component_catalogue(effective_date=second_day, authority=operation))


def test_the_component_vocabulary_is_projected_once_for_every_day_of_a_span(
    operation: PinnedAuthorityOperation,
) -> None:
    first_day, second_day = _two_days_of_one_span(operation)

    shared = registry_component_vocabulary(effective_date=first_day, authority=operation)

    assert registry_component_vocabulary(effective_date=second_day, authority=operation) is shared
    assert shared == component_vocabulary_from_entries(
        resolve_component_catalogue_entries(effective_date=second_day, authority=operation)
    )


@pytest.mark.parametrize("kind", [None, InvoiceKind.ISSUED, InvoiceKind.RECEIVED])
def test_a_category_projection_is_made_once_per_side_for_every_day_of_a_span(
    kind: InvoiceKind | None, operation: PinnedAuthorityOperation
) -> None:
    first_day, second_day = _two_days_of_one_span(operation)

    shared = registry_category_projection("cuota_less_m303", effective_date=first_day, authority=operation, kind=kind)

    assert (
        registry_category_projection("cuota_less_m303", effective_date=second_day, authority=operation, kind=kind)
        is shared
    )
    assert shared == category_projection_from_entries(
        resolve_component_catalogue_entries(effective_date=second_day, authority=operation),
        "cuota_less_m303",
        resolve_iva_category_catalogue(effective_date=second_day, authority=operation),
        kind=kind,
    )


def test_the_sides_of_a_category_projection_are_kept_apart(operation: PinnedAuthorityOperation) -> None:
    either = registry_category_projection("cuota_less_m303", effective_date=_ON, authority=operation)
    issued = registry_category_projection(
        "cuota_less_m303", effective_date=_ON, authority=operation, kind=InvoiceKind.ISSUED
    )
    received = registry_category_projection(
        "cuota_less_m303", effective_date=_ON, authority=operation, kind=InvoiceKind.RECEIVED
    )

    assert issued | received == either
