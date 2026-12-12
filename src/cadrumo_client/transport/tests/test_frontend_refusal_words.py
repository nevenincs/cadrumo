"""A timeout and a busy subject reach the operator as sentences, never as their bare reason tokens."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from cadrumo.core.errors.error_codes import resolve_error_message
from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...contracts.contracts import RefusalCode
from ..frontend_client_contracts import FrontendRefusedError

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter]

_HOLDER = "ab" * 32
_STARTED = datetime.now(UTC).replace(second=0, microsecond=0)
_RELEASED = _STARTED + timedelta(minutes=4)


def test_a_timeout_says_the_outcome_is_unknown_and_to_list_the_records_first() -> None:
    message = resolve_error_message(FrontendRefusedError(RefusalCode.TIMEOUT.value))

    assert message != RefusalCode.TIMEOUT.value
    assert "ledger evidence list" in message


def test_a_busy_subject_names_its_holder_when_it_began_and_when_it_is_released_at_the_latest() -> None:
    refused = FrontendRefusedError(
        AccessDenialCode.SUBJECT_BUSY.value,
        holder_operation_id=_HOLDER,
        holder_started_at=_STARTED,
        holder_releases_by=_RELEASED,
    )

    message = resolve_error_message(refused)

    assert _HOLDER in message
    assert _STARTED.isoformat() in message
    assert _RELEASED.isoformat() in message
    assert "ledger evidence list" in message
    assert refused.context is not None
    assert refused.context["holder_releases_by"] == _RELEASED.isoformat()


def test_a_holder_with_no_release_bound_is_named_without_inventing_one() -> None:
    message = resolve_error_message(
        FrontendRefusedError(
            AccessDenialCode.SUBJECT_BUSY.value, holder_operation_id=_HOLDER, holder_started_at=_STARTED
        )
    )

    assert _HOLDER in message
    assert _STARTED.isoformat() in message
    assert _RELEASED.isoformat() not in message


def test_a_busy_subject_with_no_holder_keeps_the_plain_sentence() -> None:
    message = resolve_error_message(FrontendRefusedError(AccessDenialCode.SUBJECT_BUSY.value))

    assert message != AccessDenialCode.SUBJECT_BUSY.value
    assert "ledger evidence list" not in message
