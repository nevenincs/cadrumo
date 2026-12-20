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
- "Número identificativo de la declaración" (108-120) is the número de
  justificante of this declaration, which the operator states as
  ``withholding.modelo_296_numero_justificante``; nothing derives it and nothing
  checks where it came from. The 2023 and 2024 designs give its form ("Campo de
  contenido numérico de 13 posiciones ... cuyos tres primeros dígitos se
  corresponderán con el código 296") and no blank for any declaration, so an
  unstated or misshapen number refuses naming the fact.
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

import re
from collections.abc import Mapping
from typing import Final

from ...domain.filing.errors import FilingExportValidationError
from ...domain.modelos.filing_record import FilingDeclarationKind
from ..filing.export_refusal_doors import ExportRefusalReason, export_design_terminal
from ..filing.producer_snapshot import (
    AmendmentEvidence,
    DeclarationContactFacts,
    FilingProducerSnapshotError,
    TaxpayerIdentityFacts,
)
from ..filing.producer_snapshot_m296 import Modelo296ProfileFacts
from ..operator_actions.preconditions import profile_required_facts_missing_verdict

#: The número de justificante of the declaration filed, design positions 108-120.
NUMERO_JUSTIFICANTE_PATH: Final = "withholding.modelo_296_numero_justificante"
#: "Campo de contenido numérico de 13 posiciones. El número de justificante que habrá
#: de figurar en el modelo 296, será un número cuyos tres primeros dígitos se
#: corresponderán con el código 296" (2023 and 2024 designs, tipo 1, 108-120).
_NUMERO_JUSTIFICANTE_SHAPE: Final = re.compile(r"^296\d{10}$")
_FACTS_MISSING_REASON: Final = "m296_profile_facts_missing"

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
    profile_values: Mapping[str, str],
) -> Modelo296ProfileFacts:
    """Return the declarante facts of one Modelo 296 export.

    Args:
        filing_year: The ejercicio the declaration covers.
        taxpayer_tax_id: The declarante's N.I.F.
        taxpayer_identity: The declarante's composed name.
        declaration_contact: The persona con quien relacionarse.
        amendment_evidence: The declaration this one amends, or ``None`` for an original.
        profile_values: The profile facts in force for the ejercicio, keyed by path.

    Raises:
        FilingProducerSnapshotError: The número de justificante is unstated or is not
            the design's thirteen digits starting with 296.
        FilingExportValidationError: The amendment is a rectificativa, a kind the
            design's 121/122 marks do not declare.
    """
    numero_justificante = (profile_values.get(NUMERO_JUSTIFICANTE_PATH) or "").strip()
    if not _NUMERO_JUSTIFICANTE_SHAPE.match(numero_justificante):
        raise _numero_justificante_unstated()
    complementaria, sustitutiva, prior_receipt = _amendment(amendment_evidence)
    return Modelo296ProfileFacts.model_validate(
        {
            "ejercicio": f"{filing_year:04d}",
            "nif_del_declarante": taxpayer_tax_id,
            "apellidos_y_nombre_o_razon_social_del": taxpayer_identity.full_name,
            "telefono": declaration_contact.phone,
            "apellidos_y_nombre": declaration_contact.full_name,
            "numero_identificativo_de_la_declaracio": numero_justificante,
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


def _numero_justificante_unstated() -> FilingProducerSnapshotError:
    paths = (NUMERO_JUSTIFICANTE_PATH,)
    return FilingProducerSnapshotError(
        f"Modelo 296 export needs profile facts that are not stated: {NUMERO_JUSTIFICANTE_PATH}",
        translated_message="application.filing.export.errors.producer_fact_required",
        context={
            "fact": NUMERO_JUSTIFICANTE_PATH,
            "missing_profile_paths": NUMERO_JUSTIFICANTE_PATH,
            "profile_path": NUMERO_JUSTIFICANTE_PATH,
            "reason": _FACTS_MISSING_REASON,
        },
        precondition_verdict=profile_required_facts_missing_verdict(modelo="296", field_paths=paths),
    )


__all__ = ["NUMERO_JUSTIFICANTE_PATH", "modelo_296_producer_profile"]
