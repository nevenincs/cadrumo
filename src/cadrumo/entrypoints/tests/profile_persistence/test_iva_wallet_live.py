"""Opt-in live application workflow test for the AEAT IVA wallet capture.

The capture root is ``StorageCategory.LIVE_STATE_IVA_WALLET`` resolved beneath
the effective storage root, the declared ``live-state/iva-wallet`` subpath.
"""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from ....adapters.outbound.aeat.sede.observation_store import FiledDeclaracionObservationStore
from ....adapters.persistence.profile.calculation_observations import IvaWalletDecisionRepository
from ....adapters.persistence.profile.tests.profile_registration import live_clave_movil_profile
from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....adapters.persistence.profile.tests.wallet_history import load_decision_history
from ....adapters.persistence.storage.tests.profile_capsule_runtime import (
    profile_authority_contexts,
)
from ....application.live.iva_remote_state import capture_iva_compensation_wallet
from ....application.modelo.iva_wallet_binding import apply_iva_compensation_decision_binding
from ....application.modelo.iva_wallet_refusal import ModeloIvaWalletReconciliationBlockedError
from ....application.user_profile.profile_record_repository import ProfileRecordRepository
from ....application.user_profile.projections import record_to_path_values
from ....core.bucket_pointer import require_active_bucket_id
from ....core.config import load_settings
from ....core.period import Period
from ....core.storage_taxonomy import StorageCategory
from ....core.storage_taxonomy_locations import storage_path
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....tests.live_gate import requires_live_enabled
from ...live_state_composition import compose_live_state

pytestmark = [pytest.mark.aeat_live, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("live_clave_movil_profile")]

__all__ = ["live_clave_movil_profile"]


def test_live_iva_wallet_capture_persists_reconciles_and_feeds_local_guard() -> None:
    """Pull the real AEAT wallet and verify persisted reconciliation locally.

    The assertions are structural and relational. They never embed the
    operator's wallet rows or amounts into source-controlled expectations.
    """

    requires_live_enabled()
    bucket_id = require_active_bucket_id()
    taxpayer_nif = _active_profile_tax_id(bucket_id)
    if taxpayer_nif is None:
        pytest.fail(f"active profile {bucket_id!r} has no identity.tax_id")

    today = date.today()
    target_year = today.year
    target_period = _quarter_period(today.month)
    target_filing_period = Period.from_year_and_code(target_year, target_period)
    settings = load_settings()
    composition = compose_live_state(
        output_root=storage_path(StorageCategory.LIVE_STATE_IVA_WALLET, settings=settings),
        bucket_id=bucket_id,
        operation=published_authority_operation(),
    )
    with bundled_indexed_authority().operation() as operation:
        report = asyncio.run(
            capture_iva_compensation_wallet(
                ports=composition.iva_remote_state_port,
                target_year=target_year,
                target_period=target_filing_period,
                output_root=composition.output_root,
                authority_operation=operation,
            ),
        )
    observation = FiledDeclaracionObservationStore(
        composition.output_root,
    ).load_iva_wallet_observation(Path(report.observation_path))
    with bundled_indexed_authority().operation() as operation:
        decision = IvaWalletDecisionRepository(operation=operation).load_decision(taxpayer_nif, target_filing_period)
    with bundled_indexed_authority().operation() as operation:
        history = load_decision_history(
            IvaWalletDecisionRepository(operation=operation), taxpayer_nif, target_filing_period
        )

    if decision is None:
        pytest.fail("live IVA wallet capture did not persist a reconciliation decision")
    if not any(item == decision for item in history):
        pytest.fail("live IVA wallet capture did not append immutable decision history")
    if observation.taxpayer_nif != taxpayer_nif:
        pytest.fail("live IVA wallet observation taxpayer did not match active profile")
    assert observation.target_year == target_year, "live IVA wallet observation year did not match requested year"
    assert observation.target_period == target_period, (
        "live IVA wallet observation period did not match requested period"
    )
    if decision.wallet_amount != observation.total_pending:
        pytest.fail("live IVA wallet decision did not bind the observed wallet amount")
    if Decimal(report.total_pending) != observation.total_pending:
        pytest.fail("live IVA wallet report did not match the persisted observation")

    backend_bindings: dict[str, Decimal] = {}
    revision = (
        published_authority_operation()
        .snapshot(
            "303",
            filing_year=target_year,
            period=target_period,
        )
        .revision
    )
    if decision.blocked:
        with (
            pytest.raises(ModeloIvaWalletReconciliationBlockedError),
            bundled_indexed_authority().operation() as operation,
        ):
            apply_iva_compensation_decision_binding(
                "303",
                target_year,
                target_filing_period,
                bucket_id=bucket_id,
                revision=revision,
                taxpayer_nif=taxpayer_nif,
                casilla_inputs={},
                backend_casilla_inputs={},
                caller_binding_values={},
                backend_binding_values=backend_bindings,
                decision=decision,
                operation=operation,
            )
        return

    with bundled_indexed_authority().operation() as operation:
        apply_iva_compensation_decision_binding(
            "303",
            target_year,
            target_filing_period,
            bucket_id=bucket_id,
            revision=revision,
            taxpayer_nif=taxpayer_nif,
            casilla_inputs={},
            backend_casilla_inputs={},
            caller_binding_values={},
            backend_binding_values=backend_bindings,
            decision=decision,
            operation=operation,
        )
    if backend_bindings.get("modelo-303-compensacion-pendiente-anteriores") != decision.selected_amount:
        pytest.fail("live IVA wallet decision did not feed the local Modelo 303 guard")


def _active_profile_tax_id(bucket_id: str) -> str | None:
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    record = ProfileRecordRepository.for_current_session(
        bucket_id, profile_decode_context=_profile_decode_context_for_test
    ).load(bucket_id)
    value = record_to_path_values(record).get("identity.tax_id")
    return value.strip().upper() if value is not None and value.strip() else None


def _quarter_period(month: int) -> str:
    return f"{((month - 1) // 3) + 1}T"
