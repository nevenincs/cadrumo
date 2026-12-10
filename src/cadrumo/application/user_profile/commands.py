"""Pydantic command and result contracts for the user-profile boundary.

Import these contracts directly from this defining module. Keeping the Pydantic
records together makes their validation dependency explicit without making the
``user_profile`` package namespace a second public API.
"""

from __future__ import annotations

from typing import Annotated, Final, Self

from pydantic import BaseModel, Field, model_validator

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.errors.severity import BaseSeverity
from ...core.filing_year import FilingYear
from ...core.identity.profile import ProfileId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...core.prose_elision import ElidedProse
from ...domain.calculations.registry.ids import RevisionId

__all__ = [
    "PROFILE_VALIDATION_ISSUE_CODE_MAX_LENGTH",
    "PROFILE_VALIDATION_ISSUE_MESSAGE_MAX_LENGTH",
    "ProfilePreflightReport",
    "ProfilePreflightRequirement",
    "ProfileValidationIssue",
    "ProfileValidationReport",
]

# ---------------------------------------------------------------------------
# Validation and preflight
# ---------------------------------------------------------------------------


#: The longest validation-issue ``message``, in characters, after elision.
PROFILE_VALIDATION_ISSUE_MESSAGE_MAX_LENGTH: Final = 512
#: The longest validation-issue ``code``, in characters.
PROFILE_VALIDATION_ISSUE_CODE_MAX_LENGTH: Final = 64

#: The validation-issue ``message`` annotation: elides rather than refusing.
#:
#: Every one of these is assembled from profile data — field paths, declared
#: values, the set of modelos a gap affects — so its length belongs to the
#: taxpayer's configuration, not to the author. Refusing the issue would fail
#: the very validation pass that exists to report the problem.
_IssueMessage = Annotated[str, ElidedProse(PROFILE_VALIDATION_ISSUE_MESSAGE_MAX_LENGTH)]


class ProfileValidationIssue(BaseModel):
    """One validation finding raised against a profile snapshot."""

    model_config = STRICT_FROZEN_CONFIG

    severity: BaseSeverity
    code: str = Field(min_length=1, max_length=PROFILE_VALIDATION_ISSUE_CODE_MAX_LENGTH)
    path: str | None = None
    message: _IssueMessage


class ProfileValidationReport(BaseModel):
    """Aggregate validation report for a profile or a registration command."""

    model_config = STRICT_FROZEN_CONFIG

    profile_id: ProfileId
    schema_version: int = Field(ge=1)
    issues: tuple[ProfileValidationIssue, ...] = ()


class ProfilePreflightRequirement(BaseModel):
    """One required-but-missing profile selector for a modelo / revision."""

    model_config = STRICT_FROZEN_CONFIG

    selector: str = Field(min_length=1, max_length=128)
    section_key: str = Field(min_length=1, max_length=64)
    field_key: str = Field(min_length=1, max_length=128)
    label: str = Field(min_length=1, max_length=512)
    legal_refs: tuple[str, ...] = ()
    modelos: tuple[str, ...] = ()


class ProfilePreflightReport(BaseModel):
    """Per-`(modelo, revision, filing_year, period)` profile readiness report."""

    model_config = STRICT_FROZEN_CONFIG

    profile_id: ProfileId
    modelo: str = Field(min_length=1, max_length=16)
    revision_id: RevisionId = Field(min_length=1, max_length=64)
    filing_year: FilingYear
    period: Period
    missing: tuple[ProfilePreflightRequirement, ...] = ()
    ready: bool
    #: Whether the per-operation axis actually assessed anything for this modelo
    #: — that is, whether any schema field declaring ``required`` also declared a
    #: ``modelo_<code>`` selector matching it. When false, no schema-required
    #: field was examined, so ``ready`` reports only the export-identity and
    #: conditional checks and MUST NOT be read as a clean bill of health.
    #: Deliberately carries no default: the single producer states it, and a
    #: default would silently assert an assessment that never ran.
    per_operation_requirements_assessed: bool

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _period_matches_filing_year(self) -> Self:
        if self.period.filing_year != self.filing_year:
            raise ValueError("filing_year must match period.filing_year")
        return self


# ---------------------------------------------------------------------------
# Portable export / import
# ---------------------------------------------------------------------------
