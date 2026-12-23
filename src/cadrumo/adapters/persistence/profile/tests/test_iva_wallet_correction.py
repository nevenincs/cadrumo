"""Real-behavior tests for the guarded IVA wallet correction path.

``iva-wallet seed`` is one-shot — it refuses to overwrite an existing record —
so a wrong opening compensation balance is otherwise unrecoverable.
``correct_iva_compensation_period_for_bucket`` is the deliberate correction
path. It delegates the write to the single-writer
``correct_iva_compensation_period`` primitive (no parallel write), emits a
``MODELO_IVA_WALLET_CORRECTED`` audit event carrying the operator reason, and
**guards the filed basis**: it refuses when a sealed (already-filed) Modelo 303
revision at or after the seeded period has consumed the seeded compensation —
the same filed-immutability risk the ledger restore guard enforces.

These tests drive the production persistence path end to end on a real isolated
bucket: a real encrypted IVA-history capability write, a real profile with
``identity.tax_id``, and a real sealed ``CalculationRevision`` in the work-unit /
revision catalogues.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.calculation_observations import (
    CalculationObservationRepository,
    IvaWalletDecisionRepository,
)
from cadrumo.adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.tests.profile_registration import register_minimal_profile
from cadrumo.adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import open_test_profile_session
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root
from cadrumo.application.calculations.observations_repository import CalculationObservationPorts
from cadrumo.application.calculations.tests.filing_evidence import general_m303_filing_evidence
from cadrumo.application.modelo.iva_wallet_seed import (
    ModeloIvaWalletCorrectionNoRecordError,
    ModeloIvaWalletCorrectionSealedError,
    correct_iva_compensation_period_for_bucket,
    seed_iva_compensation_period_for_bucket,
)
from cadrumo.application.modelo.iva_wallet_seed_ports import ModeloIvaWalletSeedPorts
from cadrumo.application.modelo.iva_wallet_values import taxpayer_nif_for_bucket
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.period import Period
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.schema_references import RegistrySnapshotRef
from cadrumo.domain.calculations.registry.tests.registry_observations import registry_grounded_observations
from cadrumo.domain.modelos.calculation_repository import upsert_calculation_revision
from cadrumo.domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from cadrumo.domain.modelos.codes import ModeloCode
from cadrumo.domain.modelos.repository import upsert_work_unit
from cadrumo.domain.modelos.work_unit import WorkUnit, derive_work_unit_id

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BUCKET_ID = "00000000-0000-4000-8000-000000000303"
_BUCKET_LABEL = "operator"
_SEED_YEAR = 2024
_SEED_PERIOD = "4T"
_SEED_FILING_PERIOD = Period.from_year_and_code(_SEED_YEAR, _SEED_PERIOD)


_M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA: CasillaId = validated_casilla_id(
    "iva.compensacion-pendiente-periodos-anteriores"
)


@pytest.fixture(autouse=True)
def _runtime(tmp_path: Path) -> Iterator[None]:
    with (
        isolated_profile_storage_root(tmp_path=tmp_path),
        open_test_profile_session(_BUCKET_ID),
    ):
        # Seeded through a detached WorkflowState, never a repository read:
        # the capsule publishes by an atomic no-replace rename onto
        # ``buckets/<profile-id>``, which a workflow-state repository
        # construction would otherwise materialise first and collide with.
        register_minimal_profile(
            profile_id=_BUCKET_ID,
            display_name=_BUCKET_LABEL,
        )
        yield


def _taxpayer_nif() -> str:
    with bundled_indexed_authority().operation() as operation:
        nif = taxpayer_nif_for_bucket(_BUCKET_ID, operation=operation)
    assert nif is not None
    return nif


def _seed_ports() -> ModeloIvaWalletSeedPorts:
    """Bind the IVA-wallet ports locally to this adapter test's secure store."""
    objects = secure_object_repository_for_bucket(_BUCKET_ID)
    with bundled_indexed_authority().operation() as operation:
        return ModeloIvaWalletSeedPorts(
            work_unit_repository=WorkUnitCatalogueRepository(
                bucket_id=_BUCKET_ID,
                objects=objects,
            ),
            calculation_repository=CalculationRevisionCatalogueRepository(
                bucket_id=_BUCKET_ID,
                objects=objects,
            ),
            bucket_event_repository=BucketEventHistoryRepository(objects=objects),
            calculation_observation_ports=CalculationObservationPorts(
                observation_repository=CalculationObservationRepository(objects=objects),
                iva_wallet_decision_repository=IvaWalletDecisionRepository(objects=objects, operation=operation),
            ),
            iva_compensation_history_repository=IvaCompensationHistoryRepository(objects=objects),
        )


def _history_repository():
    """Expose the composed history capability without importing its adapter."""
    return _seed_ports().iva_compensation_history_repository


def _seed(amount: Decimal, *, operation: PinnedAuthorityOperation) -> None:
    seed_iva_compensation_period_for_bucket(
        bucket_id=_BUCKET_ID,
        period=_SEED_FILING_PERIOD,
        amount=amount,
        ports=_seed_ports(),
        operation=operation,
    )


def _persist_sealed_303(
    *, filing_year: int, period: str, state: CalculationRevisionState, operation: PinnedAuthorityOperation
) -> None:
    from datetime import UTC, datetime

    when = datetime(2026, 1, 2, tzinfo=UTC)
    typed_period = Period.from_year_and_code(filing_year, period)
    work_unit_revision_marker = f"sealed-{filing_year}-{period.lower()}"
    work_unit_id = derive_work_unit_id(
        bucket_id=_BUCKET_ID,
        modelo="303",
        filing_year=filing_year,
        period=typed_period,
        revision_id=work_unit_revision_marker,
    )
    casilla_values: dict[CasillaId, Decimal] = {_M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA: Decimal("1000.00")}
    filing_instance_evidence = general_m303_filing_evidence(
        typed_period,
        reference="test:iva-wallet-correction",
        operation=operation,
    )
    revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit_id,
        input_values_by_casilla_id={},
        binding_overrides={},
        casilla_values=casilla_values,
        filing_instance_evidence=filing_instance_evidence,
        source_provenance=(),
    )
    work_unit = WorkUnit(
        work_unit_id=work_unit_id,
        bucket_id=_BUCKET_ID,
        modelo=ModeloCode("303"),
        filing_year=filing_year,
        period=typed_period,
        revision_id=work_unit_revision_marker,
        name=f"303-{filing_year}-{period}",
        created_at=when,
        updated_at=when,
    )
    audit_metadata: dict[str, object] = {}
    if state in {
        CalculationRevisionState.VERIFICADO_COMPLETO,
        CalculationRevisionState.PRESENTADO,
        CalculationRevisionState.PRESENTADO_SUPERSEDIDO,
    }:
        audit_metadata["verified_at"] = when
        audit_metadata["verified_by"] = "tester"
    if state in {CalculationRevisionState.PRESENTADO, CalculationRevisionState.PRESENTADO_SUPERSEDIDO}:
        audit_metadata["filed_at"] = when
        audit_metadata["filed_by"] = "tester"
    if state is CalculationRevisionState.PRESENTADO_SUPERSEDIDO:
        audit_metadata["superseded_at"] = when
    revision_fields: dict[str, object] = {
        "calculation_revision_id": revision_id,
        "work_unit_id": work_unit_id,
        "registry_snapshot_ref": RegistrySnapshotRef(
            modelo=work_unit.modelo,
            revision_id=work_unit.revision_id,
            modelo_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
        ),
        "state": state,
        "input_values_by_casilla_id": {},
        "binding_overrides": {},
        "casilla_values": casilla_values,
        "observations": registry_grounded_observations(
            modelo="303",
            filing_year=filing_year,
            period=typed_period.registry_token,
            casilla_values=casilla_values,
        ),
        "created_at": when,
        "updated_at": when,
        "filing_instance_evidence": filing_instance_evidence,
        "source_provenance": (),
        **audit_metadata,
    }
    # model_validate (not **splat) so the dict[str, object] audit_metadata does
    # not redden the type checker on every field; validators run identically.
    revision = CalculationRevision.model_validate(revision_fields)
    wu_repo = WorkUnitCatalogueRepository()
    wu_repo.save(upsert_work_unit(wu_repo.load(), work_unit))
    rev_repo = CalculationRevisionCatalogueRepository()
    rev_repo.save(
        upsert_calculation_revision(rev_repo.load(operation=operation), revision, authority=operation),
        operation=operation,
    )


def test_correction_overwrites_balance_and_emits_audit_event(*, operation: PinnedAuthorityOperation) -> None:
    """Correcting a seeded period changes the stored balance and emits the audit event."""
    _seed(Decimal("500.00"), operation=operation)

    state = correct_iva_compensation_period_for_bucket(
        bucket_id=_BUCKET_ID,
        period=_SEED_FILING_PERIOD,
        amount=Decimal("1200.50"),
        reason="typo in opening balance",
        ports=_seed_ports(),
        operation=operation,
    )

    assert state.available_end_amount == Decimal("1200.50")
    persisted = _history_repository().load_period(
        Period.from_year_and_code(_SEED_YEAR, _SEED_PERIOD), operation=operation
    )
    assert persisted is not None
    assert persisted.available_end_amount == Decimal("1200.50")
    assert persisted.taxpayer_nif == _taxpayer_nif()

    catalogue = BucketEventHistoryRepository().load()
    corrected = [
        event for event in catalogue.events.values() if event.event_type is BucketEventType.MODELO_IVA_WALLET_CORRECTED
    ]
    assert len(corrected) == 1
    payload = dict(corrected[0].payload)
    assert payload["reason"] == "typo in opening balance"
    assert payload["previous_amount"] == "500.00"
    assert payload["new_amount"] == "1200.50"
    assert payload["filing_year"] == str(_SEED_YEAR)
    assert payload["period"] == _SEED_PERIOD


def test_correction_refuses_when_no_record_exists(*, operation: PinnedAuthorityOperation) -> None:
    """Correcting a period with no seeded record refuses (seed first)."""
    with pytest.raises(ModeloIvaWalletCorrectionNoRecordError):
        correct_iva_compensation_period_for_bucket(
            bucket_id=_BUCKET_ID,
            period=_SEED_FILING_PERIOD,
            amount=Decimal("100.00"),
            reason="no record yet",
            ports=_seed_ports(),
            operation=operation,
        )


@pytest.mark.parametrize(
    "sealed_state",
    [
        CalculationRevisionState.VERIFICADO_COMPLETO,
        CalculationRevisionState.PRESENTADO,
        CalculationRevisionState.PRESENTADO_SUPERSEDIDO,
    ],
)
def test_correction_refused_when_sealed_303_consumed_the_seed(
    sealed_state: CalculationRevisionState, *, operation: PinnedAuthorityOperation
) -> None:
    """A sealed Modelo 303 at or after the seeded period blocks the correction.

    The seed for (2024, 4T) feeds the carry-forward of every later Modelo 303
    period. A sealed revision for a 2025 1T Modelo 303 has consumed that basis,
    so correcting the 2024 4T seed would silently change an already-filed
    return — refused, with the offending revision named.
    """
    _seed(Decimal("500.00"), operation=operation)
    _persist_sealed_303(filing_year=2025, period="1T", state=sealed_state, operation=operation)

    with pytest.raises(ModeloIvaWalletCorrectionSealedError) as excinfo:
        correct_iva_compensation_period_for_bucket(
            bucket_id=_BUCKET_ID,
            period=_SEED_FILING_PERIOD,
            amount=Decimal("1200.50"),
            reason="should be blocked",
            ports=_seed_ports(),
            operation=operation,
        )

    context = excinfo.value.context or {}
    assert context["blocking_filing_year"] == 2025
    assert context["blocking_period"] == "1T"
    # The stored balance is unchanged: the guard fired before any write.
    persisted = _history_repository().load_period(
        Period.from_year_and_code(_SEED_YEAR, _SEED_PERIOD), operation=operation
    )
    assert persisted is not None
    assert persisted.available_end_amount == Decimal("500.00")
    # No audit event was emitted for the refused correction.
    catalogue = BucketEventHistoryRepository().load()
    corrected = [
        event for event in catalogue.events.values() if event.event_type is BucketEventType.MODELO_IVA_WALLET_CORRECTED
    ]
    assert corrected == []


def test_correction_refused_when_same_period_sealed_303_consumed_the_seed(
    *, operation: PinnedAuthorityOperation
) -> None:
    """A sealed filing for the seeded 4T itself freezes the opening balance."""
    _seed(Decimal("500.00"), operation=operation)
    _persist_sealed_303(
        filing_year=_SEED_YEAR,
        period=_SEED_PERIOD,
        state=CalculationRevisionState.PRESENTADO,
        operation=operation,
    )

    with pytest.raises(ModeloIvaWalletCorrectionSealedError) as excinfo:
        correct_iva_compensation_period_for_bucket(
            bucket_id=_BUCKET_ID,
            period=_SEED_FILING_PERIOD,
            amount=Decimal("1200.50"),
            reason="same filing already consumed the basis",
            ports=_seed_ports(),
            operation=operation,
        )

    assert (excinfo.value.context or {})["blocking_period"] == _SEED_PERIOD
    persisted = _history_repository().load_period(_SEED_FILING_PERIOD, operation=operation)
    assert persisted is not None
    assert persisted.available_end_amount == Decimal("500.00")


def test_correction_allowed_when_only_a_draft_303_exists(*, operation: PinnedAuthorityOperation) -> None:
    """A non-sealed (BORRADOR) Modelo 303 does not block the correction.

    Anti-tautology counterpart to the sealed-guard test: a draft revision has
    not been filed, so it has not consumed the seeded basis and the correction
    proceeds. If the guard fired on a draft it would over-block legitimate
    corrections.
    """
    _seed(Decimal("500.00"), operation=operation)
    _persist_sealed_303(filing_year=2025, period="1T", state=CalculationRevisionState.BORRADOR, operation=operation)

    state = correct_iva_compensation_period_for_bucket(
        bucket_id=_BUCKET_ID,
        period=_SEED_FILING_PERIOD,
        amount=Decimal("1200.50"),
        reason="draft does not block",
        ports=_seed_ports(),
        operation=operation,
    )

    assert state.available_end_amount == Decimal("1200.50")


def test_corrected_seed_refreshes_previously_accepted_zero(*, operation: PinnedAuthorityOperation) -> None:
    from cadrumo.application.modelo.iva_wallet_gate import resolve_iva_compensation_decision_for_calculation

    _seed(Decimal("0"), operation=operation)
    _persist_sealed_303(filing_year=2025, period="1T", state=CalculationRevisionState.BORRADOR, operation=operation)
    ports = _seed_ports()
    unit = next(iter(ports.work_unit_repository.load().work_units.values()))
    snapshot = operation.snapshot("303", filing_year=2025, period="1T")
    taxpayer = taxpayer_nif_for_bucket(_BUCKET_ID, operation=operation)
    assert taxpayer is not None

    def resolve():
        return resolve_iva_compensation_decision_for_calculation(
            unit,
            snapshot=snapshot,
            operation=operation,
            supplied_decision=None,
            repository=ports.calculation_observation_ports.iva_wallet_decision_repository,
            observation_repository=ports.calculation_observation_ports.observation_repository,
            history_repository=ports.iva_compensation_history_repository,
            binding_values=None,
            backend_binding_values=None,
            casilla_inputs=None,
            backend_casilla_inputs=None,
            profile_values={"identity.tax_id": taxpayer},
        )

    original = resolve()
    assert original is not None and original.selected_amount == Decimal("0") and not original.blocked
    correct_iva_compensation_period_for_bucket(
        bucket_id=_BUCKET_ID,
        period=_SEED_FILING_PERIOD,
        amount=Decimal("125"),
        reason="correct opening balance",
        ports=ports,
        operation=operation,
    )
    updated = resolve()
    assert updated is not None and not updated.blocked
    assert updated.selected_amount == Decimal("125")
    assert updated.local_recurrence_amount == Decimal("125")
