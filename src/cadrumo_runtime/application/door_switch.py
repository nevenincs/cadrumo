"""The door's switch record of one storage root: on or off, bind and port, under a revision.

The record holds no private data. A root that has never had one written, or
whose record cannot be read, reads as the default: off, on every interface, on
the default port, also after an upgrade. Every change is made under the
record's lock, checked against the revision the caller saw, and published
atomically with the next revision.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from pydantic import ValidationError

from cadrumo.application.user_profile.door_switch_administration import DoorSwitchError, DoorSwitchRefusal
from cadrumo.core.atomic_write import atomic_write_bytes
from cadrumo.core.hashing import reject_duplicate_json_members
from cadrumo.core.locks import exclusive_file_lock
from cadrumo.core.storage_taxonomy import StorageCategory
from cadrumo.core.storage_taxonomy_locations import storage_location
from cadrumo_client.contracts.service_access import DOOR_SWITCH_DEFAULT, DoorSwitch

_MAXIMUM_RECORD_BYTES = 4096


class DoorSwitchStore:
    """Read and change the switch record of one storage root."""

    def __init__(self, root: Path) -> None:
        """Bind the store to its root's record; nothing is read or written yet."""
        self._path = root / storage_location(StorageCategory.RUNTIME_DOOR_SWITCH).relative_path()

    def read(self) -> DoorSwitch:
        """Return the record, or the default when none can be read."""
        try:
            raw = self._path.read_bytes()
        except OSError:
            return DOOR_SWITCH_DEFAULT
        if len(raw) > _MAXIMUM_RECORD_BYTES:
            return DOOR_SWITCH_DEFAULT
        try:
            document = json.loads(raw.decode("utf-8"), object_pairs_hook=reject_duplicate_json_members)
            return DoorSwitch.model_validate(document, strict=False)
        except (UnicodeError, ValueError, ValidationError):
            return DOOR_SWITCH_DEFAULT

    def change(self, update: Callable[[DoorSwitch], DoorSwitch], *, expected_revision: int | None) -> DoorSwitch:
        """Apply ``update`` to the current record and publish it at the next revision.

        ``expected_revision`` is the revision the caller saw; ``None`` changes
        whatever stands, which only turning the switch off may do.
        """
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(self._path, log_events=False):
            current = self.read()
            if expected_revision is not None and expected_revision != current.revision:
                raise DoorSwitchError(DoorSwitchRefusal.CHANGED)
            changed = update(current)
            published = DoorSwitch.model_validate(
                {**changed.model_dump(mode="json"), "revision": current.revision + 1}, strict=False
            )
            atomic_write_bytes(self._path, published.model_dump_json().encode("utf-8"))
            return published
