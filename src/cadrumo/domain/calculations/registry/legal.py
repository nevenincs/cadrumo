"""Runtime legal-reference eligibility checks.

The authority artifact carries immutable, already-published legal evidence.
Corpus extraction, textual-grounding and provenance verification are publisher
responsibilities completed before the artifact is published; runtime only
checks whether the artifact's selected citation is eligible for filing.
"""

from __future__ import annotations

from datetime import date

from ....core.revision_review import REVIEWED_REVISION_REVIEW_STATUSES, RevisionReviewStatus
from .citation_blocklist import find_known_bad
from .errors import RegistryValidationError
from .governed_fact_scope import GovernedFactSource
from .schema_references import LegalReference


def verify_legal_reference(
    reference: LegalReference, *, filing_date: date | None = None, authority: GovernedFactSource
) -> None:
    """Reject an artifact citation that is not eligible for filing.

    This deliberately does not open ``corpus_ref``. Publication has already
    established corpus provenance and textual grounding; installed runtime has
    no mutable authoring tree to verify or rebuild from.
    """
    if reference.operator_review_required_for_filing:
        if reference.review_status is not RevisionReviewStatus.OPERATOR_REVIEWED:
            raise RegistryValidationError(
                f"legal reference {reference.id!r} is {reference.review_status.value!r}; "
                "filing-grade authority requires operator review",
            )
    elif reference.review_status not in REVIEWED_REVISION_REVIEW_STATUSES:
        raise RegistryValidationError(
            f"legal reference {reference.id!r} is {reference.review_status.value!r}; "
            "filing-grade authority requires a reviewed status",
        )
    _validate_known_bad_citation(reference, filing_date=filing_date, authority=authority)


def _validate_known_bad_citation(
    reference: LegalReference, *, filing_date: date | None = None, authority: GovernedFactSource
) -> None:
    if reference.article is None:
        return
    from .setup_profile_bindings import legal_source_kind_declarations

    source = legal_source_kind_declarations(authority=authority).get(str(reference.kind))
    if source is None:
        return
    role_text = " ".join(part for part in (reference.section, reference.notes) if (part is not None and part))
    if role_text and (
        known_bad := find_known_bad(
            source,
            reference.article,
            role_text,
            effective_date=filing_date or reference.effective_from,
            effective_to=None if filing_date is not None else reference.effective_to,
            authority=authority,
        )
    ):
        raise RegistryValidationError(
            f"legal reference {reference.id!r} matches known-bad citation: {known_bad.reason}",
        )
