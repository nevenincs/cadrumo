"""Per-area AEAT sync staleness, judged through the real status reader.

The expected days are written here independently of the constants under test:
notifications 7, IVA wallet 30, and census, filed declarations, expedientes and identity checks 90.
An area is possibly stale once its last successful capture is STRICTLY older than its
horizon, so each boundary is exercised from both sides.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from ....core.period import Period
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope, revision_serving_period
from ....tests.aeat_literal_fixtures import CENSO_SOURCE_URL_FIXTURE
from ...calculations.ports import FiledDeclaracionObservationProtocol
from ...overview.calendar_models import (
    OverviewAeatEvidenceConcern,
    OverviewAeatSubmissionState,
    OverviewCalendarFilingEvidence,
)
from ...overview.evidence import (
    AeatCalendarEvidenceSources,
    CalendarEvidenceReadOutcome,
    LocalCalendarEvidenceSources,
    build_calendar_evidence_projection,
)
from ...overview.home import HomeAvailability, HomeZoneState
from ...overview.tests.calendar_test_support import modelo_record
from ...user_profile.censal_observation import CensalObservation, CensalObservationAddress, CensalObservationIdentity
from ..workspace import (
    AeatSyncAreaState,
    AeatSyncFiledDifference,
    AeatSyncFiledLocalRecord,
    AeatSyncFiledMatch,
    AeatSyncFiledRemoteRead,
    AeatSyncFiledRowV1,
    AeatSyncSelectionScopeV1,
    AeatSyncStatusArea,
    AeatSyncStatusV1,
)
from ..workspace_reader import (
    AeatSyncAreaAttempt,
    AeatSyncExpedientesCapture,
    AeatSyncNotificationsCapture,
    AeatSyncStatusSources,
    read_aeat_sync_status,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
# The exercise the shared calendar fixtures file under; the joined rows below must meet it.
_FILED_YEAR = modelo_record().filing_year
_NOW = datetime(_YEAR, 10, 29, 12, 0, tzinfo=UTC)
_SUBJECT = "X0001500M"
_UNREADABLE = "aeat_sync.status.store_unreadable"
_YEARS = tuple(sorted({_FILED_YEAR, _YEAR}))

_HORIZON_DAYS = {
    AeatSyncStatusArea.NOTIFICATIONS: 7,
    AeatSyncStatusArea.IVA_WALLET: 30,
    AeatSyncStatusArea.CENSUS: 90,
    AeatSyncStatusArea.FILED_DECLARATIONS: 90,
    AeatSyncStatusArea.IDENTITY_CHECKS: 90,
    AeatSyncStatusArea.EXPEDIENTES: 90,
}


def _census(captured_at: datetime) -> CensalObservation:
    return CensalObservation(
        identity=CensalObservationIdentity(nif=_SUBJECT),
        domicilio_fiscal=CensalObservationAddress(codigo_postal="28001"),
        domicilio_notificacion=CensalObservationAddress(),
        captured_at=captured_at,
        source_url=CENSO_SOURCE_URL_FIXTURE,
    )


def _filed_evidence(
    captured_at: datetime | None,
    *,
    availability: HomeAvailability = HomeAvailability.AVAILABLE,
    observations: tuple[FiledDeclaracionObservationProtocol, ...] = (),
):
    """Join stored register captures taken at ``captured_at`` through the calendar's own provider."""
    observable = availability in {HomeAvailability.AVAILABLE, HomeAvailability.STALE}
    return build_calendar_evidence_projection(
        local=CalendarEvidenceReadOutcome(
            state=HomeZoneState(availability=HomeAvailability.AVAILABLE),
            value=LocalCalendarEvidenceSources(),
        ),
        aeat=CalendarEvidenceReadOutcome(
            state=HomeZoneState(
                availability=availability,
                observed_at=captured_at if observable else None,
                reason_code=None if availability is HomeAvailability.AVAILABLE else _UNREADABLE,
            ),
            value=AeatCalendarEvidenceSources(filed_declaration_observations=observations) if observable else None,
        ),
        expected_tax_id=_SUBJECT,
    )


def _sources_captured_at(area: AeatSyncStatusArea, captured_at: datetime) -> AeatSyncStatusSources:
    """Sources in which only ``area`` holds a capture, taken at ``captured_at``."""
    match area:
        case AeatSyncStatusArea.CENSUS:
            return AeatSyncStatusSources(census_observation=_census(captured_at))
        case AeatSyncStatusArea.FILED_DECLARATIONS:
            return AeatSyncStatusSources(filed_evidence=_filed_evidence(captured_at))
        case AeatSyncStatusArea.NOTIFICATIONS:
            return AeatSyncStatusSources(
                notifications=AeatSyncNotificationsCapture(captured_at=captured_at, unread_count=0)
            )
        case AeatSyncStatusArea.IVA_WALLET:
            return AeatSyncStatusSources(iva_wallet_captured_at=captured_at)
        case AeatSyncStatusArea.IDENTITY_CHECKS:
            return AeatSyncStatusSources(identity_checked_at=captured_at)
        case AeatSyncStatusArea.EXPEDIENTES:
            return AeatSyncStatusSources(
                expedientes=AeatSyncExpedientesCapture(captured_at=captured_at, declaration_count=0)
            )
        case AeatSyncStatusArea.BORRADOR_100:
            return AeatSyncStatusSources(borrador_imported_at=captured_at)


def _status(sources: AeatSyncStatusSources) -> AeatSyncStatusV1:
    return read_aeat_sync_status(
        observed_at=_NOW,
        sources=sources,
        filed_declaration_years=_YEARS,
        iva_wallet_years=_YEARS,
        borrador_import_years=_YEARS,
        selection_scope=AeatSyncSelectionScopeV1(areas=(), filed_declaration_modelos=()),
    )


def _area(status: AeatSyncStatusV1, area: AeatSyncStatusArea):
    return next(item for item in status.areas if item.area is area)


@pytest.mark.parametrize("area", tuple(_HORIZON_DAYS))
@pytest.mark.parametrize(
    ("age_offset", "state"),
    (
        (timedelta(days=-1), AeatSyncAreaState.CURRENT),
        (timedelta(0), AeatSyncAreaState.CURRENT),
        (timedelta(seconds=-1), AeatSyncAreaState.CURRENT),
        (timedelta(seconds=1), AeatSyncAreaState.POSSIBLY_STALE),
        (timedelta(days=1), AeatSyncAreaState.POSSIBLY_STALE),
    ),
    ids=("a day inside", "exactly at the horizon", "a second inside", "a second past", "a day past"),
)
def test_each_area_turns_possibly_stale_only_strictly_after_its_horizon(
    area: AeatSyncStatusArea, age_offset: timedelta, state: AeatSyncAreaState
) -> None:
    horizon = timedelta(days=_HORIZON_DAYS[area])
    captured_at = _NOW - horizon - age_offset

    row = _area(_status(_sources_captured_at(area, captured_at)), area)

    assert row.state is state
    assert row.last_brought_at == captured_at
    assert row.stale_after_days == _HORIZON_DAYS[area]


@pytest.mark.parametrize("area", tuple(AeatSyncStatusArea))
def test_a_capture_made_just_now_is_current_and_one_from_the_future_is_not_stale(area: AeatSyncStatusArea) -> None:
    for captured_at in (_NOW, _NOW + timedelta(hours=1)):
        row = _area(_status(_sources_captured_at(area, captured_at)), area)

        assert row.state is AeatSyncAreaState.CURRENT
        assert row.last_brought_at == captured_at


def test_borrador_100_has_no_ruled_horizon_so_it_is_never_judged_stale() -> None:
    imported_at = _NOW - timedelta(days=3650)

    row = _area(
        _status(_sources_captured_at(AeatSyncStatusArea.BORRADOR_100, imported_at)), AeatSyncStatusArea.BORRADOR_100
    )

    assert row.state is AeatSyncAreaState.CURRENT
    assert row.stale_after_days is None
    assert row.last_brought_at == imported_at


def test_horizons_differ_by_area_for_one_capture_age() -> None:
    """Twenty days is past the notifications horizon only, inside the IVA wallet's and the 90-day areas'."""
    captured_at = _NOW - timedelta(days=20)
    sources = AeatSyncStatusSources(
        census_observation=_census(captured_at),
        identity_checked_at=captured_at,
        notifications=AeatSyncNotificationsCapture(captured_at=captured_at, unread_count=0),
        iva_wallet_captured_at=captured_at,
        filed_evidence=_filed_evidence(captured_at),
    )

    states = {item.area: item.state for item in _status(sources).areas}

    assert states == {
        AeatSyncStatusArea.CENSUS: AeatSyncAreaState.CURRENT,
        AeatSyncStatusArea.IDENTITY_CHECKS: AeatSyncAreaState.CURRENT,
        AeatSyncStatusArea.NOTIFICATIONS: AeatSyncAreaState.POSSIBLY_STALE,
        AeatSyncStatusArea.IVA_WALLET: AeatSyncAreaState.CURRENT,
        AeatSyncStatusArea.FILED_DECLARATIONS: AeatSyncAreaState.CURRENT,
        AeatSyncStatusArea.EXPEDIENTES: AeatSyncAreaState.NEVER_BROUGHT,
        AeatSyncStatusArea.BORRADOR_100: AeatSyncAreaState.NEVER_BROUGHT,
    }


def test_a_fresh_profile_has_every_area_never_brought_in_run_order() -> None:
    status = _status(AeatSyncStatusSources())

    assert [item.area for item in status.areas] == [
        AeatSyncStatusArea.CENSUS,
        AeatSyncStatusArea.IDENTITY_CHECKS,
        AeatSyncStatusArea.NOTIFICATIONS,
        AeatSyncStatusArea.IVA_WALLET,
        AeatSyncStatusArea.FILED_DECLARATIONS,
        AeatSyncStatusArea.EXPEDIENTES,
        AeatSyncStatusArea.BORRADOR_100,
    ]
    assert {item.state for item in status.areas} == {AeatSyncAreaState.NEVER_BROUGHT}
    assert all(item.last_brought_at is None for item in status.areas)
    assert (status.filed_declaration_years, status.iva_wallet_years) == (_YEARS, _YEARS)


def test_an_unreadable_store_is_unavailable_even_when_a_capture_time_is_known() -> None:
    """A time the store cannot confirm is not proof, and unavailable is not never brought."""
    sources = AeatSyncStatusSources(
        iva_wallet_captured_at=_NOW,
        unreadable={AeatSyncStatusArea.IVA_WALLET: _UNREADABLE, AeatSyncStatusArea.NOTIFICATIONS: _UNREADABLE},
    )

    status = _status(sources)

    wallet = _area(status, AeatSyncStatusArea.IVA_WALLET)
    assert (wallet.state, wallet.refusal, wallet.last_brought_at) == (AeatSyncAreaState.UNAVAILABLE, _UNREADABLE, None)
    notifications = _area(status, AeatSyncStatusArea.NOTIFICATIONS)
    assert notifications.state is AeatSyncAreaState.UNAVAILABLE
    assert _area(status, AeatSyncStatusArea.CENSUS).state is AeatSyncAreaState.NEVER_BROUGHT


@pytest.mark.parametrize(
    ("availability", "state"),
    (
        (HomeAvailability.NEVER_CAPTURED, AeatSyncAreaState.NEVER_BROUGHT),
        (HomeAvailability.UNAVAILABLE, AeatSyncAreaState.UNAVAILABLE),
        (HomeAvailability.STALE, AeatSyncAreaState.CURRENT),
    ),
)
def test_filed_declarations_keep_never_captured_unreadable_and_captured_apart(
    availability: HomeAvailability, state: AeatSyncAreaState
) -> None:
    captured_at = _NOW - timedelta(days=1)

    row = _area(
        _status(AeatSyncStatusSources(filed_evidence=_filed_evidence(captured_at, availability=availability))),
        AeatSyncStatusArea.FILED_DECLARATIONS,
    )

    assert row.state is state
    if state is AeatSyncAreaState.CURRENT:
        assert (row.last_brought_at, row.refusal) == (captured_at, None)
    elif state is AeatSyncAreaState.UNAVAILABLE:
        assert (row.last_brought_at, row.refusal) == (None, _UNREADABLE)
    else:
        assert (row.last_brought_at, row.refusal) == (None, None)
    assert (row.filed_periods is not None) is (state is AeatSyncAreaState.CURRENT)


def test_filed_periods_partition_matched_aeat_only_local_only_and_differing() -> None:
    from ...overview.tests.calendar_test_support import filed_declaration_observation

    first = filed_declaration_observation(artefacts=())
    second = replace(
        filed_declaration_observation(artefacts=(), expediente_id="22222222222222222222"),
        _period=Period.from_year_and_code(_FILED_YEAR, "2T"),
    )
    captured_at = _NOW - timedelta(days=2)
    joined = _filed_evidence(captured_at, observations=(first, second))
    contested = OverviewCalendarFilingEvidence(
        modelo="130",
        filing_year=_FILED_YEAR,
        period=Period.from_year_and_code(_FILED_YEAR, "1T"),
        aeat_submission_state=OverviewAeatSubmissionState.SUBMITTED_OBSERVED,
        aeat_evidence_conflict_reference_ids=("conflicting-register-row",),
    )
    filings = (
        modelo_record(),
        modelo_record(period=Period.from_year_and_code(_FILED_YEAR, "3T")),
        modelo_record(modelo="130"),
    )

    row = _area(
        _status(
            AeatSyncStatusSources(
                filings=filings,
                filed_evidence=replace(joined, evidence=(*joined.evidence, contested)),
            )
        ),
        AeatSyncStatusArea.FILED_DECLARATIONS,
    )

    assert row.filed_periods is not None
    assert (
        row.filed_periods.matched,
        row.filed_periods.aeat_only,
        row.filed_periods.local_only,
        row.filed_periods.differing,
    ) == (1, 1, 1, 1)


def test_an_observed_empty_register_reports_every_local_filing_as_local_only() -> None:
    row = _area(
        _status(
            AeatSyncStatusSources(filings=(modelo_record(),), filed_evidence=_filed_evidence(_NOW - timedelta(days=1)))
        ),
        AeatSyncStatusArea.FILED_DECLARATIONS,
    )

    assert row.filed_periods is not None
    assert (row.filed_periods.matched, row.filed_periods.aeat_only, row.filed_periods.local_only) == (0, 0, 1)


def test_notifications_carry_their_unread_count_and_other_areas_carry_none() -> None:
    sources = AeatSyncStatusSources(
        notifications=AeatSyncNotificationsCapture(captured_at=_NOW - timedelta(days=1), unread_count=3),
    )

    status = _status(sources)

    assert _area(status, AeatSyncStatusArea.NOTIFICATIONS).unread_notification_count == 3
    assert {
        item.unread_notification_count for item in status.areas if item.area is not AeatSyncStatusArea.NOTIFICATIONS
    } == {None}


def test_a_failed_attempt_without_any_capture_is_still_never_brought() -> None:
    attempted_at = _NOW - timedelta(hours=2)

    row = _area(
        _status(AeatSyncStatusSources(filed_attempt=AeatSyncAreaAttempt(attempted_at=attempted_at, succeeded=False))),
        AeatSyncStatusArea.FILED_DECLARATIONS,
    )

    assert row.state is AeatSyncAreaState.NEVER_BROUGHT
    assert (row.last_attempt_at, row.last_attempt_succeeded) == (attempted_at, False)
    assert row.last_brought_at is None


def test_the_status_round_trips_through_json_with_its_states_intact() -> None:
    status = _status(_sources_captured_at(AeatSyncStatusArea.NOTIFICATIONS, _NOW - timedelta(days=8)))

    restored = AeatSyncStatusV1.model_validate_json(status.model_dump_json())

    assert restored == status
    assert _area(restored, AeatSyncStatusArea.NOTIFICATIONS).state is AeatSyncAreaState.POSSIBLY_STALE


def test_a_filed_row_exposes_a_constrained_scalar_modelo_and_round_trips() -> None:
    row = AeatSyncFiledRowV1(
        modelo="303",
        filing_year=_YEAR,
        period="1T",
        match=AeatSyncFiledMatch.AEAT_ONLY,
        local_record=AeatSyncFiledLocalRecord.NONE,
        aeat_shown_at=_NOW,
    )

    schema = AeatSyncFiledRowV1.model_json_schema()["properties"]["modelo"]
    assert schema["type"] == "string"
    assert schema["pattern"] == r"^[0-9]{3}$"
    assert row.model_dump(mode="json")["modelo"] == "303"
    assert AeatSyncFiledRowV1.model_validate_json(row.model_dump_json()) == row


@pytest.mark.parametrize("modelo", [303, "30", "3030", "abc"])
def test_a_public_filed_row_refuses_invalid_modelo_values(modelo: object) -> None:
    with pytest.raises(ValidationError):
        AeatSyncFiledRowV1.model_validate(
            {
                "modelo": modelo,
                "filing_year": _YEAR,
                "period": "1T",
                "match": AeatSyncFiledMatch.AEAT_ONLY,
                "local_record": AeatSyncFiledLocalRecord.NONE,
                "aeat_shown_at": _NOW,
            }
        )


def _draft(modelo: str, period: Period, updated_at: datetime):
    from ....domain.modelos.codes import ModeloCode
    from ....domain.modelos.work_unit import WorkUnit, derive_work_unit_id
    from ...overview.tests.calendar_test_support import BUCKET_ID

    revision_id = str(revision_serving_period(modelo, period.filing_year, period.registry_token).id)
    return WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=BUCKET_ID,
            modelo=modelo,
            filing_year=period.filing_year,
            period=period,
            revision_id=revision_id,
        ),
        bucket_id=BUCKET_ID,
        modelo=ModeloCode(modelo),
        filing_year=period.filing_year,
        period=period,
        revision_id=revision_id,
        name=f"{modelo}-{period.filing_year}-{period.registry_token}",
        created_at=updated_at,
        updated_at=updated_at,
    )


def test_filed_rows_keep_the_local_record_aeat_observation_and_receipt_apart_per_match_group() -> None:
    from ...overview.tests.calendar_test_support import filed_declaration_observation

    second_quarter = Period.from_year_and_code(_FILED_YEAR, "2T")
    matched = filed_declaration_observation(artefacts=())
    aeat_only = replace(
        filed_declaration_observation(artefacts=(), expediente_id="22222222222222222222"),
        _period=second_quarter,
    )
    captured_at = _NOW - timedelta(days=2)
    joined = _filed_evidence(captured_at, observations=(matched, aeat_only))
    contested = OverviewCalendarFilingEvidence(
        modelo="130",
        filing_year=_FILED_YEAR,
        period=Period.from_year_and_code(_FILED_YEAR, "1T"),
        aeat_submission_state=OverviewAeatSubmissionState.SUBMITTED_OBSERVED,
        aeat_evidence_concerns=(OverviewAeatEvidenceConcern.INACTIVE_REGISTER,),
    )
    annual = Period.from_year_and_code(_FILED_YEAR, "0A")
    draft_at = _NOW - timedelta(days=5)
    lone_draft_at = _NOW - timedelta(days=6)
    first_filed = modelo_record()
    annual_filed = modelo_record(modelo="100", period=annual)

    area = _area(
        _status(
            AeatSyncStatusSources(
                filings=(first_filed, annual_filed),
                drafts=(
                    _draft("303", second_quarter, draft_at - timedelta(days=1)),
                    _draft("303", second_quarter, draft_at),
                    _draft("303", Period.from_year_and_code(_FILED_YEAR, "4T"), lone_draft_at),
                ),
                filed_evidence=replace(joined, evidence=(*joined.evidence, contested)),
            )
        ),
        AeatSyncStatusArea.FILED_DECLARATIONS,
    )

    assert area.filed_rows is not None
    rows = {(row.modelo, row.filing_year, row.period): row for row in area.filed_rows}
    assert set(rows) == {
        ("100", _FILED_YEAR, None),
        ("130", _FILED_YEAR, "1T"),
        ("303", _FILED_YEAR, "1T"),
        ("303", _FILED_YEAR, "2T"),
    }
    local_only, differing = rows[("100", _FILED_YEAR, None)], rows[("130", _FILED_YEAR, "1T")]
    matching, new_at_aeat = rows[("303", _FILED_YEAR, "1T")], rows[("303", _FILED_YEAR, "2T")]
    assert (local_only.match, local_only.local_record, local_only.local_record_at, local_only.aeat_shown_at) == (
        AeatSyncFiledMatch.LOCAL_ONLY,
        AeatSyncFiledLocalRecord.MARKED_FILED,
        annual_filed.filed_at,
        None,
    )
    assert (differing.match, differing.local_record, differing.aeat_shown_at, differing.differences) == (
        AeatSyncFiledMatch.DIFFERING,
        AeatSyncFiledLocalRecord.NONE,
        captured_at,
        (AeatSyncFiledDifference.STATUS,),
    )
    assert (matching.match, matching.local_record_at, matching.aeat_shown_at, matching.differences) == (
        AeatSyncFiledMatch.MATCHED,
        first_filed.filed_at,
        captured_at,
        (),
    )
    assert (new_at_aeat.match, new_at_aeat.local_record, new_at_aeat.local_record_at) == (
        AeatSyncFiledMatch.AEAT_ONLY,
        AeatSyncFiledLocalRecord.DRAFT,
        draft_at,
    )
    assert not any(row.receipt_confirmed for row in area.filed_rows)
    # No dependency answer was given, so no source read is offered; a receipt only where the register showed it.
    recapture, receipt = AeatSyncFiledRemoteRead.RECAPTURE, AeatSyncFiledRemoteRead.RECEIPT
    assert (local_only.remote_reads, local_only.read_period) == ((recapture,), "0A")
    assert (differing.remote_reads, differing.read_period) == ((recapture, receipt), "1T")
    assert (matching.remote_reads, new_at_aeat.remote_reads) == ((recapture, receipt), (recapture, receipt))
    assert area.filed_periods is not None
    assert (
        area.filed_periods.matched,
        area.filed_periods.aeat_only,
        area.filed_periods.local_only,
        area.filed_periods.differing,
    ) == (1, 1, 1, 1)


def test_a_verified_justificante_confirms_the_receipt_and_nothing_else() -> None:
    captured_at = _NOW - timedelta(days=1)
    joined = _filed_evidence(captured_at)
    verified = OverviewCalendarFilingEvidence(
        modelo="303",
        filing_year=_FILED_YEAR,
        period=Period.from_year_and_code(_FILED_YEAR, "3T"),
        aeat_submission_state=OverviewAeatSubmissionState.JUSTIFICANTE_VERIFIED,
        verified_justificante_csv="ABCDEF1234567890",
        justificante_verified=True,
    )

    area = _area(
        _status(AeatSyncStatusSources(filed_evidence=replace(joined, evidence=(verified,)))),
        AeatSyncStatusArea.FILED_DECLARATIONS,
    )

    assert area.filed_rows is not None
    (row,) = area.filed_rows
    assert (row.match, row.local_record, row.aeat_shown_at, row.receipt_confirmed) == (
        AeatSyncFiledMatch.AEAT_ONLY,
        AeatSyncFiledLocalRecord.NONE,
        captured_at,
        True,
    )
    assert row.remote_reads == (AeatSyncFiledRemoteRead.RECAPTURE,), "a verified receipt is not offered again"


def test_a_differing_row_never_carries_a_confirmed_receipt_even_when_its_evidence_says_verified() -> None:
    captured_at = _NOW - timedelta(days=1)
    joined = _filed_evidence(captured_at)
    period = Period.from_year_and_code(_FILED_YEAR, "3T")
    contested = OverviewCalendarFilingEvidence(
        modelo="303",
        filing_year=_FILED_YEAR,
        period=period,
        aeat_submission_state=OverviewAeatSubmissionState.JUSTIFICANTE_VERIFIED,
        aeat_evidence_concerns=(OverviewAeatEvidenceConcern.INACTIVE_REGISTER,),
        verified_justificante_csv="ABCDEF1234567890",
        justificante_verified=True,
    )

    area = _area(
        _status(AeatSyncStatusSources(filed_evidence=replace(joined, evidence=(contested,)))),
        AeatSyncStatusArea.FILED_DECLARATIONS,
    )

    assert area.filed_rows is not None
    (row,) = area.filed_rows
    assert (row.match, row.aeat_shown_at, row.differences, row.receipt_confirmed) == (
        AeatSyncFiledMatch.DIFFERING,
        captured_at,
        (AeatSyncFiledDifference.STATUS,),
        False,
    )


def test_a_filed_row_refuses_a_confirmed_receipt_on_a_differing_declaration() -> None:
    with pytest.raises(ValidationError, match="differing declaration cannot carry a confirmed receipt"):
        AeatSyncFiledRowV1(
            modelo="303",
            filing_year=_FILED_YEAR,
            period="3T",
            match=AeatSyncFiledMatch.DIFFERING,
            local_record=AeatSyncFiledLocalRecord.NONE,
            aeat_shown_at=_NOW,
            receipt_confirmed=True,
            differences=(AeatSyncFiledDifference.STATUS,),
        )


def test_no_filed_row_is_served_before_the_register_was_ever_read() -> None:
    area = _area(
        _status(
            AeatSyncStatusSources(
                filings=(modelo_record(),),
                filed_evidence=_filed_evidence(None, availability=HomeAvailability.NEVER_CAPTURED),
            )
        ),
        AeatSyncStatusArea.FILED_DECLARATIONS,
    )

    assert (area.filed_rows, area.filed_periods) == (None, None)


@pytest.mark.parametrize(
    ("match", "local_record", "aeat_shown_at", "differences"),
    (
        (AeatSyncFiledMatch.MATCHED, AeatSyncFiledLocalRecord.DRAFT, _NOW, ()),
        (AeatSyncFiledMatch.AEAT_ONLY, AeatSyncFiledLocalRecord.MARKED_FILED, _NOW, ()),
        (AeatSyncFiledMatch.LOCAL_ONLY, AeatSyncFiledLocalRecord.MARKED_FILED, _NOW, ()),
        (AeatSyncFiledMatch.DIFFERING, AeatSyncFiledLocalRecord.NONE, _NOW, ()),
        (AeatSyncFiledMatch.MATCHED, AeatSyncFiledLocalRecord.MARKED_FILED, _NOW, (AeatSyncFiledDifference.STATUS,)),
    ),
    ids=("matched draft", "aeat-only filed", "local-only shown", "differing without what", "matched with a difference"),
)
def test_a_filed_row_refuses_a_match_group_its_facts_contradict(
    match: AeatSyncFiledMatch,
    local_record: AeatSyncFiledLocalRecord,
    aeat_shown_at: datetime | None,
    differences: tuple[AeatSyncFiledDifference, ...],
) -> None:
    with pytest.raises(ValidationError):
        AeatSyncFiledRowV1(
            modelo="303",
            filing_year=_FILED_YEAR,
            period="1T",
            match=match,
            local_record=local_record,
            local_record_at=None if local_record is AeatSyncFiledLocalRecord.NONE else _NOW,
            aeat_shown_at=aeat_shown_at,
            differences=differences,
        )


def test_a_filed_row_offers_sources_exactly_where_the_dependency_answer_says_so() -> None:
    captured_at = _NOW - timedelta(days=1)
    joined = _filed_evidence(captured_at)
    first, second = (Period.from_year_and_code(_FILED_YEAR, code) for code in ("1T", "2T"))
    asked: list[tuple[str, int, str]] = []

    def declares(keys: tuple[tuple[str, int, str], ...]) -> frozenset[tuple[str, int, str]]:
        asked.extend(keys)
        return frozenset(key for key in keys if key[2] == "2T")

    shown = tuple(
        OverviewCalendarFilingEvidence(
            modelo="303",
            filing_year=_FILED_YEAR,
            period=period,
            aeat_submission_state=OverviewAeatSubmissionState.SUBMITTED_OBSERVED,
        )
        for period in (first, second)
    )
    area = _area(
        _status(AeatSyncStatusSources(filed_evidence=replace(joined, evidence=shown), declares_source_reads=declares)),
        AeatSyncStatusArea.FILED_DECLARATIONS,
    )

    assert area.filed_rows is not None
    reads = {row.period: row.remote_reads for row in area.filed_rows}
    assert reads == {
        "1T": (AeatSyncFiledRemoteRead.RECAPTURE, AeatSyncFiledRemoteRead.RECEIPT),
        "2T": (
            AeatSyncFiledRemoteRead.RECAPTURE,
            AeatSyncFiledRemoteRead.SOURCES,
            AeatSyncFiledRemoteRead.RECEIPT,
        ),
    }
    assert sorted(asked) == [("303", _FILED_YEAR, "1T"), ("303", _FILED_YEAR, "2T")]


@pytest.mark.parametrize(
    ("remote_reads", "read_period", "aeat_shown_at"),
    (
        ((AeatSyncFiledRemoteRead.RECEIPT, AeatSyncFiledRemoteRead.RECAPTURE), "1T", _NOW),
        ((AeatSyncFiledRemoteRead.RECAPTURE, AeatSyncFiledRemoteRead.RECAPTURE), "1T", _NOW),
        ((AeatSyncFiledRemoteRead.RECAPTURE,), None, _NOW),
        ((), "1T", _NOW),
        ((AeatSyncFiledRemoteRead.RECAPTURE,), "2T", _NOW),
        ((AeatSyncFiledRemoteRead.RECAPTURE, AeatSyncFiledRemoteRead.RECEIPT), "1T", None),
    ),
    ids=(
        "out of order",
        "repeated",
        "reads without their period",
        "period without reads",
        "another period",
        "receipt never shown",
    ),
)
def test_a_filed_row_refuses_remote_reads_its_facts_cannot_serve(
    remote_reads: tuple[AeatSyncFiledRemoteRead, ...],
    read_period: str | None,
    aeat_shown_at: datetime | None,
) -> None:
    shown = aeat_shown_at is not None
    with pytest.raises(ValidationError):
        AeatSyncFiledRowV1(
            modelo="303",
            filing_year=_FILED_YEAR,
            period="1T",
            match=AeatSyncFiledMatch.AEAT_ONLY if shown else AeatSyncFiledMatch.LOCAL_ONLY,
            local_record=AeatSyncFiledLocalRecord.NONE if shown else AeatSyncFiledLocalRecord.MARKED_FILED,
            local_record_at=None if shown else _NOW,
            aeat_shown_at=aeat_shown_at,
            remote_reads=remote_reads,
            read_period=read_period,
        )
