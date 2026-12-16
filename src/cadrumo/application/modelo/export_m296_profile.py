"""Build the Modelo 296 declarante record from facts the export already holds.

The tipo-1 record of the AEAT design (Orden EHA/3290/2008, ejercicio 2024 design)
identifies who declares, for which ejercicio, and whom AEAT contacts about it.
None of it is a new fact about the filer:

- Ejercicio (positions 5-8) is the work unit's own filing year, never a value
  entered beside it that could disagree with the draft.
- N.I.F. and "Apellidos y nombre o razón social" (9-17, 18-57) are the export
  identity: the design asks for first surname, second surname and name in that
  order for a person and the full razón social for an entity, which is the
  identity's composed full name.
- "Persona con quien relacionarse" (59-107) is the declaration contact the
  profile states (``contact.contact_person_phone`` and ``contact_person_name``);
  absent stays absent, as for every other informativa header.
- "Declaración complementaria o sustitutiva" (121-122) and the "número
  identificativo de la declaración anterior" (123-135) come from the amendment
  evidence. A complementaria writes "C" at position 121. A sustitutiva writes
  "S" at position 122, which the published layout cannot place: it declares one
  two-position field and the renderer trims a leading blank, so the "S" would
  land on position 121 and declare a complementaria. That case is refused
  rather than emitted as the wrong declaration.

The perceptor and anexo rows are not read here; they stay empty, and the
representante legal NIF (391-399, only for a declarante under fourteen) is not
stated by any profile fact, so it is left blank as the design prescribes for
every other declarante.
"""

from __future__ import annotations

from typing import Final

from ...domain.filing.errors import FilingExportValidationError
from ...domain.modelos.filing_record import FilingDeclarationKind
from ..filing.export_refusal_doors import ExportRefusalReason, export_design_terminal
from ..filing.producer_snapshot import AmendmentEvidence, DeclarationContactFacts, TaxpayerIdentityFacts
from ..filing.producer_snapshot_m296 import Modelo296ProfileFacts

#: Design position 121: "C" when the declaration adds omitted percepciones.
_COMPLEMENTARIA_MARK: Final = "C"
_SUSTITUTIVA_FACT: Final = "m296.dec.declaracion_complementaria_o_sustituti"


def modelo_296_producer_profile(
    *,
    filing_year: int,
    taxpayer_tax_id: str,
    taxpayer_identity: TaxpayerIdentityFacts,
    declaration_contact: DeclarationContactFacts,
    amendment_evidence: AmendmentEvidence | None,
) -> Modelo296ProfileFacts:
    """Return the declarante facts of one Modelo 296 export.

    Raises:
        FilingExportValidationError: The amendment is a sustitutiva, whose mark
            the published layout cannot place at its design position.
    """
    amendment_mark, prior_receipt = _amendment(amendment_evidence)
    return Modelo296ProfileFacts.model_validate(
        {
            "ejercicio": f"{filing_year:04d}",
            "nif_del_declarante": taxpayer_tax_id,
            "apellidos_y_nombre_o_razon_social_del": taxpayer_identity.full_name,
            "telefono": declaration_contact.phone,
            "apellidos_y_nombre": declaration_contact.full_name,
            "declaracion_complementaria_o_sustituti": amendment_mark,
            "numero_identificativo_de_la_declaracio_2": prior_receipt,
        },
    )


def _amendment(evidence: AmendmentEvidence | None) -> tuple[str | None, str | None]:
    """The amendment mark and the receipt of the declaration it complements, or neither for an original."""
    if evidence is None or evidence.kind is FilingDeclarationKind.ORIGINAL:
        return None, None
    if evidence.kind is FilingDeclarationKind.COMPLEMENTARIA:
        return _COMPLEMENTARIA_MARK, evidence.original_aeat_receipt
    raise FilingExportValidationError(
        f"a Modelo 296 {evidence.kind.value} declaration cannot be placed on the published layout",
        translated_message="application.filing.export.errors.producer_facts_unsupplied",
        context={"modelo": "296", "facts": _SUSTITUTIVA_FACT, "unsupported_producer_keys": _SUSTITUTIVA_FACT},
        precondition_verdict=export_design_terminal(ExportRefusalReason.MARK_UNREPRESENTABLE),
    )


__all__ = ["modelo_296_producer_profile"]
