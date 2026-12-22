"""Tests of the background WAL checkpoint of a cached SQLite engine."""

from __future__ import annotations

import shutil
import sqlite3
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import Engine

from ......core.config import Settings
from ..engine import dispose_engine, get_engine
from ..wal_checkpoint import CHANGED_ROWS_PER_CHECKPOINT

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]


@contextmanager
def _cached_engine(database: Path) -> Generator[Engine]:
    settings = Settings(cadrumo_database_url=f"sqlite:///{database.as_posix()}")
    engine = get_engine(settings)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("create table movement (id integer primary key, note text)")
        yield engine
    finally:
        dispose_engine(settings)


def _write(engine: Engine, rows: int) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql("insert into movement (note) values (?)", [("row",)] * rows)


def _rows_in_database_file_alone(database: Path, scratch: Path) -> int | None:
    """Count the rows the main database file holds without its ``-wal`` sidecar; ``None`` when it has no table yet."""
    shutil.copyfile(database, scratch)
    alone = sqlite3.connect(scratch)
    try:
        return int(alone.execute("select count(*) from movement").fetchone()[0])
    except sqlite3.OperationalError:
        return None
    finally:
        alone.close()
        scratch.unlink()


def _wait_for_rows(database: Path, scratch: Path, expected: int) -> None:
    """Wait until the background checkpoint has folded ``expected`` rows into the main database file."""
    deadline = time.monotonic() + 10
    while _rows_in_database_file_alone(database, scratch) != expected:
        if time.monotonic() > deadline:
            pytest.fail(f"no checkpoint folded {expected} rows into the database file within 10 s")
        time.sleep(0.05)


def test_a_bulk_write_is_checkpointed_in_the_background(tmp_path: Path) -> None:
    database = tmp_path / "bulk.db"
    with _cached_engine(database) as engine:
        _write(engine, CHANGED_ROWS_PER_CHECKPOINT)

        _wait_for_rows(database, tmp_path / "alone.db", CHANGED_ROWS_PER_CHECKPOINT)


def test_small_writes_owe_a_checkpoint_only_once_enough_rows_changed(tmp_path: Path) -> None:
    database = tmp_path / "small.db"
    with _cached_engine(database) as engine:
        _write(engine, CHANGED_ROWS_PER_CHECKPOINT - 1)
        before = _rows_in_database_file_alone(database, tmp_path / "alone.db")
        _write(engine, 1)

        assert before is None
        _wait_for_rows(database, tmp_path / "alone.db", CHANGED_ROWS_PER_CHECKPOINT)


def test_a_read_owes_no_checkpoint(tmp_path: Path) -> None:
    database = tmp_path / "read.db"
    with _cached_engine(database) as engine:
        _write(engine, CHANGED_ROWS_PER_CHECKPOINT - 1)
        for _ in range(4):
            with engine.begin() as connection:
                connection.exec_driver_sql("select count(*) from movement").fetchall()

        assert _rows_in_database_file_alone(database, tmp_path / "alone.db") is None


def test_a_disposed_engine_leaves_its_database_free_to_remove(tmp_path: Path) -> None:
    database = tmp_path / "gone.db"
    with _cached_engine(database) as engine:
        _write(engine, CHANGED_ROWS_PER_CHECKPOINT * 4)
        _write(engine, CHANGED_ROWS_PER_CHECKPOINT * 4)

    database.unlink()
    assert not database.with_name("gone.db-wal").exists()
