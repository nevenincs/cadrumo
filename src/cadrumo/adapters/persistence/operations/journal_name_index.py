"""Derived names of the operation journal records one kind of reader needs.

A profile's journal keeps every record for as long as the profile lives, and
most readers want a few of them: recovery acts only on those not settled, and
a census read only on those opened for a census definition. One index names
one such set, so its reader reads those records and not the whole journal.

An index is a lookup aid, never evidence: the journal loads and validates every
record a name points at before it classifies it. Every method here runs while
the caller holds the journal's exclusive lock.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ValidationError

from ....application.operations.models import OperationId
from ....core.atomic_write import DurableWriteBatch, atomic_write_hardened_bytes
from ....core.directory_scan import scan_directory
from ....core.external_constants import UTF_8_ENCODING
from ....core.hex import HEX_PATTERN_64
from ....core.link_safety import is_link_like
from ....core.models import STRICT_FROZEN_CONFIG
from ..storage.errors import RepositoryError

_HEX_64: Final = re.compile(HEX_PATTERN_64)
_NAME_INDEX_COMPLETE_FILENAME: Final = "complete"
_NAME_INDEX_DIRECTORY_MODE: Final = 0o700
_NAME_INDEX_FILE_MODE: Final = 0o600


class _IndexedName(BaseModel):
    """One record the index names; the file's name carries its identifier."""

    model_config = STRICT_FROZEN_CONFIG

    schema_version: Literal[1]


class _NameIndexCompleteness(BaseModel):
    """Witness that every record in the journal root this index is for has a name here."""

    model_config = STRICT_FROZEN_CONFIG

    schema_version: Literal[1]


_NAME_PAYLOAD: Final = _IndexedName(schema_version=1).model_dump_json() + "\n"


class OperationNameIndex:
    """One set of record names in one directory, read and written under the caller's journal lock."""

    def __init__(self, *, root: Path, write_payload: Callable[[Path, str], None]) -> None:
        """Bind the index to its own directory and the journal's fully synced payload writer."""
        self.root = root
        self._write_payload = write_payload

    def _name_path(self, operation_id: OperationId) -> Path:
        if _HEX_64.fullmatch(operation_id) is None:
            raise RepositoryError("operation name index names 64 lowercase hexadecimal identifiers")
        return self.root / f"{operation_id}.json"

    def _complete_path(self) -> Path:
        return self.root / _NAME_INDEX_COMPLETE_FILENAME

    def is_begun_unlocked(self) -> bool:
        """Report whether a rebuild has begun this index, so a record it is for must be named before it is written."""
        return os.path.lexists(self.root)

    def is_complete_unlocked(self) -> bool:
        """Report whether a readable, valid completeness witness is published."""
        path = self._complete_path()
        if not os.path.lexists(path) or is_link_like(path) or is_link_like(self.root):
            return False
        try:
            _NameIndexCompleteness.model_validate_json(path.read_text(encoding=UTF_8_ENCODING))
        except (OSError, ValidationError):
            return False
        return True

    def names_unlocked(self) -> tuple[OperationId, ...]:
        """Return every named record in identifier order, refusing a link or a file that is not a name."""
        if is_link_like(self.root):
            raise RepositoryError("operation name index cannot be a link")
        named: list[OperationId] = []
        for path in self._scan_unlocked():
            if path.name == _NAME_INDEX_COMPLETE_FILENAME:
                continue
            operation_id = path.name.removesuffix(".json")
            if path.suffix != ".json" or _HEX_64.fullmatch(operation_id) is None:
                raise RepositoryError("invalid operation name index filename")
            if is_link_like(path) or not path.is_file():
                raise RepositoryError("operation name index name is not a regular file")
            named.append(operation_id)
        return tuple(sorted(named))

    def _ensure_root_unlocked(self) -> None:
        index_root = self.root
        if os.path.lexists(index_root) and is_link_like(index_root):
            raise RepositoryError("operation name index cannot be a link")
        index_root.mkdir(exist_ok=True)
        if not index_root.is_dir():
            raise RepositoryError("operation name index is not a directory")
        try:
            # Private directory mode; Semgrep's generic file-mode rule is inverted here.
            os.chmod(index_root, _NAME_INDEX_DIRECTORY_MODE)  # nosemgrep
        except OSError as exc:
            raise RepositoryError("cannot restrict operation name index permissions") from exc

    def add_unlocked(self, operation_id: OperationId) -> None:
        """Publish ``operation_id``'s name before its record is written."""
        self._ensure_root_unlocked()
        self._write_payload(self._name_path(operation_id), _NAME_PAYLOAD)

    def discard_unlocked(self, operation_id: OperationId) -> None:
        """Drop one name if it can be dropped now.

        A name left behind changes nothing: the next inventory reads its
        record, finds it has no place in the index or is absent, and drops the
        name then. So a failure here never fails the write that called it.
        """
        try:
            self._name_path(operation_id).unlink(missing_ok=True)
        except OSError:
            return

    def publish_rebuild_unlocked(self, wanted: Collection[OperationId]) -> None:
        """Retract the witness, make the names exactly ``wanted``, then witness completeness."""
        self.begin_rebuild_unlocked(kept=wanted)
        self.complete_rebuild_unlocked(wanted)

    def begin_rebuild_unlocked(self, *, kept: Collection[OperationId] | None = None) -> None:
        """Retract the witness and drop every file that is not a name, or not one of ``kept`` when given.

        A rebuild that reads the records after giving up the journal lock
        keeps every name it finds: one may be of a record created meanwhile.
        """
        retained = None if kept is None else frozenset(kept)
        self._ensure_root_unlocked()
        complete_path = self._complete_path()
        if os.path.lexists(complete_path):
            if is_link_like(complete_path):
                raise RepositoryError("operation name index cannot be a link")
            complete_path.unlink()
        for path in self._scan_unlocked():
            if is_link_like(path) or not path.is_file():
                raise RepositoryError("operation name index name is not a regular file")
            operation_id = path.name.removesuffix(".json")
            is_name = path.suffix == ".json" and _HEX_64.fullmatch(operation_id) is not None
            if not is_name or (retained is not None and operation_id not in retained):
                path.unlink()

    def complete_rebuild_unlocked(self, wanted: Collection[OperationId]) -> None:
        """Add every missing name of ``wanted``, then witness completeness."""
        # A rebuilt name is re-derived from the record it names, so its durability
        # sync is batched: every name is synced before the witness that relies on it.
        rebuild_batch = DurableWriteBatch()
        for operation_id in sorted(frozenset(wanted) - frozenset(self.names_unlocked())):
            path = self._name_path(operation_id)
            atomic_write_hardened_bytes(
                path, _NAME_PAYLOAD.encode(UTF_8_ENCODING), mode=_NAME_INDEX_FILE_MODE, batch=rebuild_batch
            )
            try:
                os.chmod(path, _NAME_INDEX_FILE_MODE)
            except OSError as exc:
                raise RepositoryError("cannot restrict operation name index permissions") from exc
        rebuild_batch.commit()
        self._write_payload(self._complete_path(), _NameIndexCompleteness(schema_version=1).model_dump_json() + "\n")

    def _scan_unlocked(self) -> tuple[Path, ...]:
        try:
            return scan_directory(self.root, require_root=True)
        except OSError as exc:
            raise RepositoryError("cannot scan operation name index") from exc
