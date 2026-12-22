"""Real HTTP requests and encrypted custody for managed creation and binary integrity."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from .....application.export.managed_artifact_ports import (
    ArtifactCreationReceipt,
    ManagedArtifactKind,
    ManagedArtifactPurpose,
)
from ....persistence.storage.tests.secure_sql import isolated_runtime_profile
from ...storage.errors import OutboundStorageConflictError, OutboundStorageNetworkError
from ..artifact_admission import GoogleArtifactAdmission
from ..artifact_receipt_store import GoogleArtifactReceiptStore
from ..managed_artifacts import ManagedGoogleArtifacts
from ..root_folder import ensure_root_folder
from .drive_files_server import DriveFilesEndpoint, drive_files_endpoint

pytestmark = [pytest.mark.integration, pytest.mark.hex_outbound_adapter]
_PROFILE = UUID("3d2a9c41-7f5e-4b0a-9c1d-5e8f7a6b4c32")


@contextmanager
def _managed_artifacts(
    tmp_path: Path,
) -> Generator[
    tuple[DriveFilesEndpoint, GoogleArtifactReceiptStore, str, ArtifactCreationReceipt, ManagedGoogleArtifacts]
]:
    """Open a profile, a Drive endpoint, the root folder receipt and a transport bound to them."""
    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=str(_PROFILE)) as profile,
        drive_files_endpoint() as drive,
    ):
        receipts = GoogleArtifactReceiptStore(profile.repository, profile_id=_PROFILE)
        root_id = ensure_root_folder(drive.service, name="Cadrumo", profile=str(_PROFILE), receipts=receipts)
        root = receipts.load(root_id)
        assert root is not None
        transport = ManagedGoogleArtifacts(
            GoogleArtifactAdmission(drive.service, profile_id=_PROFILE, root=root, receipts=receipts), receipts=receipts
        )
        yield drive, receipts, root_id, root, transport


@pytest.mark.parametrize("duplicate", [False, True])
def test_lost_create_response_reconciles_only_one_intent_match_without_replay(tmp_path: Path, duplicate: bool) -> None:
    with _managed_artifacts(tmp_path) as (drive, receipts, _root_id, root, transport):
        publication_id = uuid4()
        parent = transport.admit(root, purpose=ManagedArtifactPurpose.PUBLICATION)
        drive.create_statuses.append(503)
        with pytest.raises(OutboundStorageNetworkError):
            transport.create(
                parent, name="unknown review", kind=ManagedArtifactKind.REVIEW_SHEET, publication_id=publication_id
            )
        assert len(drive.created_bodies) == 3  # application folder, profile root, the lost review
        identifier = str(drive.entries[-1]["id"])
        assert receipts.load(identifier) is None
        if duplicate:
            drive.entries.append({**drive.entries[-1], "id": "copied-identity"})
        drive.calls.clear()
        reconciliation = transport.admit(root, purpose=ManagedArtifactPurpose.RECONCILIATION)
        if duplicate:
            with pytest.raises(OutboundStorageConflictError):
                transport.reconcile_creation(
                    reconciliation,
                    name="unknown review",
                    kind=ManagedArtifactKind.REVIEW_SHEET,
                    publication_id=publication_id,
                )
            assert receipts.load(identifier) is None
        else:
            recovered = transport.reconcile_creation(
                reconciliation,
                name="unknown review",
                kind=ManagedArtifactKind.REVIEW_SHEET,
                publication_id=publication_id,
            )
            assert recovered.artifact_id == identifier
            assert receipts.load(identifier) == recovered
        assert set(drive.calls) <= {"files.get", "files.list"}
        assert len(drive.created_bodies) == 3
