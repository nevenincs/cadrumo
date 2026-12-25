"""Whether this process only reads a profile that another process serves.

A profile's stores are upgraded and migrated by the one process that serves
its operations, where the upgrade is journaled, announced and ordered with
the profile's writes. A process started beside it to answer reads declares
itself here once, and the code that would migrate stored records on opening
them refuses instead, so the read is handed back to the serving process.
"""

from __future__ import annotations


class ReadingProcessMigrationRefusedError(RuntimeError):
    """A stored record needs a migration that only the serving process may write."""


class _Declaration:
    reading = False


def declare_reading_process() -> None:
    """Declare, for the rest of this process's life, that it only reads the profile."""
    _Declaration.reading = True


def refuse_migration_in_reading_process() -> None:
    """Refuse a migration of stored records when this process only reads the profile."""
    if _Declaration.reading:
        raise ReadingProcessMigrationRefusedError


__all__ = ["ReadingProcessMigrationRefusedError", "declare_reading_process", "refuse_migration_in_reading_process"]
