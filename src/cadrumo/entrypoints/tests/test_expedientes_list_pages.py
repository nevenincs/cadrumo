"""The expedientes snapshot list serves the encrypted store in pages: every row once, newest first, under writes."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest

from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.live.expedientes import PersistedExpedientesSnapshot
from cadrumo.application.live.expedientes_ports import ExpedientesDeclaration
from cadrumo.application.live.expedientes_read_operation import (
    EXPEDIENTES_LIST_DEFINITION_ID,
    ExpedientesListPublicResultV1,
    ExpedientesListRequest,
    build_expedientes_list_definition,
    build_expedientes_list_registration,
)
from cadrumo.application.operations.frontend_requests import OperationResultProjectionSuccessV1
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.page_contract import encode_page_cursor
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.core.operations import OperationTerminalCondition, profile_operation_subject
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..adapter_composition_work_ports import build_expedientes_ports
from .supervised_operation_rig import build_supervised_operation, run_to_terminal, settle_and_project

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_NOW = datetime(_YEAR, 8, 24, 20, tzinfo=UTC)
_LIMIT = 4
_STORED = 3 * _LIMIT + 1


def _snapshot(*, bucket_id: str, index: int) -> PersistedExpedientesSnapshot:
    captured_at = _NOW + timedelta(minutes=index)
    declaration = ExpedientesDeclaration(
        modelo="303",
        ejercicio=_YEAR,
        period=Period.from_year_and_code(_YEAR, "1T"),
        expediente_id=f"2026303{index:09d}",
        estado="ALTA",
        presented_at=captured_at,
    )
    return PersistedExpedientesSnapshot(
        snapshot_id=f"{index:064x}",
        bucket_id=bucket_id,
        captured_at=captured_at,
        source_url="https://sede.example/expedientes",
        declarations=(declaration,),
        persisted_at=captured_at + timedelta(seconds=1),
    )


def test_pages_serve_every_stored_snapshot_once_newest_first_and_refuse_a_foreign_or_altered_cursor(
    tmp_path: Path,
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile, bundled_indexed_authority().operation() as authority:
        profile_id = UUID(profile.bucket_id)
        profile.repository.adopt_row_layout()
        repository = build_expedientes_ports(bucket_id=profile.bucket_id).snapshot_repository_factory(profile.bucket_id)
        stored = [_snapshot(bucket_id=profile.bucket_id, index=index) for index in range(_STORED)]
        for snapshot in stored:
            repository.save(snapshot)

        definition = build_expedientes_list_definition(build_expedientes_ports)
        registry = OperationRegistry(
            definitions=(definition,), public_registrations=(build_expedientes_list_registration(definition),)
        )
        rig = build_supervised_operation(
            tmp_path=tmp_path, objects=profile.repository, authority=authority, registry=registry, now=_NOW
        )
        operation_ids = iter(f"{index:x}" * 64 for index in range(3, 16))

        def request(cursor: str | None) -> OperationRequest[ExpedientesListRequest]:
            return OperationRequest(
                definition_id=EXPEDIENTES_LIST_DEFINITION_ID,
                subject_ref=profile_operation_subject(profile.bucket_id),
                payload=ExpedientesListRequest(profile_id=profile_id, limit=_LIMIT, cursor=cursor),
            )

        def page(cursor: str | None) -> ExpedientesListPublicResultV1:
            _terminal, projected = asyncio.run(
                settle_and_project(
                    rig.supervisor,
                    rig.result_service,
                    registry,
                    request(cursor),
                    ExpedientesListPublicResultV1,
                    operation_id=next(operation_ids),
                )
            )
            assert isinstance(projected, OperationResultProjectionSuccessV1)
            assert isinstance(projected.projection, ExpedientesListPublicResultV1)
            return projected.projection

        def refusal(cursor: str) -> str | None:
            submitted = asyncio.run(rig.supervisor.submit(request(cursor), operation_id=next(operation_ids)))
            terminal = asyncio.run(run_to_terminal(rig.supervisor, submitted))
            assert terminal.terminal_condition is OperationTerminalCondition.REFUSED
            assert terminal.terminal_receipt is not None
            return terminal.terminal_receipt.refusal_ref

        pages = [page(None)]
        # A capture and a rewrite of a served snapshot land between the pages.
        repository.save(_snapshot(bucket_id=profile.bucket_id, index=_STORED))
        repository.save(stored[_STORED - 1])
        while pages[-1].next_cursor is not None:
            pages.append(page(pages[-1].next_cursor))

        first_cursor = pages[0].next_cursor
        assert first_cursor is not None
        tampered = first_cursor[:-1] + ("0" if first_cursor[-1] != "0" else "1")
        foreign = encode_page_cursor((10,), operation="live.notifications.list", profile_id=profile_id)
        codes = (refusal(tampered), refusal(foreign))

    served = [item.snapshot_id for result in pages for item in result.items]
    assert [len(result.items) for result in pages] == [_LIMIT, _LIMIT, _LIMIT, 1]
    assert served == [snapshot.snapshot_id for snapshot in reversed(stored)]
    assert [result.total for result in pages] == [_STORED, *([_STORED + 1] * 3)]
    assert codes == ("REFUSED_PAGE_CURSOR", "REFUSED_PAGE_CURSOR")
