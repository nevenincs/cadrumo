"""Select each modelo's declared applicability fragment, at publication and on any runtime miss.

:func:`declared_applicability_fragment` is the one selection of the fragment
the published applicability rules record (:mod:`.applicability_rule_contract`):
publication runs it for every modelo of the generation, and runtime runs it
only when the published database cannot answer.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from .applicability_rule_contract import DeclaredApplicabilityFragment, PublishedApplicabilityRules
from .authority_store import SQLiteAuthorityReader, unretained_authority_loads
from .capture_scope_contract import CaptureScopeContract, derivation_digest
from .schema_revision_members import ApplicabilityRuleDefinition
from .snapshot_proof import module_source_closure

if TYPE_CHECKING:
    from .authority import PinnedAuthorityOperation

_DERIVATION_ROOT: Final = __name__
"""The module whose import closure publication records as the code that selected the fragments."""


def declared_applicability_fragment(
    operation: PinnedAuthorityOperation, modelo_id: str
) -> tuple[str, ApplicabilityRuleDefinition] | None:
    """The first applicability fragment ``modelo_id``'s revisions declare in directory order, with its revision.

    ``None`` when no revision of the modelo declares one. Every revision up to
    the declaring one is decoded whole.
    """
    for metadata in operation.modelo_directory(modelo_id).revisions:
        revision = operation.revision(modelo_id, metadata.id)
        if revision.applicability:
            return metadata.id, revision.applicability[0]
    return None


def published_applicability_fragment(
    operation: PinnedAuthorityOperation, modelo_id: str
) -> tuple[bool, ApplicabilityRuleDefinition | None]:
    """Answer ``modelo_id``'s declared fragment from the published rules, without decoding a revision.

    The first item says whether the published database answered: it does not
    for a reader that is not an admitted published database, a database of an
    earlier format, one whose selection code differs from this process's, or
    a modelo it does not record. The caller then selects the fragment itself.
    """
    reader = operation.reader
    if not isinstance(reader, SQLiteAuthorityReader):
        return False, None
    reader.require_pin(operation.generation)
    published = reader.applicability_rules()
    if published is None or modelo_id not in published.fragments:
        return False, None
    declared = published.fragments[modelo_id]
    if declared is None:
        return True, None
    return True, ApplicabilityRuleDefinition.model_validate_json(declared.fragment_json)


def derive_applicability_rules(operation: PinnedAuthorityOperation) -> PublishedApplicabilityRules:
    """Select every modelo's declared fragment for publication, recording the code that selected it.

    Components loaded here are not retained in the shared budget, one modelo
    at a time, so the selection does not hold the whole registry decoded.
    """
    fragments: dict[str, DeclaredApplicabilityFragment | None] = {}
    for modelo_id in operation.modelo_ids():
        with unretained_authority_loads(operation.reader):
            declared = declared_applicability_fragment(operation, modelo_id)
        fragments[modelo_id] = (
            None
            if declared is None
            else DeclaredApplicabilityFragment(revision_id=declared[0], fragment_json=declared[1].model_dump_json())
        )
    sources = module_source_closure((_DERIVATION_ROOT,))
    return PublishedApplicabilityRules(
        contract=CaptureScopeContract(sources=sources, digest=derivation_digest(sources)),
        fragments=fragments,
    )


__all__ = [
    "declared_applicability_fragment",
    "derive_applicability_rules",
    "published_applicability_fragment",
]
