"""The justificante list serves the active captures in pages from their lifecycle lookup, never a superseded one.

Real encrypted store, real capture service and the registered operation: every
active capture once, newest first, while captures and recaptures land between
pages; the total is the count the store keeps; a store whose captures lack the
lookup is refused until adoption gives it to them, checked by count and digest.
"""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import text

from cadrumo.adapters.persistence.profile.justificante_capture_snapshots import adopt_justificante_lifecycle_routes
from cadrumo.adapters.persistence.profile.store_upgrade import ProfileStoreNeedsUpgradeError
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.live.justificante import JustificanteCaptureSnapshot, JustificanteCaptureSnapshotService
from cadrumo.application.live.justificante_read_operation import (
    JUSTIFICANTE_LIST_DEFINITION_ID,
    JustificanteListPublicResultV1,
    JustificanteListRequest,
    build_justificante_list_definition,
    build_justificante_list_registration,
)
from cadrumo.application.live.snapshot_base import SnapshotLifecycleState
from cadrumo.application.operations.frontend_requests import OperationResultProjectionSuccessV1
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.page_contract import encode_page_cursor
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.core.operations import OperationTerminalCondition, profile_operation_subject
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..justificante_composition import build_justificante_capture_service
from .supervised_operation_rig import build_supervised_operation, run_to_terminal, settle_and_project

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_NOW = datetime(_YEAR, 8, 24, 20, tzinfo=UTC)
_LIMIT = 4
_AXES = tuple((modelo, period) for modelo in ("303", "130", "111", "115") for period in ("1T", "2T", "3T", "4T"))
_ACTIVE = 3 * _LIMIT + 1
_RECAPTURES = 3


def _capture(service: JustificanteCaptureSnapshotService, axis: int, version: int) -> JustificanteCaptureSnapshot:
    modelo, period = _AXES[axis]
    pdf = f"%PDF-1.4\nsynthetic receipt {axis} {version}\n%%EOF".encode()
    return service.capture(
        modelo=modelo,
        filing_year=_YEAR,
        period=Period.from_year_and_code(_YEAR, period),
        expediente_id=f"{_YEAR}{axis:04d}{version:07d}A",
        csv=f"SYNTH{axis:03d}{version:03d}CSV",
        pdf_bytes=pdf,
        pdf_sha256=hashlib.sha256(pdf).hexdigest(),
        captured_at=_NOW + timedelta(minutes=axis * 10 + version),
    )


def test_pages_serve_every_active_capture_once_newest_first_and_refuse_a_foreign_or_altered_cursor(
    tmp_path: Path,
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile, bundled_indexed_authority().operation() as authority:
        profile_id = UUID(profile.bucket_id)
        profile.repository.adopt_row_layout()
        service = build_justificante_capture_service(profile.bucket_id)
        active = [
            [_capture(service, axis, version) for version in range(_RECAPTURES + 1)][-1] for axis in range(_ACTIVE)
        ]
        with bundled_indexed_authority().operation() as operation:
            assert (
                len(service.list_snapshots(state=SnapshotLifecycleState.SUPERSEDED, operation=operation))
                == _ACTIVE * _RECAPTURES
            )

        definition = build_justificante_list_definition(build_justificante_capture_service)
        registry = OperationRegistry(
            definitions=(definition,), public_registrations=(build_justificante_list_registration(definition),)
        )
        rig = build_supervised_operation(
            tmp_path=tmp_path, objects=profile.repository, authority=authority, registry=registry, now=_NOW
        )
        operation_ids = iter(f"{index:x}" * 64 for index in range(3, 16))

        def request(cursor: str | None) -> OperationRequest[JustificanteListRequest]:
            return OperationRequest(
                definition_id=JUSTIFICANTE_LIST_DEFINITION_ID,
                subject_ref=profile_operation_subject(profile.bucket_id),
                payload=JustificanteListRequest(profile_id=profile_id, limit=_LIMIT, cursor=cursor),
            )

        def page(cursor: str | None) -> JustificanteListPublicResultV1:
            _terminal, projected = asyncio.run(
                settle_and_project(
                    rig.supervisor,
                    rig.result_service,
                    registry,
                    request(cursor),
                    JustificanteListPublicResultV1,
                    operation_id=next(operation_ids),
                )
            )
            assert isinstance(projected, OperationResultProjectionSuccessV1)
            assert isinstance(projected.projection, JustificanteListPublicResultV1)
            return projected.projection

        def refusal(cursor: str) -> str | None:
            submitted = asyncio.run(rig.supervisor.submit(request(cursor), operation_id=next(operation_ids)))
            terminal = asyncio.run(run_to_terminal(rig.supervisor, submitted))
            assert terminal.terminal_condition is OperationTerminalCondition.REFUSED
            assert terminal.terminal_receipt is not None
            return terminal.terminal_receipt.refusal_ref

        pages = [page(None)]
        # A capture on a new axis and a recapture of a served one land between the pages.
        _capture(service, _ACTIVE, 0)
        _capture(service, _ACTIVE - 1, _RECAPTURES + 1)
        while pages[-1].next_cursor is not None:
            pages.append(page(pages[-1].next_cursor))

        first_cursor = pages[0].next_cursor
        assert first_cursor is not None
        tampered = first_cursor[:-1] + ("0" if first_cursor[-1] != "0" else "1")
        foreign = encode_page_cursor((10,), operation="live.notifications.list", profile_id=profile_id)
        codes = (refusal(tampered), refusal(foreign))

    served = [item.snapshot_id for result in pages for item in result.items]
    assert [len(result.items) for result in pages] == [_LIMIT, _LIMIT, _LIMIT, 1]
    assert served == [snapshot.snapshot_id for snapshot in reversed(active)]
    assert {item.state for result in pages for item in result.items} == {SnapshotLifecycleState.ACTIVE.value}
    assert [result.total for result in pages] == [_ACTIVE, *([_ACTIVE + 1] * 3)]
    assert codes == ("REFUSED_PAGE_CURSOR", "REFUSED_PAGE_CURSOR")


def test_captures_without_their_lookup_are_refused_until_adoption_gives_it_to_them(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        profile.repository.adopt_row_layout()
        service = build_justificante_capture_service(profile.bucket_id)
        active = [[_capture(service, axis, version) for version in range(2)][-1] for axis in range(5)]
        with profile.repository.engine.begin() as connection:
            connection.execute(text("DELETE FROM secure_object_route"))

        with pytest.raises(ProfileStoreNeedsUpgradeError):
            service.active_snapshot_count()
        with pytest.raises(ProfileStoreNeedsUpgradeError):
            service.page_active_snapshots(before_route_id=None, limit=_LIMIT)

        adopt_justificante_lifecycle_routes(profile.repository, profile.bucket_id)
        adopt_justificante_lifecycle_routes(profile.repository, profile.bucket_id)

        assert service.active_snapshot_count() == len(active)
        served = [
            snapshot.snapshot_id
            for _route_id, snapshot in service.page_active_snapshots(before_route_id=None, limit=50)
        ]
    assert sorted(served) == sorted(snapshot.snapshot_id for snapshot in active)
