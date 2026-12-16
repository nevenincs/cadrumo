"""Real contract tests for registry legal and source evidence links."""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from .....tests.aeat_literal_fixtures import AEAT_NONCANONICAL_HTTP_MANUAL_URL_CANARY
from ..authority import PinnedAuthorityOperation
from ..errors import RegistryValidationError
from ..legal import verify_legal_reference
from ..schema_base import EvidenceTier
from ..schema_references import LegalReference, SourceReference

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]

# Synthetic provenance instants: no filing exercise depends on them.
_EFFECTIVE_FROM = date(1980, 1, 1)
_REVIEWED_AT = date(1980, 8, 1)


def _legal_reference_payload() -> dict[str, object]:
    return {
        "id": "ley-58-2003:art-1",
        "evidence_tier": "legal_authority",
        "authority": "boe",
        "kind": "ley",
        "corpus_ref": "corpus/normatives/html/ley-58-2003.html#a1",
        "document_id": "BOE-A-2003-23186",
        "permalink": "https://www.boe.es/buscar/act.php?id=BOE-A-2003-23186#a1",
        "effective_from": _EFFECTIVE_FROM,
        "required_text": ("Artículo 1",),
    }


def test_pending_legal_reference_refuses_review_claims() -> None:
    payload = _legal_reference_payload() | {
        "review_status": "pending_review",
        "reviewed_at": _REVIEWED_AT,
        "reviewed_by": "pending operator re-stamp",
    }

    with pytest.raises(ValidationError, match="pending legal reference must not declare"):
        LegalReference.model_validate(payload)


@pytest.mark.parametrize("review_status", ("agent_reviewed", "operator_reviewed"))
def test_reviewed_legal_reference_requires_typed_provenance(review_status: str) -> None:
    payload = _legal_reference_payload() | {"review_status": review_status}

    with pytest.raises(ValidationError, match="requires reviewed_by and reviewed_at"):
        LegalReference.model_validate(payload)


def test_automation_review_supplies_filing_grade_authority(operation: PinnedAuthorityOperation) -> None:
    """automation review satisfies the review gate; only the absence of review does not.

    This asserts the opposite of what it once did. Demanding
    ``operator_reviewed`` specifically made filing-grade authority
    unreachable by construction, because nothing in this project may stamp
    that status -- so the gate refused every reference reviewed to the
    standard actually available, which is the whole corpus rather than its
    unreviewed part. A check no input can pass tests nothing.

    Paired with the refusal below, which is what keeps this from being an
    assertion that the gate accepts anything at all.
    """
    reference = LegalReference.model_validate(
        _legal_reference_payload()
        | {
            "review_status": "agent_reviewed",
            "reviewed_at": _REVIEWED_AT,
            "reviewed_by": "automation-review",
        },
    )

    assert verify_legal_reference(reference, authority=operation) is None


def test_an_unreviewed_legal_reference_still_cannot_supply_filing_grade_authority(
    operation: PinnedAuthorityOperation,
) -> None:
    """Bite proof: widening to the reviewed SET did not empty the check.

    ``pending_review`` is the one status the gate must still refuse. Without
    this, admitting ``agent_reviewed`` could have been written as admitting
    everything and no test would have noticed.
    """
    reference = LegalReference.model_validate(
        _legal_reference_payload() | {"review_status": "pending_review"},
    )

    with pytest.raises(RegistryValidationError, match="requires a reviewed status"):
        verify_legal_reference(reference, authority=operation)


def test_legal_reference_preserves_https_permalink_fragment() -> None:
    reference = LegalReference(
        id="ley-58-2003:art-1",
        evidence_tier=EvidenceTier.LEGAL_AUTHORITY,
        authority="boe",
        kind="ley",
        corpus_ref="corpus/normatives/html/ley-58-2003.html#a1",
        document_id="BOE-A-2003-23186",
        permalink="https://www.boe.es/buscar/act.php?id=BOE-A-2003-23186#a1",
        effective_from=_EFFECTIVE_FROM,
        review_status="operator_reviewed",
        reviewed_at=_REVIEWED_AT,
        reviewed_by="registry reviewer",
        required_text=("Artículo 1",),
    )

    assert str(reference.permalink) == "https://www.boe.es/buscar/act.php?id=BOE-A-2003-23186#a1"


@pytest.mark.parametrize("permalink", ("not-a-url", "http://www.boe.es/act"))
def test_legal_reference_refuses_noncanonical_permalink(permalink: str) -> None:
    with pytest.raises(ValidationError, match="permalink"):
        LegalReference(
            id="ley-58-2003:art-1",
            evidence_tier=EvidenceTier.LEGAL_AUTHORITY,
            authority="boe",
            kind="ley",
            corpus_ref="corpus/normatives/html/ley-58-2003.html#a1",
            document_id="BOE-A-2003-23186",
            permalink=permalink,
            effective_from=_EFFECTIVE_FROM,
            review_status="operator_reviewed",
            reviewed_at=_REVIEWED_AT,
            reviewed_by="registry reviewer",
            required_text=("Artículo 1",),
        )


@pytest.mark.parametrize("source_url", ("not-a-url", AEAT_NONCANONICAL_HTTP_MANUAL_URL_CANARY))
def test_source_reference_refuses_noncanonical_source_url(source_url: str) -> None:
    with pytest.raises(ValidationError, match="source_url"):
        SourceReference(
            id="aeat-manual-2025",
            evidence_tier="official_source_guidance",
            authority="aeat",
            kind="manual_pdf",
            corpus_path="aeat/manuals/manual-2025.pdf",
            sha256="a" * 64,
            bytes=1,
            retrieved_at=_REVIEWED_AT,
            source_url=source_url,
            review_status="pending_review",
        )
