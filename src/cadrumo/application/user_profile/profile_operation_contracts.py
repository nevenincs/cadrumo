"""Canonical public registered operations for active user-profile maintenance."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, NonNegativeInt, field_validator, model_validator

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.identity.digest import ContentDigest
from ...core.models import STRICT_FROZEN_CONFIG, STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import profile_operation_subject
from ...core.text_bounds import PROFILE_TEXT_MAX_LENGTH
from ...domain.user_profile.plantilla_media import PlantillaMediaState
from ...domain.user_profile.values import ProfileFactEffectiveWindow
from ..operations.models import OperationTerminalReceipt
from .ascendant_rows import ProfileAscendantRow
from .bundle_export_contracts import (
    ProfileBundleExportPurpose,
    ProfileBundleExportResult,
)
from .descendant_rows import ProfileDescendantRow
from .row_parts import ProfileRowPartInput

PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID = "user-profile.field-mutation"

PROFILE_PATCH_OPERATION_DEFINITION_ID = "user-profile.patch"

PROFILE_REPEATABLE_ROW_MUTATION_OPERATION_DEFINITION_ID = "user-profile.repeatable-row-mutation"

PROFILE_REPEATABLE_ROW_UPDATE_OPERATION_DEFINITION_ID = "user-profile.repeatable-row-update"

PROFILE_REPEATABLE_ROW_REMOVE_OPERATION_DEFINITION_ID = "user-profile.repeatable-row-remove"

PROFILE_COMPLETE_SETUP_OPERATION_DEFINITION_ID = "user-profile.complete-setup"

PROFILE_BUNDLE_EXPORT_OPERATION_DEFINITION_ID = "user-profile.bundle-export"

PROFILE_FIELD_MUTATION_PHASES = (
    "user-profile.field-mutation.preflight",
    "user-profile.field-mutation.execute",
    "user-profile.field-mutation.settlement",
)

PROFILE_PATCH_PHASES = (
    "user-profile.patch.preflight",
    "user-profile.patch.execute",
    "user-profile.patch.settlement",
)

PROFILE_PLANTILLA_MEDIA_PHASES = (
    "user-profile.plantilla-media.preflight",
    "user-profile.plantilla-media.execute",
    "user-profile.plantilla-media.settlement",
)

PROFILE_DESCENDANTS_PHASES = (
    "user-profile.descendants.preflight",
    "user-profile.descendants.execute",
    "user-profile.descendants.settlement",
)

PROFILE_ASCENDANTS_PHASES = (
    "user-profile.ascendants.preflight",
    "user-profile.ascendants.execute",
    "user-profile.ascendants.settlement",
)

PROFILE_REPEATABLE_ROW_MUTATION_PHASES = (
    "user-profile.repeatable-row-mutation.preflight",
    "user-profile.repeatable-row-mutation.execute",
    "user-profile.repeatable-row-mutation.settlement",
)

PROFILE_REPEATABLE_ROW_UPDATE_PHASES = (
    "user-profile.repeatable-row-update.preflight",
    "user-profile.repeatable-row-update.execute",
    "user-profile.repeatable-row-update.settlement",
)

PROFILE_REPEATABLE_ROW_REMOVE_PHASES = (
    "user-profile.repeatable-row-remove.preflight",
    "user-profile.repeatable-row-remove.execute",
    "user-profile.repeatable-row-remove.settlement",
)

PROFILE_COMPLETE_SETUP_PHASES = (
    "user-profile.complete-setup.preflight",
    "user-profile.complete-setup.execute",
    "user-profile.complete-setup.settlement",
)

PROFILE_BUNDLE_EXPORT_PHASES = (
    "user-profile.bundle-export.preflight",
    "user-profile.bundle-export.secret-consume",
    "user-profile.bundle-export.execute",
    "user-profile.bundle-export.settlement",
)

PROFILE_BUNDLE_EXPORT_INPUT_KIND = "profile.bundle-export.passphrase"


class ProfileFieldMutationOperationRequest(BaseModel):
    """One scalar field replacement, optionally bounded by inclusive effective dates."""

    model_config = STRICT_FROZEN_CONFIG

    profile_id: UUID
    expected_revision: int = Field(ge=1)
    expected_content_digest: ContentDigest
    path: str = Field(min_length=1, max_length=256)
    value: str
    effective_window: ProfileFactEffectiveWindow | None = None


class ProfilePatchValue(BaseModel):
    """One explicitly supplied wizard answer, including an explicit blank."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    question_id: str = Field(
        min_length=1,
        max_length=128,
        description="A question_id from the questions page of user-profile.view. descendientes-count answered 0 states "
        "that there are no descendants; the descendants themselves are recorded with user-profile.descendants.",
    )
    value: str = Field(
        max_length=PROFILE_TEXT_MAX_LENGTH,
        repr=False,
        description="The answer in the form the question takes, or an empty text to withdraw it.",
    )


class ProfilePatchOperationRequest(BaseModel):
    """One atomic wizard patch against an exact encrypted profile revision."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    expected_revision: int = Field(ge=1)
    expected_content_digest: ContentDigest
    values: tuple[ProfilePatchValue, ...] = Field(default=(), max_length=256, repr=False)
    colegio_concertado: bool | None = None

    @field_validator("values")
    @classmethod
    @pydantic_validation_boundary
    def _require_distinct_questions(cls, values: tuple[ProfilePatchValue, ...]) -> tuple[ProfilePatchValue, ...]:
        if len({item.question_id for item in values}) != len(values):
            raise ValueError("profile patch must not repeat a question")
        return values


class ProfilePlantillaMediaSet(BaseModel):
    """Declare one calendar year's exact, unrounded workforce amount."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: Literal["set"] = "set"
    average_workforce: str = Field(min_length=1, max_length=128, repr=False)
    state: PlantillaMediaState

    @field_validator("average_workforce")
    @classmethod
    @pydantic_validation_boundary
    def _require_finite_decimal(cls, value: str) -> str:
        try:
            amount = Decimal(value)
        except InvalidOperation as error:
            raise ValueError("average workforce must be decimal text") from error
        if not amount.is_finite():
            raise ValueError("average workforce must be finite")
        return value


class ProfilePlantillaMediaRemove(BaseModel):
    """Withdraw a declared calendar year without reusing its stored index."""

    model_config = STRICT_FROZEN_CONFIG

    kind: Literal["remove"] = "remove"


class ProfilePlantillaMediaOperationRequest(BaseModel):
    """One atomic year mutation against an exact profile revision."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    expected_revision: int = Field(ge=1)
    expected_content_digest: ContentDigest
    year: int
    change: Annotated[ProfilePlantillaMediaSet | ProfilePlantillaMediaRemove, Field(discriminator="kind")]


#: The canonical stored index of one household row, as the profile view serves it in ``row_index``.
_HOUSEHOLD_ROW_INDEX_PATTERN = r"^(0|[1-9][0-9]{0,3})$"


def _require_one_household_change(*changes: object) -> None:
    if sum(change is not None for change in changes) != 1:
        raise ValueError("a household change states the whole set, one row to add or one row to remove")


class ProfileDescendantsOperationRequest(BaseModel):
    """Replace a descendant family at an exact encrypted revision.

    Exactly one of ``descendants`` (the whole family), ``add_row`` (the stored
    family plus one row) and ``remove_row_index`` (the stored family without the
    row the view served at that index) is stated.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    expected_revision: int = Field(ge=1)
    expected_content_digest: ContentDigest
    descendants: tuple[ProfileDescendantRow, ...] | None = Field(default=None, max_length=256, repr=False)
    add_row: ProfileDescendantRow | None = Field(default=None, repr=False)
    remove_row_index: str | None = Field(default=None, pattern=_HOUSEHOLD_ROW_INDEX_PATTERN)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_one_change(self) -> Self:
        _require_one_household_change(self.descendants, self.add_row, self.remove_row_index)
        return self


class ProfileAscendantsOperationRequest(BaseModel):
    """Replace the set of ascendants at an exact encrypted revision.

    Exactly one of ``ascendants`` (the whole set), ``add_row`` (the stored set
    plus one row) and ``remove_row_index`` (the stored set without the row the
    view served at that index) is stated.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    expected_revision: int = Field(ge=1)
    expected_content_digest: ContentDigest
    ascendants: tuple[ProfileAscendantRow, ...] | None = Field(default=None, max_length=256, repr=False)
    add_row: ProfileAscendantRow | None = Field(default=None, repr=False)
    remove_row_index: str | None = Field(default=None, pattern=_HOUSEHOLD_ROW_INDEX_PATTERN)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_one_change(self) -> Self:
        _require_one_household_change(self.ascendants, self.add_row, self.remove_row_index)
        return self


class ProfileRepeatableRowValue(BaseModel):
    """One submitted value keyed by its field within a schema-declared row."""

    model_config = STRICT_FROZEN_CONFIG

    field_key: str = Field(min_length=1, max_length=128)
    value: str


class ProfileRepeatableRowPartsValue(BaseModel):
    """The structured parts of one packed field, stated in place of its text value.

    The parts are judged by the grammar of the text form and stored as its one canonical text.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    field_key: str = Field(min_length=1, max_length=128)
    parts: tuple[ProfileRowPartInput, ...] = Field(max_length=256)


def _require_distinct_part_fields(part_values: tuple[ProfileRepeatableRowPartsValue, ...]) -> None:
    keys = tuple(item.field_key for item in part_values)
    if len(set(keys)) != len(keys):
        raise ValueError("repeatable-row operation parts must not repeat a field key")


def _require_one_form_per_field(
    values: tuple[ProfileRepeatableRowValue, ...], part_values: tuple[ProfileRepeatableRowPartsValue, ...]
) -> None:
    """Refuse a field stated both as text and as parts: the two forms are alternatives."""
    both = {item.field_key for item in values} & {item.field_key for item in part_values}
    if both:
        raise ValueError("a packed field is stated as text or as parts, not both")


class ProfileRepeatableRowMutationOperationRequest(BaseModel):
    """One atomic new-row request for a schema-declared repeatable section.

    A packed field (``usos``, ``valores_catastrales``, ``mejoras``, ``inquilinos``) is stated either
    as its text in ``values`` or as ``part_values``; stating one field in both is refused.
    """

    model_config = STRICT_FROZEN_CONFIG

    profile_id: UUID
    expected_revision: int = Field(ge=1)
    expected_content_digest: ContentDigest
    section_key: str = Field(min_length=1, max_length=128)
    values: tuple[ProfileRepeatableRowValue, ...] = ()
    part_values: tuple[ProfileRepeatableRowPartsValue, ...] = ()

    @field_validator("values")
    @classmethod
    @pydantic_validation_boundary
    def _require_distinct_field_keys(
        cls, value: tuple[ProfileRepeatableRowValue, ...]
    ) -> tuple[ProfileRepeatableRowValue, ...]:
        keys = tuple(item.field_key for item in value)
        if len(set(keys)) != len(keys):
            raise ValueError("repeatable-row operation values must not repeat a field key")
        return value

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_one_form_and_some_value(self) -> Self:
        _require_distinct_part_fields(self.part_values)
        _require_one_form_per_field(self.values, self.part_values)
        if not self.part_values and not any(item.value.strip() for item in self.values):
            raise ValueError("repeatable-row operation must include at least one non-blank value")
        return self


class ProfileRepeatableRowTargetOperationRequest(BaseModel):
    """One stable existing schema row and exact profile revision."""

    model_config = STRICT_FROZEN_CONFIG

    profile_id: UUID
    expected_revision: int = Field(ge=1)
    expected_content_digest: ContentDigest
    section_key: str = Field(min_length=1, max_length=128)
    row_key: str = Field(max_length=32)

    @field_validator("row_key")
    @classmethod
    @pydantic_validation_boundary
    def _require_canonical_row_key(cls, value: str) -> str:
        if value and (not value.isdecimal() or str(int(value)) != value):
            raise ValueError("repeatable-row identity must be a canonical index or empty base row")
        return value


class ProfileRepeatableRowUpdateOperationRequest(ProfileRepeatableRowTargetOperationRequest):
    """Replace only named row fields and explicitly clear named fields.

    A packed field is replaced either by its text in ``values`` or by ``part_values``; stating
    one field in both is refused.
    """

    values: tuple[ProfileRepeatableRowValue, ...] = ()
    part_values: tuple[ProfileRepeatableRowPartsValue, ...] = ()
    clear_fields: tuple[str, ...] = ()

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_one_form(self) -> Self:
        _require_distinct_part_fields(self.part_values)
        _require_one_form_per_field(self.values, self.part_values)
        return self

    @field_validator("values")
    @classmethod
    @pydantic_validation_boundary
    def _require_distinct_values(
        cls, value: tuple[ProfileRepeatableRowValue, ...]
    ) -> tuple[ProfileRepeatableRowValue, ...]:
        if len({item.field_key for item in value}) != len(value):
            raise ValueError("repeatable-row update values must not repeat a field key")
        return value

    @field_validator("clear_fields")
    @classmethod
    @pydantic_validation_boundary
    def _require_distinct_clears(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("repeatable-row update clear fields must not repeat a key")
        return value


class ProfileRepeatableRowRemoveOperationRequest(ProfileRepeatableRowTargetOperationRequest):
    """Remove one stable schema row through the canonical tombstone writer."""


class ProfileCompleteSetupOperationRequest(BaseModel):
    """Promote one fully populated exact profile revision to complete setup."""

    model_config = STRICT_FROZEN_CONFIG

    profile_id: UUID
    expected_revision: int = Field(ge=1)
    expected_content_digest: ContentDigest


class ProfileBundleExportOperationRequest(BaseModel):
    """One active-profile bundle publication request retained in encrypted custody."""

    model_config = STRICT_FROZEN_CONFIG

    profile_id: UUID
    destination: Path
    purpose: ProfileBundleExportPurpose

    @field_validator("destination")
    @classmethod
    @pydantic_validation_boundary
    def _require_absolute_destination(cls, destination: Path) -> Path:
        if not destination.is_absolute():
            raise ValueError("runtime bundle export requires an absolute destination")
        return destination


class ProfileBundleExportOperationProjection(ProfileBundleExportResult):
    """Public typed export receipt, released only after profile-value consent."""


def project_profile_bundle_export_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    """Release the canonical export receipt only for its settled profile subject."""
    if not isinstance(result, ProfileBundleExportResult):
        raise TypeError("unexpected profile bundle export result")
    if receipt.identity.subject_ref != profile_operation_subject(result.profile_id):
        raise ValueError("profile bundle export result does not match its settled subject")
    return ProfileBundleExportOperationProjection.model_validate(result.model_dump(mode="python"))


class ProfileMutationOperationResult(BaseModel):
    """Safe revision witness for a completed profile-fact mutation."""

    model_config = STRICT_FROZEN_CONFIG

    profile_id: UUID
    record_revision: int = Field(ge=1)
    content_digest: ContentDigest


class ProfilePatchOperationResult(ProfileMutationOperationResult):
    """Encrypted revision witness for the complete atomic patch."""

    changed: bool


class ProfilePlantillaMediaOperationResult(ProfileMutationOperationResult):
    """Encrypted publication witness for one calendar year's workforce."""

    year: int
    changed: bool


class ProfileDescendantsOperationResult(ProfileMutationOperationResult):
    """Encrypted family replacement witness without retained personal rows."""

    total: NonNegativeInt
    changed: bool


class ProfileAscendantsOperationResult(ProfileMutationOperationResult):
    """Encrypted ascendant replacement witness without retained personal rows."""

    total: NonNegativeInt
    changed: bool


class ProfileRepeatableRowMutationOperationResult(ProfileMutationOperationResult):
    """Safe row identity and revision witness for a completed row mutation."""

    section_key: str = Field(min_length=1, max_length=128)
    row_index: NonNegativeInt


class ProfileRepeatableRowChangeOperationResult(ProfileMutationOperationResult):
    """Safe durable witness for an existing row's update or removal."""

    section_key: str = Field(min_length=1, max_length=128)
    row_key: str = Field(max_length=32)
    changed: bool


class ProfileCompleteSetupOperationResult(ProfileMutationOperationResult):
    """Safe durable witness for a setup promotion or idempotent no-op."""

    already_complete: bool


class ProfileMutationOperationProjection(BaseModel):
    """Public profile revision witness, excluding private result content fingerprints."""

    model_config = STRICT_FROZEN_CONFIG
    profile_id: UUID
    record_revision: int = Field(ge=1)


class ProfilePatchOperationProjection(ProfileMutationOperationProjection):
    """Public atomic patch outcome without private facts or content fingerprint."""

    changed: bool


class ProfilePlantillaMediaOperationProjection(ProfileMutationOperationProjection):
    """Settled year and revision without private workforce values or fingerprints."""

    year: int
    changed: bool


class ProfileDescendantsOperationProjection(ProfileMutationOperationProjection):
    """Settled family count and change without personal rows or fingerprints."""

    total: NonNegativeInt
    changed: bool


class ProfileAscendantsOperationProjection(ProfileMutationOperationProjection):
    """Settled ascendant count and change without personal rows or fingerprints."""

    total: NonNegativeInt
    changed: bool


class ProfileRepeatableRowMutationOperationProjection(ProfileMutationOperationProjection):
    """Public location of the newly committed profile row."""

    section_key: str = Field(min_length=1, max_length=128)
    row_index: NonNegativeInt


class ProfileRepeatableRowChangeOperationProjection(ProfileMutationOperationProjection):
    """Public stable row identity and whether the record changed."""

    section_key: str = Field(min_length=1, max_length=128)
    row_key: str = Field(max_length=32)
    changed: bool


class ProfileCompleteSetupOperationProjection(ProfileMutationOperationProjection):
    """Public setup completion witness without private content digest."""

    already_complete: bool


def project_profile_mutation_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    """Release only the declared profile witness after exact-subject validation."""
    if not isinstance(result, ProfileMutationOperationResult):
        raise TypeError("unexpected profile mutation result")
    if receipt.identity.subject_ref != profile_operation_subject(str(result.profile_id)):
        raise ValueError("profile mutation result does not match its settled subject")
    if isinstance(result, ProfilePatchOperationResult):
        return ProfilePatchOperationProjection(
            profile_id=result.profile_id,
            record_revision=result.record_revision,
            changed=result.changed,
        )
    if isinstance(result, ProfilePlantillaMediaOperationResult):
        return ProfilePlantillaMediaOperationProjection(
            profile_id=result.profile_id,
            record_revision=result.record_revision,
            year=result.year,
            changed=result.changed,
        )
    if isinstance(result, ProfileDescendantsOperationResult):
        return ProfileDescendantsOperationProjection(
            profile_id=result.profile_id,
            record_revision=result.record_revision,
            total=result.total,
            changed=result.changed,
        )
    if isinstance(result, ProfileAscendantsOperationResult):
        return ProfileAscendantsOperationProjection(
            profile_id=result.profile_id,
            record_revision=result.record_revision,
            total=result.total,
            changed=result.changed,
        )
    if isinstance(result, ProfileRepeatableRowChangeOperationResult):
        return ProfileRepeatableRowChangeOperationProjection(
            profile_id=result.profile_id,
            record_revision=result.record_revision,
            section_key=result.section_key,
            row_key=result.row_key,
            changed=result.changed,
        )
    if isinstance(result, ProfileRepeatableRowMutationOperationResult):
        return ProfileRepeatableRowMutationOperationProjection(
            profile_id=result.profile_id,
            record_revision=result.record_revision,
            section_key=result.section_key,
            row_index=result.row_index,
        )
    if isinstance(result, ProfileCompleteSetupOperationResult):
        return ProfileCompleteSetupOperationProjection(
            profile_id=result.profile_id,
            record_revision=result.record_revision,
            already_complete=result.already_complete,
        )
    return ProfileMutationOperationProjection(profile_id=result.profile_id, record_revision=result.record_revision)
