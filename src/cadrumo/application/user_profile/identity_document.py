"""Which identity document the profile's own tax identifier is, and which fields concern its holder.

A detail printed on one kind of document only, such as the número de soporte
of a NIE, belongs to a taxpayer holding that document. The write door refuses
it for another holder and the overview does not offer it to one, both reading
the document from ``identity.tax_id`` through the one classification here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ...core.identity.documents import IdentityDocument, IdentityError, validate_identity
from ...domain.calculations.registry.tax_id_format import runtime_tax_id_format

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
    from ...domain.user_profile.schema import ProfileFieldDefinition

PROFILE_TAX_ID_PATH: Final = "identity.tax_id"
"""Where the profile states the taxpayer's own NIF, NIE or CIF."""


def profile_identity_document(
    values: Mapping[str, str],
    *,
    authority: GovernedFactSource | None = None,
) -> IdentityDocument | None:
    """Return the document the stated tax identifier is, or ``None`` while it is unstated or unreadable.

    An identifier the domain cannot classify decides nothing: a field limited
    to one document's holder stays offered and admitted until the identifier
    says which document the taxpayer holds.
    """
    raw = values.get(PROFILE_TAX_ID_PATH)
    if raw is None or not raw.strip():
        return None
    try:
        return validate_identity(raw.strip().upper(), runtime_tax_id_format(authority=authority))
    except IdentityError:
        return None


def field_concerns_document(field: ProfileFieldDefinition, document: IdentityDocument | None) -> bool:
    """Return whether ``field`` concerns the holder of ``document``.

    A field naming no documents concerns every taxpayer, and an undecided
    document excludes nobody.
    """
    return not field.identity_documents or document is None or document in field.identity_documents


__all__ = ["PROFILE_TAX_ID_PATH", "field_concerns_document", "profile_identity_document"]
