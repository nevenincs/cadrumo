"""Startup inventory over canonical credential-free operation journals."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from pathlib import Path
from typing import Any, override
from uuid import UUID

import pytest
from pydantic import ValidationError

import cadrumo.adapters.persistence.operations.journal as journal_module
from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository, SnapshotJournalRepository
from cadrumo.adapters.persistence.operations.lease import OperationLeaseFilesystemRepository
from cadrumo.adapters.persistence.operations.secure_references import operation_secure_reference_repository
from cadrumo.adapters.persistence.storage.errors import RepositoryError
from cadrumo.application.operations.composition import compose_operation_services
from cadrumo.application.operations.models import OperationId, OperationIdentity, OperationTerminalReceipt
from cadrumo.application.operations.persistence.events import OperationTerminalEvent
from cadrumo.application.operations.persistence.journal import (
    OperationPersistedSnapshot,
    OperationRecoveryInventoryDisposition,
)
from cadrumo.application.operations.persistence.leases import (
    OperationLeaseDisposition,
    OperationOwnerLease,
    operation_conflict_scope_reference,
)
from cadrumo.application.operations.tests.authority_test_support import unread_authority_operation
from cadrumo.application.persistence_errors import PersistenceDegradationError
from cadrumo.application.user_profile.censal_operation import CENSAL_OPERATION_DEFINITION_ID
from cadrumo.application.user_profile.censal_readback import read_latest_censal_observation
from cadrumo.core.errors.error_codes import RETIRED_ERROR_CODE_SUCCESSORS, declared_error_codes_by_qualname
from cadrumo.core.operations import OperationEffect, OperationLifecycle, OperationTerminalCondition

from .supervisor_test_support import WaitingExecutor, supervisor_registry
from .test_journal import STARTED, journal_snapshot

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]


def _journal_path(root: Path, operation_id: str) -> Path:
    return root / "operation-journals" / f"{operation_id}.json"


async def _create(
    root: Path, operation_id: str, *, terminal: bool = False, definition_id: str = "test.operation"
) -> None:
    """Create one real journal and owner lease through their canonical adapters."""
    journal = OperationJournalRepository(storage_root=root)
    initial_template = journal_snapshot(revision=0, sequence=1)
    identity = OperationIdentity(
        operation_id=operation_id, definition_id=definition_id, subject_ref=f"subject:{operation_id[0]}"
    )
    event = initial_template.events[0].model_copy(update={"identity": identity})
    initial = OperationPersistedSnapshot.model_validate(
        initial_template.model_copy(update={"identity": identity, "events": (event,)}).model_dump(mode="python")
    )
    lease = OperationOwnerLease(
        operation_id=operation_id,
        scope_ref=operation_conflict_scope_reference(
            definition_id=identity.definition_id, subject_ref=identity.subject_ref
        ),
        owner_id="e" * 64,
        token="f" * 64,
        acquired_at=STARTED,
        expires_at=STARTED + timedelta(hours=1),
    )
    acquired = await OperationLeaseFilesystemRepository(storage_root=root).acquire(lease, observed_at=STARTED)
    assert acquired.disposition is OperationLeaseDisposition.ACQUIRED
    await journal.create(initial, lease=lease)
    if terminal:
        settled_at = STARTED + timedelta(minutes=1)
        receipt = OperationTerminalReceipt(
            identity=identity,
            revision=1,
            condition=OperationTerminalCondition.INTERRUPTED,
            effect=OperationEffect.NONE,
            settled_at=settled_at,
        )
        terminal_event = OperationTerminalEvent(
            identity=identity,
            revision=1,
            sequence=2,
            timestamp=settled_at,
            code="operation.terminal",
            receipt=receipt,
        )
        successor = OperationPersistedSnapshot.model_validate(
            initial.model_copy(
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
        await journal.commit_settlement(successor, expected_revision=0, lease=lease)


def test_inventory_pages_include_terminal_and_refused_entries_without_changing_files(tmp_path: Path) -> None:
    ids = tuple(character * 64 for character in "abcd")

    async def exercise() -> None:
        for operation_id in ids:
            await _create(tmp_path, operation_id, terminal=operation_id == ids[1])
        corrupt = _journal_path(tmp_path, ids[2])
        current_document = json.loads(corrupt.read_text(encoding="utf-8"))
        current_document["history"] = []
        corrupt.write_text(json.dumps(current_document), encoding="utf-8")
        old_format = _journal_path(tmp_path, ids[3])
        old_document = json.loads(old_format.read_text(encoding="utf-8"))
        old_document["snapshot"]["schema_version"] = 6
        old_format.write_text(json.dumps(old_document), encoding="utf-8")
        original_bytes = {operation_id: _journal_path(tmp_path, operation_id).read_bytes() for operation_id in ids}

        journal = OperationJournalRepository(storage_root=tmp_path)
        first = await journal.inventory_page(after=None, limit=2)
        second = await journal.inventory_page(after=first.next_cursor, limit=2)
        assert tuple(entry.operation_id for entry in first.entries) == ids[:2]
        assert tuple(entry.disposition for entry in first.entries) == (
            OperationRecoveryInventoryDisposition.NONTERMINAL,
            OperationRecoveryInventoryDisposition.TERMINAL,
        )
        assert tuple(entry.definition_id for entry in first.entries) == ("test.operation", "test.operation")
        assert first.next_cursor == ids[1] and first.has_more
        terminal_page = await journal.inventory_page(after=ids[0], limit=1)
        assert tuple(entry.operation_id for entry in terminal_page.entries) == (ids[1],)
        assert terminal_page.next_cursor == ids[1] and terminal_page.has_more
        assert tuple(entry.operation_id for entry in second.entries) == ids[2:]
        assert tuple(entry.disposition for entry in second.entries) == (
            OperationRecoveryInventoryDisposition.REFUSED,
            OperationRecoveryInventoryDisposition.REFUSED,
        )
        assert tuple(entry.definition_id for entry in second.entries) == (None, None), "an unread record names nothing"
        assert second.next_cursor == ids[3] and not second.has_more
        assert (await journal.inventory_page(after=second.next_cursor, limit=2)).entries == ()
        assert {
            operation_id: _journal_path(tmp_path, operation_id).read_bytes() for operation_id in ids
        } == original_bytes

        services = compose_operation_services(
            registry=supervisor_registry(
                executor_type=WaitingExecutor,
                build=lambda: WaitingExecutor(started=asyncio.Event(), release=asyncio.Event()),
            ),
            authority_operation=unread_authority_operation(),
            journal=journal,
            reader=journal,
            event_stream=journal,
            leases=OperationLeaseFilesystemRepository(storage_root=tmp_path),
            operands=operation_secure_reference_repository(),
            owner_id="1" * 64,
            lease_token_factory=lambda: "2" * 64,
            clock=lambda: STARTED,
            lease_duration=timedelta(minutes=10),
            execution_timeout=timedelta(minutes=1),
            cleanup_timeout=timedelta(minutes=1),
        )
        unsettled = await services.recovery_inventory()
        assert unsettled == (first.entries[0], *second.entries), "the settled record is not a recovery concern"
        assert {
            operation_id: _journal_path(tmp_path, operation_id).read_bytes() for operation_id in ids
        } == original_bytes

    asyncio.run(exercise())


@pytest.mark.parametrize("filename", ("malformed.json", "malformed.lease.json"))
def test_inventory_refuses_malformed_name_even_beyond_the_first_page(tmp_path: Path, filename: str) -> None:
    async def exercise() -> None:
        await _create(tmp_path, "a" * 64)
        journal = OperationJournalRepository(storage_root=tmp_path)
        malformed = tmp_path / "operation-journals" / filename
        malformed.write_text("{}", encoding="utf-8")
        original = malformed.read_bytes()
        with pytest.raises(RepositoryError, match="invalid operation journal inventory filename"):
            await journal.inventory_page(after=None, limit=1)
        assert malformed.read_bytes() == original

    asyncio.run(exercise())


def test_inventory_absence_is_empty_but_scan_failure_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "absent"
    journal = OperationJournalRepository(storage_root=root)
    empty = asyncio.run(journal.inventory_page(after=None, limit=1))
    assert empty.entries == () and empty.next_cursor is None and not empty.has_more
    assert not root.exists()

    async def exercise() -> None:
        await _create(tmp_path, "a" * 64)
        existing = OperationJournalRepository(storage_root=tmp_path)
        original_scan = journal_module.scan_directory

        def refuse_scan(path: Path, **kwargs: Any) -> tuple[Path, ...]:
            if path == tmp_path / "operation-journals":
                raise PermissionError("synthetic directory refusal")
            return original_scan(path, **kwargs)

        monkeypatch.setattr(journal_module, "scan_directory", refuse_scan)
        with pytest.raises(RepositoryError, match="cannot scan operation journal inventory"):
            await existing.inventory_page(after=None, limit=1)
        assert _journal_path(tmp_path, "a" * 64).exists()

    asyncio.run(exercise())


@pytest.mark.parametrize("limit", (0, 129))
def test_inventory_rejects_unbounded_page_limits_without_creating_storage(tmp_path: Path, limit: int) -> None:
    repository = OperationJournalRepository(storage_root=tmp_path)
    with pytest.raises(ValidationError):
        asyncio.run(repository.inventory_page(after=None, limit=limit))
    assert not (tmp_path / "operation-journals").exists()


def test_inventory_refuses_invalid_cursor_before_filesystem_access(tmp_path: Path) -> None:
    repository = OperationJournalRepository(storage_root=tmp_path)
    with pytest.raises(ValidationError):
        asyncio.run(repository.inventory_page(after="NOT_A_LOWERCASE_OPERATION_ID", limit=1))
    assert not (tmp_path / "operation-journals").exists()


class _CountedLoads(OperationJournalRepository):
    """The real journal, counting the snapshots read one by one after the inventory."""

    def __init__(self, *, storage_root: Path) -> None:
        super().__init__(storage_root=storage_root)
        self.loads = 0

    @override
    async def load(self, operation_id: OperationId) -> OperationPersistedSnapshot:
        self.loads += 1
        return await super().load(operation_id)


def test_the_census_readback_reads_again_only_records_opened_for_a_census_definition(tmp_path: Path) -> None:
    """Every other journaled operation is passed over on its inventory classification alone."""
    others = tuple(character * 64 for character in "abcde")

    async def exercise() -> int:
        for operation_id in others:
            await _create(tmp_path, operation_id, terminal=operation_id != others[0])
        await _create(tmp_path, "f" * 64, terminal=True, definition_id=CENSAL_OPERATION_DEFINITION_ID)
        journal = _CountedLoads(storage_root=tmp_path)
        observed = await read_latest_censal_observation(
            UUID(int=1), journal=journal, operands=operation_secure_reference_repository()
        )
        assert observed is None, "an interrupted census capture never replaces the absent one"
        return journal.loads

    assert asyncio.run(exercise()) == 1


def test_the_census_readback_is_unavailable_over_a_history_holding_an_unreadable_record(tmp_path: Path) -> None:
    """An unread record might be a census capture, so passing over records never passes over this one."""

    async def exercise() -> None:
        await _create(tmp_path, "a" * 64, terminal=True)
        unreadable = _journal_path(tmp_path, "a" * 64)
        unreadable.write_text(unreadable.read_text(encoding="utf-8")[:-40], encoding="utf-8")
        with pytest.raises(PersistenceDegradationError, match="censal_capture_history"):
            await read_latest_censal_observation(
                UUID(int=1),
                journal=OperationJournalRepository(storage_root=tmp_path),
                operands=operation_secure_reference_repository(),
            )

    asyncio.run(exercise())


def _clone_terminal(root: Path, template_id: str, operation_ids: tuple[str, ...]) -> None:
    """Write terminal records under new identities from one record the real journal settled."""
    template = _journal_path(root, template_id).read_text(encoding="utf-8")
    for operation_id in operation_ids:
        _journal_path(root, operation_id).write_text(template.replace(template_id, operation_id), encoding="utf-8")


def _paged_entries(journal: OperationJournalRepository) -> Any:
    async def collect() -> tuple[Any, ...]:
        entries: list[Any] = []
        after = None
        while True:
            page = await journal.inventory_page(after=after, limit=128)
            entries.extend(page.entries)
            if not page.has_more:
                return tuple(entries)
            after = page.next_cursor

    return asyncio.run(collect())


def test_a_full_inventory_classifies_every_record_as_the_pages_do_across_capture_batches(tmp_path: Path) -> None:
    """Concurrent capture keeps identifier order, refusal and lifecycle exactly as page-by-page reads."""
    terminal_id, running_id = "0" * 64, "1" * 64
    asyncio.run(_create(tmp_path, terminal_id, terminal=True))
    asyncio.run(_create(tmp_path, running_id))
    clones = tuple(f"{index:064x}" for index in range(2, 302))
    _clone_terminal(tmp_path, terminal_id, clones)
    corrupted = (clones[0], clones[127], clones[128], clones[-1])
    for operation_id in corrupted:
        path = _journal_path(tmp_path, operation_id)
        document = json.loads(path.read_text(encoding="utf-8"))
        document["history"] = []
        path.write_text(json.dumps(document), encoding="utf-8")
    journal = OperationJournalRepository(storage_root=tmp_path)
    ids = (terminal_id, running_id, *clones)
    original_bytes = {operation_id: _journal_path(tmp_path, operation_id).read_bytes() for operation_id in ids}

    full = _paged_entries(journal)

    assert tuple(entry.operation_id for entry in full) == tuple(sorted(ids))
    dispositions = {entry.operation_id: entry.disposition for entry in full}
    assert dispositions[running_id] is OperationRecoveryInventoryDisposition.NONTERMINAL
    assert {
        operation_id
        for operation_id, disposition in dispositions.items()
        if disposition is OperationRecoveryInventoryDisposition.REFUSED
    } == set(corrupted)
    assert (
        sum(disposition is OperationRecoveryInventoryDisposition.TERMINAL for disposition in dispositions.values())
        == len(ids) - len(corrupted) - 1
    )
    assert {operation_id: _journal_path(tmp_path, operation_id).read_bytes() for operation_id in ids} == original_bytes


def test_a_record_whose_read_is_refused_inside_a_concurrent_batch_is_refused_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A captured read refusal reaches the same classification a sequential read gives it."""
    terminal_id = "0" * 64
    asyncio.run(_create(tmp_path, terminal_id, terminal=True))
    clones = tuple(f"{index:064x}" for index in range(1, 20))
    _clone_terminal(tmp_path, terminal_id, clones)
    unreadable = clones[7]
    journal = OperationJournalRepository(storage_root=tmp_path)
    repository = journal._repository
    real_read = repository._read_payload

    def refusing_read(operation_id: str) -> str:
        if operation_id == unreadable:
            raise RepositoryError(f"cannot read operation journal {operation_id}")
        return real_read(operation_id)

    monkeypatch.setattr(repository, "_read_payload", refusing_read)

    full = _paged_entries(journal)

    assert [entry.operation_id for entry in full] == [terminal_id, *clones]
    assert {
        entry.operation_id for entry in full if entry.disposition is OperationRecoveryInventoryDisposition.REFUSED
    } == {unreadable}
    assert all(entry.definition_id == "test.operation" for entry in full if entry.operation_id != unreadable)


_RETIRED_CODE_RECORD = Path(__file__).parent / "fixtures" / "retired_failure_code_journal.json"
"""A terminal Modelo calculation an installation recorded on 2026-11-08, under a code since retired."""


def test_a_terminal_record_settled_under_a_retired_code_reads_as_settled_history(tmp_path: Path) -> None:
    raw = _RETIRED_CODE_RECORD.read_text(encoding="utf-8")
    document = json.loads(raw)
    operation_id = document["snapshot"]["identity"]["operation_id"]
    retired = document["snapshot"]["terminal_receipt"]["failure_error_code"]
    assert retired not in {code.code for code in declared_error_codes_by_qualname().values()}
    journal = OperationJournalRepository(storage_root=tmp_path)
    path = SnapshotJournalRepository(storage_root=tmp_path).path_for(operation_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw, encoding="utf-8")

    page = asyncio.run(journal.inventory_page(after=None, limit=128))

    assert [(entry.operation_id, entry.disposition, entry.definition_id) for entry in page.entries] == [
        (operation_id, OperationRecoveryInventoryDisposition.TERMINAL, "modelo.work.calculate")
    ]
    receipt = asyncio.run(journal.load(operation_id)).terminal_receipt
    assert receipt is not None
    assert receipt.failure_error_code == RETIRED_ERROR_CODE_SUCCESSORS[retired]
    assert path.read_text(encoding="utf-8") == raw, "the recorded history stays as it was written"


def _unsettled_names(root: Path) -> set[str]:
    """The records the journal's unsettled index names, and whether it witnesses completeness."""
    index = root / "operation-journals" / "unsettled-operations"
    return {path.name for path in index.iterdir()} if index.is_dir() else set()


def _corrupt(root: Path, operation_id: str) -> None:
    path = _journal_path(root, operation_id)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["history"] = []
    path.write_text(json.dumps(document), encoding="utf-8")


def _counting_reads(journal: OperationJournalRepository, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every journal record whose text the repository reads from now on."""
    repository = journal._repository
    real_read = repository._read_payload
    read: list[str] = []

    def counting_read(operation_id: str) -> str:
        read.append(operation_id)
        return real_read(operation_id)

    monkeypatch.setattr(repository, "_read_payload", counting_read)
    return read


def test_the_unsettled_inventory_reads_no_settled_record_once_its_index_is_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A long history costs its first inventory once; afterwards only work under way is read."""
    settled_id, running_id = "0" * 64, "1" * 64
    asyncio.run(_create(tmp_path, settled_id, terminal=True))
    clones = tuple(f"{index:064x}" for index in range(2, 200))
    _clone_terminal(tmp_path, settled_id, clones)
    asyncio.run(_create(tmp_path, running_id))
    # The history as an installation without the index left it.
    for name in _unsettled_names(tmp_path):
        (tmp_path / "operation-journals" / "unsettled-operations" / name).unlink()
    journal = OperationJournalRepository(storage_root=tmp_path)
    read = _counting_reads(journal, monkeypatch)

    first = asyncio.run(journal.unsettled_inventory())

    assert sorted(read) == sorted((settled_id, running_id, *clones)), "no index vouches yet: every record is read"
    assert [(entry.operation_id, entry.disposition) for entry in first] == [
        (running_id, OperationRecoveryInventoryDisposition.NONTERMINAL)
    ]
    assert _unsettled_names(tmp_path) == {f"{running_id}.json", "complete"}

    read.clear()
    again = asyncio.run(journal.unsettled_inventory())

    assert again == first
    assert read == [running_id]
    full = _paged_entries(journal)
    assert again == tuple(
        entry for entry in full if entry.disposition is not OperationRecoveryInventoryDisposition.TERMINAL
    ), "the indexed inventory names exactly what a read of every record finds unsettled"


def test_a_created_record_is_named_unsettled_until_its_settlement(tmp_path: Path) -> None:
    """Create and settlement keep the index, so no later inventory scans for either."""
    running_id, settled_id, later_id = "a" * 64, "b" * 64, "c" * 64

    async def exercise() -> None:
        journal = OperationJournalRepository(storage_root=tmp_path)
        assert await journal.unsettled_inventory() == ()
        await _create(tmp_path, running_id)
        assert [entry.operation_id for entry in await journal.unsettled_inventory()] == [running_id]
        assert _unsettled_names(tmp_path) == {f"{running_id}.json", "complete"}
        await _create(tmp_path, settled_id, terminal=True)
        assert _unsettled_names(tmp_path) == {f"{running_id}.json", "complete"}
        await _create(tmp_path, later_id)
        assert [entry.operation_id for entry in await journal.unsettled_inventory()] == [running_id, later_id]

    asyncio.run(exercise())


def test_a_name_that_outlived_its_reason_is_dropped_and_changes_nothing(tmp_path: Path) -> None:
    """A crash between a name and its record, or between a settlement and its name's removal, leaves only a name."""
    running_id, settled_id, absent_id = "a" * 64, "b" * 64, "c" * 64

    async def exercise() -> None:
        await _create(tmp_path, running_id)
        await _create(tmp_path, settled_id, terminal=True)
        journal = OperationJournalRepository(storage_root=tmp_path)
        assert [entry.operation_id for entry in await journal.unsettled_inventory()] == [running_id]
        index = tmp_path / "operation-journals" / "unsettled-operations"
        name = (index / f"{running_id}.json").read_bytes()
        (index / f"{settled_id}.json").write_bytes(name)
        (index / f"{absent_id}.json").write_bytes(name)

        assert [entry.operation_id for entry in await journal.unsettled_inventory()] == [running_id]
        assert _unsettled_names(tmp_path) == {f"{running_id}.json", "complete"}

    asyncio.run(exercise())


def test_an_unreadable_unsettled_record_is_refused_by_every_inventory(tmp_path: Path) -> None:
    """Only a record known to be settled is passed over; this one is read, and refused, each time."""
    running_id, damaged_id = "a" * 64, "b" * 64

    async def exercise() -> None:
        await _create(tmp_path, running_id)
        await _create(tmp_path, damaged_id)
        journal = OperationJournalRepository(storage_root=tmp_path)
        _corrupt(tmp_path, damaged_id)
        expected = [
            (running_id, OperationRecoveryInventoryDisposition.NONTERMINAL),
            (damaged_id, OperationRecoveryInventoryDisposition.REFUSED),
        ]
        for _ in range(2):
            entries = await journal.unsettled_inventory()
            assert [(entry.operation_id, entry.disposition) for entry in entries] == expected
        assert f"{damaged_id}.json" in _unsettled_names(tmp_path)

    asyncio.run(exercise())


def test_no_index_is_witnessed_while_a_record_cannot_be_read(tmp_path: Path) -> None:
    """A history never fully read vouches for nothing: each inventory reads it all again and refuses the same way."""
    settled_id, damaged_id = "a" * 64, "b" * 64

    async def exercise() -> None:
        await _create(tmp_path, settled_id, terminal=True)
        await _create(tmp_path, damaged_id, terminal=True)
        _corrupt(tmp_path, damaged_id)
        journal = OperationJournalRepository(storage_root=tmp_path)
        for _ in range(2):
            entries = await journal.unsettled_inventory()
            assert [(entry.operation_id, entry.disposition) for entry in entries] == [
                (damaged_id, OperationRecoveryInventoryDisposition.REFUSED)
            ]
            assert "complete" not in _unsettled_names(tmp_path)

    asyncio.run(exercise())


@pytest.mark.parametrize("foreign", ("note.txt", "not-an-operation.json"))
def test_an_index_holding_anything_but_names_is_rebuilt_from_the_records(tmp_path: Path, foreign: str) -> None:
    running_id, unnamed_id = "a" * 64, "b" * 64

    async def exercise() -> None:
        await _create(tmp_path, running_id)
        await _create(tmp_path, unnamed_id)
        journal = OperationJournalRepository(storage_root=tmp_path)
        await journal.unsettled_inventory()
        index = tmp_path / "operation-journals" / "unsettled-operations"
        (index / f"{unnamed_id}.json").unlink()
        (index / foreign).write_text("{}", encoding="utf-8")

        entries = await journal.unsettled_inventory()

        assert [entry.operation_id for entry in entries] == [running_id, unnamed_id]
        assert _unsettled_names(tmp_path) == {f"{running_id}.json", f"{unnamed_id}.json", "complete"}

    asyncio.run(exercise())


def test_the_unsettled_inventory_of_an_absent_journal_is_empty_and_creates_nothing(tmp_path: Path) -> None:
    absent = OperationJournalRepository(storage_root=tmp_path / "absent")
    assert asyncio.run(absent.unsettled_inventory()) == ()
    assert not (tmp_path / "absent").exists()


def _add_unknown_member(root: Path, operation_id: str) -> None:
    """Write what a newer build writes: a member of the history's event this build's model does not know."""
    path = _journal_path(root, operation_id)
    document = json.loads(path.read_text(encoding="utf-8"))
    for event in (document["history"][0], document["snapshot"]["events"][0]):
        event["acknowledged_by"] = "later-build"
    path.write_text(json.dumps(document), encoding="utf-8")


def test_a_record_failing_only_for_unknown_members_is_read_as_foreign_by_recovery_and_never_written(
    tmp_path: Path,
) -> None:
    """Recovery learns its lifecycle and what it holds; every reader that could write it back still refuses it."""
    foreign_id = "a" * 64

    async def exercise() -> None:
        await _create(tmp_path, foreign_id)
        _add_unknown_member(tmp_path, foreign_id)
        stored = _journal_path(tmp_path, foreign_id).read_bytes()
        journal = OperationJournalRepository(storage_root=tmp_path)

        for _ in range(2):
            (entry,) = await journal.unsettled_inventory()
            assert entry.operation_id == foreign_id
            assert entry.disposition is OperationRecoveryInventoryDisposition.NONTERMINAL
            assert entry.foreign
            assert (entry.definition_id, entry.subject_ref) == ("test.operation", "subject:a")

        (paged,) = (await journal.inventory_page(after=None, limit=1)).entries
        assert paged.disposition is OperationRecoveryInventoryDisposition.REFUSED
        assert paged.unread_coordinates is not None
        assert (paged.unread_coordinates.definition_id, paged.unread_coordinates.subject_ref) == (
            "test.operation",
            "subject:a",
        )
        with pytest.raises(RepositoryError):
            await journal.load(foreign_id)
        assert _journal_path(tmp_path, foreign_id).read_bytes() == stored

    asyncio.run(exercise())


def test_a_record_with_an_unknown_member_and_a_damaged_one_stays_refused_with_what_it_names(tmp_path: Path) -> None:
    damaged_id = "b" * 64

    async def exercise() -> None:
        await _create(tmp_path, damaged_id)
        _add_unknown_member(tmp_path, damaged_id)
        path = _journal_path(tmp_path, damaged_id)
        document = json.loads(path.read_text(encoding="utf-8"))
        document["snapshot"]["revision"] = "0"
        path.write_text(json.dumps(document), encoding="utf-8")

        (entry,) = await OperationJournalRepository(storage_root=tmp_path).unsettled_inventory()

        assert entry.disposition is OperationRecoveryInventoryDisposition.REFUSED
        assert not entry.foreign
        assert entry.definition_id is None
        assert entry.unread_coordinates is not None
        assert (entry.unread_coordinates.definition_id, entry.unread_coordinates.subject_ref) == (
            "test.operation",
            "subject:b",
        )

    asyncio.run(exercise())


def test_a_record_whose_text_names_nothing_is_named_by_its_definition_index_alone(tmp_path: Path) -> None:
    """The index's directory names tell the definition; no subject can then be shown to differ."""
    truncated_id, unindexed_id = "c" * 64, "d" * 64

    async def exercise() -> None:
        await _create(tmp_path, truncated_id)
        journal = OperationJournalRepository(storage_root=tmp_path)
        assert [
            entry.operation_id
            for entry in await journal.definition_inventory(definition_ids=frozenset({"test.operation"}))
        ] == [truncated_id]
        await _create(tmp_path, unindexed_id, definition_id="test.unindexed")
        for operation_id in (truncated_id, unindexed_id):
            path = _journal_path(tmp_path, operation_id)
            path.write_text(path.read_text(encoding="utf-8")[:40], encoding="utf-8")

        entries = {entry.operation_id: entry for entry in await journal.unsettled_inventory()}

        assert {entry.disposition for entry in entries.values()} == {OperationRecoveryInventoryDisposition.REFUSED}
        named = entries[truncated_id].unread_coordinates
        assert named is not None
        assert (named.definition_id, named.subject_ref) == ("test.operation", None)
        assert entries[unindexed_id].unread_coordinates is None, "no index names it, so nothing of it is known"

    asyncio.run(exercise())


def test_a_record_that_is_not_text_is_refused_alone_by_the_inventory(tmp_path: Path) -> None:
    damaged_id, sound_id = "c" * 64, "d" * 64

    async def exercise() -> None:
        await _create(tmp_path, damaged_id)
        await _create(tmp_path, sound_id)
        _journal_path(tmp_path, damaged_id).write_bytes(b"\xff\xfe")

        entries = await OperationJournalRepository(storage_root=tmp_path).unsettled_inventory()

        assert {entry.operation_id: entry.disposition for entry in entries} == {
            damaged_id: OperationRecoveryInventoryDisposition.REFUSED,
            sound_id: OperationRecoveryInventoryDisposition.NONTERMINAL,
        }

    asyncio.run(exercise())
