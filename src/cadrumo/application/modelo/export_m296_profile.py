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
- "Declaración complementaria" (121) and "declaración sustitutiva" (122) come
  from the amendment evidence: a complementaria writes "C" at 121, a sustitutiva
  "S" at 122, and an original leaves both blank.
- "Número identificativo de la declaración anterior" (123-135) is the receipt of
  the declaration a complementaria or sustitutiva amends; for an original the
  design says "en cualquier otro caso deberá rellenarse a CEROS".
- "Tipo de soporte" (58) is the layout's own constant "T": this file is
  generated for telematic presentation (Orden EHA/3290/2008 arts. 9 and 15).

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
#: Design position 122: "S" when the declaration annuls and replaces an earlier one.
_SUSTITUTIVA_MARK: Final = "S"
#: Positions 123-135 of an original: "Campo de contenido numérico de 13 posiciones.
#: En cualquier otro caso deberá rellenarse a CEROS."
_NO_PRIOR_DECLARATION: Final = "0" * 13
_AMENDMENT_FACTS: Final = "m296.dec.declaracion_complementaria,m296.dec.declaracion_sustitutiva"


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
        FilingExportValidationError: The amendment is a rectificativa, a kind the
            design's 121/122 marks do not declare.
    """
    complementaria, sustitutiva, prior_receipt = _amendment(amendment_evidence)
    return Modelo296ProfileFacts.model_validate(
        {
            "ejercicio": f"{filing_year:04d}",
            "nif_del_declarante": taxpayer_tax_id,
            "apellidos_y_nombre_o_razon_social_del": taxpayer_identity.full_name,
            "telefono": declaration_contact.phone,
            "apellidos_y_nombre": declaration_contact.full_name,
            "declaracion_complementaria": complementaria,
            "declaracion_sustitutiva": sustitutiva,
            "numero_identificativo_de_la_declaracio_2": prior_receipt,
        },
    )


def _amendment(evidence: AmendmentEvidence | None) -> tuple[str | None, str | None, str | None]:
    """The 121 and 122 marks and the receipt of the declaration they amend, or zeros for an original."""
    if evidence is None or evidence.kind is FilingDeclarationKind.ORIGINAL:
        return None, None, _NO_PRIOR_DECLARATION
    if evidence.kind is FilingDeclarationKind.COMPLEMENTARIA:
        return _COMPLEMENTARIA_MARK, None, evidence.original_aeat_receipt
    if evidence.kind is FilingDeclarationKind.SUSTITUTIVA:
        return None, _SUSTITUTIVA_MARK, evidence.original_aeat_receipt
    raise FilingExportValidationError(
        f"a Modelo 296 {evidence.kind.value} declaration has no mark on the published layout",
        translated_message="application.filing.export.errors.producer_facts_unsupplied",
        context={"modelo": "296", "facts": _AMENDMENT_FACTS, "unsupported_producer_keys": _AMENDMENT_FACTS},
        precondition_verdict=export_design_terminal(ExportRefusalReason.MARK_UNREPRESENTABLE),
    )


__all__ = ["modelo_296_producer_profile"]
