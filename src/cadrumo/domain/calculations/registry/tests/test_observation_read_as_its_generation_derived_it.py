"""An IVA observation its own generation derived is read by its shape, and any other is validated in full."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from ....iva.flow import IvaFlowDirection
from ....iva.schema import IvaCategory, IvaLedgerObservationRole, IvaRateKind
from ..authority import PinnedAuthorityOperation
from ..governed_fact_scope import reading_derivations_of, reading_own_derivations, validating_governed_facts
from ..ledger_iva_bindings import IvaLedgerObservation
from .authored_editions import filing_year_envelope

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]


def _sale() -> IvaLedgerObservation:
    return IvaLedgerObservation(
        ledger_id="venta",
        transaction_date=date(filing_year_envelope().horizon, 2, 10),
        category=IvaCategory("domestic_general"),
        rate_kind=IvaRateKind("general"),
        flow_direction=IvaFlowDirection.from_registry("repercutido"),
        base_amount=Decimal("100.00"),
        iva_amount=Decimal("21.00"),
        observation_role=IvaLedgerObservationRole.SETTLEMENT,
    )


def test_a_kept_observation_reads_back_as_it_was_derived(operation: PinnedAuthorityOperation) -> None:
    derived = _sale()
    kept = derived.model_dump_json()

    with reading_derivations_of(operation):
        assert reading_own_derivations()
        assert IvaLedgerObservation.model_validate_json(kept) == derived
    assert not reading_own_derivations()
    with validating_governed_facts(operation):
        assert IvaLedgerObservation.model_validate_json(kept) == derived


def test_only_its_own_generation_reads_an_observation_without_asking_the_registry(
    operation: PinnedAuthorityOperation,
) -> None:
    # A rate kind the generation in scope does not publish, as a record another generation derived may hold.
    foreign = json.dumps({**json.loads(_sale().model_dump_json()), "rate_kind": "a-rate-kind-of-another-generation"})

    with validating_governed_facts(operation), pytest.raises(ValidationError):
        IvaLedgerObservation.model_validate_json(foreign)
    with reading_derivations_of(operation):
        assert IvaLedgerObservation.model_validate_json(foreign).rate_kind == "a-rate-kind-of-another-generation"


def test_the_shape_of_an_observation_is_checked_whoever_derived_it(operation: PinnedAuthorityOperation) -> None:
    document = json.loads(_sale().model_dump_json())
    misshapen = (
        {key: value for key, value in document.items() if key != "ledger_id"},
        {**document, "base_amount": "not an amount"},
        {**document, "flow_direction": 7},
        {**document, "unknown_member": 1},
    )

    for record in misshapen:
        with reading_derivations_of(operation), pytest.raises(ValidationError):
            IvaLedgerObservation.model_validate_json(json.dumps(record))
