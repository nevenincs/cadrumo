"""Checkpoints of a SQLite write-ahead log, taken off the write path.

SQLite folds the pages committed to the ``-wal`` sidecar into the database
file at a checkpoint. Left to its automatic checkpoint, the commit that crosses
the page bound copies every page and syncs the file before it returns. A bulk
ledger write dirties tens of thousands of pages, because the keyed indexes are
ordered by digests, so each such write waited for a checkpoint of everything it
had just written, longer the larger the ledger.

Here a commit only counts the rows it changed. Once an engine's commits have
changed enough rows, one background thread takes a ``PASSIVE`` checkpoint, which
neither waits for nor blocks readers and writers. What a commit guarantees is
unchanged: its pages are in the sidecar either way. The automatic checkpoint
stays set, at a bound no ordinary write reaches, for a sidecar the background
checkpoint could not keep up with.
"""

from __future__ import annotations

from threading import Condition, Thread
from typing import Final
from weakref import WeakKeyDictionary, WeakSet

from sqlalchemy import Connection, Engine, event
from sqlalchemy.exc import SQLAlchemyError

from .....core.logging import get_logger

_log = get_logger(__name__)
# Rows the commits of one engine change before a checkpoint is owed. A ledger row
# dirties about twenty pages, another secure object a handful.
CHANGED_ROWS_PER_CHECKPOINT: Final = 512
_SEEN_CHANGES: Final = "wal_checkpoint_changes_seen"


class _WalCheckpointer:
    """Takes the checkpoints engines owe, one at a time, on a thread of its own."""

    def __init__(self) -> None:
        self._condition = Condition()
        self._changed: WeakKeyDictionary[Engine, int] = WeakKeyDictionary()
        self._retired: WeakSet[Engine] = WeakSet()
        self._owed: list[Engine] = []
        self._running: Engine | None = None
        self._thread: Thread | None = None

    def committed(self, connection: Connection) -> None:
        """Count the rows ``connection`` changed since its last commit, and owe a checkpoint once enough have."""
        total = getattr(connection.connection.dbapi_connection, "total_changes", None)
        if not isinstance(total, int):
            return
        changed = total - connection.info.get(_SEEN_CHANGES, 0)
        if changed <= 0:
            return
        connection.info[_SEEN_CHANGES] = total
        engine = connection.engine
        with self._condition:
            changed += self._changed.get(engine, 0)
            if changed < CHANGED_ROWS_PER_CHECKPOINT or engine in self._retired:
                self._changed[engine] = changed
                return
            self._changed[engine] = 0
            if engine is self._running or any(owed is engine for owed in self._owed):
                # The checkpoint under way may have started before these pages were committed.
                self._changed[engine] = CHANGED_ROWS_PER_CHECKPOINT
                return
            self._owed.append(engine)
            if self._thread is None or not self._thread.is_alive():
                self._thread = Thread(target=self._run, name="wal-checkpoint", daemon=True)
                self._thread.start()
            self._condition.notify_all()

    def retire(self, engine: Engine) -> None:
        """Stop checkpointing ``engine`` and wait out a checkpoint of it under way, so its pool can be closed."""
        with self._condition:
            self._retired.add(engine)
            self._owed = [owed for owed in self._owed if owed is not engine]
            while self._running is engine:
                self._condition.wait()

    def settle(self, engine: Engine) -> None:
        """Wait until no checkpoint of ``engine`` is owed or under way."""
        with self._condition:
            while self._running is engine or any(owed is engine for owed in self._owed):
                self._condition.wait()

    def _run(self) -> None:
        while True:
            with self._condition:
                while not self._owed:
                    self._condition.wait()
                engine = self._owed.pop(0)
                self._running = engine
            try:
                _checkpoint(engine)
            finally:
                with self._condition:
                    self._running = None
                    self._condition.notify_all()
                del engine


def _checkpoint(engine: Engine) -> None:
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA wal_checkpoint(PASSIVE)").fetchall()
    except SQLAlchemyError as error:
        # The pages stay in the sidecar; a later checkpoint or the closing connection folds them in.
        _log.debug("background WAL checkpoint failed error_type=%s", type(error).__name__)


_checkpointer: Final = _WalCheckpointer()


def checkpoint_in_background(engine: Engine) -> None:
    """Have ``engine``'s write commits owe background checkpoints. A no-op unless it is a SQLite file database."""
    database = engine.url.database
    if not engine.dialect.name.startswith("sqlite") or database is None or database in {"", ":memory:"}:
        return
    event.listen(engine, "commit", _checkpointer.committed)


def retire_background_checkpoints(engine: Engine) -> None:
    """Stop background checkpoints of ``engine`` before its pool is closed."""
    _checkpointer.retire(engine)


def settle_background_checkpoints(engine: Engine) -> None:
    """Wait until every checkpoint ``engine`` owes has been taken."""
    _checkpointer.settle(engine)


__all__ = [
    "CHANGED_ROWS_PER_CHECKPOINT",
    "checkpoint_in_background",
    "retire_background_checkpoints",
    "settle_background_checkpoints",
]
