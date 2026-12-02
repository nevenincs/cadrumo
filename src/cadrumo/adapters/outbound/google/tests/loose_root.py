"""A profile root as earlier releases created it: owned and marked, but loose in My Drive."""

from __future__ import annotations

from uuid import UUID

from .....application.export.managed_artifact_ports import ArtifactCreationReceipt, ManagedArtifactKind
from ..artifact_admission import creation_properties
from ..artifact_receipt_store import GoogleArtifactReceiptStore
from .drive_files_server import DriveFilesEndpoint

LOOSE_ROOT_ID = "loose-root"


def loose_profile_root(
    drive: DriveFilesEndpoint, receipts: GoogleArtifactReceiptStore, *, profile_id: UUID, name: str
) -> ArtifactCreationReceipt:
    """Retain a marked root that sits directly in My Drive, with its creation receipt."""
    attempt = receipts.begin_root_creation()
    drive.entries.append(
        {
            "id": LOOSE_ROOT_ID,
            "name": name,
            "mimeType": "application/vnd.google-apps.folder",
            "parents": ["root"],
            "trashed": False,
            "ownedByMe": True,
            "appProperties": creation_properties(
                profile_id=profile_id, creation_id=attempt.creation_id, kind=ManagedArtifactKind.ROOT
            ),
        }
    )
    receipt = ArtifactCreationReceipt(
        profile_id=profile_id,
        root_folder_id=LOOSE_ROOT_ID,
        artifact_id=LOOSE_ROOT_ID,
        creation_id=attempt.creation_id,
        kind=ManagedArtifactKind.ROOT,
    )
    receipts.complete_root_creation(receipt)
    return receipt
