"""Derived names of the operation journal records not yet known to be settled.

A profile's journal keeps every record for as long as the profile lives, and
recovery only ever acts on the few that are not settled. This index names
those, so a worker's startup inventory reads them and not the whole journal.

The index is a lookup aid, never evidence: the journal loads and validates every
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
_UNSETTLED_INDEX_DIRNAME: Final = "unsettled-operations"
_UNSETTLED_INDEX_COMPLETE_FILENAME: Final = "complete"
_UNSETTLED_INDEX_DIRECTORY_MODE: Final = 0o700
_UNSETTLED_INDEX_FILE_MODE: Final = 0o600


class _UnsettledName(BaseModel):
    """One record created and not yet known to be settled; the file's name carries its identifier."""

    model_config = STRICT_FROZEN_CONFIG

    schema_version: Literal[1]


class _UnsettledIndexCompleteness(BaseModel):
    """Witness that every record in the journal root that is not settled has a name here."""

    model_config = STRICT_FROZEN_CONFIG

    schema_version: Literal[1]


_NAME_PAYLOAD: Final = _UnsettledName(schema_version=1).model_dump_json() + "\n"


class OperationUnsettledIndex:
    """The unsettled-record names under one journal root, read and written under the caller's journal lock."""

    def __init__(self, *, journal_root: Path, write_payload: Callable[[Path, str], None]) -> None:
        """Bind the index to its journal root and the journal's fully synced payload writer."""
        self.root = journal_root / _UNSETTLED_INDEX_DIRNAME
        self._write_payload = write_payload

    def _name_path(self, operation_id: OperationId) -> Path:
        if _HEX_64.fullmatch(operation_id) is None:
            raise RepositoryError("operation unsettled index names 64 lowercase hexadecimal identifiers")
        return self.root / f"{operation_id}.json"

    def _complete_path(self) -> Path:
        return self.root / _UNSETTLED_INDEX_COMPLETE_FILENAME

    def is_complete_unlocked(self) -> bool:
        """Report whether a readable, valid completeness witness is published."""
        path = self._complete_path()
        if not os.path.lexists(path) or is_link_like(path) or is_link_like(self.root):
            return False
        try:
            _UnsettledIndexCompleteness.model_validate_json(path.read_text(encoding=UTF_8_ENCODING))
        except (OSError, ValidationError):
            return False
        return True

    def names_unlocked(self) -> tuple[OperationId, ...]:
        """Return every named record in identifier order, refusing a link or a file that is not a name."""
        if is_link_like(self.root):
            raise RepositoryError("operation unsettled index cannot be a link")
        try:
            paths = scan_directory(self.root, require_root=True)
        except OSError as exc:
            raise RepositoryError("cannot scan operation unsettled index") from exc
        named: list[OperationId] = []
        for path in paths:
            if path.name == _UNSETTLED_INDEX_COMPLETE_FILENAME:
                continue
            operation_id = path.name.removesuffix(".json")
            if path.suffix != ".json" or _HEX_64.fullmatch(operation_id) is None:
                raise RepositoryError("invalid operation unsettled index filename")
            if is_link_like(path) or not path.is_file():
                raise RepositoryError("operation unsettled index name is not a regular file")
            named.append(operation_id)
        return tuple(sorted(named))

    def _ensure_root_unlocked(self) -> None:
        index_root = self.root
        if os.path.lexists(index_root) and is_link_like(index_root):
            raise RepositoryError("operation unsettled index cannot be a link")
        index_root.mkdir(exist_ok=True)
        if not index_root.is_dir():
            raise RepositoryError("operation unsettled index is not a directory")
        try:
            # Private directory mode; Semgrep's generic file-mode rule is inverted here.
            os.chmod(index_root, _UNSETTLED_INDEX_DIRECTORY_MODE)  # nosemgrep
        except OSError as exc:
            raise RepositoryError("cannot restrict operation unsettled index permissions") from exc

    def add_unlocked(self, operation_id: OperationId) -> None:
        """Publish ``operation_id`` as unsettled before its record is written."""
        self._ensure_root_unlocked()
        self._write_payload(self._name_path(operation_id), _NAME_PAYLOAD)

    def discard_unlocked(self, operation_id: OperationId) -> None:
        """Drop one name if it can be dropped now.

        A name left behind changes nothing: the next inventory reads its
        record, finds it settled or absent, and drops the name then. So a
        failure here never fails the settlement that called it.
        """
        try:
            self._name_path(operation_id).unlink(missing_ok=True)
        except OSError:
            return

    def publish_rebuild_unlocked(self, unsettled: Collection[OperationId]) -> None:
        """Retract the witness, make the names exactly ``unsettled``, then witness completeness."""
        self._ensure_root_unlocked()
        complete_path = self._complete_path()
        if os.path.lexists(complete_path):
            if is_link_like(complete_path):
                raise RepositoryError("operation unsettled index cannot be a link")
            complete_path.unlink()
        wanted = frozenset(unsettled)
        try:
            present = scan_directory(self.root, require_root=True)
        except OSError as exc:
            raise RepositoryError("cannot scan operation unsettled index") from exc
        kept: set[OperationId] = set()
        for path in present:
            if is_link_like(path) or not path.is_file():
                raise RepositoryError("operation unsettled index name is not a regular file")
            operation_id = path.name.removesuffix(".json")
            if path.suffix == ".json" and operation_id in wanted:
                kept.add(operation_id)
            else:
                path.unlink()
        # A rebuilt name is re-derived from the record it names, so its durability
        # sync is batched: every name is synced before the witness that relies on it.
        rebuild_batch = DurableWriteBatch()
        for operation_id in sorted(wanted - kept):
            path = self._name_path(operation_id)
            atomic_write_hardened_bytes(
                path, _NAME_PAYLOAD.encode(UTF_8_ENCODING), mode=_UNSETTLED_INDEX_FILE_MODE, batch=rebuild_batch
            )
            try:
                os.chmod(path, _UNSETTLED_INDEX_FILE_MODE)
            except OSError as exc:
                raise RepositoryError("cannot restrict operation unsettled index permissions") from exc
        rebuild_batch.commit()
        self._write_payload(complete_path, _UnsettledIndexCompleteness(schema_version=1).model_dump_json() + "\n")
