"""The journal's by-definition inventory: complete, built once, and never a read of unrelated history."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository, SnapshotJournalRepository
from cadrumo.adapters.persistence.storage.errors import RepositoryError
from cadrumo.application.journal_repository import JournalBusyError, JournalRepositoryBase
from cadrumo.application.operations.persistence.journal import (
    OperationRecoveryInventoryDisposition,
    OperationRecoveryInventoryEntry,
)
from cadrumo.core.locks import exclusive_file_lock

from .test_startup_inventory import _clone_terminal, _create, _journal_path

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_WANTED = "test.wanted"
_ALSO_WANTED = "test.also-wanted"
_TERMINAL = OperationRecoveryInventoryDisposition.TERMINAL
_NONTERMINAL = OperationRecoveryInventoryDisposition.NONTERMINAL
_REFUSED = OperationRecoveryInventoryDisposition.REFUSED


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every journal record file read from now on, by whichever path reads it."""
    seen: list[str] = []
    original = JournalRepositoryBase._read_payload

    def counted(self: Any, operation_id: str) -> str:
        seen.append(operation_id)
        return original(self, operation_id)

    monkeypatch.setattr(JournalRepositoryBase, "_read_payload", counted)
    return seen


def _inventory(root: Path, *definition_ids: str) -> list[tuple[str, OperationRecoveryInventoryDisposition]]:
    entries: tuple[OperationRecoveryInventoryEntry, ...] = asyncio.run(
        OperationJournalRepository(storage_root=root).definition_inventory(
            definition_ids=frozenset(definition_ids or (_WANTED,))
        )
    )
    return [(entry.operation_id, entry.disposition) for entry in entries]


def _index(root: Path, definition_id: str = _WANTED) -> Path:
    return root / "operation-journals" / f"definition-{definition_id}.index"


def _names(root: Path) -> set[str]:
    return {path.name for path in _index(root).iterdir()} if _index(root).is_dir() else set()


def _add(root: Path, operation_id: str, *, terminal: bool = True, definition_id: str = _WANTED) -> None:
    asyncio.run(_create(root, operation_id, terminal=terminal, definition_id=definition_id))


def test_an_unindexed_journal_is_read_once_and_then_only_for_its_wanted_records(
    tmp_path: Path, reads: list[str]
) -> None:
    unrelated, wanted = "0" * 64, "f" * 64
    _add(tmp_path, unrelated, definition_id="test.operation")
    clones = tuple(f"{index:064x}" for index in range(1, 300))
    _clone_terminal(tmp_path, unrelated, clones)
    _add(tmp_path, wanted)
    assert not _index(tmp_path).exists(), "a definition nobody asked for keeps no index"
    reads.clear()

    assert _inventory(tmp_path) == [(wanted, _TERMINAL)]
    assert set(reads) == {unrelated, wanted, *clones}
    assert _names(tmp_path) == {f"{wanted}.json", "complete"}

    reads.clear()
    assert _inventory(tmp_path) == [(wanted, _TERMINAL)]
    assert reads == [wanted]


def test_a_record_created_after_the_index_is_named_and_an_unrelated_one_is_not(
    tmp_path: Path, reads: list[str]
) -> None:
    _add(tmp_path, "a" * 64)
    assert _inventory(tmp_path) == [("a" * 64, _TERMINAL)]
    _add(tmp_path, "b" * 64, terminal=False)
    _add(tmp_path, "c" * 64, definition_id="test.operation")
    reads.clear()

    assert _inventory(tmp_path) == [("a" * 64, _TERMINAL), ("b" * 64, _NONTERMINAL)]
    assert set(reads) == {"a" * 64, "b" * 64}


def test_a_second_definition_builds_its_own_index_and_both_answer_in_identifier_order(tmp_path: Path) -> None:
    _add(tmp_path, "a" * 64, definition_id=_ALSO_WANTED)
    _add(tmp_path, "b" * 64)
    assert _inventory(tmp_path) == [("b" * 64, _TERMINAL)]

    assert _inventory(tmp_path, _WANTED, _ALSO_WANTED) == [("a" * 64, _TERMINAL), ("b" * 64, _TERMINAL)]
    assert (_index(tmp_path, _ALSO_WANTED) / "complete").is_file()


def test_a_record_created_while_the_index_is_built_is_not_missed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The build lists the records before it reads them; one created in between is named by its own create."""
    _add(tmp_path, "a" * 64)
    original = SnapshotJournalRepository._read_definitions

    def created_meanwhile(self: Any, operation_ids: Any) -> Any:
        # Creating takes the journal lock, so this also proves the build does not hold it here.
        with exclusive_file_lock(self.lock_target, timeout=5.0):
            pass
        monkeypatch.setattr(SnapshotJournalRepository, "_read_definitions", original)
        _add(tmp_path, "b" * 64)
        assert tuple(operation_ids) == ("a" * 64,)
        return original(self, operation_ids)

    monkeypatch.setattr(SnapshotJournalRepository, "_read_definitions", created_meanwhile)

    expected = [("a" * 64, _TERMINAL), ("b" * 64, _TERMINAL)]
    assert _inventory(tmp_path) == expected
    assert _names(tmp_path) == {f"{'a' * 64}.json", f"{'b' * 64}.json", "complete"}
    assert _inventory(tmp_path) == expected


def test_a_second_build_keeps_a_name_published_during_the_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two readers may build at once; neither drops what a create named while the other was reading."""
    _add(tmp_path, "a" * 64)
    original = SnapshotJournalRepository._read_definitions

    def built_meanwhile(self: Any, operation_ids: Any) -> Any:
        monkeypatch.setattr(SnapshotJournalRepository, "_read_definitions", original)
        _add(tmp_path, "b" * 64)
        assert [entry[0] for entry in _inventory(tmp_path)] == ["a" * 64, "b" * 64]
        return original(self, operation_ids)

    monkeypatch.setattr(SnapshotJournalRepository, "_read_definitions", built_meanwhile)

    assert [entry[0] for entry in _inventory(tmp_path)] == ["a" * 64, "b" * 64]


@pytest.mark.parametrize("damage", ("truncated", "no-identity", "another-identity"))
def test_an_unreadable_record_refuses_and_leaves_no_witness_until_it_is_readable(tmp_path: Path, damage: str) -> None:
    """What it was opened for cannot be told, so it is refused beside every record that can be read."""
    _add(tmp_path, "a" * 64)
    _add(tmp_path, "b" * 64, definition_id="test.operation")
    path = _journal_path(tmp_path, "b" * 64)
    whole = path.read_text(encoding="utf-8")
    path.write_text(
        {"truncated": whole[:-40], "no-identity": "{}", "another-identity": whole.replace("b" * 64, "c" * 64)}[damage],
        encoding="utf-8",
    )

    for _ in range(2):
        assert _inventory(tmp_path) == [("a" * 64, _TERMINAL), ("b" * 64, _REFUSED)]
        assert "complete" not in _names(tmp_path)

    path.write_text(whole, encoding="utf-8")
    assert _inventory(tmp_path) == [("a" * 64, _TERMINAL)]
    assert "complete" in _names(tmp_path)


def test_an_indexed_record_that_no_longer_validates_is_refused(tmp_path: Path) -> None:
    """Building reads only what a record was opened for; answering validates each named record in full."""
    _add(tmp_path, "a" * 64)
    path = _journal_path(tmp_path, "a" * 64)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["history"] = []
    path.write_text(json.dumps(document), encoding="utf-8")

    for _ in range(2):
        assert _inventory(tmp_path) == [("a" * 64, _REFUSED)]


@pytest.mark.parametrize("failure", (JournalBusyError("operation journal"), RepositoryError("held")))
def test_a_record_the_unlocked_pass_could_not_read_is_read_again_under_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    _add(tmp_path, "a" * 64)
    original = SnapshotJournalRepository._read_definition
    failures = [failure]

    def held_once(self: Any, operation_id: str) -> str:
        if failures:
            raise failures.pop()
        return original(self, operation_id)

    monkeypatch.setattr(SnapshotJournalRepository, "_read_definition", held_once)

    assert _inventory(tmp_path) == [("a" * 64, _TERMINAL)]


def test_a_name_without_its_record_or_of_another_definition_is_dropped(tmp_path: Path) -> None:
    _add(tmp_path, "a" * 64)
    _add(tmp_path, "b" * 64, definition_id="test.operation")
    _inventory(tmp_path)
    name = (_index(tmp_path) / f"{'a' * 64}.json").read_bytes()
    for stray in ("b" * 64, "c" * 64):
        (_index(tmp_path) / f"{stray}.json").write_bytes(name)

    assert _inventory(tmp_path) == [("a" * 64, _TERMINAL)]
    assert _names(tmp_path) == {f"{'a' * 64}.json", "complete"}


def test_an_index_holding_a_foreign_file_is_built_again(tmp_path: Path) -> None:
    _add(tmp_path, "a" * 64)
    _inventory(tmp_path)
    (_index(tmp_path) / f"{'a' * 64}.json").unlink()
    (_index(tmp_path) / "note.txt").write_text("", encoding="utf-8")

    assert _inventory(tmp_path) == [("a" * 64, _TERMINAL)]
    assert _names(tmp_path) == {f"{'a' * 64}.json", "complete"}


def test_an_absent_journal_holds_nothing_and_stays_absent(tmp_path: Path) -> None:
    assert _inventory(tmp_path / "absent") == []
    assert not (tmp_path / "absent").exists()
