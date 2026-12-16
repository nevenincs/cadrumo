"""Convenio doble imposición limitation-of-benefits advisory for M210 verification.

A bilateral double-taxation treaty (CDI) rate override is only available to a
filer who actually satisfies the treaty's residence and beneficial-ownership
conditions; several CDIs bundled in this project's corpus (see e.g. the
Spain-Germany art. 11 exemption, ``convenio-es-de-2011:art-11``, which
conditions source-state exemption on the recipient being the "beneficiario
efectivo" of the interest) restrict the benefit to a genuine beneficial owner,
and the wider OECD Model Convention limitation-of-benefits (LOB) concept
further restricts treaty relief for entities lacking economic substance in
their state of residence. The engine has no way to verify beneficial ownership
or substance from a filer-supplied ``country_of_fiscal_residence`` alone, so
whenever a Convenio override is actually applied to a Modelo 210 rate this
module surfaces a non-blocking :class:`ModeloVerificationFinding` telling the
operator to confirm LOB eligibility against the specific treaty text — never
silently trusting the residence declaration (``no-silent-under-declaration``).

The advisory is derived from the canonical ``irnr.convenio.override`` fact and
the filer's :class:`~domain.deadlines.models.TaxpayerProfile`
``country_of_fiscal_residence``.

See Also:
    :func:`~application.modelo.m210_rate.resolve_m210_rate`
        Application-layer replay of the same tipo-de-gravamen resolution path;
        this advisory reads the same governed fact to detect a matched override.
    :func:`~application.modelo.verification_revision_findings.collect_revision_verification_findings`
        Verification collector that appends this advisory beside the DT 12ª /
        art. 20 / art. 52 advisories using the same non-blocking mechanism.
    ``irnr.convenio.override``
        Cross-cutting treaty-override governed fact whose typed query detects a
        matched treaty row.

Core types:
:class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date

from ...core.casilla_id import CasillaId
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.calculations.registry.irnr_tipo_renta import require_tipo_renta_irnr
from ...domain.calculations.registry.schema import RegistrySnapshot
from ...domain.deadlines.models import TaxpayerProfile
from ...domain.modelos.errors import ModeloError
from ...domain.modelos.verification_report import (
    ModeloVerificationFinding,
    ModeloVerificationFindingKind,
    ModeloVerificationFindingSeverity,
)
from .calculation_input_refusal_doors import semantic_role_ambiguous_verdict
from .m210_convenio_facts import resolve_m210_convenio_override
from .semantic_role_resolution import AmbiguousSemanticRoleCasillaError, casilla_id_for_unique_semantic_role

_IRNR_TIPO_RENTA_ROLE = "irnr_tipo_renta"


def m210_convenio_lob_advisory_finding(
    snapshot: RegistrySnapshot,
    profile: TaxpayerProfile,
    input_values_by_casilla_id: Mapping[CasillaId, str],
    *,
    devengo_date: date,
    operation: PinnedAuthorityOperation,
) -> ModeloVerificationFinding | None:
    """Warn to confirm treaty LOB eligibility when a Convenio override applies.

    Fires only when the profile declares a ``country_of_fiscal_residence`` AND
    the canonical fact authority resolves a treaty override row at
    ``devengo_date`` for ``(country, tipo_renta)`` — i.e.
    only when treaty-based relief is genuinely being claimed, never for a filer
    on the plain TRLIRNR domestic baseline. The finding is ADVISORY because
    beneficial-ownership and limitation-of-benefits eligibility depend on facts
    (economic substance, ownership chain) this engine cannot verify from the
    profile alone; a legitimately-eligible treaty claim must remain permissible
    (``no-silent-under-declaration``). Grounded generically in the OECD Model
    Convention limitation-of-benefits framework plus the matched treaty's own
    beneficial-ownership article when the row carries one.

    ``snapshot`` is a :class:`RegistrySnapshot`; ``profile`` is a :class:`TaxpayerProfile`.
    """
    country = profile.country_of_fiscal_residence
    if not (country is not None and country):
        return None

    try:
        tipo_renta_id = casilla_id_for_unique_semantic_role(snapshot, _IRNR_TIPO_RENTA_ROLE)
    except AmbiguousSemanticRoleCasillaError as exc:
        raise ModeloError(
            str(exc),
            translated_message="application.modelo.errors.semantic_role_ambiguous",
            context=exc.ambiguity.context(),
            precondition_verdict=semantic_role_ambiguous_verdict(exc.ambiguity.semantic_role),
        ) from exc

    if tipo_renta_id is None:
        return None

    tipo_renta_raw = input_values_by_casilla_id.get(tipo_renta_id, "")
    try:
        tipo_renta = require_tipo_renta_irnr(tipo_renta_raw, authority=operation)
    except RegistryValidationError:
        return None

    override = resolve_m210_convenio_override(
        country_code=country,
        tipo_renta=tipo_renta,
        devengo_date=devengo_date,
        operation=operation,
    )
    if override is None:
        return None

    return ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.ADVISORY,
        severity=ModeloVerificationFindingSeverity.WARNING,
        casilla_id=tipo_renta_id,
        message_locale_key="application.modelo.findings.m210_convenio_lob_advisory",
        message_facts={
            "country_code": override.country_code,
            "document_id": override.document_id,
            "tipo_renta_code": tipo_renta.value,
        },
        legal_refs=override.fact.legal_refs,
        source_refs=override.fact.source_refs,
    )


__all__ = ["m210_convenio_lob_advisory_finding"]
