"""What reconciling an AEAT register entry reads of the calculation-revision catalogue.

A profile holds revisions of several work units, each unit's rendered from its
own stored rendering body, and an AEAT-confirmed chain entry for some units.
Reconciling the register entry a chain entry already records compares AEAT's
content with the one revision that entry was filed from: only that revision is
decoded and only the rendering row it refers to is read, so a second entry of
the same run reads no more of the catalogue than its own revision. A stored
revision that no longer validates refuses the reconciliation that compares it
and no other.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from cadrumo.adapters.persistence.profile.justificante import JustificanteRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.tests.calculation_catalogue_tamper_support import (
    rewrite_stored_revision_catalogue,
)
from cadrumo.adapters.persistence.profile.tests.ready_profile_support import seed_ready_profile
from cadrumo.adapters.persistence.storage.secure_object_namespaces import (
    MODELO_CALCULATION_RENDERING_SNAPSHOT_NAMESPACE,
)
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from cadrumo.application.modelo.calculation_helpers import external_filing_observations
from cadrumo.application.modelo.external_import_actions import build_external_filing_record
from cadrumo.application.modelo.filing_chain_reconciliation import (
    AeatRegisterEntry,
    FilingReconciliationOutcome,
    FilingReconciliationPorts,
    FilingReconciliationResult,
    reconcile_aeat_register_entry,
)
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.modelos.calculation_repository import CalculationRevisionPersistenceError
from cadrumo.domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionCatalogue,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from cadrumo.domain.modelos.calculation_revision_rendering import CalculationRenderingSnapshot
from cadrumo.domain.modelos.filing_record import (
    AeatRegisterRef,
    ExternalEvidenceKind,
    FilingDeclarationKind,
    ModeloRecordCatalogue,
    derive_filing_record_id,
)
from cadrumo.domain.modelos.filing_repository import upsert_filing_record
from cadrumo.domain.modelos.tests.work_unit_catalogue_support import build_work_unit_catalogue
from cadrumo.domain.modelos.work_unit import WorkUnit, derive_work_unit_id

from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET_ID = "13000000-0000-4000-8000-0000000000c2"
_TAX_ID = "X0001500M"
_MODELO = "130"
_PER_UNIT = 3
_QUARTERS = ("1T", "2T", "3T", "4T")
_AMOUNT = Decimal("1500.00")
_C01: CasillaId = validated_casilla_id("01")
_ACTOR = "aeat-filed-history"


def _year() -> int:
    return filing_year_envelope().horizon


def _at(minutes: int = 0) -> datetime:
    return datetime(_year(), 4, 2, 9, 0, tzinfo=UTC) + timedelta(minutes=minutes)


@dataclass(frozen=True, slots=True)
class _Seeded:
    profile: TestRuntimeProfile
    units: tuple[WorkUnit, ...]
    filed: dict[str, CalculationRevision]
    """The revision each unit's confirmed chain entry was filed from, by work unit."""

    def ports(self) -> FilingReconciliationPorts:
        objects = self.profile.repository
        return FilingReconciliationPorts(
            filing_repository=ModeloRecordCatalogueRepository(objects=objects),
            calculation_repository=CalculationRevisionCatalogueRepository(objects=objects),
            work_lifecycle=WorkLifecyclePorts(
                work_unit_repository=WorkUnitCatalogueRepository(objects=objects),
                bucket_event_repository=BucketEventHistoryRepository(objects=objects),
            ),
            observation_repository=CalculationObservationRepository(),
            justificante_repository=JustificanteRepository(),
        )


@dataclass(slots=True)
class _Reads:
    """The stored revisions decoded, by key, and the rendering rows read, by digest."""

    revisions: Counter[str] = field(default_factory=Counter)
    rendering_rows: Counter[str] = field(default_factory=Counter)


def _expediente(unit: WorkUnit) -> str:
    return f"EXP-{unit.period.code}"


def _unit(operation: PinnedAuthorityOperation, period: Period) -> tuple[WorkUnit, CalculationRenderingSnapshot]:
    snapshot = operation.snapshot(
        _MODELO, filing_year=period.filing_year, period=period.code, grade=RegistryAuthorityGrade.CALCULATION
    )
    rendering = CalculationRenderingSnapshot.capture(snapshot, authority_generation=operation.pin().logical_generation)
    revision_id = snapshot.snapshot_ref.revision_id
    unit = WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=_BUCKET_ID, modelo=_MODELO, filing_year=period.filing_year, period=period, revision_id=revision_id
        ),
        bucket_id=_BUCKET_ID,
        modelo=_MODELO,
        filing_year=period.filing_year,
        period=period,
        revision_id=revision_id,
        name=f"{_MODELO}-{period.code}",
        created_at=_at(),
        updated_at=_at(),
    )
    return unit, rendering


def _revision(
    unit: WorkUnit, rendering: CalculationRenderingSnapshot, operation: PinnedAuthorityOperation, *, index: int
) -> CalculationRevision:
    """One presented revision of ``unit``, the first of each unit stating AEAT's amount."""
    amount = _AMOUNT + index
    inputs = {_C01: str(amount)}
    outputs = {_C01: amount}
    snapshot = operation.snapshot(
        _MODELO, filing_year=unit.filing_year, period=unit.period.code, grade=RegistryAuthorityGrade.CALCULATION
    )
    revision_id = derive_calculation_revision_id(
        work_unit_id=unit.work_unit_id,
        input_values_by_casilla_id=inputs,
        binding_overrides={},
        casilla_values=outputs,
        source_transaction_ids=(),
        filing_instance_evidence=None,
        source_provenance=(),
        rendering_snapshot=rendering,
    )
    return CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id=unit.work_unit_id,
        registry_snapshot_ref=snapshot.snapshot_ref,
        state=CalculationRevisionState.BORRADOR,
        input_values_by_casilla_id=inputs,
        casilla_values=outputs,
        observations=external_filing_observations(casilla_values=outputs, snapshot=snapshot),
        filing_instance_evidence=None,
        rendering_snapshot=rendering,
        created_at=_at(index),
        updated_at=_at(index),
        source_provenance=(),
    )


@pytest.fixture
def seeded(tmp_path: Path, operation: PinnedAuthorityOperation) -> Iterator[_Seeded]:
    """Several units of revisions over their own rendering bodies, each unit's first revision filed and confirmed."""
    units: list[WorkUnit] = []
    revisions: dict[str, CalculationRevision] = {}
    filed: dict[str, CalculationRevision] = {}
    for code in _QUARTERS:
        unit, rendering = _unit(operation, Period.from_year_and_code(_year(), code))
        units.append(unit)
        for index in range(_PER_UNIT):
            revision = _revision(unit, rendering, operation, index=index)
            revisions[revision.calculation_revision_id] = revision
            filed.setdefault(unit.work_unit_id, revision)
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        seed_ready_profile(bucket_id=_BUCKET_ID, at=_at())
        objects = profile.repository
        WorkUnitCatalogueRepository(objects=objects).save(build_work_unit_catalogue(tuple(units)))
        CalculationRevisionCatalogueRepository(objects=objects).save(
            CalculationRevisionCatalogue(revisions=revisions), operation=operation
        )
        chain = ModeloRecordCatalogue()
        for unit in units:
            revision = filed[unit.work_unit_id]
            chain = upsert_filing_record(
                chain,
                build_external_filing_record(
                    filing_record_id=derive_filing_record_id(
                        work_unit_id=unit.work_unit_id,
                        calculation_revision_id=revision.calculation_revision_id,
                        filed_by=_ACTOR,
                    ),
                    work_unit=unit,
                    calculation_revision_id=revision.calculation_revision_id,
                    filed_at=_at(30),
                    filed_by=_ACTOR,
                    evidence_kind=ExternalEvidenceKind.AEAT_CSV_REGISTER,
                    evidence_reference_id=_expediente(unit),
                    declaration_kind=FilingDeclarationKind.ORIGINAL,
                    aeat_register=AeatRegisterRef(expediente_id=_expediente(unit), presented_at=_at(20)),
                    operation=operation,
                ),
            )
        ModeloRecordCatalogueRepository(objects=objects).save(chain, operation=operation)
        yield _Seeded(profile=profile, units=tuple(units), filed=filed)


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> _Reads:
    """Record each stored revision the repository decodes and each rendering row it reads, doing both as before."""
    seen = _Reads()
    validate = CalculationRevisionCatalogueRepository._validated_catalogue
    load_many_current = SecureObjectRepository.load_many_current

    def validating(self: CalculationRevisionCatalogueRepository, payload: bytes, **arguments: Any) -> Any:
        seen.revisions.update(json.loads(payload)["payload"]["revisions"].keys())
        return validate(self, payload, **arguments)

    def loading_many(self: SecureObjectRepository, namespace: str, object_keys: Any, **arguments: Any) -> Any:
        keys = tuple(object_keys)
        if namespace == MODELO_CALCULATION_RENDERING_SNAPSHOT_NAMESPACE.namespace:
            seen.rendering_rows.update(keys)
        return load_many_current(self, namespace, keys, **arguments)

    monkeypatch.setattr(CalculationRevisionCatalogueRepository, "_validated_catalogue", validating)
    monkeypatch.setattr(SecureObjectRepository, "load_many_current", loading_many)
    return seen


def _entry(unit: WorkUnit) -> AeatRegisterEntry:
    return AeatRegisterEntry(
        bucket_id=_BUCKET_ID,
        modelo=_MODELO,
        filing_year=unit.filing_year,
        period=unit.period,
        register=AeatRegisterRef(expediente_id=_expediente(unit), presented_at=_at(20)),
        evidence_kind=ExternalEvidenceKind.AEAT_CSV_REGISTER,
        tax_id=_TAX_ID,
        casilla_values={_C01: _AMOUNT},
    )


def _reconcile(
    ports: FilingReconciliationPorts, operation: PinnedAuthorityOperation, unit: WorkUnit
) -> FilingReconciliationResult:
    return reconcile_aeat_register_entry(_entry(unit), ports=ports, operation=operation, actor=_ACTOR, clock=_at(60))


def _rendering_digest(revision: CalculationRevision) -> str:
    assert revision.rendering_snapshot is not None
    return revision.rendering_snapshot.rendering_digest


def _break_revision(seeded: _Seeded, key: str) -> None:
    """Store ``key``'s revision again with a state no revision has."""

    def break_it(envelope: dict[str, Any]) -> None:
        envelope["payload"]["revisions"][key]["state"] = "not_a_calculation_state"

    rewrite_stored_revision_catalogue(seeded.profile.repository, break_it)


def test_each_entry_reads_only_the_revision_it_compares_and_its_rendering_row(
    seeded: _Seeded, operation: PinnedAuthorityOperation, reads: _Reads
) -> None:
    first_unit, second_unit = seeded.units[:2]
    first, second = seeded.filed[first_unit.work_unit_id], seeded.filed[second_unit.work_unit_id]
    ports = seeded.ports()

    first_result = _reconcile(ports, operation, first_unit)
    after_first = (Counter(reads.revisions), Counter(reads.rendering_rows))
    second_result = _reconcile(ports, operation, second_unit)

    assert len({_rendering_digest(revision) for revision in seeded.filed.values()}) == len(seeded.units)
    assert first_result.outcome is FilingReconciliationOutcome.ALREADY_RECORDED
    assert second_result.outcome is FilingReconciliationOutcome.ALREADY_RECORDED
    assert after_first == (
        Counter({first.calculation_revision_id: 1}),
        Counter({_rendering_digest(first): 1}),
    )
    assert reads.revisions == Counter({first.calculation_revision_id: 1, second.calculation_revision_id: 1})
    assert reads.rendering_rows == Counter({_rendering_digest(first): 1, _rendering_digest(second): 1})


def test_a_revision_that_no_longer_validates_does_not_refuse_an_entry_that_does_not_compare_it(
    seeded: _Seeded, operation: PinnedAuthorityOperation
) -> None:
    compared_unit, other_unit = seeded.units[:2]
    _break_revision(seeded, seeded.filed[other_unit.work_unit_id].calculation_revision_id)

    result = _reconcile(seeded.ports(), operation, compared_unit)

    assert result.outcome is FilingReconciliationOutcome.ALREADY_RECORDED
    assert result.differing_casilla_ids == ()


def test_a_revision_that_no_longer_validates_refuses_the_entry_that_compares_it(
    seeded: _Seeded, operation: PinnedAuthorityOperation
) -> None:
    unit = seeded.units[0]
    broken = seeded.filed[unit.work_unit_id]
    _break_revision(seeded, broken.calculation_revision_id)

    with pytest.raises(CalculationRevisionPersistenceError) as refused:
        _reconcile(seeded.ports(), operation, unit)

    assert refused.value.context == {
        "reason": "invalid_payload",
        "work_unit_id": unit.work_unit_id,
        "calculation_revision_id": broken.calculation_revision_id,
    }
