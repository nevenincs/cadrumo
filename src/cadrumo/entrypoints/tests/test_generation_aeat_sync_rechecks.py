"""A generation reads the census and the notification custody count once, and rechecks each cheaply.

Every test runs the composed readers over a real encrypted profile bucket: the
operation journal, the encrypted result custody and the notification document
store are the production adapters, and journal records are written through the
journal's own create and settlement doors.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from ...adapters.persistence.operations import journal as journal_module
from ...adapters.persistence.operations.journal import OperationJournalRepository
from ...adapters.persistence.operations.lease import OperationLeaseFilesystemRepository
from ...adapters.persistence.operations.secure_references import operation_secure_reference_repository
from ...adapters.persistence.operations.tests.test_journal import STARTED, journal_snapshot
from ...adapters.persistence.profile.notification_documents import notification_document_repository
from ...adapters.persistence.profile.snapshots import SecureSnapshotRepository
from ...adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ...application.aeat_sync.workspace import AeatSyncWorkspaceAvailability, AeatSyncWorkspaceSource
from ...application.live.notification_documents import NotificationDocumentRecord
from ...application.live.notification_ports import NotificationParseRefusal
from ...application.operations.models import OperationIdentity, OperationTerminalReceipt
from ...application.operations.persistence.events import OperationTerminalEvent
from ...application.operations.persistence.journal import (
    OperationPersistedSnapshot,
    OperationSecureReferenceStore,
)
from ...application.operations.persistence.leases import (
    OperationLeaseDisposition,
    OperationOwnerLease,
    operation_conflict_scope_reference,
)
from ...application.operations.registry import OperationPublicContractSetV1
from ...application.overview.home import HomeAccountSession, HomeSessionPosture
from ...application.persistence_errors import PersistenceDegradationError
from ...application.tests.workbench_generation_support import (
    NOW,
    Repository,
    censal_test_operation_definition,
    plain_generation_door,
    profile_record,
)
from ...application.user_profile.censal_observation import CensalObservation
from ...application.user_profile.censal_operation import build_censal_operation_registration
from ...application.user_profile.censal_preview_operation import (
    CENSAL_PREVIEW_OPERATION_DEFINITION_ID,
    CensalPreviewOperationResult,
)
from ...application.workbench_generation_reader import SecureProfileWorkbenchGenerationReadDoorV1
from ...core.config import load_settings
from ...core.errors.hierarchy import InternalInvariantError
from ...core.operations import (
    OperationEffect,
    OperationLifecycle,
    OperationTerminalCondition,
    profile_operation_subject,
)
from ...core.paths import effective_storage_root
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.user_profile.values import UserProfileFact
from ...tests.aeat_literal_fixtures import NOTIFICATION_DETALLE_SEDE_URL_FIXTURE
from ..censal_readback_composition import read_stored_censal_observation
from ..workbench_generation_composition import StoredNotificationCustodyCounter
from .test_censal_operation_operand import censal_operation_operand

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_BUCKET_ID = "7c1d2e3f-4a5b-4c6d-8e7f-90a1b2c3d4e5"
_PROFILE_ID = UUID(_BUCKET_ID)


@dataclass(frozen=True, slots=True)
class _InFlight:
    """A journaled operation still holding its lease, to be settled later."""

    initial: OperationPersistedSnapshot
    lease: OperationOwnerLease


def _observation(minutes: int) -> CensalObservation:
    observation = censal_operation_operand().observation
    return observation.model_copy(update={"captured_at": observation.captured_at + timedelta(minutes=minutes)})


async def _open(operation_id: str, *, definition_id: str, subject_ref: str) -> _InFlight:
    """Create one journal record and its owner lease through the canonical adapters."""
    root = effective_storage_root()
    template = journal_snapshot(revision=0, sequence=1)
    identity = OperationIdentity(operation_id=operation_id, definition_id=definition_id, subject_ref=subject_ref)
    initial = OperationPersistedSnapshot.model_validate(
        template.model_copy(
            update={"identity": identity, "events": (template.events[0].model_copy(update={"identity": identity}),)}
        ).model_dump(mode="python")
    )
    lease = OperationOwnerLease(
        operation_id=operation_id,
        scope_ref=operation_conflict_scope_reference(definition_id=definition_id, subject_ref=subject_ref),
        owner_id="e" * 64,
        token="f" * 64,
        acquired_at=STARTED,
        expires_at=STARTED + timedelta(hours=1),
    )
    acquired = await OperationLeaseFilesystemRepository(storage_root=root).acquire(lease, observed_at=STARTED)
    assert acquired.disposition is OperationLeaseDisposition.ACQUIRED
    await OperationJournalRepository(storage_root=root).create(initial, lease=lease)
    return _InFlight(initial=initial, lease=lease)


async def _settle(
    in_flight: _InFlight, *, operands: OperationSecureReferenceStore, observation: CensalObservation | None
) -> None:
    """Settle a record: successfully with a stored preview result when given an observation, else interrupted."""
    settled_at = STARTED + timedelta(minutes=1)
    identity = in_flight.initial.identity
    result_ref = (
        None
        if observation is None
        else await operands.put(
            CensalPreviewOperationResult(
                profile_id=_PROFILE_ID, source_url=observation.source_url, observation=observation
            ),
            written_at=settled_at,
        )
    )
    receipt = OperationTerminalReceipt(
        identity=identity,
        revision=1,
        condition=OperationTerminalCondition.INTERRUPTED
        if result_ref is None
        else OperationTerminalCondition.SUCCEEDED,
        effect=OperationEffect.NONE,
        settled_at=settled_at,
        result_ref=result_ref,
    )
    terminal_event = OperationTerminalEvent(
        identity=identity, revision=1, sequence=2, timestamp=settled_at, code="operation.terminal", receipt=receipt
    )
    successor = OperationPersistedSnapshot.model_validate(
        in_flight.initial.model_copy(
            update={
                "revision": 1,
                "lifecycle": OperationLifecycle.TERMINAL,
                "terminal_condition": receipt.condition,
                "effect": receipt.effect,
                "updated_at": settled_at,
                "event_cursor": 2,
                "events": (terminal_event,),
                "terminal_receipt": receipt,
            }
        ).model_dump(mode="python")
    )
    await OperationJournalRepository(storage_root=effective_storage_root()).commit_settlement(
        successor, expected_revision=0, lease=in_flight.lease
    )


def _census(operation_id: str) -> _InFlight:
    return asyncio.run(
        _open(
            operation_id,
            definition_id=CENSAL_PREVIEW_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(_BUCKET_ID),
        )
    )


def _capture_census(operation_id: str, operands: OperationSecureReferenceStore, observation: CensalObservation) -> None:
    asyncio.run(_settle(_census(operation_id), operands=operands, observation=observation))


def _other_operations(*characters: str, operands: OperationSecureReferenceStore) -> None:
    for character in characters:
        operation_id = character * 64
        in_flight = asyncio.run(_open(operation_id, definition_id="test.operation", subject_ref=f"subject:{character}"))
        asyncio.run(_settle(in_flight, operands=operands, observation=None))


@contextmanager
def _profile(tmp_path: Path) -> Generator[OperationSecureReferenceStore]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        yield operation_secure_reference_repository(objects=profile.repository)


@pytest.fixture
def decodes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The journal records the real repository decodes, by operation id."""
    return journal_decodes(monkeypatch)


def journal_decodes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record, by operation id, every journal record the real repository decodes from now on."""
    decoded: list[str] = []
    original = journal_module.SnapshotJournalRepository._decode_payload

    def counted(self: Any, operation_id: str, raw: str) -> Any:
        decoded.append(operation_id)
        return original(self, operation_id, raw)

    monkeypatch.setattr(journal_module.SnapshotJournalRepository, "_decode_payload", counted)
    return decoded


@dataclass
class _CountedCensus:
    """The composed census reader, counting its reads."""

    reads: int = 0

    def __call__(self) -> CensalObservation | None:
        self.reads += 1
        return asyncio.run(read_stored_censal_observation(_PROFILE_ID))


def test_a_second_census_read_decodes_only_census_records(tmp_path: Path, decodes: list[str]) -> None:
    """The first read of a history names its census captures; no later read touches another record."""
    first, second = _observation(0), _observation(5)
    with _profile(tmp_path) as operands:
        _other_operations("a", "b", "c", operands=operands)
        _capture_census("d" * 64, operands, first)
        census = _CountedCensus()
        assert census() == first
        _other_operations("e", "f", operands=operands)
        _capture_census("0" * 64, operands, second)
        decodes.clear()

        assert census() == second
        assert set(decodes) == {"d" * 64, "0" * 64}


def test_a_census_capture_in_flight_at_one_read_answers_the_next_once_settled(tmp_path: Path) -> None:
    observation = _observation(0)
    with _profile(tmp_path) as operands:
        in_flight = _census("b" * 64)
        census = _CountedCensus()
        assert census() is None
        asyncio.run(_settle(in_flight, operands=operands, observation=observation))

        assert census() == observation


def test_a_census_record_removed_between_reads_no_longer_answers(tmp_path: Path) -> None:
    older, newer = _observation(0), _observation(5)
    with _profile(tmp_path) as operands:
        _capture_census("b" * 64, operands, older)
        _capture_census("c" * 64, operands, newer)
        census = _CountedCensus()
        assert census() == newer
        OperationJournalRepository(storage_root=effective_storage_root())._repository.path_for("c" * 64).unlink()

        assert census() == older


def test_a_damaged_census_record_makes_an_indexed_read_unavailable(tmp_path: Path) -> None:
    with _profile(tmp_path) as operands:
        _capture_census("b" * 64, operands, _observation(0))
        census = _CountedCensus()
        census()
        path = OperationJournalRepository(storage_root=effective_storage_root())._repository.path_for("b" * 64)
        path.write_text("{}", encoding="utf-8")

        with pytest.raises(PersistenceDegradationError, match="censal_capture_history"):
            census()


@pytest.mark.parametrize("damaged", ["c", "a"], ids=["census-record", "record-of-another-operation"])
def test_reading_the_census_again_replaces_a_record_that_cannot_be_read(tmp_path: Path, damaged: str) -> None:
    """The new capture is later than anything the damaged record holds, so it answers and the record stays as it is."""
    with _profile(tmp_path) as operands:
        _other_operations("a", operands=operands)
        _capture_census("c" * 64, operands, _observation(0))
        path = OperationJournalRepository(storage_root=effective_storage_root())._repository.path_for(damaged * 64)
        _truncate(path)
        stored = path.read_bytes()
        census = _CountedCensus()
        with pytest.raises(PersistenceDegradationError, match="censal_capture_history"):
            census()

        read_again = _observation(0).model_copy(update={"captured_at": datetime.now(UTC) + timedelta(seconds=1)})
        _capture_census("d" * 64, operands, read_again)

        assert census() == read_again
        assert path.read_bytes() == stored


def _generation_door(
    operation: PinnedAuthorityOperation, census: _CountedCensus, *, mid_generation: Callable[[], None]
) -> SecureProfileWorkbenchGenerationReadDoorV1:
    """A generation over one declaration-free profile whose second session check runs ``mid_generation``.

    A capture checks the account session once before it reads anything and
    once more after every source, the census included, has been read and
    before the capture is rechecked.
    """
    checks = iter((False, True))

    def account_session() -> HomeAccountSession:
        if next(checks):
            mid_generation()
        return HomeAccountSession(posture=HomeSessionPosture.ACTIVE, profile_label="Perfil local", expires_at=NOW)

    return replace(
        plain_generation_door(operation, profile=Repository(profile_record(operation))),
        census_observation_reader=census,
        account_session_reader=account_session,
    )


def test_a_generation_reads_the_census_and_rechecks_it_once(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    with _profile(tmp_path) as operands:
        _other_operations("a", "b", operands=operands)
        _capture_census("c" * 64, operands, _observation(0))
        census = _CountedCensus()

        _generation_door(authority_operation, census, mid_generation=lambda: None).read_workbench_generation_inputs()

        assert census.reads == 2


def _truncate(path: Path) -> None:
    path.write_text(path.read_text(encoding="utf-8")[:40], encoding="utf-8")


def _written_by_a_newer_build(path: Path) -> None:
    """Give the record's events a member this build's models do not know."""
    document = json.loads(path.read_text(encoding="utf-8"))
    for event in (*document["history"], *document["snapshot"]["events"]):
        event["acknowledged_by"] = "later-build"
    path.write_text(json.dumps(document), encoding="utf-8")


@pytest.mark.parametrize(
    ("damaged", "damage"),
    [("c", _written_by_a_newer_build), ("c", _truncate), ("a", _truncate)],
    ids=["census-of-a-newer-build", "census-truncated", "other-truncated"],
)
def test_one_unreadable_record_leaves_only_the_census_unavailable_and_the_generation_reads(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
    damaged: str,
    damage: Callable[[Path], None],
) -> None:
    with _profile(tmp_path) as operands:
        _other_operations("a", "b", operands=operands)
        _capture_census("c" * 64, operands, _observation(0))
        path = OperationJournalRepository(storage_root=effective_storage_root())._repository.path_for(damaged * 64)
        damage(path)
        stored = path.read_bytes()

        door = replace(
            _generation_door(authority_operation, _CountedCensus(), mid_generation=lambda: None),
            profile_repository=Repository(
                profile_record(authority_operation, facts=(UserProfileFact(path="identity.tax_id", value="X0001500M"),))
            ),
            operation_contracts=OperationPublicContractSetV1.build(
                (build_censal_operation_registration(censal_test_operation_definition()).contract,)
            ),
        )

        inputs = door.read_workbench_generation_inputs()

        aeat_sync = inputs.aeat_sync.value
        assert aeat_sync is not None
        census = {
            (source.availability, source.refusal)
            for zone in aeat_sync.zones
            for source in zone.sources
            if source.source is AeatSyncWorkspaceSource.AEAT_CENSUS
        }
        assert census == {(AeatSyncWorkspaceAvailability.UNAVAILABLE, "workbench.aeat_sync.census_history_unreadable")}
        assert aeat_sync.census_observation is None
        assert path.read_bytes() == stored


def test_a_census_capture_landing_mid_generation_refuses_the_generation(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    with _profile(tmp_path) as operands:
        _other_operations("a", "b", operands=operands)
        _capture_census("c" * 64, operands, _observation(0))
        census = _CountedCensus()
        door = _generation_door(
            authority_operation,
            census,
            mid_generation=lambda: _capture_census("d" * 64, operands, _observation(5)),
        )

        with pytest.raises(InternalInvariantError, match="changed during capture"):
            door.read_workbench_generation_inputs()
        assert census.reads == 2


def _notification_document(certificado_id: str) -> NotificationDocumentRecord:
    return NotificationDocumentRecord(
        certificado_id=certificado_id,
        bucket_id=_BUCKET_ID,
        attachment_id="a" * 64,
        document_sha256="a" * 64,
        byte_size=12,
        source_url=NOTIFICATION_DETALLE_SEDE_URL_FIXTURE,
        fetched_at=STARTED,
        parse_refusal=NotificationParseRefusal.DOCUMENT_UNREADABLE,
    )


def test_the_custody_count_holds_on_unchanged_rows_and_is_counted_again_when_one_is_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listings: list[str] = []
    original = SecureSnapshotRepository.list_snapshots

    def counted(self: Any) -> Any:
        listings.append("documents")
        return original(self)

    monkeypatch.setattr(SecureSnapshotRepository, "list_snapshots", counted)
    with _profile(tmp_path):
        documents = notification_document_repository(_BUCKET_ID, load_settings())
        documents.save(_notification_document("2699101808461"))
        counter = StoredNotificationCustodyCounter(_BUCKET_ID)
        prior = counter.count()
        assert prior.count == 1 and len(prior.stored_keys) == 1

        assert counter.recount(prior) == 1
        assert listings == ["documents"], "unchanged rows are not read again"
        documents.save(_notification_document("2596230606502"))
        assert counter.recount(prior) == 2
