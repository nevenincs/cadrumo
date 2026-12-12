"""The published profile grounding: which modelos and provisions consume each profile key.

The grounding index depends only on the published registry and on the code
that inverts its profile bindings. Publication derives it once per generation
and records it, with the source closure of that code, in the published
database, covered by its physical digest; a runtime reader then answers it
from a few rows instead of decoding every revision.

At runtime the index is used only when the database was admitted by physical
digest and this process runs exactly the recorded closure. A database of an
earlier format, or a closure that changed, falls back to inverting the
registry through the same function.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from .capture_scope_contract import CaptureScopeContract

PROFILE_GROUNDING_DDL: Final[tuple[str, ...]] = (
    "CREATE TABLE profile_grounding_contract (singleton INTEGER PRIMARY KEY CHECK (singleton = 1), "
    "derivation_digest TEXT NOT NULL CHECK (length(derivation_digest) = 64)) STRICT",
    "CREATE TABLE profile_grounding_sources (module TEXT PRIMARY KEY, "
    "sha256 TEXT NOT NULL CHECK (length(sha256) = 64)) STRICT",
    "CREATE TABLE profile_grounding_keys (profile_key TEXT PRIMARY KEY CHECK (length(profile_key) > 0)) STRICT",
    "CREATE TABLE profile_grounding_members (profile_key TEXT NOT NULL "
    "REFERENCES profile_grounding_keys(profile_key), member_kind TEXT NOT NULL "
    "CHECK (member_kind IN ('modelo', 'legal_ref', 'source_ref')), member TEXT NOT NULL, "
    "PRIMARY KEY (profile_key, member_kind, member)) STRICT, WITHOUT ROWID",
)
"""The profile-grounding tables of a ``cadrumo-authority-sqlite-v8`` database, one statement each."""

PROFILE_GROUNDING_TABLES: Final[tuple[str, ...]] = (
    "profile_grounding_contract",
    "profile_grounding_sources",
    "profile_grounding_keys",
    "profile_grounding_members",
)
"""The table names :data:`PROFILE_GROUNDING_DDL` creates, in the same order."""

MODELO_MEMBER: Final = "modelo"
LEGAL_REF_MEMBER: Final = "legal_ref"
SOURCE_REF_MEMBER: Final = "source_ref"


@dataclass(frozen=True, slots=True)
class GroundingMembers:
    """The sorted modelos, legal references and source references grounding one profile key."""

    modelos: tuple[str, ...]
    legal_refs: tuple[str, ...]
    source_refs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PublishedProfileGrounding:
    """Everything publication writes into the profile-grounding tables.

    ``contract`` names the code that inverted the registry, with the same
    closure digest the capture scope records for its own derivation.
    """

    contract: CaptureScopeContract
    members: Mapping[str, GroundingMembers]


__all__ = [
    "LEGAL_REF_MEMBER",
    "MODELO_MEMBER",
    "PROFILE_GROUNDING_DDL",
    "PROFILE_GROUNDING_TABLES",
    "SOURCE_REF_MEMBER",
    "GroundingMembers",
    "PublishedProfileGrounding",
]
