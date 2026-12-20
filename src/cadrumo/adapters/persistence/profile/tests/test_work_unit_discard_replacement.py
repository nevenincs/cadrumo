"""A discarded declaration gives way to a new one for the same period, and stays readable for audit."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.modelo.action_errors import WorkUnitMutationRefusedError
from cadrumo.application.modelo.external_import_actions import ExternalFilingTarget, stage_external_filing_work_unit
from cadrumo.application.modelo.metadata_projection import ModeloWorkMetadataSnapshot
from cadrumo.application.modelo.work_addressing import ensure_modelo_work_unit_for_active_target
from cadrumo.application.modelo.work_lifecycle import (
    create_work_unit,
    discard_work_unit,
    list_work_units,
    rename_work_unit,
)
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.application.modelo.work_selection import ModeloWorkSelectorRequest, select_modelo_work_resolution
from cadrumo.core.period import Period
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.modelos.codes import ModeloCode
from cadrumo.domain.modelos.work_unit import WorkUnit, WorkUnitState

from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope, revision_selected_for
from .ready_profile_support import seed_ready_profile

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_T0 = datetime(_HORIZON, 6, 5, 9, 0, 0, tzinfo=UTC)
_PROFILE_ID = "13000000-0000-4000-8000-000000000231"
_MODELO = "130"
_PERIOD = Period.from_year_and_code(_HORIZON, "1T")
_REVISION_ID = revision_selected_for(_MODELO, _HORIZON, "1T").id


@dataclass(frozen=True)
class _Work:
    bucket_id: str
    ports: WorkLifecyclePorts
    operation: PinnedAuthorityOperation

    def create(self, *, hours: int) -> WorkUnit:
        return create_work_unit(
            bucket_id=self.bucket_id,
            modelo=_MODELO,
            filing_year=_PERIOD.filing_year,
            period=_PERIOD,
            revision_id=_REVISION_ID,
            ports=self.ports,
            clock=_T0 + timedelta(hours=hours),
            operation=self.operation,
        )

    def discard(self, unit: WorkUnit, *, hours: int) -> WorkUnit:
        return discard_work_unit(
            unit.work_unit_id, actor="operator", ports=self.ports, clock=_T0 + timedelta(hours=hours)
        )

    def unit_for_the_period(self) -> WorkUnit | None:
        return select_modelo_work_resolution(
            ModeloWorkSelectorRequest(
                bucket_id=self.bucket_id,
                modelo=ModeloCode(_MODELO),
                filing_year=_PERIOD.filing_year,
                period=_PERIOD,
            ),
            catalogue=self.ports.work_unit_repository.load(),
            bucket_id=self.bucket_id,
        ).work_unit


@pytest.fixture
def work(tmp_path: Path, operation: PinnedAuthorityOperation) -> Iterator[_Work]:
    """One isolated synthetic profile ready for a quarterly declaration."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_PROFILE_ID) as profile:
        seed_ready_profile(bucket_id=profile.bucket_id, at=_T0)
        yield _Work(
            bucket_id=profile.bucket_id,
            ports=WorkLifecyclePorts(
                work_unit_repository=WorkUnitCatalogueRepository(objects=profile.repository),
                bucket_event_repository=BucketEventHistoryRepository(),
            ),
            operation=operation,
        )


def test_creating_after_a_discard_opens_a_new_unit_that_names_the_discarded_one(work: _Work) -> None:
    """The period is open again, and both the record and its creation event say what was replaced."""
    first = work.create(hours=0)
    discarded = work.discard(first, hours=1)

    second = work.create(hours=2)

    assert first.replaces_work_unit_id is None
    assert second.state is WorkUnitState.BORRADOR
    assert second.work_unit_id != first.work_unit_id
    assert second.replaces_work_unit_id == first.work_unit_id
    assert work.ports.work_unit_repository.load().get(first.work_unit_id) == discarded

    created = {
        event.object_id: event.payload
        for event in work.ports.bucket_event_repository.load().events.values()
        if event.event_type is BucketEventType.MODELO_WORK_UNIT_CREATED
    }
    assert created[second.work_unit_id]["replaces_work_unit_id"] == first.work_unit_id
    assert "replaces_work_unit_id" not in created[first.work_unit_id]


def test_creating_again_while_a_unit_is_in_use_returns_it(work: _Work) -> None:
    """Creation stays idempotent for the first unit of a period and for a replacement."""
    first = work.create(hours=0)
    assert work.create(hours=1) == first

    work.discard(first, hours=2)
    second = work.create(hours=3)
    assert work.create(hours=4) == second


def test_each_discard_and_create_adds_one_link_to_the_chain(work: _Work) -> None:
    """Repeated replacement never reuses an identity, and each unit names the one just before it."""
    chain = [work.create(hours=0)]
    for step in range(1, 4):
        work.discard(chain[-1], hours=2 * step)
        chain.append(work.create(hours=2 * step + 1))

    assert len({unit.work_unit_id for unit in chain}) == len(chain)
    assert [unit.replaces_work_unit_id for unit in chain] == [None, *(unit.work_unit_id for unit in chain[:-1])]

    kept = list_work_units(bucket_id=work.bucket_id, include_discarded=True, ports=work.ports)
    assert {unit.work_unit_id for unit in kept} == {unit.work_unit_id for unit in chain}
    assert list_work_units(bucket_id=work.bucket_id, ports=work.ports) == (chain[-1],)


def test_the_unit_for_a_period_is_the_one_in_use(work: _Work) -> None:
    """A period resolves to its live unit; with none in use, to the one discarded last."""
    first = work.create(hours=0)
    assert work.unit_for_the_period() == first

    work.discard(first, hours=1)
    second = work.create(hours=2)
    assert work.unit_for_the_period() == second

    discarded_second = work.discard(second, hours=3)
    assert work.unit_for_the_period() == discarded_second


def test_resuming_a_period_after_a_discard_creates_the_replacement_once(work: _Work) -> None:
    """The operator's create verb opens the replacement, then resumes it."""

    def ensure() -> tuple[WorkUnit, bool]:
        ensured = ensure_modelo_work_unit_for_active_target(
            bucket_id=work.bucket_id,
            modelo=_MODELO,
            filing_year=_PERIOD.filing_year,
            period=_PERIOD,
            registry_revision_id=None,
            catalogue=work.ports.work_unit_repository.load(),
            ports=work.ports,
            operation=work.operation,
        )
        return ensured.work_unit, ensured.reused

    first = work.create(hours=0)
    work.discard(first, hours=1)

    replacement, reused = ensure()
    assert replacement.replaces_work_unit_id == first.work_unit_id
    assert reused is False
    assert ensure() == (replacement, True)


def test_an_imported_filing_opens_a_replacement_for_a_discarded_period(work: _Work) -> None:
    """Evidence of an already filed return is not stranded by an earlier discard."""
    first = work.create(hours=0)
    work.discard(first, hours=1)

    staged = stage_external_filing_work_unit(
        ExternalFilingTarget(_MODELO, _PERIOD.filing_year, _PERIOD),
        bucket_id=work.bucket_id,
        repository=work.ports.work_unit_repository,
        operation=work.operation,
        clock=_T0 + timedelta(hours=2),
    )

    assert staged is not None
    assert staged.work_unit.replaces_work_unit_id == first.work_unit_id
    assert staged.catalogue.get(staged.work_unit.work_unit_id) == staged.work_unit


def test_the_replacement_survives_the_operation_projection(work: _Work) -> None:
    """The result the frontends receive keeps the link and still proves the unit's identity."""
    work.discard(work.create(hours=0), hours=1)
    second = work.create(hours=2)

    snapshot = ModeloWorkMetadataSnapshot.from_work_unit(second)

    assert snapshot.replaces_work_unit_id == second.replaces_work_unit_id
    assert snapshot.to_work_unit() == second


def test_changing_a_discarded_unit_names_the_creation_of_its_replacement(work: _Work) -> None:
    """The discarded unit stays unchanged, and the refusal carries the way on for its period."""
    first = work.create(hours=0)
    work.discard(first, hours=1)

    with pytest.raises(WorkUnitMutationRefusedError) as raised:
        rename_work_unit(first.work_unit_id, "otra", actor="operator", ports=work.ports, clock=_T0 + timedelta(hours=2))

    verdict = raised.value.terminal_precondition_verdict
    assert verdict is not None
    assert verdict.action is not None
    assert verdict.action.action_id == "operator.modelo.work.create"
    assert {item.argument_name: item.value for item in verdict.argument_bindings} == {
        "modelo": _MODELO,
        "year": _PERIOD.filing_year,
        "period": _PERIOD.registry_token,
    }
