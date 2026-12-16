"""Bounded profile edits preserve the effective answers around the edit."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from pydantic import ValidationError

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.user_profile.errors import ProfileSchemaValidationError
from ....domain.user_profile.values import (
    ProfileFactEffectiveWindow,
    ProfileSetupState,
    UserProfileFact,
    UserProfileRecord,
    create_user_profile_record,
)
from ...modelo.declaration_targets import declaration_targets
from ..fact_write import _judge_bounded_field_change
from ..projections import record_to_path_values

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PATH = "iva.intracommunity_operations_exceed_50000_eur"
_PROFILE = "00000000-0000-4000-8000-000000000000"
_YEAR = filing_year_envelope().horizon
_WINDOW = ProfileFactEffectiveWindow(valid_from=date(_YEAR, 3, 1), valid_to=date(_YEAR, 5, 31))
_DAY = timedelta(days=1)


def _record(operation: PinnedAuthorityOperation, *facts: UserProfileFact) -> UserProfileRecord:
    return create_user_profile_record(
        context=operation.profile_create_context(),
        profile_id=_PROFILE,
        facts=facts,
        setup_state=ProfileSetupState.INCOMPLETE,
    )


def _edit(operation: PinnedAuthorityOperation, record: UserProfileRecord) -> UserProfileRecord:
    judged = _judge_bounded_field_change(
        _PROFILE, record, _PATH, "true", _WINDOW, schema=operation.profile_schema(), authority=operation
    )
    return _record(operation, *judged.facts)


def test_inclusive_boundaries_override_overlaps_and_leave_surrounding_facts(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    unrelated = UserProfileFact(path="iva.does_intracomunitario", value=True)
    later = UserProfileFact(path=_PATH, value=True, valid_from=date(_YEAR, 7, 1))
    before = _record(
        authority_operation,
        UserProfileFact(path=_PATH, value=True),
        UserProfileFact(path=_PATH, value=True, valid_from=date(_YEAR, 2, 1), valid_to=date(_YEAR, 6, 15)),
        UserProfileFact(path=_PATH, value=False, valid_from=date(_YEAR, 4, 1), valid_to=date(_YEAR, 6, 30)),
        later,
        unrelated,
    )
    after = _edit(authority_operation, before)

    assert unrelated in after.facts
    assert later in after.facts
    for outside in (
        date(_YEAR, 1, 31),
        _WINDOW.valid_from - _DAY,
        _WINDOW.valid_to + _DAY,
        date(_YEAR, 6, 16),
        date(_YEAR, 7, 1),
    ):
        assert record_to_path_values(after, as_of=outside) == record_to_path_values(before, as_of=outside)
    for inside in (_WINDOW.valid_from, date(_YEAR, 4, 1), _WINDOW.valid_to):
        assert record_to_path_values(after, as_of=inside)[_PATH] == "true"
    assert _edit(authority_operation, after).facts == after.facts


def test_an_unanswered_fact_stays_unanswered_outside_the_window(authority_operation: PinnedAuthorityOperation) -> None:
    after = _edit(authority_operation, _record(authority_operation))

    assert _PATH not in record_to_path_values(after, as_of=_WINDOW.valid_from - _DAY)
    assert record_to_path_values(after, as_of=_WINDOW.valid_from)[_PATH] == "true"
    assert record_to_path_values(after, as_of=_WINDOW.valid_to)[_PATH] == "true"
    assert _PATH not in record_to_path_values(after, as_of=_WINDOW.valid_to + _DAY)


def test_modelo_349_declaration_periods_use_the_fact_at_period_end(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    before = _record(
        authority_operation,
        UserProfileFact(path="identity.tax_id", value="00000000T"),
        UserProfileFact(path="taxpayer_type.entity_type", value="natural_person"),
        UserProfileFact(path="tax_residence.jurisdiction_scope", value="common_regime"),
        UserProfileFact(path="iva.does_intracomunitario", value=True),
        UserProfileFact(path="iva.regime", value="GENERAL"),
        UserProfileFact(path="iva.redeme_enrolled", value=False),
        UserProfileFact(path="iva.cash_accounting_regime_enrolled", value=False),
        UserProfileFact(path="iva.voluntary_sii_enrolled", value=False),
        UserProfileFact(path=_PATH, value=False),
    )
    targets = declaration_targets(authority_operation, profile=_edit(authority_operation, before))
    codes = {
        target.period.registry_token
        for target in targets
        if target.modelo == "349" and target.period.filing_year == _YEAR
    }

    assert {"03", "04", "05", "2T", "3T", "4T"} <= codes
    assert codes.isdisjoint({"01", "02", "06", "1T"})


def test_bounded_edit_refuses_a_nondated_field(authority_operation: PinnedAuthorityOperation) -> None:
    with pytest.raises(ProfileSchemaValidationError, match="does not support"):
        _judge_bounded_field_change(
            _PROFILE,
            _record(authority_operation),
            "identity.tax_id",
            "00000000T",
            _WINDOW,
            schema=authority_operation.profile_schema(),
            authority=authority_operation,
        )


def test_effective_interval_refuses_reversed_dates() -> None:
    with pytest.raises(ValidationError, match="valid_from is after valid_to"):
        ProfileFactEffectiveWindow(valid_from=_WINDOW.valid_to, valid_to=_WINDOW.valid_from)
