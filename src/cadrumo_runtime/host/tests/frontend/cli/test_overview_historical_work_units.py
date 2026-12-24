"""Regression coverage for historical work units on overview surfaces."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from contextvars import ContextVar
from datetime import date
from pathlib import Path

import pytest
from click.testing import Result

from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import bound_test_profile_record
from cadrumo.core.bucket_pointer import resolve_active_bucket_id
from cadrumo.core.period import Period
from cadrumo.core.time.clock import now
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.published_authority import published_snapshot
from cadrumo.domain.modelos.codes import ModeloCode
from cadrumo.domain.modelos.repository import upsert_work_unit
from cadrumo.domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from cadrumo.domain.user_profile.setup_answers import ART109_COVERAGE_PROFILE_PATH
from cadrumo.domain.user_profile.values import UserProfileFact
from cadrumo.tests.cli_envelope import unwrap_schema_envelope

from ...native_commands.runtime_profile_cli_fixture import NativeCliProfileFixture, native_cli_profile_scope
from .overview_native_support import invoke_native_overview

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
]
_ACTIVE_NATIVE: ContextVar[NativeCliProfileFixture | None] = ContextVar("overview_historical_native", default=None)


@pytest.fixture(autouse=True)
def _native_profile(tmp_path: Path) -> Iterator[None]:
    with native_cli_profile_scope(tmp_path) as fixture:
        fixture.register(
            label="Historical overview profile",
            # Residency decides IRPF or IRNR, so without it Modelo 130 has no
            # registry row for a work unit to enrich.
            facts={
                "taxpayer_type.fiscal_residency": "resident_irpf",
                "withholding.has_employees": "false",
                "withholding.pays_professionals_with_retencion": "false",
                "withholding.pays_rent_with_retencion": "false",
                "withholding.pays_capital_income_with_retencion": "false",
                "iva.does_intracomunitario": "false",
                "obligations.third_party_transactions_above_347_threshold": "false",
            },
        )
        token = _ACTIVE_NATIVE.set(fixture)
        try:
            yield
        finally:
            _ACTIVE_NATIVE.reset(token)


def _invoke(args: Sequence[str]) -> Result:
    fixture = _ACTIVE_NATIVE.get()
    if fixture is None:
        raise AssertionError("historical native fixture is not active")
    return invoke_native_overview(fixture, args)


_FILED_CALCULATION_REVISION_ID = "a" * 64
_CURRENT_FILING_RECORD_ID = "b" * 64


def _revision_for_target(*, modelo: str, year: int, period: str) -> str:
    return str(published_snapshot(modelo, filing_year=year, period=period).revision.id)


def _create_historical_work_unit(
    *,
    bucket_id: str,
    modelo: str,
    year: int,
    period: str,
    filed_calculation_revision_id: str | None = None,
    current_filing_record_id: str | None = None,
) -> str:
    work_period = Period.from_year_and_code(year, period)
    revision_id = _revision_for_target(modelo=modelo, year=year, period=period)
    work_unit_id = derive_work_unit_id(
        bucket_id=bucket_id,
        modelo=modelo,
        filing_year=year,
        period=work_period,
        revision_id=revision_id,
    )
    created_at = now()
    unit = WorkUnit(
        work_unit_id=work_unit_id,
        bucket_id=bucket_id,
        modelo=ModeloCode(modelo),
        filing_year=year,
        period=work_period,
        revision_id=revision_id,
        name=f"{modelo}-{year}-{period}",
        created_at=created_at,
        updated_at=created_at,
        filed_calculation_revision_id=filed_calculation_revision_id,
        current_filing_record_id=current_filing_record_id,
    )
    repository = WorkUnitCatalogueRepository(bucket_id=bucket_id)
    repository.save(upsert_work_unit(repository.load(), unit))
    return work_unit_id


def _answer_art109_for(profile_id: str, years: Iterable[int]) -> None:
    """State, for each year, that less than 70 % of the activity income bore a withholding (RIRPF art. 109).

    The answer is a year's own, so an undated one files no Modelo 130 for any year.
    """
    with bound_test_profile_record(profile_id) as repository, bundled_indexed_authority().operation():
        current = repository.load(profile_id)
        repository.apply_fact_changes(
            profile_id,
            facts=(
                *current.facts,
                *(
                    UserProfileFact(
                        path=ART109_COVERAGE_PROFILE_PATH,
                        value=False,
                        valid_from=date(year, 1, 1),
                        valid_to=date(year, 12, 31),
                    )
                    for year in years
                ),
            ),
            expected_revision=current.record_revision,
            expected_content_digest=current.content_digest,
            event_type=BucketEventType.PROFILE_VALUES_UPDATED,
            event_payload={},
            now=now(),
        )


def _seed_historical_m130_m303_work() -> dict[tuple[str, int, str], str]:
    bucket_id = resolve_active_bucket_id()
    assert bucket_id is not None
    targets = (
        ("130", 2022, "1T"),
        ("303", 2022, "1T"),
        ("130", 2023, "2T"),
        ("303", 2023, "2T"),
    )
    _answer_art109_for(bucket_id, {year for _modelo, year, _period in targets})
    return {
        (modelo, year, period): _create_historical_work_unit(
            bucket_id=bucket_id,
            modelo=modelo,
            year=year,
            period=period,
        )
        for modelo, year, period in targets
    }


def _calendar_entries_by_target(entries: list[dict[str, object]]) -> dict[tuple[str, str], dict[str, object]]:
    """Index compact calendar rows by their public target identity."""
    result: dict[tuple[str, str], dict[str, object]] = {}
    for entry in entries:
        modelo = entry.get("modelo")
        period = entry.get("period")
        if isinstance(modelo, str) and isinstance(period, str):
            result[(modelo, period)] = entry
    return result


def _backlog_entries_by_target(entries: list[dict[str, object]]) -> dict[tuple[str, int, str], dict[str, object]]:
    """Index the detailed backlog rows by their full persisted target identity."""
    result: dict[tuple[str, int, str], dict[str, object]] = {}
    for entry in entries:
        modelo = entry.get("modelo")
        filing_year = entry.get("filing_year")
        period = entry.get("period")
        if isinstance(modelo, str) and isinstance(filing_year, int) and isinstance(period, str):
            result[(modelo, filing_year, period)] = entry
    return result


def test_calendar_surfaces_created_historical_m130_m303_work_units() -> None:
    created = _seed_historical_m130_m303_work()

    result = _invoke(
        [
            "--format",
            "json",
            "app",
            "overview",
            "calendar",
            "--from",
            "2022-01-01",
            "--to",
            "2023-12-31",
        ],
    )

    assert result.exit_code == 0, result.output
    entries = _calendar_entries_by_target(unwrap_schema_envelope(result.output)["entries"])
    for modelo, year, period in created:
        entry = entries[(modelo, f"{year} {period}")]
        assert entry["user_state"] == "late"


def test_backlog_default_surface_includes_created_historical_m130_m303_work_units() -> None:
    created = _seed_historical_m130_m303_work()

    result = _invoke(
        [
            "--format",
            "json",
            "app",
            "overview",
            "backlog",
        ],
    )

    assert result.exit_code == 0, result.output
    payload = unwrap_schema_envelope(result.output)
    assert payload["range"]["from_date"] <= "2022-01-01"
    items = _backlog_entries_by_target(payload["items"])
    for (modelo, year, period), work_unit_id in created.items():
        item = items[(modelo, year, f"{year} {period}")]
        # The pinned registry now covers these historical windows. The work
        # unit enriches the authoritative deadline row rather than replacing it.
        assert item["source"] == "registry_deadline"
        assert item["local_work_unit_id"] == work_unit_id
        assert item["user_state"] == "late"


def test_filed_historical_work_unit_is_calendar_filed_not_backlog_late() -> None:
    bucket_id = resolve_active_bucket_id()
    assert bucket_id is not None
    work_unit_id = _create_historical_work_unit(
        bucket_id=bucket_id,
        modelo="130",
        year=2022,
        period="1T",
        filed_calculation_revision_id=_FILED_CALCULATION_REVISION_ID,
        current_filing_record_id=_CURRENT_FILING_RECORD_ID,
    )

    backlog_result = _invoke(
        [
            "--format",
            "json",
            "app",
            "overview",
            "backlog",
        ],
    )

    assert backlog_result.exit_code == 0, backlog_result.output
    backlog_payload = unwrap_schema_envelope(backlog_result.output)
    assert all(item["local_work_unit_id"] != work_unit_id for item in backlog_payload["items"])

    calendar_result = _invoke(
        [
            "--format",
            "json",
            "app",
            "overview",
            "calendar",
            "--from",
            "2022-01-01",
            "--to",
            "2022-12-31",
        ],
    )

    assert calendar_result.exit_code == 0, calendar_result.output
    entries = _calendar_entries_by_target(unwrap_schema_envelope(calendar_result.output)["entries"])
    entry = entries[("130", "2022 1T")]
    assert entry["user_state"] == "filed"
    assert entry["local_filing_state"] == "ready_to_file"
