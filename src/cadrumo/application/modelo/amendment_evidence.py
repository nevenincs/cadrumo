"""Whether a declaration recorded as filed holds the evidence a correction of it needs.

A correction (a complementaria, a sustitutiva or a rectificativa) always
amends the latest declaration AEAT confirmed for the period, so the period
needs one confirmed declaration with its imported official evidence, the
justificante. A Modelo 303 correction also carries forward the filing evidence
the corrected calculation was stored with. The amendment applies these two
tests when it runs, and the correction offer applies the same tests before
the filer starts one, so a correction the amendment would refuse is never
offered as available.
"""

from __future__ import annotations

from enum import StrEnum

from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.filing_record import ModeloRecord, ModeloRecordCatalogue


class AmendmentEvidenceGap(StrEnum):
    """The evidence a correction of a filed declaration lacks."""

    #: No declaration of the period is confirmed by an imported AEAT justificante.
    CONFIRMED_DECLARATION_MISSING = "confirmed_declaration_missing"
    #: The corrected Modelo 303 calculation was stored without its filing evidence.
    FILING_INSTANCE_EVIDENCE_MISSING = "filing_instance_evidence_missing"


def confirmed_amendment_baseline(catalogue: ModeloRecordCatalogue, in_force: ModeloRecord) -> ModeloRecord | None:
    """The latest declaration of the period AEAT confirmed with imported evidence, which a correction amends.

    Core type: :class:`~cadrumo.domain.modelos.filing_record.ModeloRecord`.

    ``None`` when the period holds none, so no correction can be prepared.
    """
    baseline = catalogue.latest_confirmed_for(
        bucket_id=in_force.bucket_id,
        modelo=in_force.modelo,
        filing_year=in_force.filing_year,
        period=in_force.period,
        member_nif=in_force.member_nif,
    )
    if baseline is None or baseline.external_evidence is None:
        return None
    return baseline


def corrected_revision_lacks_filing_evidence(
    modelo: str, source_revision: CalculationRevision, *, authority: GovernedFactSource
) -> bool:
    """Whether the corrected calculation is a Modelo 303 one stored without the filing evidence its correction needs.

    Core type: :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`.
    """
    return (
        modelo == form_for_role("iva.periodic", authority=authority)
        and source_revision.filing_instance_evidence is None
    )


def amendment_evidence_gap(
    catalogue: ModeloRecordCatalogue,
    in_force: ModeloRecord,
    source_revision: CalculationRevision,
    *,
    authority: GovernedFactSource,
) -> AmendmentEvidenceGap | None:
    """The first evidence a correction of ``in_force`` lacks, in the order the amendment checks; ``None`` when none.

    Core types: :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`,
    :class:`~cadrumo.domain.modelos.filing_record.ModeloRecord`.

    ``source_revision`` is the calculation ``in_force`` records as filed.
    """
    if confirmed_amendment_baseline(catalogue, in_force) is None:
        return AmendmentEvidenceGap.CONFIRMED_DECLARATION_MISSING
    if corrected_revision_lacks_filing_evidence(str(in_force.modelo), source_revision, authority=authority):
        return AmendmentEvidenceGap.FILING_INSTANCE_EVIDENCE_MISSING
    return None


__all__ = [
    "AmendmentEvidenceGap",
    "amendment_evidence_gap",
    "confirmed_amendment_baseline",
    "corrected_revision_lacks_filing_evidence",
]
