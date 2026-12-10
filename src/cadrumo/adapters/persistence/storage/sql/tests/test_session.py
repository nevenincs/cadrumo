"""Unit tests for the :func:`cadrumo.adapters.persistence.storage.sql.session.session_scope` unit-of-work helper.

Validates commit-on-success and rollback-on-exception semantics by
running statements through real SQLAlchemy sessions backed by SQLite.
"""

from __future__ import annotations

import logging
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError

from ......tests.log_records import delivered_records
from ...errors import StorageValidationError
from ...tests.engine_bootstrap import bootstrap_sqlite_engine
from ..session import session_scope

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]
_SESSION_LOGGER_NAME = "cadrumo.adapters.persistence.storage.sql.session"
_INSERT_INDEX_ROW = text(
    "insert into ledger_transaction_index "
    "(bucket_id, transaction_id, filing_date, eligible_from, eligible_to, provider_key) "
    "values ('b', :transaction_id, '2026-01-01', '2026-01-01', '2026-01-01', x'00')",
)


@contextmanager
def _engine(tmp_path: Path) -> Generator[Engine]:
    engine = bootstrap_sqlite_engine(tmp_path / "session.db")
    try:
        yield engine
    finally:
        engine.dispose()


def test_session_scope_commits_on_success(tmp_path: Path) -> None:
    """A normal exit from :func:`session_scope` persists the unit of work."""
    with _engine(tmp_path) as engine:
        with session_scope(engine) as session:
            session.execute(_INSERT_INDEX_ROW, {"transaction_id": "t" * 64})
        with engine.connect() as conn:
            count = conn.execute(text("select count(*) from ledger_transaction_index")).scalar_one()
        assert count == 1


def test_session_scope_rolls_back_and_logs_on_exception(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An exception inside :func:`session_scope` rolls back and logs diagnostics."""
    with _engine(tmp_path) as engine:
        caplog.set_level(logging.DEBUG, logger=_SESSION_LOGGER_NAME)
        with pytest.raises(StorageValidationError), session_scope(engine) as session:
            session.execute(_INSERT_INDEX_ROW, {"transaction_id": "u" * 64})
            raise StorageValidationError(
                translated_message="errors.integrity.integrity_storage_validation",
            )
        with engine.connect() as conn:
            count = conn.execute(text("select count(*) from ledger_transaction_index")).scalar_one()
        assert count == 0
        messages = tuple(
            record.getMessage() for record in delivered_records(caplog) if record.name == _SESSION_LOGGER_NAME
        )
        assert "session_scope rolling back due to exception" in messages


def test_serializable_session_blocks_insert_after_absence_read_until_commit(tmp_path: Path) -> None:
    """SQLite reserves the writer before a serializable session reads absence."""
    transaction_id = "v" * 64
    with _engine(tmp_path) as engine:
        with session_scope(engine, serializable=True) as session:
            absent_count = session.execute(
                text("select count(*) from ledger_transaction_index where transaction_id = :transaction_id"),
                {"transaction_id": transaction_id},
            ).scalar_one()
            assert absent_count == 0

            with engine.connect() as competing_connection:
                competing_connection.exec_driver_sql("PRAGMA busy_timeout=0")
                with pytest.raises(OperationalError, match="locked"):
                    competing_connection.execute(
                        _INSERT_INDEX_ROW,
                        {"transaction_id": transaction_id},
                    )
                    competing_connection.commit()
                competing_connection.rollback()

            still_absent_count = session.execute(
                text("select count(*) from ledger_transaction_index where transaction_id = :transaction_id"),
                {"transaction_id": transaction_id},
            ).scalar_one()
            assert still_absent_count == 0

        with engine.begin() as later_connection:
            later_connection.execute(_INSERT_INDEX_ROW, {"transaction_id": transaction_id})
        with engine.connect() as connection:
            committed_count = connection.execute(
                text("select count(*) from ledger_transaction_index where transaction_id = :transaction_id"),
                {"transaction_id": transaction_id},
            ).scalar_one()
        assert committed_count == 1
