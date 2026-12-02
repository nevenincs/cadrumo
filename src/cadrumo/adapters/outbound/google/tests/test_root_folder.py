"""Profile roots live in My Drive/Cadrumo under plain names, owned through receipts and markers."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID, uuid4

import pytest

from .....application.export.managed_artifact_ports import profile_root_folder_name
from ....persistence.storage.tests.secure_sql import isolated_runtime_profile
from ...storage.errors import OutboundStorageConflictError
from ..artifact_admission import CREATION_MARKER, KIND_MARKER, PROFILE_MARKER
from ..artifact_receipt_store import GoogleArtifactReceiptStore
from ..drive_entries import OWNERSHIP_KEY, OWNERSHIP_VALUE
from ..root_folder import ROOT_TITLE_WRITE, ensure_root_folder
from ..root_layout import APPLICATION_ROOT_ID_MARKER, load_root_layout
from .drive_files_server import DriveFilesEndpoint, drive_files_endpoint
from .loose_root import LOOSE_ROOT_ID, loose_profile_root

pytestmark = [pytest.mark.integration, pytest.mark.hex_outbound_adapter]

_PROFILE = "3d2a9c41-7f5e-4b0a-9c1d-5e8f7a6b4c32"
_NAME = profile_root_folder_name("Ana")
_IDENTIFIER_SUFFIXED_NAME = f"Cadrumo {_PROFILE[:8]}"
_FOLDER = "application/vnd.google-apps.folder"


def _entry(drive: DriveFilesEndpoint, identifier: str) -> dict[str, object]:
    return next(entry for entry in drive.entries if entry["id"] == identifier)


def _only_marked_parent_lookups(drive: DriveFilesEndpoint) -> bool:
    """Every listing is the authorized metadata lookup of the marked application folder in My Drive."""
    return all(
        query.startswith("'root' in parents")
        and f"key='{OWNERSHIP_KEY}' and value='{OWNERSHIP_VALUE}'" in query
        and f"key='{KIND_MARKER}' and value='application_root'" in query
        and "name" not in query
        for query in drive.list_queries
    )


def test_first_sign_in_creates_the_root_inside_the_cadrumo_folder(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_PROFILE) as profile, drive_files_endpoint() as drive:
        receipts = GoogleArtifactReceiptStore(profile.repository, profile_id=UUID(_PROFILE))
        identifier = ensure_root_folder(drive.service, profile=_PROFILE, name=_NAME, receipts=receipts)

        parent_body, root_body = drive.created_bodies
        assert parent_body["name"] == "Cadrumo" and parent_body["parents"] == ["root"]
        parent_id = parent_body["id"]
        receipt = receipts.load(identifier)
        assert receipt is not None
        assert root_body == {
            "name": _NAME,
            "mimeType": _FOLDER,
            "parents": [parent_id],
            "appProperties": {
                OWNERSHIP_KEY: OWNERSHIP_VALUE,
                PROFILE_MARKER: _PROFILE,
                CREATION_MARKER: str(receipt.creation_id),
                KIND_MARKER: "root",
            },
        }
        state = load_root_layout(profile.repository, UUID(_PROFILE))
        assert state is not None and state.phase == "complete"
        assert state.root_id == identifier and state.parent_id == parent_id
        assert _only_marked_parent_lookups(drive)
        assert "files.update" not in drive.calls

        assert ensure_root_folder(drive.service, profile=_PROFILE, name=_NAME, receipts=receipts) == identifier
        assert len(drive.created_bodies) == 2
        assert "files.update" not in drive.calls
        assert _only_marked_parent_lookups(drive)


def test_marked_cadrumo_folder_is_found_by_marker_and_a_same_named_folder_is_not(tmp_path: Path) -> None:
    creation_id = str(uuid4())
    marked = {
        "id": "marked-cadrumo",
        "name": "Cadrumo",
        "parents": ["root"],
        "mimeType": _FOLDER,
        "trashed": False,
        "ownedByMe": True,
        "appProperties": {
            OWNERSHIP_KEY: OWNERSHIP_VALUE,
            KIND_MARKER: "application_root",
            CREATION_MARKER: creation_id,
            APPLICATION_ROOT_ID_MARKER: "marked-cadrumo",
        },
    }
    unmarked = {
        "id": "unmarked-cadrumo",
        "name": "Cadrumo",
        "parents": ["root"],
        "mimeType": _FOLDER,
        "trashed": False,
        "ownedByMe": True,
    }
    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_PROFILE) as profile,
        drive_files_endpoint(entries=(unmarked, marked)) as drive,
    ):
        receipts = GoogleArtifactReceiptStore(profile.repository, profile_id=UUID(_PROFILE))
        identifier = ensure_root_folder(drive.service, profile=_PROFILE, name=_NAME, receipts=receipts)
        assert [body["name"] for body in drive.created_bodies] == [_NAME]
        assert _entry(drive, identifier)["parents"] == ["marked-cadrumo"]
        assert _entry(drive, "unmarked-cadrumo") == unmarked
        assert _only_marked_parent_lookups(drive)


def test_same_named_foreign_folders_are_neither_searched_nor_adopted(tmp_path: Path) -> None:
    foreign = [
        {"id": f"foreign-{index}", "name": name, "parents": ["root"], "mimeType": _FOLDER, "trashed": False}
        for index, name in enumerate((_NAME, _IDENTIFIER_SUFFIXED_NAME))
    ]
    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_PROFILE) as profile,
        drive_files_endpoint(entries=foreign) as drive,
    ):
        receipts = GoogleArtifactReceiptStore(profile.repository, profile_id=UUID(_PROFILE))
        identifier = ensure_root_folder(drive.service, profile=_PROFILE, name=_NAME, receipts=receipts)
        assert identifier not in {"foreign-0", "foreign-1"}
        assert drive.entries[:2] == foreign
        assert "files.update" not in drive.calls
        assert _only_marked_parent_lookups(drive)


def test_pending_root_create_is_not_blindly_retried(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_PROFILE) as profile, drive_files_endpoint() as drive:
        receipts = GoogleArtifactReceiptStore(profile.repository, profile_id=UUID(_PROFILE))
        receipts.begin_root_creation()
        with pytest.raises(OutboundStorageConflictError, match="unknown outcome"):
            ensure_root_folder(drive.service, profile=_PROFILE, name=_NAME, receipts=receipts)
        assert drive.calls == []


def test_reused_root_is_rechecked_and_trashed_root_is_not_replaced(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_PROFILE) as profile, drive_files_endpoint() as drive:
        receipts = GoogleArtifactReceiptStore(profile.repository, profile_id=UUID(_PROFILE))
        identifier = ensure_root_folder(drive.service, profile=_PROFILE, name=_NAME, receipts=receipts)
        _entry(drive, identifier)["trashed"] = True
        with pytest.raises(OutboundStorageConflictError):
            ensure_root_folder(drive.service, profile=_PROFILE, name=_NAME, receipts=receipts)
        assert len(drive.created_bodies) == 2


def test_folder_name_is_plain_words_without_an_identifier() -> None:
    assert _NAME == "Cadrumo - Ana"
    assert profile_root_folder_name(None) == "Cadrumo"
    assert profile_root_folder_name("  ") == "Cadrumo"
    assert _PROFILE[:8] not in _NAME


def test_loose_identifier_named_root_is_moved_into_cadrumo_and_retitled_once(tmp_path: Path) -> None:
    handoffs: list[tuple[str, bool]] = []
    acknowledgements: list[tuple[str, bool]] = []

    def before(action: str, *, writes: bool = False) -> None:
        handoffs.append((action, writes))

    def acknowledged(action: str, *, writes: bool = False) -> None:
        acknowledgements.append((action, writes))

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_PROFILE) as profile, drive_files_endpoint() as drive:
        receipts = GoogleArtifactReceiptStore(profile.repository, profile_id=UUID(_PROFILE))
        receipt = loose_profile_root(drive, receipts, profile_id=UUID(_PROFILE), name=_IDENTIFIER_SUFFIXED_NAME)

        identifier = ensure_root_folder(
            drive.service,
            profile=_PROFILE,
            name=_NAME,
            receipts=receipts,
            before_handoff=before,
            acknowledged=acknowledged,
        )

        assert identifier == LOOSE_ROOT_ID
        assert receipts.load(identifier) == receipt
        (parent_body,) = drive.created_bodies
        assert parent_body["name"] == "Cadrumo" and parent_body["parents"] == ["root"]
        root = _entry(drive, identifier)
        assert root["parents"] == [parent_body["id"]]
        assert root["name"] == _NAME
        assert drive.calls.count("files.update") == 2
        assert ("drive.layout.move-root", True) in handoffs
        assert (ROOT_TITLE_WRITE, True) in handoffs
        assert handoffs == acknowledgements

        ensure_root_folder(drive.service, profile=_PROFILE, name=_NAME, receipts=receipts)
        assert drive.calls.count("files.update") == 2
        assert len(drive.created_bodies) == 1
        assert _only_marked_parent_lookups(drive)


def test_known_root_that_lost_its_marker_is_refused_not_moved_or_retitled(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_PROFILE) as profile, drive_files_endpoint() as drive:
        receipts = GoogleArtifactReceiptStore(profile.repository, profile_id=UUID(_PROFILE))
        loose_profile_root(drive, receipts, profile_id=UUID(_PROFILE), name=_IDENTIFIER_SUFFIXED_NAME)
        _entry(drive, LOOSE_ROOT_ID)["appProperties"] = {}
        with pytest.raises(OutboundStorageConflictError):
            ensure_root_folder(drive.service, profile=_PROFILE, name=_NAME, receipts=receipts)
        root = _entry(drive, LOOSE_ROOT_ID)
        assert root["name"] == _IDENTIFIER_SUFFIXED_NAME and root["parents"] == ["root"]
        assert "files.update" not in drive.calls
        assert drive.created_bodies == []
