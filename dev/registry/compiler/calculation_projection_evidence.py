"""Validate and pin the official BOE source of a projected calculation change."""

from __future__ import annotations

from pathlib import Path
from xml.etree.ElementTree import Element

from defusedxml.ElementTree import fromstring
from pydantic import Field

from cadrumo.core.hashing import sha256_hex
from cadrumo.core.text_fold import normalise_corpus_text
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.ids import LegalRefId, SourceRefId
from cadrumo.domain.calculations.registry.schema_base import EvidenceTier, PublishingAuthority, RegistryModel
from cadrumo.domain.calculations.registry.schema_catalogues import RegistryCatalogues
from cadrumo.domain.calculations.registry.schema_formula import ProjectedCalculationEvidence
from cadrumo.domain.calculations.registry.schema_references import LegalReference, SourceReference

from .corpus_source_location import locate_corpus_file
from .legal_grounding import verify_legal_reference_grounding


class ProvisionReference(RegistryModel):
    """Authority and amendment identifiers in a declared BOE provision."""

    legal_ref: LegalRefId
    source_ref: SourceRefId
    amending_document_id: str = Field(pattern=r"^BOE-A-\d{4}-\d+$")
    amending_provision: str = Field(min_length=1)


def pin_provision(
    reference: ProvisionReference,
    clauses: tuple[str, ...],
    catalogues: RegistryCatalogues,
    source_root: Path,
) -> ProjectedCalculationEvidence:
    """Verify the exact enacted redaction and pin the clauses the change relies on."""
    legal, source = _official_provision(reference, catalogues)
    corpus_path, anchor = _provision_source_anchor(legal, source)
    path = locate_corpus_file(source_root, corpus_path)
    payload = path.read_bytes() if path is not None else b""
    if not payload or sha256_hex(payload) != source.sha256 or len(payload) != source.bytes:
        raise RegistryValidationError(
            f"calculation delta provision {legal.id!r} has a missing or different source digest"
        )
    verify_legal_reference_grounding(legal, source_root=source_root)
    version = _anchored_redaction(payload, anchor, legal.id)
    _require_enactment(reference, legal, version)
    _require_dispositive_clauses(legal.id, version, clauses)
    return ProjectedCalculationEvidence(
        legal=legal, source=source, amending_document_id=reference.amending_document_id, required_text=clauses
    )


def _official_provision(
    reference: ProvisionReference, catalogues: RegistryCatalogues
) -> tuple[LegalReference, SourceReference]:
    legal = catalogues.legal.get(reference.legal_ref)
    source = catalogues.sources.get(reference.source_ref)
    if (
        legal is None
        or source is None
        or legal.authority != source.authority
        or legal.authority is not PublishingAuthority.BOE
        or source.evidence_tier is not EvidenceTier.LEGAL_AUTHORITY
    ):
        raise RegistryValidationError(
            f"calculation delta requires official provision and source {reference.legal_ref!r}"
        )
    return legal, source


def _provision_source_anchor(legal: LegalReference, source: SourceReference) -> tuple[str, str]:
    corpus_path, marker, anchor = legal.corpus_ref.partition("#")
    if (
        not marker
        or not anchor
        or source.corpus_path != corpus_path
        or source.published_at != legal.published_at
        or source.source_url
        != f"https://www.boe.es/datosabiertos/api/legislacion-consolidada/id/{legal.document_id}/texto/bloque/{anchor}"
    ):
        raise RegistryValidationError(f"calculation delta provision {legal.id!r} has inconsistent source identity")
    return corpus_path, anchor


def _anchored_redaction(payload: bytes, anchor: str, legal_id: LegalRefId) -> Element:
    versions = [
        version
        for block in fromstring(payload).iter("bloque")
        if block.get("id") == anchor
        for version in block.findall("version")
    ]
    if len(versions) != 1:
        raise RegistryValidationError(f"calculation delta provision {legal_id!r} requires one anchored BOE redaction")
    return versions[0]


def _require_enactment(reference: ProvisionReference, legal: LegalReference, version: Element) -> None:
    published = legal.published_at
    amendment = normalise_corpus_text(
        " ".join(text for note in version.findall("blockquote") for text in note.itertext())
    )
    if (
        published is None
        or version.get("id_norma") != reference.amending_document_id
        or version.get("fecha_publicacion") != published.strftime("%Y%m%d")
        or version.get("fecha_vigencia") != legal.effective_from.strftime("%Y%m%d")
        or normalise_corpus_text(reference.amending_provision) not in amendment
    ):
        raise RegistryValidationError(f"calculation delta provision {legal.id!r} has inconsistent enactment evidence")


def _require_dispositive_clauses(legal_id: LegalRefId, version: Element, clauses: tuple[str, ...]) -> None:
    paragraphs = ["".join(node.itertext()).strip() for node in version.findall("p")]
    first = [normalise_corpus_text(paragraph) for paragraph in paragraphs if paragraph.startswith("1.")]
    if len(first) != 1 or any(normalise_corpus_text(clause) not in first[0] for clause in clauses):
        raise RegistryValidationError(
            f"calculation delta provision {legal_id!r} does not support its value or predicate"
        )
