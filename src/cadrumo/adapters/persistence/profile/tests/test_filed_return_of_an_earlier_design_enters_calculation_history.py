"""A return read with the design of its own year is held in calculation history under that design.

The write door and every later reader ask one question of the registry: which
edition a filed document of this year and period is stamped with. The files are
the synthetic ones of the reading tests, stored through the real repository.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.calculations.binding_prefill import observation_from_iva_compensation_history
from cadrumo.application.calculations.iva_compensation_annual_partition import period_state_from_303_envelope
from cadrumo.application.calculations.iva_compensation_history import iva_compensation_state_from_observation_envelope
from cadrumo.application.calculations.m303_carry_ingress import validate_normalized_m303_carry_observation_envelope
from cadrumo.application.calculations.observations_repository import (
    ObservationEnvelopePayload,
    ObservationSourceKind,
)
from cadrumo.application.calculations.revision_carry_gate import revision_carry_outcome
from cadrumo.application.live.expedientes_ports import ExpedientesDeclaration
from cadrumo.application.live.filed_held_state import FiledHeldState, filed_held_states
from cadrumo.application.live.filed_history_discovery import recapture_divergence_notices
from cadrumo.application.live.filed_observation_persistence import (
    filed_observation_filing_kind,
    filed_observation_source_metadata,
)
from cadrumo.core.casilla_id import CasillaId
from cadrumo.core.iva_compensation_provenance import IvaCompensationStateProvenance
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.bindings import RegistryModeloObservation
from cadrumo.domain.calculations.registry.errors import RegistrySnapshotError
from cadrumo.domain.calculations.registry.revision_selection_use import RevisionSelectionUse

from .....core.period import Period
from ....outbound.aeat.sede.declarations_observations import (
    registry_observation_from_filed_declaration,
    reread_held_filed_declaration,
)
from ....outbound.aeat.sede.schema import FiledDeclaracionObservation
from ....outbound.aeat.sede.tests.test_filed_return_is_read_with_the_design_of_its_year import (
    EACH_RETURN,
    RETURNS,
    YEAR,
    Filed,
    filed_file,
    held_unread,
)

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]

_CARRY = pytest.mark.parametrize("filed", [item for item in RETURNS if item.modelo == "303"], ids=lambda f: f.period)


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as pinned:
        yield pinned


@pytest.fixture
def repository(tmp_path: Path) -> Iterator[CalculationObservationRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path):
        yield CalculationObservationRepository()


def _read(filed: Filed, operation: PinnedAuthorityOperation) -> FiledDeclaracionObservation:
    body = filed_file(filed, operation)
    return reread_held_filed_declaration(
        held_unread(filed, body, operation), load_artefact=lambda _ref: body, operation=operation
    )


def _envelope(
    read: FiledDeclaracionObservation,
    repository: CalculationObservationRepository,
    operation: PinnedAuthorityOperation,
) -> ObservationEnvelopePayload:
    return repository.prepare_observation_envelope(
        registry_observation_from_filed_declaration(read, operation=operation),
        source_kind=ObservationSourceKind.AEAT_SEDE_JUSTIFICANTE,
        stamped_revision_id=read.registry_snapshot_ref.revision_id,
        captured_at=read.presented_at,
        source_metadata=filed_observation_source_metadata(read),
        source_headers=read.headers,
        filing_kind=filed_observation_filing_kind(read),
        operation=operation,
    )


def _stored(
    filed: Filed, repository: CalculationObservationRepository, operation: PinnedAuthorityOperation
) -> ObservationEnvelopePayload:
    repository.save(_envelope(_read(filed, operation), repository, operation))
    loaded = repository.load_observation(filed.modelo, Period.from_year_and_code(YEAR, filed.period))
    assert loaded is not None
    return loaded


@EACH_RETURN
def test_the_return_is_stored_and_read_back_under_the_edition_that_read_it(
    filed: Filed, repository: CalculationObservationRepository, operation: PinnedAuthorityOperation
) -> None:
    stored = _stored(filed, repository, operation)

    assert stored.registry_snapshot_ref == operation.filed_document_ref(
        filed.modelo, filing_year=YEAR, period=filed.period
    )
    assert stored.stamped_for is RevisionSelectionUse.FILED_DOCUMENT
    assert not revision_carry_outcome(stored.registry_snapshot_ref, operation=operation).refused
    figures = set(stored.observation.casilla_values.values())
    assert {Decimal(amount.cents) / 100 for amount in filed.amounts} <= figures


@_CARRY
def test_every_reader_takes_the_carry_through_the_boxes_of_that_edition(
    filed: Filed, repository: CalculationObservationRepository, operation: PinnedAuthorityOperation
) -> None:
    stored = _stored(filed, repository, operation)

    assert validate_normalized_m303_carry_observation_envelope(stored, operation=operation) == stored
    partition = period_state_from_303_envelope(stored, operation=operation)
    state = iva_compensation_state_from_observation_envelope(
        stored,
        taxpayer_nif="12345678Z",
        provenance=IvaCompensationStateProvenance.AEAT_CAPTURE,
        expediente_id=f"{YEAR}303{filed.period[0]}0000001A",
        status="ALTA",
        source_observation_key="synthetic",
        operation=operation,
    )
    carried = observation_from_iva_compensation_history(state, operation=operation)

    # 400.00 brought forward unused and the 42.50 the quarter itself left.
    assert (partition.applied_amount, partition.pending_for_later_amount) == (Decimal("200.00"), Decimal("400.00"))
    assert (partition.generated_amount, partition.available_end_amount) == (Decimal("42.50"), Decimal("442.50"))
    assert (state.prior_pending_amount, state.available_end_amount) == (Decimal("600.00"), Decimal("442.50"))
    assert state.final_result_amount == Decimal("-42.50")
    assert state.registry_snapshot_ref == stored.registry_snapshot_ref
    own_boxes: set[CasillaId] = {
        casilla.id for casilla in operation.revision("303", stored.stamped_revision_id).casillas
    }
    assert set(carried.casilla_values) <= own_boxes
    assert Decimal("442.50") in carried.casilla_values.values()


@EACH_RETURN
@pytest.mark.parametrize("source", [ObservationSourceKind.APP_FILING, ObservationSourceKind.OPERATOR_MANUAL])
def test_figures_that_are_not_the_aeats_document_keep_the_edition_a_calculation_selects(
    filed: Filed,
    source: ObservationSourceKind,
    repository: CalculationObservationRepository,
    operation: PinnedAuthorityOperation,
) -> None:
    calculated = operation.revision_for_context(filed.modelo, filing_year=YEAR, period=filed.period)
    empty = RegistryModeloObservation(modelo=filed.modelo, filing_year=YEAR, period=filed.period, observations=())
    own = operation.filed_document_ref(filed.modelo, filing_year=YEAR, period=filed.period)

    with pytest.raises(RegistrySnapshotError, match="differs from the law-determined"):
        repository.prepare_observation_envelope(
            empty,
            source_kind=source,
            stamped_revision_id=own.revision_id,
            captured_at=datetime(YEAR + 1, 1, 30, tzinfo=UTC),
            operation=operation,
        )
    if filed.modelo == "390":
        kept = repository.prepare_observation_envelope(
            empty,
            source_kind=source,
            stamped_revision_id=calculated.id,
            captured_at=datetime(YEAR + 1, 1, 30, tzinfo=UTC),
            operation=operation,
        )
        assert kept.registry_snapshot_ref.selected_for is RevisionSelectionUse.OPERATION
        assert "stamped_for" not in kept.model_dump()
        assert not revision_carry_outcome(kept.registry_snapshot_ref, operation=operation).refused


def _row(read: FiledDeclaracionObservation, *, expediente_id: str | None = None, days_later: int = 0):
    return ExpedientesDeclaration(
        modelo=read.modelo,
        ejercicio=read.ejercicio,
        period=read.period,
        expediente_id=expediente_id or read.expediente_id,
        estado="ALTA",
        presented_at=read.presented_at.replace(day=read.presented_at.day + days_later),
    )


@EACH_RETURN
def test_a_return_counts_as_read_only_while_history_carries_its_figures(
    filed: Filed, repository: CalculationObservationRepository, operation: PinnedAuthorityOperation
) -> None:
    read = _read(filed, operation)

    def state(observation: FiledDeclaracionObservation) -> FiledHeldState:
        return filed_held_states(
            (_row(read),),
            held_observation=lambda _key: observation,
            stored_figures=repository.load_observation,
            operation=operation,
        )[read.expediente_id][0]

    # Read, and refused at the write door: the listing says so.
    assert state(read) is FiledHeldState.HELD_FIGURES_UNREAD
    repository.save(_envelope(read, repository, operation))
    assert state(read) is FiledHeldState.HELD_AND_READ
    # The same return as an earlier build kept it, read with another year's design.
    other_design = operation.reading_snapshot(filed.modelo, filing_year=YEAR, period=filed.period).snapshot_ref
    assert state(read.model_copy(update={"registry_snapshot_ref": other_design})) is FiledHeldState.HELD_FIGURES_UNREAD


@_CARRY
def test_of_two_standing_returns_the_later_one_is_in_use_and_neither_is_a_change_of_the_other(
    filed: Filed, repository: CalculationObservationRepository, operation: PinnedAuthorityOperation
) -> None:
    earlier = _read(filed, operation)
    figures = tuple(
        item.model_copy(update={"value": "700.02"}) if item.value == "700.01" else item for item in earlier.casillas
    )
    assert figures != earlier.casillas
    later = earlier.model_copy(
        update={
            "expediente_id": earlier.expediente_id[:-1] + "B",
            "presented_at": earlier.presented_at.replace(day=earlier.presented_at.day + 3),
            "casillas": figures,
        }
    )
    custody = {item.expediente_id: item for item in (earlier, later)}
    repository.save(_envelope(later, repository, operation))

    states = filed_held_states(
        (_row(earlier), _row(later)),
        held_observation=lambda key: custody[key[3]],
        stored_figures=repository.load_observation,
        operation=operation,
    )

    assert states == {
        earlier.expediente_id: (FiledHeldState.HELD_NOT_IN_USE, None),
        later.expediente_id: (FiledHeldState.HELD_AND_READ, None),
    }
    assert recapture_divergence_notices((earlier,), repository=repository, operation=operation) == ()
    changed = later.model_copy(update={"casillas": earlier.casillas})
    assert len(recapture_divergence_notices((changed,), repository=repository, operation=operation)) == 1
