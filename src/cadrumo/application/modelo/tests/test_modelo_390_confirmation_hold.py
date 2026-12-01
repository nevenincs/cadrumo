"""The workbench read says, in words, while the Modelo 390 confirmation cannot be given yet."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID

import pytest

from ....core.external_constants import OutputLanguage
from ....core.period import Period
from ....core.time.clock import MADRID_TZ, frozen_clock
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tax_id_format import runtime_tax_id_format
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..edit_admission import RESPONSIBLE_OWNER
from ..edit_models import ModeloEditDomainRefusalV1, ModeloEditRefusalCode, ModeloEditRefusedV1
from ..m303_exonerado_390_applicability_attestation import (
    modelo_390_attestation_first_day,
    modelo_390_attestation_observable_at,
)
from ..work_form_service import modelo_work_form_load
from ..workbench_projection import (
    ModeloWorkbenchFormProjectionV1,
    project_modelo_workbench_form,
    restore_modelo_workbench_form,
)
from ..workbench_read import ModeloWorkbenchFormReadV1, modelo_390_confirmation_hold
from .work_form_fixture import built_form

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PERIOD = Period.from_year_and_code(filing_year_envelope().horizon, "4T")
_LAST_DAY = datetime.combine(_PERIOD.end_date, time(12), tzinfo=UTC)
_FIRST_DAY = modelo_390_attestation_first_day(_PERIOD)
_MADRID_MIDNIGHT = datetime.combine(_FIRST_DAY, time(0), tzinfo=MADRID_TZ).astimezone(UTC)


def test_the_last_quarter_is_first_admitted_on_new_years_day() -> None:
    assert date(_PERIOD.filing_year + 1, 1, 1) == _FIRST_DAY


@pytest.mark.parametrize("language", list(OutputLanguage))
@pytest.mark.parametrize("instant", [_LAST_DAY - timedelta(days=1), _LAST_DAY], ids=["before", "last-day"])
def test_an_open_period_holds_the_confirmation_with_its_reason_in_words(
    language: OutputLanguage, instant: datetime
) -> None:
    with frozen_clock(instant):
        hold = modelo_390_confirmation_hold(_PERIOD, language=language)

    assert hold is not None
    assert hold.reason == "period_open"
    assert hold.words.strip()
    assert "%{" not in hold.words
    # The words name the first day admitted, which falls in the next year for the last quarter.
    assert str(_FIRST_DAY.year) in hold.words


def test_the_words_name_the_first_admitted_day_not_the_last_day_of_the_period() -> None:
    with frozen_clock(_LAST_DAY):
        hold = modelo_390_confirmation_hold(_PERIOD, language=OutputLanguage.ES)

    assert hold is not None
    assert str(_FIRST_DAY.year) in hold.words
    assert str(_PERIOD.end_date.year) in hold.words  # the period's own words name its year
    assert f"{_FIRST_DAY.day} " in hold.words
    assert f"{_PERIOD.end_date.day} " not in hold.words


@pytest.mark.parametrize(
    "instant",
    [_MADRID_MIDNIGHT, _LAST_DAY + timedelta(days=40)],
    ids=["peninsular-midnight", "after"],
)
def test_once_the_period_ends_nothing_holds_the_confirmation(instant: datetime) -> None:
    with frozen_clock(instant):
        assert modelo_390_confirmation_hold(_PERIOD, language=OutputLanguage.ES) is None


def test_the_period_ends_at_peninsular_midnight_not_utc_midnight() -> None:
    before = _MADRID_MIDNIGHT - timedelta(minutes=1)
    utc_midnight = datetime.combine(_FIRST_DAY, time(0), tzinfo=UTC)

    assert not modelo_390_attestation_observable_at(observed_at=before, captured_at=before, period=_PERIOD)
    assert modelo_390_attestation_observable_at(
        observed_at=_MADRID_MIDNIGHT, captured_at=_MADRID_MIDNIGHT, period=_PERIOD
    )
    # UTC midnight falls after peninsular midnight, so it is admitted too.
    assert modelo_390_attestation_observable_at(observed_at=utc_midnight, captured_at=utc_midnight, period=_PERIOD)


@pytest.mark.parametrize("offset", [timedelta(days=-1), timedelta(0), timedelta(days=1)])
def test_the_hold_agrees_with_what_admission_would_refuse(offset: timedelta) -> None:
    """The read and the admission judge the same instant by the same rule, so the window never offers a refusal."""
    instant = _LAST_DAY + offset
    with frozen_clock(instant):
        held = modelo_390_confirmation_hold(_PERIOD, language=OutputLanguage.EN) is not None

    assert held is not modelo_390_attestation_observable_at(observed_at=instant, captured_at=instant, period=_PERIOD)


def test_the_public_projection_carries_the_hold_unchanged(operation: PinnedAuthorityOperation) -> None:
    form = built_form(operation, "303", _PERIOD.filing_year, "4T", entered=frozenset(), language=OutputLanguage.EN)
    with frozen_clock(_LAST_DAY - timedelta(days=1)):
        hold = modelo_390_confirmation_hold(_PERIOD, language=OutputLanguage.EN)
    read = ModeloWorkbenchFormReadV1(
        load=modelo_work_form_load(form, verified=False, filed=False),
        admission=ModeloEditRefusedV1(
            refusal=ModeloEditDomainRefusalV1(
                code=ModeloEditRefusalCode.ADMISSION_DENIED,
                facts=("current_calculation_revision_id",),
                responsible_owner=RESPONSIBLE_OWNER,
                reconsideration_condition="calculate the declaration first",
            )
        ),
        calculation_revision_id=None,
        verification_report_id=None,
        asks_m303_evidence=True,
        asks_modelo_390=True,
        registry_revision_id=form.registry_revision_id,
        tax_id_format=runtime_tax_id_format(authority=operation),
        modelo_390_hold=hold,
    )

    projection = project_modelo_workbench_form(
        UUID("13000000-0000-4000-8000-000000000456"), read.load.form.work_unit_id, read
    )

    assert projection.modelo_390_hold == hold
    public = ModeloWorkbenchFormProjectionV1.model_validate_json(projection.model_dump_json())
    assert restore_modelo_workbench_form(public).modelo_390_hold == hold
