"""CLI surface tests for the registered IVA-wallet balance read."""

from __future__ import annotations

from decimal import Decimal
from typing import cast
from uuid import UUID

import pytest
import typer

from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion

from ....core.external_constants import OutputLanguage
from ....core.iva_compensation_provenance import IvaCompensationStateProvenance
from ....core.operations import OperationEffect, OperationTerminalCondition
from ....core.period import Period
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.iva_compensation.balance import IvaWalletObservedCarry
from .. import modelo_iva_wallet_commands as handler
from .. import operation_modelo_iva_wallet_balance as bridge
from ..modelo_iva_wallet_results import IvaWalletBalanceResult

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_PROFILE = UUID("21212121-2121-4121-8121-212121212121")
_OPERATION_ID = "a" * 64
_AS_OF_YEAR = filing_year_envelope().horizon


def _read(observed: IvaWalletObservedCarry | None) -> bridge.ModeloIvaWalletBalanceRead:
    projection = bridge.ModeloIvaWalletBalanceProjection.worded(
        profile_id=_PROFILE,
        as_of_year=_AS_OF_YEAR,
        total_balance="300.00",
        active_balance="200.00",
        expired_balance="100.00",
        lot_count=2,
        next_expiry_year=_AS_OF_YEAR + 1,
        unallocated_applied_amount="0.00",
        language=OutputLanguage.EN,
        observed_carry=observed,
    )
    completion = RegisteredOperationCompletion(
        operation_id=_OPERATION_ID,
        projection=projection,
        effect=OperationEffect.NONE,
        terminal_condition=OperationTerminalCondition.SUCCEEDED,
    )
    return bridge.ModeloIvaWalletBalanceRead(completion=completion, projection=projection)


@pytest.mark.parametrize("has_observed_carry", [False, True])
def test_balance_command_emits_the_registered_projection_without_local_reads(
    monkeypatch: pytest.MonkeyPatch,
    has_observed_carry: bool,
) -> None:
    submissions: list[dict[str, object]] = []
    envelopes: list[dict[str, object]] = []
    observed = (
        IvaWalletObservedCarry(
            amount=Decimal("895.00"),
            period=Period.from_year_and_code(_AS_OF_YEAR, "1T"),
            provenance=IvaCompensationStateProvenance.APP_FILING,
        )
        if has_observed_carry
        else None
    )

    def read(*_args: object, **kwargs: object) -> bridge.ModeloIvaWalletBalanceRead:
        submissions.append(kwargs)
        return _read(observed)

    monkeypatch.setattr(handler, "read_modelo_iva_wallet_balance_for_cli", read)
    monkeypatch.setattr(handler, "emit_envelope", lambda *_args, **kwargs: envelopes.append(kwargs))

    handler.iva_wallet_balance_cmd(cast(typer.Context, cast(object, None)), as_of_year=_AS_OF_YEAR)

    assert submissions == [{"as_of_year": _AS_OF_YEAR}]
    assert len(envelopes) == 1
    envelope = envelopes[0]
    assert envelope["command"] == "modelo.iva_wallet.balance"
    result = cast(IvaWalletBalanceResult, envelope["result"])
    assert result.as_of_year == _AS_OF_YEAR
    assert result.total_balance == "300.00"
    assert result.active_balance == "200.00"
    assert result.expired_balance == "100.00"
    assert result.lot_count == 2
    assert result.next_expiry_year == _AS_OF_YEAR + 1
    assert result.unallocated_applied_amount == "0.00"
    lines = [
        "operation\tmodelo.iva-wallet.balance",
        f"as_of_year\t{_AS_OF_YEAR}",
        "total_balance\t300.00",
        "active_balance\t200.00",
        "expired_balance\t100.00",
        "lot_count\t2",
        f"next_expiry_year\t{_AS_OF_YEAR + 1}",
        "unallocated_applied_amount\t0.00",
    ]
    if has_observed_carry:
        payload = result.model_dump(mode="json")["observed_carry"]
        assert payload["amount"] == "895.00"
        assert payload["period"] == {"filing_year": _AS_OF_YEAR, "code": "1T"}
        assert payload["provenance"] == "app_filing"
        lines += [
            "observed_carry_amount\t895.00",
            f"observed_carry_period\t{_AS_OF_YEAR} 1T",
            "observed_carry_provenance\tapp_filing",
        ]
    else:
        assert "observed_carry" not in result.model_dump(mode="json")
    assert envelope["lines"] == lines
