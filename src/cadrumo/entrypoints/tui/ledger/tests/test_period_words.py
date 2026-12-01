"""Records names a period in words ("anual", "1.er trimestre"), never by the registry's code ("0A", "1T")."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from .....application.operations.public_period import PublicPeriod
from .....core.config import override_settings
from .....core.filing_year import FilingYear
from .....core.i18n.render import tr
from .....core.period import Period
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.modelos.codes import ModeloCode
from ...aeat_sync.screen_presentation import declaration_address
from ..entries_common import PERIOD_CODES, period_label, period_options

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def test_every_period_choice_reads_in_words_and_still_submits_its_code() -> None:
    with override_settings(cadrumo_output_language="es"):
        options = period_options()
        annual = tr("application.modelo.finding_fact.period.annual")

    assert tuple(code for _label, code in options) == PERIOD_CODES
    assert all(label != code for label, code in options)
    assert dict((code, label) for label, code in options)["0A"] == annual


def test_a_named_period_carries_its_words_and_year_not_its_code() -> None:
    year = filing_year_envelope().horizon
    with override_settings(cadrumo_output_language="es"):
        label = period_label(PublicPeriod(filing_year=year, code="1T"))
        quarter = tr("application.modelo.finding_fact.period.quarter_1")

    assert quarter in label
    assert str(year) in label
    assert "1T" not in label.split()


@dataclass
class _Row:
    modelo: ModeloCode
    filing_year: FilingYear
    period: Period


def test_an_aeat_sync_declaration_is_addressed_by_its_period_in_words() -> None:
    year = filing_year_envelope().horizon
    with override_settings(cadrumo_output_language="es"):
        address = declaration_address(_Row(ModeloCode("390"), year, Period.from_year_and_code(year, "0A")))
        annual = tr("application.modelo.finding_fact.period.annual")

    assert annual in address
    assert "0A" not in address.split()
