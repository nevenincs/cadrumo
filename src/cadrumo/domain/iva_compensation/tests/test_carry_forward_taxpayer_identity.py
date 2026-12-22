"""IVA compensation records identify their subject through the tax-id authority.

``IvaCompensationPeriodState`` and ``IvaCompensationCarryForwardLot`` name the
filing subject, and those values reach carry-forward projection, wallet balance
and live history consumers as if they identified that subject. A bounded plain
string cannot enforce the AEAT checksum, so ``taxpayer_nif='bad'`` was
persistable and returned intact; both fields are now
:data:`~cadrumo.domain.calculations.registry.tax_id_format.SubjectTaxId`, the same authority every other
subject-identifying field uses.

Anti-tautology: the checksum-invalid case (``12345678A``) is one letter away
from the valid one (``12345678Z``), so a guard that merely checked shape or
length would accept it and fail this test. The whitespace case asserts the
NORMALISED value, so a validator that accepted the input without canonicalising
it also fails.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast

import pytest
from pydantic import ValidationError

from ....core.errors.hierarchy import InternalInvariantError
from ....core.iva_compensation_provenance import IvaCompensationStateProvenance
from ....core.period import Period
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.governed_fact_boundary import load_governed_model, validate_governed_model
from ...calculations.registry.schema_references import RegistrySnapshotRef
from ...calculations.registry.tests.fact_scope import outside_governed_fact_validation
from ..carry_forward import (
    IvaCompensationCarryForwardLot,
    IvaCompensationExpiryReviewState,
    IvaCompensationPeriodState,
    create_iva_compensation_carry_forward_lot,
)
from ..reconciliation import (
    IvaCompensationReconciliationDecision,
    reconcile_iva_compensation_wallet,
    validate_iva_compensation_reconciliation_decision,
)

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_VALID_NIF = "12345678Z"
#: Same eight digits as ``_VALID_NIF`` with the wrong control letter, so only a
#: real checksum — not a shape or length check — can tell them apart.
_CHECKSUM_INVALID_NIF = "12345678A"
_PRESENTED_AT = datetime(_HORIZON - 1, 4, 20, tzinfo=UTC)
_REGISTRY_SNAPSHOT_REF = RegistrySnapshotRef(
    modelo="303",
    revision_id=str(_HORIZON - 1),
    modelo_year=_HORIZON - 1,
    period="1T",
)


def _period_state(taxpayer_nif: str, *, authority: PinnedAuthorityOperation) -> IvaCompensationPeriodState:
    return load_governed_model(
        IvaCompensationPeriodState,
        {
            "taxpayer_nif": taxpayer_nif,
            "provenance": IvaCompensationStateProvenance.AEAT_CAPTURE,
            "filing_year": _HORIZON - 1,
            "period": Period.from_year_and_code(_HORIZON - 1, "1T"),
            "registry_snapshot_ref": _REGISTRY_SNAPSHOT_REF,
            "expediente_id": "202530300000001Z",
            "status": "presented",
            "presented_at": _PRESENTED_AT,
            "generated_amount": Decimal("100.00"),
            "available_end_amount": Decimal("100.00"),
            "source_observation_key": f"303:{_HORIZON - 1}:1T",
        },
        authority=authority,
    )


def _lot(taxpayer_nif: str, *, authority: PinnedAuthorityOperation) -> IvaCompensationCarryForwardLot:
    return create_iva_compensation_carry_forward_lot(
        authority=authority,
        taxpayer_nif=taxpayer_nif,
        source_filing_year=_HORIZON - 1,
        source_period=Period.from_year_and_code(_HORIZON - 1, "1T"),
        generated_amount=Decimal("100.00"),
        applied_amount=Decimal("40.00"),
        remaining_amount=Decimal("60.00"),
        age_years=0,
        expiry_review_state=IvaCompensationExpiryReviewState.ACTIVE,
        source_observation_key=f"303:{_HORIZON - 1}:1T",
    )


@pytest.mark.parametrize("malformed", ["bad", _CHECKSUM_INVALID_NIF])
def test_period_state_refuses_a_malformed_taxpayer_identity(
    malformed: str,
    operation: PinnedAuthorityOperation,
) -> None:
    with outside_governed_fact_validation(), pytest.raises((ValidationError, ValueError)):
        _period_state(malformed, authority=operation)


@pytest.mark.parametrize("malformed", ["bad", _CHECKSUM_INVALID_NIF])
def test_carry_forward_lot_refuses_a_malformed_taxpayer_identity(
    malformed: str,
    operation: PinnedAuthorityOperation,
) -> None:
    with outside_governed_fact_validation(), pytest.raises((ValidationError, ValueError)):
        _lot(malformed, authority=operation)


def test_period_state_normalises_a_valid_whitespace_padded_identity(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        assert _period_state(f"  {_VALID_NIF}  ", authority=operation).taxpayer_nif == _VALID_NIF


def test_carry_forward_lot_normalises_a_valid_whitespace_padded_identity(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        assert _lot(f"  {_VALID_NIF}  ", authority=operation).taxpayer_nif == _VALID_NIF


def test_period_state_accepts_a_valid_identity_unchanged(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        state = _period_state(_VALID_NIF, authority=operation)
        assert state.taxpayer_nif == _VALID_NIF
        assert validate_governed_model(state, authority=operation) is state


def test_period_state_allows_an_explicitly_undeclared_subject(operation: PinnedAuthorityOperation) -> None:
    """None is the declared 'subject not carried' case, distinct from malformed.

    The annual-partition reconstruction rebuilds period states from casilla
    observations, which record no taxpayer. Those states are scaffold for the
    FIFO partition and are never persisted, so they declare no subject rather
    than fabricating a label. This must stay distinguishable from the
    malformed cases above, which are still refused.
    """
    with outside_governed_fact_validation():
        state = load_governed_model(
            IvaCompensationPeriodState,
            {
                "taxpayer_nif": None,
                "provenance": IvaCompensationStateProvenance.CASILLA_RECONSTRUCTION,
                "filing_year": _HORIZON - 1,
                "period": Period.from_year_and_code(_HORIZON - 1, "1T"),
                "registry_snapshot_ref": _REGISTRY_SNAPSHOT_REF,
                "presented_at": _PRESENTED_AT,
                "generated_amount": Decimal("100.00"),
                "available_end_amount": Decimal("100.00"),
                "source_observation_key": f"303:{_HORIZON - 1}:1T",
            },
            authority=operation,
        )

    assert state.taxpayer_nif is None


def test_iva_compensation_models_enforce_form_role_and_lot_identity_at_explicit_authority(
    operation: PinnedAuthorityOperation,
) -> None:
    """Option B boundaries validate outside ambient scope and reject invalid form roles or absent authority."""
    wrong_ref = RegistrySnapshotRef(modelo="100", revision_id=str(_HORIZON - 1), modelo_year=_HORIZON - 1, period="1T")
    with outside_governed_fact_validation():
        bad_state = IvaCompensationPeriodState(
            taxpayer_nif=_VALID_NIF,
            provenance=IvaCompensationStateProvenance.CASILLA_RECONSTRUCTION,
            filing_year=_HORIZON - 1,
            period=Period.from_year_and_code(_HORIZON - 1, "1T"),
            registry_snapshot_ref=wrong_ref,
            presented_at=_PRESENTED_AT,
            generated_amount=Decimal("100.00"),
            available_end_amount=Decimal("100.00"),
            source_observation_key=f"303:{_HORIZON - 1}:1T",
        )
        with pytest.raises(ValueError, match="Modelo 303"):
            validate_governed_model(bad_state, authority=operation)

        lot = _lot(_VALID_NIF, authority=operation)
        assert validate_governed_model(lot, authority=operation) is lot

        decision = reconcile_iva_compensation_wallet(
            taxpayer_nif=_VALID_NIF,
            target_year=_HORIZON - 1,
            target_period=Period.from_year_and_code(_HORIZON - 1, "1T"),
            target_registry_snapshot_ref=_REGISTRY_SNAPSHOT_REF,
            wallet=None,
            local_recurrence_amount=Decimal("0"),
            is_first_iva_period=True,
            decided_at=_PRESENTED_AT,
            authority=operation,
        )
        assert isinstance(decision, IvaCompensationReconciliationDecision)
        assert validate_iva_compensation_reconciliation_decision(decision, authority=operation) is decision

        wrong_decision = IvaCompensationReconciliationDecision(
            taxpayer_nif=_VALID_NIF,
            target_year=_HORIZON - 1,
            target_period=Period.from_year_and_code(_HORIZON - 1, "1T"),
            target_registry_snapshot_ref=wrong_ref,
            source_registry_snapshot_refs=(),
            selected_authority="missing",
            selected_amount=None,
            wallet_amount=None,
            local_recurrence_amount=None,
            override_amount=None,
            divergence="missing",
            blocked=True,
            stale_wallet=False,
            reason_identity="no_usable_authority",
            decided_at=_PRESENTED_AT,
        )
        with pytest.raises(ValueError, match="Modelo 303"):
            validate_iva_compensation_reconciliation_decision(wrong_decision, authority=operation)

        with pytest.raises(InternalInvariantError, match="explicit GovernedFactSource"):
            bad_state.validate_governed_facts(cast(Any, None))
