"""Profile-bound saved-revision publication and human disclosure contracts."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, Field

from ...core.errors.hierarchy import CadrumoError
from ...core.external_constants import OutputLanguage
from ...core.hashing import content_hash_hex
from ...core.hex import Hex64Str
from ...core.i18n.render import tr
from ...core.identity.digest import ContentDigest
from ...core.identity.hex_ids import CalculationRevisionId
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ..operations.interactions import OperationResponseIntentValue
from ..operations.models import CredentialFreeOperationRequest, OperationIdentity, OperationRevision
from ..operations.next_step import OperationNextStepErrorMixin, OperationSignInGoogleStepV1
from ..operations.registry import OperationSchemaBindingV1
from ..user_profile.google_configuration_operation_ports import (
    GoogleConfigurationAcknowledgement,
    GoogleConfigurationCommit,
    GoogleConfigurationHandoff,
)
from .managed_artifact_ports import ArtifactCreationReceipt
from .publication_receipt import PublicationReceipt, ReadableExportAuthorization, ReadablePayloadCategory
from .review_snapshot import ReviewSnapshot

GOOGLE_REVIEW_OPERATION_DEFINITION_ID = "export.google-review"
_SIGN_IN_GOOGLE_LOCALE_KEY = "google_review.next_step.sign_in"


class GoogleReviewAccountRequiredError(OperationNextStepErrorMixin, CadrumoError):
    """The profile has no Google sign-in, or no Drive folder from one, to publish the review to.

    A refusal the person puts right by signing the profile in with Google,
    which creates the Drive folder; nothing was read from or sent to Google.
    """


def google_account_required() -> GoogleReviewAccountRequiredError:
    """The refusal of a publication with nowhere to publish, offering the Google sign-in that sets it up."""

    def worded(language: OutputLanguage) -> OperationSignInGoogleStepV1:
        return OperationSignInGoogleStepV1(words=tr(_SIGN_IN_GOOGLE_LOCALE_KEY, locale=language.value))

    return GoogleReviewAccountRequiredError(
        "the profile has no Google sign-in with a Drive folder to publish to", next_step=worded
    )


class GoogleReviewDeclinedError(CadrumoError):
    """The person cancelled the publication at its review; nothing was read from or sent to Google."""


def google_review_declined() -> GoogleReviewDeclinedError:
    """The refusal a cancelled publication settles with, worded as the person's own cancellation."""
    return GoogleReviewDeclinedError("the person cancelled the publication at its review")


class GoogleReviewRequest(CredentialFreeOperationRequest):
    """Select retained local evidence, never caller-provided financial contents."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    calculation_revision_id: CalculationRevisionId
    publication_id: UUID
    filing_record_id: Hex64Str | None = Field(default=None, exclude_if=lambda value: value is None)


class GoogleReviewProposal(BaseModel):
    """Exact immutable baseline and destination inspected before publication."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    identity: OperationIdentity
    revision: OperationRevision
    request: GoogleReviewRequest
    snapshot_ref: ContentDigest
    snapshot_digest: ContentDigest
    publication: PublicationReceipt
    root_folder_name: str = Field(min_length=1)
    payload_categories: tuple[ReadablePayloadCategory, ...]

    @property
    def digest(self) -> ContentDigest:
        """Bind consent to contents, destination and operation identity."""
        return content_hash_hex(self.model_dump(mode="json"))


class GoogleReviewProjection(BaseModel):
    """Human disclosure of the exact selected revision and readable destination."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    identity: OperationIdentity
    revision: OperationRevision
    profile_id: UUID
    publication_id: UUID
    calculation_revision_id: CalculationRevisionId
    filing_record_id: Hex64Str | None = Field(default=None, exclude_if=lambda value: value is None)
    root_folder_id: str
    root_folder_name: str = Field(min_length=1)
    """The plain-words name the profile's managed Drive folder carries after publication."""
    snapshot_digest: ContentDigest
    payload_categories: tuple[ReadablePayloadCategory, ...]
    readable_by_authorized_users: Literal[True] = True
    reviewed_proposal_digest: ContentDigest

    @property
    def discloses_a_readable_calculation(self) -> bool:
        """Whether a named, authorized-readable folder receives the calculation and at most the ledger."""
        categories = set(self.payload_categories)
        return (
            bool(self.root_folder_id.strip())
            and self.readable_by_authorized_users
            and ReadablePayloadCategory.CALCULATION in categories
            and categories <= {ReadablePayloadCategory.CALCULATION, ReadablePayloadCategory.LEDGER}
        )


class GoogleReviewResponse(BaseModel):
    """Human intent; only the runtime's consumed response grants authority."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    response_version: Literal[1] = 1
    intent: OperationResponseIntentValue


class GoogleReviewResult(BaseModel):
    """Verified publication identity, without credentials or financial rows."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    publication_id: UUID
    snapshot_digest: ContentDigest
    root_folder_id: str
    spreadsheet_id: str
    spreadsheet_url: str


class GoogleReviewExecutionResult(BaseModel):
    """Encrypted terminal result correlated to the exact invocation."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    identity: OperationIdentity
    result: GoogleReviewResult
    effect: Literal["none", "updated"]


class GoogleReviewPublish(Protocol):
    """Publish using admitted effect and receipt custody callbacks."""

    def __call__(
        self,
        snapshot: ReviewSnapshot,
        publication: PublicationReceipt,
        authorization: ReadableExportAuthorization,
        *,
        root_folder_name: str,
        commit: GoogleConfigurationCommit,
        before_handoff: GoogleConfigurationHandoff,
        acknowledged: GoogleConfigurationAcknowledgement,
    ) -> PublicationReceipt:
        """Return the persisted provider-verified publication receipt.

        The profile root is retitled to the reviewed ``root_folder_name``
        first, a guarded write reported through the same callbacks.
        """
        ...


@dataclass(frozen=True, slots=True)
class GoogleReviewOperationPorts:
    """Immutable worker profile and authority binding; preparation is local only."""

    profile_id: UUID
    operation: PinnedAuthorityOperation
    load_snapshot: Callable[[CalculationRevisionId], ReviewSnapshot]
    load_root: Callable[[], ArtifactCreationReceipt]
    root_folder_name: Callable[[], str]
    publish: GoogleReviewPublish
    load_publication: Callable[[UUID], PublicationReceipt | None]
    load_filing_snapshot: Callable[[CalculationRevisionId, Hex64Str], ReviewSnapshot] | None = None


class GoogleReviewOperationPortsFactory(Protocol):
    """Compose local ports without acquiring credentials or contacting Google."""

    def __call__(self, *, profile_id: UUID, operation: PinnedAuthorityOperation) -> GoogleReviewOperationPorts:
        """Bind the exact worker authority pin and active profile."""
        ...


GOOGLE_REVIEW_REVIEW_SCHEMA_BINDING = OperationSchemaBindingV1.bind(
    schema_id=GOOGLE_REVIEW_OPERATION_DEFINITION_ID + ".review", schema_version=1, model_type=GoogleReviewProjection
)
GOOGLE_REVIEW_RESPONSE_SCHEMA_BINDING = OperationSchemaBindingV1.bind(
    schema_id=GOOGLE_REVIEW_OPERATION_DEFINITION_ID + ".response", schema_version=1, model_type=GoogleReviewResponse
)
