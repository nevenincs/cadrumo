"""A refusal whose step cannot be served keeps its code, its sentence and its context."""

from __future__ import annotations

import logging

import pytest
from pydantic import ValidationError

from cadrumo.tests.log_records import delivered_records

from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...aggregation.errors import RetencionesWindowEmptyError
from ..error_detail import build_operation_error_detail
from ..next_step import OperationNextStepV1, OperationOpenProfileFieldStepV1

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_LOGGER_NAME = "cadrumo.application.operations.error_detail"
_PRIVATE = "PRIVATE FIELD PATH"


def _served(_language: OutputLanguage) -> OperationNextStepV1:
    return OperationOpenProfileFieldStepV1(path="withholding.has_employees", words="Open it")


def _unaddressable(_language: OutputLanguage) -> OperationNextStepV1:
    return OperationOpenProfileFieldStepV1(path=_PRIVATE, words="Open it")


def _refusal(*, further: bool) -> RetencionesWindowEmptyError:
    return RetencionesWindowEmptyError(
        tr("application.aggregation.retenciones.window_empty_work"),
        context={"modelo": "111", "period": "1T", "filing_year": _HORIZON - 1},
        next_step=_served if further else _unaddressable,
        further_steps=(_unaddressable,) if further else (),
    )


@pytest.mark.parametrize("further", [False, True])
def test_a_step_that_cannot_be_addressed_costs_only_the_steps(further: bool, caplog: pytest.LogCaptureFixture) -> None:
    with pytest.raises(ValidationError):
        _unaddressable(OutputLanguage.ES)

    with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
        detail = build_operation_error_detail(_refusal(further=further))

    assert detail is not None
    assert detail.refusal_words is not None and "111" in detail.refusal_words
    assert {entry.key for entry in detail.context} >= {"modelo", "period", "filing_year"}
    assert detail.next_step is None and detail.further_steps == ()
    (record,) = delivered_records(caplog, _LOGGER_NAME)
    assert "ValidationError" in record.getMessage()
    assert _PRIVATE not in record.getMessage() and _PRIVATE not in detail.model_dump_json()
