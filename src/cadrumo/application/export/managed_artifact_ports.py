"""Profile-bound creation evidence and freshly admitted outbound artifacts."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Protocol, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.product_identity import PRODUCT_IDENTITY

_PROFILE_DISCRIMINATOR_LENGTH: Final[int] = 8


def profile_root_folder_name(profile: str) -> str:
    """Return the name of the Drive folder created for ``profile``.

    The start of the profile ID keeps two profiles signed in to one Google
    account apart without putting the profile's label in the user's Drive.
    """
    return f"{PRODUCT_IDENTITY.prose_name} {profile[:_PROFILE_DISCRIMINATOR_LENGTH]}"


class ManagedArtifactKind(StrEnum):
    """Closed kinds admitted beneath one profile's root."""

    ROOT = "root"
    FOLDER = "folder"
    REVIEW_SHEET = "review_sheet"
    EVIDENCE_PACKAGE = "evidence_package"
    CIPHERTEXT = "ciphertext"
    MIRROR_MANIFEST = "mirror_manifest"
    PROBE = "probe"

    @property
    def is_container(self) -> bool:
        """Whether children may be created beneath this kind."""
        return self in {ManagedArtifactKind.ROOT, ManagedArtifactKind.FOLDER}


class ManagedArtifactPurpose(StrEnum):
    """Technical purposes that cannot produce business input records."""

    ADMISSION = "admission"
    PUBLICATION = "publication"
    RECONCILIATION = "reconciliation"
    BASELINE_VERIFICATION = "baseline_verification"
    BACKUP_INTEGRITY = "backup_integrity"


class ArtifactCreationReceipt(BaseModel):
    """Exact locally retained creation identity, never reconstructed from a marker."""

    model_config = STRICT_FROZEN_CONFIG

    profile_id: UUID
    root_folder_id: str = Field(min_length=1)
    artifact_id: str = Field(min_length=1)
    parent_id: str | None = Field(default=None, min_length=1)
    creation_id: UUID
    kind: ManagedArtifactKind
    publication_id: UUID | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _identity_shape(self) -> Self:
        if self.kind is ManagedArtifactKind.ROOT:
            if self.artifact_id != self.root_folder_id or self.parent_id is not None:
                raise ValueError("root creation identity must anchor itself without an external parent")
        elif self.parent_id is None or self.artifact_id == self.root_folder_id or self.parent_id == self.artifact_id:
            raise ValueError("child creation identity requires a distinct managed parent")
        return self


@dataclass(frozen=True, slots=True)
class AdmittedArtifact:
    """In-memory admission; adapters must recheck it at each request and retry."""

    receipt: ArtifactCreationReceipt
    purpose: ManagedArtifactPurpose


class ArtifactReceiptStore(Protocol):
    """Exact-profile encrypted custody for identities established by creation."""

    def load(self, artifact_id: str) -> ArtifactCreationReceipt | None:
        """Load a locally recorded identity; unknown provider IDs remain unknown."""
        ...

    def record(self, receipt: ArtifactCreationReceipt) -> None:
        """Persist acknowledged creation without replacing a conflicting identity."""
        ...

    def root_placement(self, root_id: str) -> tuple[str, str, str] | None:
        """Return recorded application parent, its creation marker and My Drive ID."""
        ...
