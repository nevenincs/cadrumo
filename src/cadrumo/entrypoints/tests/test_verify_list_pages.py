"""The verify history is served in pages from keyed lookups: whole or filtered by surface and NIF, newest first.

Real encrypted store, the real verify service and the registered operation:
each filter's page reads only its own HMAC lookup, never a plaintext surface or
NIF, and its total is the count the store keeps; a cursor serves only the
listing it came from; a store whose observations lack the lookups is refused
until adoption gives it to them.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import text

from cadrumo.adapters.persistence.profile.store_upgrade import ProfileStoreNeedsUpgradeError
from cadrumo.adapters.persistence.profile.verify_observations import VerifyObservationRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.live.verify import VerifyObservation, VerifyService, VerifySurface
from cadrumo.application.live.verify_read_contracts import VerifyListPublicResultV1, VerifyListRequest
from cadrumo.application.live.verify_read_operation import (
    VERIFY_LIST_DEFINITION_ID,
    build_verify_list_definition,
    build_verify_list_registration,
)
from cadrumo.application.operations.frontend_requests import OperationResultProjectionSuccessV1
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.core.identity_check_verdict import IdentityCheckVerdict
from cadrumo.core.operations import OperationTerminalCondition, profile_operation_subject
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .supervised_operation_rig import build_supervised_operation, run_to_terminal, settle_and_project

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_NOW = datetime(_YEAR, 8, 24, 20, tzinfo=UTC)
_NIF_A = "ES00000000T"
_NIF_B = "PT999999990"
_STORED = 12
_LIMIT = 2


def _record(service: VerifyService, bucket_id: str, index: int) -> VerifyObservation:
    return service.record(
        bucket_id=bucket_id,
        surface=VerifySurface.NIF_IVA if index % 2 == 0 else VerifySurface.TGVI,
        nif=_NIF_A if index % 3 == 0 else _NIF_B,
        verdict=IdentityCheckVerdict.VALID,
        checked_at=_NOW + timedelta(minutes=index),
    )


def test_each_filter_pages_its_own_observations_newest_first_with_its_total(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile, bundled_indexed_authority().operation() as authority:
        profile_id = UUID(profile.bucket_id)
        profile.repository.adopt_row_layout()

        def persistence(bucket_id: str) -> VerifyObservationRepository:
            return VerifyObservationRepository(bucket_id=bucket_id, objects=profile.repository)

        service = VerifyService(persistence=persistence(profile.bucket_id))
        stored = [_record(service, profile.bucket_id, index) for index in range(_STORED)]

        definition = build_verify_list_definition(persistence)
        registry = OperationRegistry(
            definitions=(definition,), public_registrations=(build_verify_list_registration(definition),)
        )
        rig = build_supervised_operation(
            tmp_path=tmp_path, objects=profile.repository, authority=authority, registry=registry, now=_NOW
        )
        operation_ids = iter(f"{index:02x}" * 32 for index in range(1, 200))

        def request(
            surface: VerifySurface | None, nif: str | None, cursor: str | None
        ) -> OperationRequest[VerifyListRequest]:
            return OperationRequest(
                definition_id=VERIFY_LIST_DEFINITION_ID,
                subject_ref=profile_operation_subject(profile.bucket_id),
                payload=VerifyListRequest(profile_id=profile_id, surface=surface, nif=nif, limit=_LIMIT, cursor=cursor),
            )

        def page(surface: VerifySurface | None, nif: str | None, cursor: str | None) -> VerifyListPublicResultV1:
            _terminal, projected = asyncio.run(
                settle_and_project(
                    rig.supervisor,
                    rig.result_service,
                    registry,
                    request(surface, nif, cursor),
                    VerifyListPublicResultV1,
                    operation_id=next(operation_ids),
                )
            )
            assert isinstance(projected, OperationResultProjectionSuccessV1)
            assert isinstance(projected.projection, VerifyListPublicResultV1)
            return projected.projection

        def listing(surface: VerifySurface | None, nif: str | None) -> tuple[list[str], set[int], str | None]:
            pages = [page(surface, nif, None)]
            while pages[-1].next_cursor is not None:
                pages.append(page(surface, nif, pages[-1].next_cursor))
            served = [item.observation_id for result in pages for item in result.items]
            return served, {result.total for result in pages}, pages[0].next_cursor

        filters: list[tuple[VerifySurface | None, str | None]] = [
            (None, None),
            (VerifySurface.TGVI, None),
            (None, _NIF_A),
            (VerifySurface.NIF_IVA, _NIF_B),
        ]
        listed = {selected: listing(*selected) for selected in filters}

        tgvi_cursor = listed[(VerifySurface.TGVI, None)][2]
        assert tgvi_cursor is not None
        submitted = asyncio.run(
            rig.supervisor.submit(request(None, _NIF_A, tgvi_cursor), operation_id=next(operation_ids))
        )
        crossed = asyncio.run(run_to_terminal(rig.supervisor, submitted))

        with profile.repository.engine.connect() as connection:
            route_bytes = b"".join(
                bytes(lookup) + str(value).encode()
                for lookup, value in connection.execute(text("SELECT lookup_key, value FROM secure_object_route"))
            )

    for (surface, nif), (served, totals, _cursor) in listed.items():
        expected = [
            observation.observation_id
            for observation in reversed(stored)
            if (surface is None or observation.surface is surface) and (nif is None or observation.nif == nif)
        ]
        assert served == expected
        assert totals == {len(expected)}
    assert crossed.terminal_condition is OperationTerminalCondition.REFUSED
    assert crossed.terminal_receipt is not None
    assert crossed.terminal_receipt.refusal_ref == "REFUSED_PAGE_CURSOR"
    for plaintext in (_NIF_A, _NIF_B, VerifySurface.TGVI.value, VerifySurface.NIF_IVA.value):
        assert plaintext.encode() not in route_bytes


def test_observations_without_their_lookups_are_refused_until_adoption_gives_them_back(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        profile.repository.adopt_row_layout()
        repository = VerifyObservationRepository(bucket_id=profile.bucket_id, objects=profile.repository)
        service = VerifyService(persistence=repository)
        stored = [_record(service, profile.bucket_id, index) for index in range(5)]
        with profile.repository.engine.begin() as connection:
            connection.execute(text("DELETE FROM secure_object_route"))

        with pytest.raises(ProfileStoreNeedsUpgradeError):
            service.observation_count(bucket_id=profile.bucket_id, surface=None, nif=None)

        repository.adopt_stored_layout()
        repository.adopt_stored_layout()

        count = service.observation_count(bucket_id=profile.bucket_id, surface=VerifySurface.NIF_IVA, nif=None)
        served = service.page_observations(
            bucket_id=profile.bucket_id, surface=None, nif=None, before_route_id=None, limit=50
        )
    assert count == sum(observation.surface is VerifySurface.NIF_IVA for observation in stored)
    assert sorted(observation.observation_id for _position, observation in served) == sorted(
        observation.observation_id for observation in stored
    )
