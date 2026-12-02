"""The Drive folder Cadrumo creates for a profile and keeps everything under.

Cadrumo never works inside a folder the user points it at. Signing in creates
one folder for the profile inside the marked Cadrumo folder in the user's My
Drive, stamped with the application's ownership marker in the creating call,
and its ID is stored for the profile. Every workbook and every mirrored object
lives beneath it; nothing is created loose in My Drive.

A stored ID is not trusted on its own. Before it is used as a parent it is read
back from Drive and must still be a live folder carrying the marker, so an ID
that reached the profile store any other way is refused rather than written
under.

The folder's visible name is plain words the person can read. It carries no
identity: a folder is owned through its receipt and marker, and a known root
whose name differs (an older identifier-suffixed name, or a renamed profile)
is retitled in place on its next use.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import TYPE_CHECKING, Final
from uuid import UUID

from ....application.export.managed_artifact_ports import (
    ArtifactCreationReceipt,
    ManagedArtifactKind,
    ManagedArtifactPurpose,
)
from ....application.user_profile.google_configuration_operation_ports import (
    GoogleConfigurationAcknowledgement,
    GoogleConfigurationCommit,
    GoogleConfigurationHandoff,
)
from ....core.external_constants import GOOGLE_DRIVE_FOLDER_MIME_TYPE
from ...persistence.storage.runtime_repository import secure_object_repository_for_active_bucket
from ..storage.errors import OutboundStorageConflictError, OutboundStorageValidationError
from .api import ExecutableRequest, RequestRetryPolicy, drive_v3_service, execute_request
from .artifact_admission import (
    GoogleArtifactAdmission,
    creation_properties,
    managed_artifact_refusal,
    validate_creation_metadata,
)
from .artifact_receipt_store import GoogleArtifactReceiptStore
from .root_layout import GoogleRootLayout

if TYPE_CHECKING:
    from google.auth.credentials import Credentials
    from googleapiclient._apis.drive.v3.resources import DriveResource, File

ROOT_TITLE_READ: Final[str] = "drive.files.get.root-title"
ROOT_TITLE_WRITE: Final[str] = "drive.files.update.root-title"
_TITLE_FIELDS: Final[str] = "id,name,mimeType,trashed,parents,appProperties"


class RootFolderPreconditionCondition(StrEnum):
    """Closed terminal conditions owned by the profile root folder."""

    API_CLIENT_AVAILABLE = "google.root_folder.api_client_available"


def ensure_profile_root_folder(
    credentials: Credentials,
    *,
    profile: str,
    name: str,
    commit: GoogleConfigurationCommit,
    before_handoff: GoogleConfigurationHandoff,
    acknowledged: GoogleConfigurationAcknowledgement,
) -> str:
    """Reuse an exact retained creation receipt or create one inside My Drive/Cadrumo."""
    drive = drive_v3_service(
        credentials, unavailable_condition_id=RootFolderPreconditionCondition.API_CLIENT_AVAILABLE.value
    )
    receipts = GoogleArtifactReceiptStore(
        secure_object_repository_for_active_bucket(), profile_id=UUID(profile), commit=commit
    )
    return ensure_root_folder(
        drive,
        profile=profile,
        name=name,
        receipts=receipts,
        before_handoff=before_handoff,
        acknowledged=acknowledged,
    )


def ensure_root_folder(
    drive: DriveResource,
    *,
    profile: str,
    name: str,
    receipts: GoogleArtifactReceiptStore,
    before_handoff: GoogleConfigurationHandoff | None = None,
    acknowledged: GoogleConfigurationAcknowledgement | None = None,
) -> str:
    """Create a marked root once under ``name`` inside My Drive/Cadrumo, or place and retitle the known root.

    A new root is created directly in the marked application folder. A known
    root still loose in My Drive is moved into it by the journaled layout
    operation, then given ``name``. Ambiguous attempts require explicit
    reconciliation.
    """
    profile_id = UUID(profile)
    before = before_handoff if before_handoff is not None else _unobserved
    after = acknowledged if acknowledged is not None else _unobserved
    prior = receipts.root_attempt()
    if prior is not None:
        if prior.receipt is None:
            raise OutboundStorageConflictError(
                "a prior root creation has an unknown outcome; automatic retry is refused",
                context={"effect_uncertain": True},
            )
        admission = GoogleArtifactAdmission(
            drive,
            profile_id=profile_id,
            root=prior.receipt,
            receipts=receipts,
            before_handoff=before_handoff,
            acknowledged=acknowledged,
        )
        settle_known_root(admission, receipts=receipts, name=name)
        return prior.receipt.artifact_id
    placement = GoogleRootLayout(
        drive,
        receipts.repository,
        root=None,
        profile_id=profile_id,
        commit=receipts.commit,
        before_handoff=before,
        acknowledged=after,
    ).prepare_parent()
    if placement.parent_id is None:
        raise managed_artifact_refusal("layout_parent_missing")
    attempt = receipts.begin_root_creation()
    if before_handoff is not None:
        before_handoff("drive.files.create.root", writes=True)
    created = execute_request(
        drive.files().create(
            body={
                "name": name,
                "mimeType": GOOGLE_DRIVE_FOLDER_MIME_TYPE,
                "parents": [placement.parent_id],
                "appProperties": creation_properties(
                    profile_id=profile_id, creation_id=attempt.creation_id, kind=ManagedArtifactKind.ROOT
                ),
            },
            fields="id",
        ),
        action="drive.files.create.root",
        retry=RequestRetryPolicy.SINGLE_ATTEMPT,
    )
    identifier = created.get("id")
    if not isinstance(identifier, str) or not identifier.strip():
        raise OutboundStorageValidationError(
            "root creation returned no usable identity", context={"effect_uncertain": True}
        )
    receipt = ArtifactCreationReceipt(
        profile_id=profile_id,
        root_folder_id=identifier,
        artifact_id=identifier,
        creation_id=attempt.creation_id,
        kind=ManagedArtifactKind.ROOT,
    )
    receipts.complete_root_creation(receipt)
    if acknowledged is not None:
        acknowledged("drive.files.create.root", writes=True)
    GoogleArtifactAdmission(
        drive,
        profile_id=profile_id,
        root=receipt,
        receipts=receipts,
        before_handoff=before_handoff,
        acknowledged=acknowledged,
    ).require(identifier, kind=ManagedArtifactKind.ROOT)
    GoogleRootLayout(
        drive, receipts.repository, root=receipt, commit=receipts.commit, before_handoff=before, acknowledged=after
    ).record_created_root(placement)
    return identifier


def _unobserved(action: str, *, writes: bool = False) -> None:
    """Accept a boundary report when the caller binds no effect observer."""


def settle_known_root(admission: GoogleArtifactAdmission, *, receipts: GoogleArtifactReceiptStore, name: str) -> None:
    """Keep a known root in My Drive/Cadrumo under its plain name before it is used.

    Sign-in and publication both run this. The root is admitted by its receipt
    and markers, placed by the one journaled layout operation (a no-op once it
    is inside the application folder, a single guarded parents update while it
    is still loose in My Drive), then retitled. Every write is reported through
    the admission's handoff and acknowledgement callbacks.
    """
    root = admission.root
    admission.require(root.artifact_id, kind=ManagedArtifactKind.ROOT)
    GoogleRootLayout(
        admission.drive,
        receipts.repository,
        root=root,
        commit=receipts.commit,
        before_handoff=admission.before_handoff if admission.before_handoff is not None else _unobserved,
        acknowledged=admission.acknowledged if admission.acknowledged is not None else _unobserved,
    ).organize()
    retitle_root_folder(admission, name=name)


def retitle_root_folder(admission: GoogleArtifactAdmission, *, name: str) -> bool:
    """Give the admitted profile root its plain visible name; return whether Drive changed.

    The root is the exact folder named by the retained creation receipt and is
    re-admitted by its markers first; the current name is never used to find,
    adopt or trust a folder. A root already carrying ``name`` is left alone, so
    repeating the call writes nothing. The rename is one guarded remote write
    reported through the handoff and acknowledgement callbacks, and its
    response must show the same marked folder under the new name.
    """
    root = admission.root
    if root.kind is not ManagedArtifactKind.ROOT or not name.strip():
        raise managed_artifact_refusal("root_title_invalid")
    admission.admit(root, purpose=ManagedArtifactPurpose.ADMISSION)
    current = _root_title_call(
        admission,
        admission.drive.files().get(fileId=root.artifact_id, fields=_TITLE_FIELDS),
        action=ROOT_TITLE_READ,
        writes=False,
    )
    validate_creation_metadata(root, current)
    if current.get("name") == name:
        return False
    renamed = _root_title_call(
        admission,
        admission.drive.files().update(fileId=root.artifact_id, body={"name": name}, fields=_TITLE_FIELDS),
        action=ROOT_TITLE_WRITE,
        writes=True,
    )
    validate_creation_metadata(root, renamed)
    if renamed.get("name") != name:
        raise managed_artifact_refusal("root_title_unconfirmed", uncertain=True)
    return True


def _root_title_call(
    admission: GoogleArtifactAdmission, request: ExecutableRequest[File], *, action: str, writes: bool
) -> Mapping[str, object]:
    if admission.before_handoff is not None:
        admission.before_handoff(action, writes=writes)
    entry = execute_request(request, action=action, retry=RequestRetryPolicy.SINGLE_ATTEMPT)
    if admission.acknowledged is not None:
        admission.acknowledged(action, writes=writes)
    return entry


def require_owned_root_folder(credentials: Credentials, *, root_folder_id: str, profile: str) -> None:
    """Refuse a stored root folder ID that is not a live folder this application created.

    Args:
        credentials: Credentials of the signed-in account.
        root_folder_id: The ID stored for the profile.
        profile: Exact active profile whose creation receipt is required.

    Raises:
        :exc:`~adapters.outbound.storage.errors.OutboundStorageConflictError`:
            When Drive does not show the folder to this application, or the
            entry is trashed, is not a folder, or lacks the marker. A folder
            created under another client is invisible here, and the remedy
            is the same in every case: sign in again.
    """
    drive = drive_v3_service(
        credentials, unavailable_condition_id=RootFolderPreconditionCondition.API_CLIENT_AVAILABLE.value
    )
    receipts = GoogleArtifactReceiptStore(secure_object_repository_for_active_bucket(), profile_id=UUID(profile))
    require_owned_folder(drive, root_folder_id=root_folder_id, profile=profile, receipts=receipts)


def require_owned_folder(
    drive: DriveResource, *, root_folder_id: str, profile: str, receipts: GoogleArtifactReceiptStore
) -> None:
    """Admit the exact locally retained profile root before any descendant access."""
    root = receipts.load(root_folder_id)
    if root is None:
        raise OutboundStorageConflictError("stored root lacks local creation evidence; sign in to create a fresh root")
    GoogleArtifactAdmission(drive, profile_id=UUID(profile), root=root, receipts=receipts).require(
        root_folder_id, kind=ManagedArtifactKind.ROOT
    )


__all__ = [
    "ROOT_TITLE_READ",
    "ROOT_TITLE_WRITE",
    "RootFolderPreconditionCondition",
    "ensure_profile_root_folder",
    "ensure_root_folder",
    "require_owned_folder",
    "require_owned_root_folder",
    "retitle_root_folder",
    "settle_known_root",
]
