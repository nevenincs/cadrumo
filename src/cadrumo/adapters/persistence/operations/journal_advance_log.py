"""Advances of one operation journal record, appended instead of rewritten.

An operation's record is created as one atomic file. Each later advance is
one line appended to a log beside it: the digest of the advanced snapshot and
the snapshot itself. Reading the record folds the log over the file, so an
advance costs one append, and only an advance that recovery depends on is
flushed to the device before its writer continues.

A line is trusted only when its digest matches its bytes. A last line that
does not, or that lacks its newline, is an append the process did not finish:
it is read as never written, which is the state its writer had not yet been
told was durable. A damaged line before the last one is corruption.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from pydantic import TypeAdapter

from ....core.external_constants import UTF_8_ENCODING
from ....core.hashing import sha256_hex

_ADVANCE_LOG_SUFFIX: Final = ".advances"
_DIGEST_LENGTH: Final = 64
_CONTINUED: Final = ("schema_version", "identity", "definition_contract_digest", "started_at")
"""What every advance of one record repeats unchanged from the snapshot it advances."""
_OBJECT: Final = TypeAdapter(dict[str, object])
_LIST: Final = TypeAdapter(list[object])


@dataclass(frozen=True, slots=True)
class FoldedJournalRecord:
    """A record's text with its appended advances applied."""

    payload: str
    applied: int
    unfinished_tail: bool


def advance_log_path(record_path: Path) -> Path:
    """Return the path of the advance log kept beside ``record_path``."""
    return record_path.with_suffix(_ADVANCE_LOG_SUFFIX)


def advance_line(snapshot_json: str) -> bytes:
    """Return the log line recording one advanced snapshot, given as single-line JSON."""
    payload = snapshot_json.encode(UTF_8_ENCODING)
    if b"\n" in payload:
        raise ValueError("an advance is recorded as one line")
    return sha256_hex(payload).encode("ascii") + b" " + payload + b"\n"


def _snapshot_of(line: bytes) -> dict[str, object] | None:
    """Return the snapshot a whole, undamaged line records, or ``None``."""
    digest, separator, payload = line.partition(b" ")
    if not separator or len(digest) != _DIGEST_LENGTH or sha256_hex(payload).encode("ascii") != digest:
        return None
    return _OBJECT.validate_json(payload)


def fold_advances(record: str, log: bytes) -> FoldedJournalRecord:
    """Apply the advances in ``log`` to the stored ``record`` text.

    An advance at or below the record's revision is already part of it and is
    passed over, so a record rewritten whole beside a log it has absorbed
    reads the same with or without that log.

    Raises:
        ValueError: A line other than the last is damaged, or the record or an
            advance is not shaped as a journal record.
    """
    if not log:
        return FoldedJournalRecord(payload=record, applied=0, unfinished_tail=False)
    lines = log.split(b"\n")
    unfinished_tail = lines.pop() != b""
    document = _OBJECT.validate_json(record)
    current = _OBJECT.validate_python(document.get("snapshot"))
    history = _LIST.validate_python(document.get("history"))
    applied = 0
    for position, line in enumerate(lines):
        snapshot = _snapshot_of(line)
        if snapshot is None:
            if position != len(lines) - 1:
                raise ValueError("operation journal advance log is damaged before its last line")
            unfinished_tail = True
            break
        revision = snapshot.get("revision")
        held = current.get("revision")
        if not isinstance(revision, int) or not isinstance(held, int):
            raise ValueError("operation journal advance carries no revision")
        if revision <= held:
            continue
        if revision != held + 1 or any(snapshot.get(member) != current.get(member) for member in _CONTINUED):
            raise ValueError("operation journal advance does not continue its record")
        history = [*history, *_LIST.validate_python(snapshot.get("events", []))]
        current = snapshot
        applied += 1
    if not applied:
        return FoldedJournalRecord(payload=record, applied=0, unfinished_tail=unfinished_tail)
    return FoldedJournalRecord(
        payload=json.dumps({**document, "snapshot": current, "history": history}),
        applied=applied,
        unfinished_tail=unfinished_tail,
    )


__all__ = ["FoldedJournalRecord", "advance_line", "advance_log_path", "fold_advances"]
