"""Backend wallet capture persistence and reconciliation tests."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.outbound.aeat.sede.iva_compensation_wallet_parsing import parse_iva_compensation_wallet_html
from cadrumo.adapters.outbound.aeat.sede.observation_store import FiledDeclaracionObservationStore
from cadrumo.adapters.persistence.profile.calculation_observations import (
    CalculationObservationRepository,
    IvaWalletDecisionRepository,
)
from cadrumo.adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import (
    dev_test_database_password,
    isolated_runtime_profile,
    read_db_at_rest_bytes,
)
from cadrumo.application.calculations.observations_repository import iva_wallet_decision_key
from cadrumo.application.live.iva_remote_state import list_iva_compensation_history
from cadrumo.application.live.iva_remote_state_ports import IvaRemoteStatePort
from cadrumo.core.external_constants import load_external_constants
from cadrumo.core.iva_compensation_provenance import IvaCompensationStateProvenance
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo.domain.calculations.registry.schema_references import RegistrySnapshotRef
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.iva_compensation.carry_forward import IvaCompensationPeriodState
from cadrumo.domain.iva_compensation.reconciliation import (
    IvaCompensationAuthoritySource,
    IvaCompensationDecisionReason,
    IvaCompensationReconciliationDecision,
)
from cadrumo.entrypoints.live_state_composition import compose_live_state, persist_and_reconcile_iva_compensation_wallet
from dev.registry.compiler.authority import compiled_bundled_authority

FILING_YEAR = filing_year_envelope().horizon
PRIOR_YEAR = FILING_YEAR - 1
FLOOR_YEAR = filing_year_envelope().floor
MIDDLE_YEAR = FLOOR_YEAR + 2

_EXTERNAL = load_external_constants()
WALLET_URL = f"{_EXTERNAL.aeat.domains.sede}{_EXTERNAL.aeat.sede_paths.iva_compensation_wallet}"

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

#: A checksum-valid synthetic NIF. This value reaches
#: ``IvaCompensationPeriodState.taxpayer_nif``, which is a ``SubjectTaxId``,
#: so a placeholder label is refused at the boundary.
_TAXPAYER_REF = "12345678Z"
_CAPTURED_AT = datetime(FILING_YEAR, 5, 20, 10, 30, 0, tzinfo=UTC)
_SESSION_BUCKET_ID = "38383838-3838-4383-8383-383838383838"
_OTHER_SESSION_BUCKET_ID = "39393939-3939-4393-8393-393939393939"


def _remote_state_port(output_root: Path, *, operation: PinnedAuthorityOperation) -> IvaRemoteStatePort:
    """Compose the history reader against the active test bucket."""
    return compose_live_state(
        output_root=output_root,
        bucket_id=_SESSION_BUCKET_ID,
        operation=operation,
    ).iva_remote_state_port


def _snapshot_ref(filing_year: int, period: str) -> RegistrySnapshotRef:
    return compiled_bundled_authority().snapshot("303", filing_year=filing_year, period=period).snapshot_ref


def _wallet_html(*, total: str, rows: str, target_year: int, target_period: str) -> str:
    return f"""
    <html><body>
      <h1>Cartera de cuotas de IVA a compensar</h1>
      <ul>
        <li><strong>Ejercicio:</strong><span>{target_year}</span></li>
        <li><strong>Período:</strong><span>{target_period}</span></li>
      </ul>
      <ul>
        <li><strong>Cuotas a compensar pendientes de períodos anteriores:</strong>
          <span>{total}</span></li>
      </ul>
      <table id="tablaResultados">
        <thead>
          <tr>
            <th>Ejercicio</th><th>Período</th><th>Cuota Disponible</th>
          </tr>
        </thead>
        <tbody>
          {rows}
        </tbody>
      </table>
    </body></html>
    """


@contextmanager
def _secure_backend(tmp_path: Path):
    """Bind an isolated encrypted profile and the authority scope its records need.

    A persisted IVA compensation row carries a Spanish tax identifier, which is
    validated against the registry authority rather than a Python pattern, so
    the scope belongs to every test that writes one.
    """
    with (
        bundled_indexed_authority().operation() as pinned,
        validating_governed_facts(pinned),
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_SESSION_BUCKET_ID) as profile,
    ):
        yield profile.paths.database_file


def test_wallet_capture_backend_persists_reloads_reconciles_and_hides_storage_identity(tmp_path: Path) -> None:
    with _secure_backend(tmp_path) as db_path:
        observation_repo = CalculationObservationRepository()
        _store_prior_compensation(amount=Decimal("1200.00"))
        observation = parse_iva_compensation_wallet_html(
            _wallet_html(
                total="1.200,00",
                rows=f"<tr><td>{FILING_YEAR}</td><td>1T</td><td>1.200,00</td></tr>",
                target_year=FILING_YEAR,
                target_period="2T",
            ),
            taxpayer_nif=_TAXPAYER_REF,
            authenticated_identity=_TAXPAYER_REF,
            target_year=FILING_YEAR,
            target_period=Period.from_year_and_code(FILING_YEAR, "2T"),
            source_url=WALLET_URL,
            captured_at=_CAPTURED_AT,
        )

        with bundled_indexed_authority().operation() as operation:
            report = persist_and_reconcile_iva_compensation_wallet(
                observation,
                output_root=tmp_path / "wallet-evidence",
                repository=observation_repo,
                decided_at=_CAPTURED_AT,
                authority_operation=operation,
            )

        reloaded_wallet = FiledDeclaracionObservationStore(tmp_path / "wallet-evidence").load_iva_wallet_observation(
            Path(report.observation_path),
        )
        with bundled_indexed_authority().operation() as operation:
            reloaded_decision = IvaWalletDecisionRepository(operation=operation).load_decision(
                _TAXPAYER_REF,
                Period.from_year_and_code(FILING_YEAR, "2T"),
            )

        assert reloaded_wallet == observation
        assert reloaded_decision is not None
        assert not hasattr(report, "taxpayer_nif")
        assert report.taxpayer_ref.startswith("sha256:")
        assert report.total_pending == "1200.00"
        assert report.selected_authority == "aeat_wallet"
        assert report.local_recurrence_amount == "1200.00"
        assert report.divergence == "match"
        assert report.blocked is False
        assert report.decision_key == iva_wallet_decision_key(
            _TAXPAYER_REF, Period.from_year_and_code(FILING_YEAR, "2T")
        )
        database_bytes = read_db_at_rest_bytes(db_path)
        assert _TAXPAYER_REF.encode("ascii") not in database_bytes
        assert f"{_TAXPAYER_REF}:{FILING_YEAR}:2T".encode("ascii") not in database_bytes


def test_wallet_reconciliation_uses_runtime_bound_repository_for_decision_persistence(tmp_path: Path) -> None:
    with (
        bundled_indexed_authority().operation() as pinned,
        validating_governed_facts(pinned),
        isolated_runtime_profile(tmp_path=tmp_path / "wallet-profile", bucket_id=_SESSION_BUCKET_ID) as profile,
    ):
        observation_repo = CalculationObservationRepository(objects=profile.repository)
        with bundled_indexed_authority().operation() as operation:
            decision_repo = IvaWalletDecisionRepository(objects=profile.repository, operation=operation)
        _store_prior_compensation(amount=Decimal("1200.00"))
        observation = parse_iva_compensation_wallet_html(
            _wallet_html(
                total="1.200,00",
                rows=f"<tr><td>{FILING_YEAR}</td><td>1T</td><td>1.200,00</td></tr>",
                target_year=FILING_YEAR,
                target_period="2T",
            ),
            taxpayer_nif=_TAXPAYER_REF,
            authenticated_identity=_TAXPAYER_REF,
            target_year=FILING_YEAR,
            target_period=Period.from_year_and_code(FILING_YEAR, "2T"),
            source_url=WALLET_URL,
            captured_at=_CAPTURED_AT,
        )

        report = persist_and_reconcile_iva_compensation_wallet(
            observation,
            output_root=tmp_path / "wallet-evidence-bound",
            repository=observation_repo,
            decision_repository=decision_repo,
            decided_at=_CAPTURED_AT,
            authority_operation=pinned,
        )

        assert report.divergence == "match"
        assert decision_repo.load_decision(_TAXPAYER_REF, Period.from_year_and_code(FILING_YEAR, "2T")) is not None

    with (
        isolated_runtime_profile(tmp_path=tmp_path / "other-profile", bucket_id=_OTHER_SESSION_BUCKET_ID),
        bundled_indexed_authority().operation() as operation,
    ):
        assert (
            IvaWalletDecisionRepository(operation=operation).load_decision(
                _TAXPAYER_REF, Period.from_year_and_code(FILING_YEAR, "2T")
            )
            is None
        )


def test_iva_wallet_history_report_surfaces_lots_and_authority_decisions(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with _secure_backend(tmp_path):
        history_repo = IvaCompensationHistoryRepository()
        history_repo.save_period(
            IvaCompensationPeriodState(
                provenance=IvaCompensationStateProvenance.AEAT_CAPTURE,
                taxpayer_nif=_TAXPAYER_REF,
                filing_year=FLOOR_YEAR,
                period=Period.from_year_and_code(FLOOR_YEAR, "4T"),
                registry_snapshot_ref=_snapshot_ref(FLOOR_YEAR, "4T"),
                expediente_id=f"{FLOOR_YEAR}30300000004Z",
                status="ALTA",
                presented_at=_CAPTURED_AT,
                generated_amount=Decimal("100.00"),
                applied_amount=Decimal("0.00"),
                available_end_amount=Decimal("100.00"),
                source_observation_key=f"303:{FLOOR_YEAR}:4T:EXP-{FLOOR_YEAR}-4T",
            ),
        )
        history_repo.save_period(
            IvaCompensationPeriodState(
                provenance=IvaCompensationStateProvenance.AEAT_CAPTURE,
                taxpayer_nif=_TAXPAYER_REF,
                filing_year=MIDDLE_YEAR,
                period=Period.from_year_and_code(MIDDLE_YEAR, "1T"),
                registry_snapshot_ref=_snapshot_ref(MIDDLE_YEAR, "1T"),
                expediente_id=f"{MIDDLE_YEAR}30300000001Z",
                status="ALTA",
                presented_at=_CAPTURED_AT,
                generated_amount=Decimal("30.00"),
                applied_amount=Decimal("40.00"),
                available_end_amount=Decimal("90.00"),
                source_observation_key=f"303:{MIDDLE_YEAR}:1T:EXP-{MIDDLE_YEAR}-1T",
            ),
        )
        IvaWalletDecisionRepository(operation=operation).save_decision(
            IvaCompensationReconciliationDecision(
                taxpayer_nif=_TAXPAYER_REF,
                target_year=FILING_YEAR,
                target_period=Period.from_year_and_code(FILING_YEAR, "2T"),
                target_registry_snapshot_ref=_snapshot_ref(FILING_YEAR, "2T"),
                source_registry_snapshot_refs=(_snapshot_ref(MIDDLE_YEAR, "1T"),),
                selected_authority="aeat_wallet",
                selected_amount=Decimal("90.00"),
                wallet_amount=Decimal("90.00"),
                local_recurrence_amount=Decimal("90.00"),
                override_amount=None,
                divergence="match",
                blocked=False,
                stale_wallet=False,
                reason_identity=IvaCompensationDecisionReason.AEAT_WALLET_VALIDATED,
                wallet_captured_at=_CAPTURED_AT,
                decided_at=_CAPTURED_AT,
                authority_sources=(
                    IvaCompensationAuthoritySource(
                        source_kind="aeat_wallet",
                        source_locator=f"wallet:{FILING_YEAR}:2T",
                        amount=Decimal("90.00"),
                        registry_snapshot_refs=(),
                    ),
                    IvaCompensationAuthoritySource(
                        source_kind="filed_history_observation",
                        source_locator=f"303:{MIDDLE_YEAR}:1T:EXP-{MIDDLE_YEAR}-1T",
                        source_modelo="303",
                        source_filing_year=MIDDLE_YEAR,
                        source_periods=(Period.from_year_and_code(MIDDLE_YEAR, "1T"),),
                        amount=Decimal("90.00"),
                        registry_snapshot_refs=(_snapshot_ref(MIDDLE_YEAR, "1T"),),
                    ),
                ),
            ),
        )

        report = list_iva_compensation_history(
            ports=_remote_state_port(tmp_path / "wallet-evidence", operation=operation),
            as_of_year=FILING_YEAR,
        )

    assert report.row_count == 2
    assert report.carry_forward_lot_count == 2
    assert [(lot.source_filing_year, lot.source_period) for lot in report.carry_forward_lots] == [
        (FLOOR_YEAR, Period.from_year_and_code(FLOOR_YEAR, "4T")),
        (MIDDLE_YEAR, Period.from_year_and_code(MIDDLE_YEAR, "1T")),
    ]
    assert report.carry_forward_lots[0].applied_amount == "40.00"
    assert report.carry_forward_lots[0].remaining_amount == "60.00"
    assert report.carry_forward_lots[0].age_years == 4
    assert report.carry_forward_lots[0].expiry_review_state == "expiry_review_due"
    assert report.authority_decision_count == 1
    decision = report.authority_decisions[0]
    assert decision.selected_authority == "aeat_wallet"
    assert decision.selected_amount == "90.00"
    assert any(
        "source_kind" not in source and source.startswith("aeat_wallet") for source in decision.authority_sources
    )
    assert f"wallet:{FILING_YEAR}:2T" not in report.model_dump_json()
    assert f"{FLOOR_YEAR}30300000004Z" not in report.model_dump_json()
    assert f"{MIDDLE_YEAR}30300000001Z" not in report.model_dump_json()
    assert _TAXPAYER_REF not in report.model_dump_json()


def test_remote_iva_evidence_roundtrips_through_profile_secure_sql(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with (
        bundled_indexed_authority().operation() as pinned,
        validating_governed_facts(pinned),
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_SESSION_BUCKET_ID) as profile,
    ):
        assert dev_test_database_password(profile.settings)

        history_repo = IvaCompensationHistoryRepository()
        history_repo.save_period(
            IvaCompensationPeriodState(
                provenance=IvaCompensationStateProvenance.AEAT_CAPTURE,
                taxpayer_nif=_TAXPAYER_REF,
                filing_year=PRIOR_YEAR,
                period=Period.from_year_and_code(PRIOR_YEAR, "4T"),
                registry_snapshot_ref=_snapshot_ref(PRIOR_YEAR, "4T"),
                expediente_id=f"{PRIOR_YEAR}30300000004Z",
                status="ALTA",
                presented_at=_CAPTURED_AT,
                prior_pending_amount=Decimal("25.00"),
                applied_amount=Decimal("5.00"),
                pending_for_later_amount=Decimal("80.00"),
                period_result_amount=Decimal("-20.00"),
                final_result_amount=Decimal("-20.00"),
                generated_amount=Decimal("20.00"),
                available_end_amount=Decimal("100.00"),
                source_observation_key=f"303:{PRIOR_YEAR}:4T:EXP-{PRIOR_YEAR}-4T",
            ),
        )

        wallet = parse_iva_compensation_wallet_html(
            _wallet_html(
                total="100,00",
                rows=f"<tr><td>{PRIOR_YEAR}</td><td>4T</td><td>100,00</td></tr>",
                target_year=FILING_YEAR,
                target_period="1T",
            ),
            taxpayer_nif=_TAXPAYER_REF,
            authenticated_identity=_TAXPAYER_REF,
            target_year=FILING_YEAR,
            target_period=Period.from_year_and_code(FILING_YEAR, "1T"),
            source_url=WALLET_URL,
            captured_at=_CAPTURED_AT,
        )
        wallet_ref = FiledDeclaracionObservationStore(tmp_path / "remote-iva-evidence").persist_iva_wallet_observation(
            wallet,
        )
        assert _secure_object_namespace_count(profile.paths.database_file, wallet_ref.parts[-2]) == 1
        assert not (tmp_path / "remote-iva-evidence").exists()

        IvaWalletDecisionRepository(operation=operation).save_decision(
            IvaCompensationReconciliationDecision(
                taxpayer_nif=_TAXPAYER_REF,
                target_year=FILING_YEAR,
                target_period=Period.from_year_and_code(FILING_YEAR, "1T"),
                target_registry_snapshot_ref=_snapshot_ref(FILING_YEAR, "1T"),
                source_registry_snapshot_refs=(_snapshot_ref(PRIOR_YEAR, "4T"),),
                selected_authority="aeat_wallet",
                selected_amount=Decimal("100.00"),
                wallet_amount=Decimal("100.00"),
                local_recurrence_amount=Decimal("100.00"),
                override_amount=None,
                divergence="match",
                blocked=False,
                stale_wallet=False,
                reason_identity=IvaCompensationDecisionReason.AEAT_WALLET_VALIDATED,
                wallet_captured_at=_CAPTURED_AT,
                decided_at=_CAPTURED_AT,
                authority_sources=(
                    IvaCompensationAuthoritySource(
                        source_kind="aeat_wallet",
                        source_locator=str(wallet_ref),
                        amount=Decimal("100.00"),
                        registry_snapshot_refs=(),
                        captured_at=_CAPTURED_AT,
                    ),
                    IvaCompensationAuthoritySource(
                        source_kind="filed_history_observation",
                        source_locator=f"303:{PRIOR_YEAR}:4T:EXP-{PRIOR_YEAR}-4T",
                        source_modelo="303",
                        source_filing_year=PRIOR_YEAR,
                        source_periods=(Period.from_year_and_code(PRIOR_YEAR, "4T"),),
                        amount=Decimal("100.00"),
                        registry_snapshot_refs=(_snapshot_ref(PRIOR_YEAR, "4T"),),
                        captured_at=_CAPTURED_AT,
                    ),
                ),
            ),
        )

        reloaded_wallet = FiledDeclaracionObservationStore(
            tmp_path / "remote-iva-evidence",
        ).load_iva_wallet_observation(wallet_ref)
        reloaded_history = IvaCompensationHistoryRepository().load_period(
            Period.from_year_and_code(PRIOR_YEAR, "4T"), operation=pinned
        )
        reloaded_decision = IvaWalletDecisionRepository(operation=operation).load_decision(
            _TAXPAYER_REF,
            Period.from_year_and_code(FILING_YEAR, "1T"),
        )
        report = list_iva_compensation_history(
            ports=_remote_state_port(tmp_path / "remote-iva-evidence", operation=operation),
            as_of_year=FILING_YEAR,
        )

        assert reloaded_wallet == wallet
        assert reloaded_history is not None
        assert reloaded_history.pending_for_later_amount == Decimal("80.00")
        assert reloaded_history.generated_amount == Decimal("20.00")
        assert reloaded_history.available_end_amount == Decimal("100.00")
        assert reloaded_decision is not None
        assert reloaded_decision.selected_amount == reloaded_history.available_end_amount
        assert report.row_count == 1
        assert report.authority_decision_count == 1
        assert report.authority_decisions[0].taxpayer_ref.startswith("sha256:")
        assert _TAXPAYER_REF not in report.model_dump_json()

        database_bytes = read_db_at_rest_bytes(profile.paths.database_file)
        assert _TAXPAYER_REF.encode("ascii") not in database_bytes
        assert f"{PRIOR_YEAR}30300000004Z".encode() not in database_bytes


def _store_prior_compensation(*, amount: Decimal) -> None:
    IvaCompensationHistoryRepository().save_period(
        IvaCompensationPeriodState(
            provenance=IvaCompensationStateProvenance.AEAT_CAPTURE,
            taxpayer_nif=_TAXPAYER_REF,
            filing_year=FILING_YEAR,
            period=Period.from_year_and_code(FILING_YEAR, "1T"),
            registry_snapshot_ref=_snapshot_ref(FILING_YEAR, "1T"),
            expediente_id=f"{FILING_YEAR}30300000001Z",
            status="ALTA",
            presented_at=_CAPTURED_AT,
            generated_amount=amount,
            applied_amount=Decimal("0.00"),
            available_end_amount=amount,
            source_observation_key=f"303:{FILING_YEAR}:1T:EXP-{FILING_YEAR}-1T",
        ),
    )


def _secure_object_namespace_count(database_path: Path, namespace: str) -> int:
    with sqlite3.connect(database_path) as connection:
        row = connection.execute(
            "SELECT COUNT(*) FROM secure_objects WHERE namespace = ?",
            (namespace,),
        ).fetchone()
    return int(row[0])
