"""Schema and row-shape helpers for SQL secure-object persistence."""

from __future__ import annotations

import json
import re
from typing import Final

from sqlalchemy import Connection, Engine, text

from .....core.external_constants import UTF_8_ENCODING
from .....core.hex import HEX_PATTERN_64
from .....core.time.clock import now
from .....core.type_guards import is_object_list
from ..errors import StorageValidationError

VARCHAR_64: Final[str] = "VARCHAR(64)"

_REVISION_ID_RE: Final[re.Pattern[str]] = re.compile(HEX_PATTERN_64)
"""Revision ids are :func:`sha256_hex` output, so lowercase hex is the whole shape."""


def ensure_quarantine_table(engine: Engine) -> None:
    """Create the quarantine archive table with the secure-object metadata shape."""
    with engine.begin() as connection:
        connection.execute(
            # Static bootstrap DDL; no user-controlled SQL reaches this statement.
            text(  # nosemgrep
                "CREATE TABLE IF NOT EXISTS secure_objects_quarantine ("
                "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "  source_id INTEGER NOT NULL,"
                "  namespace VARCHAR(128) NOT NULL,"
                "  object_key BLOB NOT NULL,"
                "  classification VARCHAR(32) NOT NULL,"
                "  schema_version INTEGER NOT NULL,"
                "  written_at DATETIME NOT NULL,"
                f"  revision_id {VARCHAR_64},"
                f"  previous_revision_id {VARCHAR_64},"
                "  revision_ancestor_ids TEXT,"
                f"  previous_payload_hash {VARCHAR_64},"
                f"  payload_hash {VARCHAR_64},"
                f"  ciphertext_hash {VARCHAR_64},"
                "  revision_written_at DATETIME,"
                "  write_provenance VARCHAR(255),"
                "  source_event_id VARCHAR(128),"
                "  conflict_policy VARCHAR(32),"
                "  payload BLOB NOT NULL,"
                "  quarantined_at DATETIME NOT NULL"
                ")",
            ),
        )


def parse_revision_ancestor_ids(raw_value: object) -> tuple[str, ...]:
    """Parse stored secure-object revision ancestry JSON."""
    if raw_value in (None, ""):
        return ()
    if isinstance(raw_value, memoryview):
        text_value = raw_value.tobytes().decode(UTF_8_ENCODING)
    elif isinstance(raw_value, bytes | bytearray):
        text_value = bytes(raw_value).decode(UTF_8_ENCODING)
    else:
        text_value = str(raw_value)
    try:
        parsed = json.loads(text_value)
    except json.JSONDecodeError as exc:
        raise StorageValidationError(
            translated_message="errors.integrity.integrity_storage_secure_object_revision_ancestry_json",
        ) from exc
    if not is_object_list(parsed):
        raise StorageValidationError(
            translated_message="errors.integrity.integrity_storage_secure_object_revision_ancestry_shape",
        )
    revision_ids: list[str] = []
    for item in parsed:
        if not isinstance(item, str) or _REVISION_ID_RE.fullmatch(item) is None:
            raise StorageValidationError(
                translated_message="errors.integrity.integrity_storage_secure_object_revision_ancestry_shape",
            )
        revision_ids.append(item)
    return tuple(revision_ids)


def build_revision_ancestor_ids(
    previous_revision_id: str | None,
    previous_revision_ancestor_ids: tuple[str, ...],
) -> tuple[str, ...]:
    """Prepend the direct parent revision to the ancestry chain."""
    if previous_revision_id is None:
        return ()
    return (
        previous_revision_id,
        *tuple(item for item in previous_revision_ancestor_ids if item != previous_revision_id),
    )


def database_bytes(value: object) -> bytes:
    """Normalise SQLite bytes-ish values returned through text queries."""
    if isinstance(value, bytes | bytearray):
        return bytes(value)
    if isinstance(value, memoryview):
        return value.tobytes()
    if isinstance(value, str):
        return value.encode(UTF_8_ENCODING)
    raise TypeError(f"database_bytes: expected bytes-like or str, found {type(value).__name__}")


def quarantine_timestamp() -> str:
    """Return the timestamp format used by secure-object quarantine rows."""
    return now().isoformat()


NAMESPACE_ROW_COUNT_TRIGGERS: Final[tuple[tuple[str, str], ...]] = (
    (
        "tr_secure_objects_row_count_insert",
        "CREATE TRIGGER tr_secure_objects_row_count_insert AFTER INSERT ON secure_objects BEGIN "
        "INSERT INTO secure_namespace_row_count (namespace, row_count) VALUES (NEW.namespace, 1) "
        "ON CONFLICT (namespace) DO UPDATE SET row_count = row_count + 1; END",
    ),
    (
        "tr_secure_objects_row_count_delete",
        "CREATE TRIGGER tr_secure_objects_row_count_delete AFTER DELETE ON secure_objects BEGIN "
        "UPDATE secure_namespace_row_count SET row_count = row_count - 1 WHERE namespace = OLD.namespace; END",
    ),
    (
        "tr_secure_objects_row_count_move",
        "CREATE TRIGGER tr_secure_objects_row_count_move AFTER UPDATE OF namespace ON secure_objects "
        "WHEN OLD.namespace IS NOT NEW.namespace BEGIN "
        "UPDATE secure_namespace_row_count SET row_count = row_count - 1 WHERE namespace = OLD.namespace; "
        "INSERT INTO secure_namespace_row_count (namespace, row_count) VALUES (NEW.namespace, 1) "
        "ON CONFLICT (namespace) DO UPDATE SET row_count = row_count + 1; END",
    ),
)
"""The triggers that keep ``secure_namespace_row_count`` in the transaction of every row change."""


def namespace_row_count_triggers_installed(connection: Connection) -> bool:
    """Return whether every row-count trigger is installed, so the counts are maintained."""
    installed = connection.execute(
        text("SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'secure_objects'"),
    ).scalars()
    return {name for name, _ddl in NAMESPACE_ROW_COUNT_TRIGGERS} <= set(installed)


def install_namespace_row_counts(connection: Connection) -> None:
    """Count every namespace's rows and install the triggers that keep the counts, in the caller's transaction.

    The caller holds the write reservation, so no row changes between the
    count and the triggers. A database whose triggers are all installed is
    left as it is; one holding only some of them is counted again.
    """
    if namespace_row_count_triggers_installed(connection):
        return
    connection.execute(text("DROP TRIGGER IF EXISTS tr_secure_objects_row_count_insert"))
    connection.execute(text("DROP TRIGGER IF EXISTS tr_secure_objects_row_count_delete"))
    connection.execute(text("DROP TRIGGER IF EXISTS tr_secure_objects_row_count_move"))
    connection.execute(text("DELETE FROM secure_namespace_row_count"))
    connection.execute(
        text(
            "INSERT INTO secure_namespace_row_count (namespace, row_count) "
            "SELECT namespace, COUNT(*) FROM secure_objects GROUP BY namespace",
        ),
    )
    for _name, ddl in NAMESPACE_ROW_COUNT_TRIGGERS:
        connection.execute(text(ddl))


ROUTE_ROW_COUNT_TRIGGERS: Final[tuple[tuple[str, str], ...]] = (
    (
        "tr_secure_object_route_count_insert",
        "CREATE TRIGGER tr_secure_object_route_count_insert AFTER INSERT ON secure_object_route BEGIN "
        "INSERT INTO secure_route_row_count (namespace, lookup_key, row_count) "
        "VALUES (NEW.namespace, NEW.lookup_key, 1) "
        "ON CONFLICT (namespace, lookup_key) DO UPDATE SET row_count = row_count + 1; END",
    ),
    (
        "tr_secure_object_route_count_delete",
        "CREATE TRIGGER tr_secure_object_route_count_delete AFTER DELETE ON secure_object_route BEGIN "
        "UPDATE secure_route_row_count SET row_count = row_count - 1 "
        "WHERE namespace = OLD.namespace AND lookup_key = OLD.lookup_key; END",
    ),
)
"""The triggers that keep ``secure_route_row_count`` in the transaction of every route change.

A route is only inserted and deleted, never updated in place.
"""


def route_row_count_triggers_installed(connection: Connection) -> bool:
    """Return whether every route-count trigger is installed, so the counts are maintained."""
    installed = connection.execute(
        text("SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'secure_object_route'"),
    ).scalars()
    return {name for name, _ddl in ROUTE_ROW_COUNT_TRIGGERS} <= set(installed)


def install_route_row_counts(connection: Connection) -> None:
    """Count the objects each lookup finds and install the triggers that keep the counts, in the caller's transaction.

    The caller holds the write reservation, so no route changes between the
    count and the triggers. A database whose triggers are all installed is
    left as it is; one holding only some of them is counted again.
    """
    if route_row_count_triggers_installed(connection):
        return
    connection.execute(text("DROP TRIGGER IF EXISTS tr_secure_object_route_count_insert"))
    connection.execute(text("DROP TRIGGER IF EXISTS tr_secure_object_route_count_delete"))
    connection.execute(text("DELETE FROM secure_route_row_count"))
    connection.execute(
        text(
            "INSERT INTO secure_route_row_count (namespace, lookup_key, row_count) "
            "SELECT namespace, lookup_key, COUNT(*) FROM secure_object_route GROUP BY namespace, lookup_key",
        ),
    )
    for _name, ddl in ROUTE_ROW_COUNT_TRIGGERS:
        connection.execute(text(ddl))
