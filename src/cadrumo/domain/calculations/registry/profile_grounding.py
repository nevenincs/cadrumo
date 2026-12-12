"""Reverse grounding index from profile keys to their consuming registry bindings.

The interactive profile setup flow renders a legal-provenance zone on every
question page: which modelos consume the fact being asked, and under which
legal provisions. That grounding is never hand-authored — it is a projection
over the validated registry: every ``source = "profile"``
:class:`BindingDefinition` names the profile key(s) it consumes in its
selector and carries its own ``legal_refs`` / ``source_refs``, so the index
inverts that relation. Publication inverts it once per generation and
records it in the published database; the flow reads it at flow-compile
time.

Only value-consuming selector members contribute (the scalar ``profile_key``
and the composite ``profile_keys``). A ``required_when_profile_key`` gate
names a key to *test*, not to *file*, so counting it would over-claim the
gated key's legal basis; it is deliberately excluded.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Final

from pydantic import BaseModel, Field, ValidationError

from ....core.aggregation import BindingSourceKind
from ....core.modelo import Modelo
from ....core.models import STRICT_FROZEN_CONFIG
from .authority import PinnedAuthorityOperation
from .authority_store import SQLiteAuthorityReader, unretained_authority_loads
from .binding_selector_utils import provider_member
from .capture_scope_contract import CaptureScopeContract, derivation_digest
from .errors import RegistryValidationError
from .profile_bindings import ProfileProvider
from .profile_grounding_contract import GroundingMembers, PublishedProfileGrounding
from .schema import BindingDefinition
from .snapshot_proof import module_source_closure


def _runtime_object(value: object) -> object:
    """Capture a provider before retaining its malformed-boundary fallback."""
    return value


class ProfileKeyGrounding(BaseModel):
    """Union grounding for one profile key across every consuming binding.

    ``modelos`` names every modelo with at least one revision whose
    ``source = "profile"`` binding consumes the key; ``legal_refs`` and
    ``source_refs`` are the sorted unions of those bindings' grounding.
    """

    model_config = STRICT_FROZEN_CONFIG

    profile_key: str = Field(min_length=1)
    modelos: tuple[Modelo, ...]
    legal_refs: tuple[str, ...]
    source_refs: tuple[str, ...]


_GROUNDING_INDEX_CACHE_MAXSIZE = 4
_DERIVATION_ROOT: Final = __name__
"""The module whose import closure publication records as the code that inverted the registry."""

_grounding_index_cache: dict[str, Mapping[str, ProfileKeyGrounding]] = {}
_grounding_index_cache_lock = threading.Lock()


def build_profile_grounding_index(
    operation: PinnedAuthorityOperation,
) -> Mapping[str, ProfileKeyGrounding]:
    """Return every profile key's grounding: the modelos and provisions whose profile bindings consume it.

    A key never consumed by any profile binding is simply absent (the flow
    renders no legal zone for it: nothing is invented). The index of a
    published generation is read from the rows publication recorded for it.
    A database of an earlier format, one derived by code this process no
    longer runs, or a reader that is not a published database is inverted
    here, walking every revision the pinned generation publishes.

    Memoised per published logical generation in a small FIFO-bounded dict:
    at most :data:`_GROUNDING_INDEX_CACHE_MAXSIZE` entries are retained,
    evicting the oldest when a new generation is published into a
    long-running process.
    """
    cache_key = operation.generation.logical_generation
    with _grounding_index_cache_lock:
        cached = _grounding_index_cache.get(cache_key)
    if cached is not None:
        return cached
    published = published_profile_grounding(operation)
    if published is None:
        index = _grounding_from_members(_invert_profile_bindings(operation))
    else:
        index = _grounding_from_members(published.members)
    with _grounding_index_cache_lock:
        _grounding_index_cache[cache_key] = index
        while len(_grounding_index_cache) > _GROUNDING_INDEX_CACHE_MAXSIZE:
            del _grounding_index_cache[next(iter(_grounding_index_cache))]
    return index


def published_profile_grounding(operation: PinnedAuthorityOperation) -> PublishedProfileGrounding | None:
    """Return the grounding the operation's admitted database publishes, when this process may use it.

    ``None`` for a reader that is not an admitted published database, a
    database published without the grounding, or one whose derivation code
    differs from this process's: the caller then inverts the registry.
    """
    reader = operation.reader
    if not isinstance(reader, SQLiteAuthorityReader):
        return None
    reader.require_pin(operation.generation)
    return reader.profile_grounding()


def derive_profile_grounding(operation: PinnedAuthorityOperation) -> PublishedProfileGrounding:
    """Invert the generation's profile bindings for publication, recording the code that did it.

    Components loaded here are not retained in the shared budget, so the
    walk does not hold the whole registry decoded.
    """
    with unretained_authority_loads(operation.reader):
        members = _invert_profile_bindings(operation)
    sources = module_source_closure((_DERIVATION_ROOT,))
    return PublishedProfileGrounding(
        contract=CaptureScopeContract(sources=sources, digest=derivation_digest(sources)),
        members=members,
    )


def _fold_profile_bindings(
    bindings: Iterable[BindingDefinition],
    modelo_id: str,
    *,
    modelos: dict[str, set[str]],
    legal_refs: dict[str, set[str]],
    source_refs: dict[str, set[str]],
) -> None:
    """Add one revision's profile bindings to the per-key modelo, legal and source sets."""
    for binding in bindings:
        if binding.source is not BindingSourceKind.PROFILE:
            continue
        for key in binding_profile_keys(binding):
            modelos.setdefault(key, set()).add(modelo_id)
            legal_refs.setdefault(key, set()).update(binding.legal_refs)
            source_refs.setdefault(key, set()).update(binding.source_refs)


def _invert_profile_bindings(operation: PinnedAuthorityOperation) -> Mapping[str, GroundingMembers]:
    """Walk every published revision's bindings into each profile key's sorted grounding members."""
    modelos: dict[str, set[str]] = {}
    legal_refs: dict[str, set[str]] = {}
    source_refs: dict[str, set[str]] = {}
    for modelo_id, revision_id in operation.revision_ids():
        _fold_profile_bindings(
            operation.revision(modelo_id, revision_id).bindings,
            modelo_id,
            modelos=modelos,
            legal_refs=legal_refs,
            source_refs=source_refs,
        )
    return {
        key: GroundingMembers(
            modelos=tuple(sorted(modelos[key])),
            legal_refs=tuple(sorted(legal_refs[key])),
            source_refs=tuple(sorted(source_refs[key])),
        )
        for key in sorted(modelos)
    }


def _grounding_from_members(members: Mapping[str, GroundingMembers]) -> Mapping[str, ProfileKeyGrounding]:
    # Every reader of a generation shares this index, so none may change it for the others.
    return MappingProxyType(
        {
            key: ProfileKeyGrounding(
                profile_key=key,
                modelos=tuple(Modelo(code) for code in grounding.modelos),
                legal_refs=grounding.legal_refs,
                source_refs=grounding.source_refs,
            )
            for key, grounding in sorted(members.items())
        }
    )


def binding_profile_keys(binding: BindingDefinition) -> tuple[str, ...]:
    """Return the value-consuming profile keys named by a profile binding's selector.

    Only value-consuming selector members contribute: the scalar
    ``profile_key`` and the composite ``profile_keys``. A
    ``required_when_profile_key`` gate names a key to TEST, not to file, so
    including it would over-claim that key's legal basis.

    Shared with the surfaces that must name the profile fact behind an
    unresolved profile binding, rather than the binding's own identifier - the
    grounding index below inverts the same relation across the whole
    registry, and a per-binding caller needs the same extraction without
    building that index.
    """
    selector = _runtime_object(binding.provider)
    if isinstance(selector, BaseModel) and not isinstance(selector, ProfileProvider):
        # A different binding-source family's selector (manual_input, relation,
        # ...); its shape never carries a profile key, so no read is needed.
        return ()
    if not isinstance(selector, ProfileProvider):
        if binding.source is not BindingSourceKind.PROFILE:
            return ()
        # A ``source = "profile"`` binding whose selector has not been
        # hydrated into the typed model by construction (e.g. built via
        # ``model_construct``). Re-validate through the declared model --
        # ``ProfileProvider`` -- rather than reading the raw mapping with
        # string-literal keys, so a field the model no longer declares fails
        # loud instead of silently under-reporting this key's grounding.
        try:
            selector = provider_member(binding, ProfileProvider)
        except ValidationError as exc:
            raise RegistryValidationError(
                f"binding {binding.id!r} has malformed profile selector: {exc}",
            ) from exc
    scalar = (selector.profile_key,) if selector.profile_key is not None else ()
    return scalar + tuple(selector.profile_keys)


__all__ = [
    "ProfileKeyGrounding",
    "binding_profile_keys",
    "build_profile_grounding_index",
    "derive_profile_grounding",
    "published_profile_grounding",
]
