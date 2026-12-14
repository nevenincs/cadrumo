from __future__ import annotations

import pytest

from ....core.period import Period
from ....domain.calculations.registry import authority as authority_module
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ..work_address_errors import ModeloWorkPeriodTokenError
from ..work_addressing import modelo_work_address_from_operator_target

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def test_operator_target_accepts_typed_core_period() -> None:
    targets = (
        ("303", Period.from_year_and_code(2026, "1T")),
        ("390", Period.from_year_and_code(2026, "0A")),
        ("303", Period.from_year_and_code(2026, "03")),
    )

    for modelo, period in targets:
        with bundled_indexed_authority().operation() as operation:
            address = modelo_work_address_from_operator_target(
                work_unit_id=None,
                modelo=modelo,
                year=2026,
                period=period,
                registry_revision_id=None,
                operation=operation,
            )

        assert address.period == period
        assert address.filing_year == 2026


def test_operator_target_rejects_period_the_modelo_does_not_declare() -> None:
    with bundled_indexed_authority().operation() as operation, pytest.raises(ModeloWorkPeriodTokenError) as exc_info:
        modelo_work_address_from_operator_target(
            work_unit_id=None,
            modelo="303",
            year=2026,
            period=Period.from_year_and_code(2026, "0A"),
            registry_revision_id=None,
            operation=operation,
        )

    assert exc_info.value.context is not None
    assert exc_info.value.context["modelo"] == "303"
    assert "0A" not in str(exc_info.value.context["tokens"]).split(", ")


def test_operator_target_rejects_period_year_mismatch() -> None:
    with bundled_indexed_authority().operation() as operation, pytest.raises(ModeloWorkPeriodTokenError) as exc_info:
        modelo_work_address_from_operator_target(
            work_unit_id=None,
            modelo="130",
            year=2025,
            period=Period.from_year_and_code(2026, "1T"),
            registry_revision_id=None,
            operation=operation,
        )

    assert exc_info.value.context is not None
    assert exc_info.value.context["year"] == 2025


def test_worker_period_mismatch_uses_supplied_authority_pin_without_opening_another_lease(
    monkeypatch: pytest.MonkeyPatch, *, authority_operation: PinnedAuthorityOperation
) -> None:
    def unexpected_lease() -> object:
        pytest.fail("worker natural-address validation must use its existing authority pin")

    monkeypatch.setattr(authority_module, "bundled_indexed_authority", unexpected_lease)

    with pytest.raises(ModeloWorkPeriodTokenError) as exc_info:
        modelo_work_address_from_operator_target(
            work_unit_id=None,
            modelo="303",
            year=2025,
            period=Period.from_year_and_code(2026, "1T"),
            registry_revision_id=None,
            operation=authority_operation,
        )

    assert exc_info.value.context is not None
    assert exc_info.value.context["year"] == 2025
    assert "1T" in str(exc_info.value.context["tokens"])
