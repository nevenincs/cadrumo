"""A command that stops waiting names the running operation by its words and start time, never its identity."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from cadrumo.application.operations.definition_wording import operation_name
from cadrumo.core.errors.error_codes import resolve_error_message
from cadrumo.core.operations import OperationEffect
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo_client.commands.errors import started_words
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationProgress
from cadrumo_client.commands.registered_operation_errors import registered_operation_still_running

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_OPERATION_ID = "da097a87" + "0" * 56
_STARTED = datetime(filing_year_envelope().horizon, 12, 2, 17, 5, tzinfo=UTC)


def test_the_still_running_message_names_the_operation_and_when_it_started_without_its_id() -> None:
    """The served name and local start time are said; the 64-hex identity stays out of the message."""
    progress = RegisteredOperationProgress(effect=OperationEffect.UNKNOWN, started_at=_STARTED)

    error = registered_operation_still_running(_OPERATION_ID, "ledger.import", progress, None)
    message = resolve_error_message(error)

    assert operation_name("ledger.import") in message
    assert started_words(_STARTED) in message
    assert "da097a87" not in message
    assert error.context is not None
    assert error.context["operation_id"] == _OPERATION_ID
    assert error.context["effect"] == "unknown"


def test_the_start_time_is_said_in_local_time() -> None:
    """The time is the computer's own clock, not UTC."""
    local = _STARTED.astimezone()

    assert f"{local.hour:02d}:{local.minute:02d}" in started_words(_STARTED)


def test_an_operation_no_catalogue_words_is_named_by_its_start_time_alone() -> None:
    """A run of an unworded operation still reads without an identity."""
    progress = RegisteredOperationProgress(started_at=_STARTED)

    error = registered_operation_still_running(_OPERATION_ID, "retired.operation", progress, None)
    message = resolve_error_message(error)

    assert started_words(_STARTED) in message
    assert "retired.operation" not in message
    assert "da097a87" not in message
