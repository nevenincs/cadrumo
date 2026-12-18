"""A hand-recorded observation types each value by its casilla and names every casilla it refuses.

A text casilla takes text, a numeric one an amount; a printed number the
revision's own form layout shows names its casilla; and one bad casilla never
hides which, or why, while nothing of the request is stored. The functions
are the real owning ones over a real isolated profile and the published
authority; the figures are synthetic.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.modelo.action_errors import ModeloLocalObservationError
from cadrumo.application.modelo.calculation_action_ports import CalculationActionPortsFactory
from cadrumo.application.modelo.filing_record_view_operation import ModeloFilingObservationLayerProjection
from cadrumo.application.modelo.local_observation_actions import (
    LocalObservationPorts,
    ModeloLocalObservationResult,
    record_operator_local_observation,
)
from cadrumo.application.modelo.local_observation_operation import build_modelo_local_observation_definition
from cadrumo.application.modelo.registry_helpers import NUMERIC_CASILLA_DATA_TYPES
from cadrumo.application.operations.error_detail import build_operation_error_detail
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.casilla_membership import (
    casilla_noncanonical_reference_targets,
    casillas_by_id,
)
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET_ID = "13000000-0000-4000-8000-0000000000c2"
_YEAR = filing_year_envelope().horizon
_ANNUAL = Period.from_year_and_code(_YEAR, "0A")
_TEXT_CASILLA = "0065"


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as pinned:
        yield pinned


@pytest.fixture
def ports(tmp_path: Path) -> Iterator[LocalObservationPorts]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as runtime:
        yield LocalObservationPorts(
            bucket_id=_BUCKET_ID,
            observation_repository=CalculationObservationRepository(),
            bucket_event_repository=BucketEventHistoryRepository(objects=runtime.repository),
            work_unit_repository=WorkUnitCatalogueRepository(objects=runtime.repository),
        )


def _record(
    operation: PinnedAuthorityOperation,
    ports: LocalObservationPorts,
    modelo: str,
    casilla_values: dict[str, object],
) -> ModeloLocalObservationResult:
    return record_operator_local_observation(
        modelo=modelo,
        filing_year=_YEAR,
        period=_ANNUAL,
        casilla_values=casilla_values,
        reason="copied from the filed return",
        actor="operator",
        ports=ports,
        operation=operation,
    )


def _unused_factory() -> CalculationActionPortsFactory:
    return cast(CalculationActionPortsFactory, cast(object, lambda **_kwargs: None))


def _revision_and_layout(operation: PinnedAuthorityOperation, modelo: str):
    revision = operation.revision_for_context(modelo, filing_year=_YEAR, period=_ANNUAL.registry_token)
    return revision, operation.form_layout(modelo, revision.id)


def _numeric_casillas(operation: PinnedAuthorityOperation, modelo: str) -> tuple[str, ...]:
    revision, _layout = _revision_and_layout(operation, modelo)
    return tuple(
        sorted(casilla.id for casilla in revision.casillas if str(casilla.data_type) in NUMERIC_CASILLA_DATA_TYPES)
    )


def _printed_box(operation: PinnedAuthorityOperation, modelo: str) -> tuple[str, str]:
    """A box number the form layout prints that is not itself a casilla id, and the one casilla it names."""
    revision, layout = _revision_and_layout(operation, modelo)
    assert layout is not None
    declared = casillas_by_id(revision)
    for placement in sorted(layout.placements, key=lambda item: item.casilla_id):
        box = placement.box_number
        if (
            box
            and box not in declared
            and placement.casilla_id in _numeric_casillas(operation, modelo)
            and casilla_noncanonical_reference_targets(revision, box, layout) == (placement.casilla_id,)
        ):
            return str(box), str(placement.casilla_id)
    raise AssertionError(f"no printed box number of {modelo} names exactly one numeric casilla")


def test_a_text_casilla_is_recorded_as_text_and_shown_in_its_layer(
    operation: PinnedAuthorityOperation, ports: LocalObservationPorts
) -> None:
    revision, _layout = _revision_and_layout(operation, "100")
    assert str(casillas_by_id(revision)[_TEXT_CASILLA].data_type) == "text"
    amount = _numeric_casillas(operation, "100")[0]

    recorded = _record(operation, ports, "100", {_TEXT_CASILLA: "Synthetic text", amount: "12.50"})

    assert recorded.casilla_values == {_TEXT_CASILLA: "Synthetic text", amount: Decimal("12.50")}
    layers = ports.observation_repository.load_observation_layers("100", _ANNUAL)
    assert layers.pending_local is not None
    shown = dict(ModeloFilingObservationLayerProjection.from_envelope(layers.pending_local).casilla_values)
    assert shown == {_TEXT_CASILLA: "Synthetic text", amount: "12.50"}


def test_a_printed_form_box_number_names_its_casilla(
    operation: PinnedAuthorityOperation, ports: LocalObservationPorts
) -> None:
    box, target = _printed_box(operation, "390")

    recorded = _record(operation, ports, "390", {box: "10.00"})

    assert recorded.casilla_values == {target: Decimal("10.00")}


def test_every_refused_casilla_is_named_with_why_and_nothing_is_stored(
    operation: PinnedAuthorityOperation, ports: LocalObservationPorts
) -> None:
    first, second, third = _numeric_casillas(operation, "100")[:3]

    with pytest.raises(ModeloLocalObservationError) as caught:
        _record(
            operation,
            ports,
            "100",
            {"9999": "1.00", first: "not an amount", second: "1.005", third: "2.00", _TEXT_CASILLA: "text"},
        )

    context = caught.value.context
    assert context is not None
    assert context["unknown_casillas"] == "9999"
    assert context["not_amount_casillas"] == f"{first}, {second}"
    assert context["refused_casilla_count"] == 3
    words = str(context["refused_casillas"])
    assert "9999" in words and f"{first}, {second}" in words
    # The operation publishes this refusal's detail, so a frontend such as the MCP serves the same names and words.
    assert build_modelo_local_observation_definition(_unused_factory()).public_error_detail is True
    detail = build_operation_error_detail(caught.value)
    assert detail is not None and detail.refusal_words is not None
    assert "9999" in detail.refusal_words and f"{first}, {second}" in detail.refusal_words
    assert detail.context_mapping()["unknown_casillas"] == "9999"
    assert ports.observation_repository.load_observation_layers("100", _ANNUAL).pending_local is None


def test_two_references_to_one_casilla_are_refused_by_name(
    operation: PinnedAuthorityOperation, ports: LocalObservationPorts
) -> None:
    box, target = _printed_box(operation, "390")

    with pytest.raises(ModeloLocalObservationError) as caught:
        _record(operation, ports, "390", {box: "1.00", target: "1.00"})

    context = caught.value.context
    assert context is not None
    repeated = str(context["repeated_casillas"])
    assert target in repeated and box in repeated
