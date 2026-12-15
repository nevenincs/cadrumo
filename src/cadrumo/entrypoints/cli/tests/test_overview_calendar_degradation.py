"""The overview calendar's optional-evidence loaders degrade, never hard-refuse.

A live run found `overview calendar` hard-refused for a never-filed taxpayer with
`Local modelo event evidence is unavailable for this calendar row` — the
same operability class the backlog work-unit fix addressed. The three calendar-evidence loaders enrich the
schedule-derived calendar with observed AEAT events and filing evidence; when
their optional persisted state cannot be loaded they must DEGRADE to a
schedule-only calendar with a WARNING notice (over-reporting an obligation as
still due — the safe direction), not refuse the whole surface.

These tests force each loader's dependency to raise and assert the loader
returns empty rows plus a notice rather than raising a `typer.BadParameter`.
"""

from __future__ import annotations

from datetime import date

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....application.overview.calendar_models import OverviewCalendarRange
from ....core.json_contract import NoticeSeverity
from ...adapter_composition_work_ports import build_expedientes_ports
from ...overview_evidence_composition import (
    local_calendar_filing_evidence,
    local_live_calendar_events,
    local_modelo_record_calendar_events,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_RANGE = OverviewCalendarRange(from_date=date(2025, 1, 1), to_date=date(2025, 12, 31))


def test_live_events_loader_degrades_to_notice() -> None:
    with bundled_indexed_authority().operation() as operation:
        events, notice = local_live_calendar_events(
            "bogus-bucket",
            _RANGE,
            as_of=date(2025, 6, 1),
            expedientes_ports=build_expedientes_ports(bucket_id="bogus-bucket"),
            operation=operation,
        )
    assert events == ()
    assert notice is not None
    assert notice.severity is NoticeSeverity.WARNING
    assert notice.code == "overview.calendar_live_events_degraded"


def test_modelo_record_events_loader_degrades_to_notice() -> None:
    with bundled_indexed_authority().operation() as operation:
        events, notice = local_modelo_record_calendar_events("bogus-bucket", _RANGE, operation=operation)
    assert events == ()
    assert notice is not None
    assert notice.severity is NoticeSeverity.WARNING
    assert notice.code == "overview.calendar_modelo_events_degraded"


def test_filing_evidence_loader_degrades_to_notice() -> None:
    with bundled_indexed_authority().operation() as operation:
        evidence, notice = local_calendar_filing_evidence("bogus-bucket", (), operation=operation)
    assert evidence == ()
    assert notice is not None
    assert notice.severity is NoticeSeverity.WARNING
    assert notice.code == "overview.calendar_filing_evidence_degraded"
