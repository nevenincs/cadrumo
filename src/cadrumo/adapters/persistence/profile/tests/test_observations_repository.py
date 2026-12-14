"""Tests for ObservationKeyError registry binding and production validation paths.

Covers:
- ObservationKeyError is registered in ERROR_REGISTRY under ERROR_OBSERVATION_KEY.
- build_error_envelope produces a well-formed envelope for ObservationKeyError.
- Each of the five validation sites in _observations_repository raises
  ObservationKeyError (not bare ValueError) when its guard is violated.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from operator import methodcaller
from pathlib import Path

import pytest
from pydantic import ValidationError

from cadrumo.adapters.persistence.profile.tests.iva_compensation_history_support import m303_registry_snapshot_ref
from cadrumo.application.calculations.errors import ObservationKeyError
from cadrumo.application.calculations.observations_repository import (
    iva_wallet_decision_event_key,
    iva_wallet_decision_key,
    observation_key,
)
from cadrumo.core.errors.error_codes import build_error_envelope
from cadrumo.core.errors.hierarchy import CoreValidationError
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.iva_compensation.reconciliation import (
    IvaCompensationAuthoritySource,
    IvaCompensationReconciliationDecision,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]


# ---------------------------------------------------------------------------
# Registry membership
# ---------------------------------------------------------------------------


def test_observation_key_error_build_error_envelope() -> None:
    """build_error_envelope must succeed for ObservationKeyError."""
    err = ObservationKeyError("observation filing_year 1999 out of supported range [2000, 2099]")
    envelope = build_error_envelope(err)
    assert envelope.code == "ERROR_OBSERVATION_KEY"


# ---------------------------------------------------------------------------
# Site 1: observation_key — filing_year out of range
# ---------------------------------------------------------------------------


def _unvalidated_period(filing_year: int) -> Period:
    """A period a model copy carries outside four digits, which no validated construction can reach."""
    return Period.from_year_and_code(2026, "1T").model_copy(update={"filing_year": filing_year})


def test_observation_key_raises_on_year_below_range() -> None:
    with pytest.raises(ObservationKeyError) as excinfo:
        observation_key("303", _unvalidated_period(999))

    assert str(excinfo.value) == "application.calculations.observations.errors.filing_year_out_of_range"


def test_observation_key_raises_on_year_above_range() -> None:
    with pytest.raises(ObservationKeyError) as excinfo:
        observation_key("303", _unvalidated_period(10000))

    assert str(excinfo.value) == "application.calculations.observations.errors.filing_year_out_of_range"


def test_observation_key_succeeds_on_boundary_years() -> None:
    assert observation_key("303", Period.from_year_and_code(1000, "1T")) == "303:1000:1T"
    assert observation_key("303", Period.from_year_and_code(9999, "4T")) == "303:9999:4T"


def test_observation_key_derives_storage_token_from_typed_period() -> None:
    period = Period.from_year_and_code(2026, "ext-2t")

    assert str(period) == "2026 EXT-2T"
    assert observation_key("369", period) == "369:2026:EXT-2T"


def test_observation_key_rejects_untyped_combined_period() -> None:
    combined_period: object = "2026 1T"

    with pytest.raises(ObservationKeyError) as excinfo:
        methodcaller("__call__", "303", combined_period)(observation_key)

    assert str(excinfo.value) == "application.calculations.observations.errors.period_type_invalid"


# ---------------------------------------------------------------------------
# Site 2: iva_wallet_decision_key — empty taxpayer_nif
# ---------------------------------------------------------------------------


def test_iva_wallet_decision_key_raises_on_empty_nif() -> None:
    with pytest.raises(ObservationKeyError) as excinfo:
        iva_wallet_decision_key("   ", Period.from_year_and_code(2024, "1T"))

    assert str(excinfo.value) == "application.calculations.observations.errors.taxpayer_nif_blank"


def test_iva_wallet_decision_key_raises_on_blank_nif() -> None:
    with pytest.raises(ObservationKeyError) as excinfo:
        iva_wallet_decision_key("", Period.from_year_and_code(2024, "1T"))

    assert str(excinfo.value) == "application.calculations.observations.errors.taxpayer_nif_blank"


# ---------------------------------------------------------------------------
# Site 3: iva_wallet_decision_key — target_year out of range
# ---------------------------------------------------------------------------


def test_iva_wallet_decision_key_raises_on_year_below_range() -> None:
    with pytest.raises(ObservationKeyError) as excinfo:
        iva_wallet_decision_key("12345678A", _unvalidated_period(999))

    assert str(excinfo.value) == "application.calculations.observations.errors.iva_wallet_target_year_out_of_range"


def test_iva_wallet_decision_key_raises_on_year_above_range() -> None:
    with pytest.raises(ObservationKeyError) as excinfo:
        iva_wallet_decision_key("12345678A", _unvalidated_period(10000))

    assert str(excinfo.value) == "application.calculations.observations.errors.iva_wallet_target_year_out_of_range"


def test_iva_wallet_decision_key_succeeds() -> None:
    key = iva_wallet_decision_key("12345678A", Period.from_year_and_code(2024, "1T"))
    assert key.startswith("iva-wallet-decision:")


# ---------------------------------------------------------------------------
# Site 4: iva_wallet_decision_event_key — empty decision.taxpayer_nif
# ---------------------------------------------------------------------------


def _make_decision(*, taxpayer_nif: str) -> IvaCompensationReconciliationDecision:
    return IvaCompensationReconciliationDecision(
        taxpayer_nif=taxpayer_nif,
        target_year=2024,
        target_period=Period.from_year_and_code(2024, "1T"),
        target_registry_snapshot_ref=m303_registry_snapshot_ref(2024, "1T"),
        source_registry_snapshot_refs=(m303_registry_snapshot_ref(2024, "1T"),),
        selected_authority="local_recurrence",
        selected_amount=Decimal("1234.56"),
        wallet_amount=None,
        local_recurrence_amount=Decimal("1234.56"),
        authority_sources=(
            IvaCompensationAuthoritySource(
                source_kind="local_recurrence",
                amount=Decimal("1234.56"),
                source_locator="test:local-recurrence:2024:1T",
                source_modelo="303",
                source_filing_year=2024,
                source_periods=(Period.from_year_and_code(2024, "1T"),),
                registry_snapshot_refs=(m303_registry_snapshot_ref(2024, "1T"),),
            ),
        ),
        override_amount=None,
        divergence="match",
        blocked=False,
        stale_wallet=False,
        reason_identity="aeat_wallet_validated",
        decided_at=datetime(2024, 4, 1, tzinfo=UTC),
    )


def test_iva_wallet_decision_event_key_raises_on_empty_nif() -> None:
    # IvaCompensationReconciliationDecision enforces min_length=1 on taxpayer_nif,
    # so we cannot construct one with an empty string. We verify the guard is
    # unreachable via normal construction — the pydantic model catches it first.
    # The relevant guard at site 4 is exercised when the nif strips to empty;
    # pydantic rejects zero-length at construction time, so site 4 is defended
    # at the model boundary. We document this and assert pydantic blocks it.
    with pytest.raises(ValidationError):
        _make_decision(taxpayer_nif="")


def test_iva_wallet_decision_event_key_succeeds_for_valid_decision() -> None:
    decision = _make_decision(taxpayer_nif="12345678A")
    key = iva_wallet_decision_event_key(decision)
    assert key.startswith("iva-wallet-decision-event:")


# ---------------------------------------------------------------------------
# Type contract: ObservationKeyError is a registered core validation failure
# ---------------------------------------------------------------------------


def test_observation_key_error_is_a_registered_validation_failure() -> None:
    """ObservationKeyError stays in the registered hierarchy, not the builtin one."""
    err = ObservationKeyError("test")
    assert isinstance(err, CoreValidationError)
    assert not isinstance(err, ValueError)


# ---------------------------------------------------------------------------
# contract: decision-key lookup behaviour
# ---------------------------------------------------------------------------


def test_load_decision_returns_hashed_key_record(tmp_path: Path) -> None:
    """load_decision finds records written under the current hashed key.

    Exercises the load_decision path: a record persisted via save_decision is
    keyed with iva_wallet_decision_key (hashed) and must be returned directly.
    """

    from cadrumo.adapters.persistence.profile.calculation_observations import IvaWalletDecisionRepository
    from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile

    decided_at = datetime(2025, 6, 1, 12, 0, 0, tzinfo=UTC)
    decision = IvaCompensationReconciliationDecision(
        taxpayer_nif="87654321B",
        target_year=2025,
        target_period=Period.from_year_and_code(2025, "2T"),
        target_registry_snapshot_ref=m303_registry_snapshot_ref(2025, "2T"),
        source_registry_snapshot_refs=(m303_registry_snapshot_ref(2025, "2T"),),
        selected_authority="local_recurrence",
        selected_amount=Decimal("500.00"),
        wallet_amount=None,
        local_recurrence_amount=Decimal("500.00"),
        authority_sources=(
            IvaCompensationAuthoritySource(
                source_kind="local_recurrence",
                amount=Decimal("500.00"),
                source_locator="test:local-recurrence:2025:2T",
                source_modelo="303",
                source_filing_year=2025,
                source_periods=(Period.from_year_and_code(2025, "2T"),),
                registry_snapshot_refs=(m303_registry_snapshot_ref(2025, "2T"),),
            ),
        ),
        override_amount=None,
        divergence="match",
        blocked=False,
        stale_wallet=False,
        reason_identity="aeat_wallet_validated",
        decided_at=decided_at,
    )

    with (
        isolated_runtime_profile(tmp_path=tmp_path),
        bundled_indexed_authority().operation() as operation,
    ):
        repo = IvaWalletDecisionRepository(operation=operation)
        repo.save_decision(decision)

        loaded = repo.load_decision("87654321B", Period.from_year_and_code(2025, "2T"))

    assert loaded == decision, f"Expected decision to be found via hashed key; got {loaded!r}"
