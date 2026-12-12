"""The published applicability rules: the rule fragment each modelo's revisions first declare.

A modelo's applicability rule is the first ``applicability`` fragment its
revisions declare in directory order. Finding it decodes whole revisions,
the largest components a generation holds, so a cold calendar paid seconds
for a few dozen small fragments. Publication selects each modelo's fragment
once per generation and records it, with the source closure of the code that
selected it, in the published database, covered by its physical digest.

At runtime a fragment is used only when the database was admitted by
physical digest and this process runs exactly the recorded closure. A
database of an earlier format, or a closure that changed, falls back to
selecting the fragment from the decoded revisions through the same function.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from .capture_scope_contract import CaptureScopeContract

APPLICABILITY_RULE_DDL: Final[tuple[str, ...]] = (
    "CREATE TABLE applicability_rule_contract (singleton INTEGER PRIMARY KEY CHECK (singleton = 1), "
    "derivation_digest TEXT NOT NULL CHECK (length(derivation_digest) = 64)) STRICT",
    "CREATE TABLE applicability_rule_sources (module TEXT PRIMARY KEY, "
    "sha256 TEXT NOT NULL CHECK (length(sha256) = 64)) STRICT",
    "CREATE TABLE applicability_rules (modelo_id TEXT PRIMARY KEY CHECK (length(modelo_id) > 0), "
    "revision_id TEXT, fragment TEXT, "
    "CHECK ((revision_id IS NULL) = (fragment IS NULL))) STRICT",
)
"""The applicability-rule tables of a ``cadrumo-authority-sqlite-v8`` database, one statement each."""

APPLICABILITY_RULE_TABLES: Final[tuple[str, ...]] = (
    "applicability_rule_contract",
    "applicability_rule_sources",
    "applicability_rules",
)
"""The table names :data:`APPLICABILITY_RULE_DDL` creates, in the same order."""


@dataclass(frozen=True, slots=True)
class DeclaredApplicabilityFragment:
    """The revision that first declares a modelo's applicability rule, and the fragment as canonical JSON."""

    revision_id: str
    fragment_json: str


@dataclass(frozen=True, slots=True)
class PublishedApplicabilityRules:
    """Everything publication writes into the applicability-rule tables.

    ``fragments`` holds every modelo of the generation; ``None`` where no
    revision of the modelo declares a rule.
    """

    contract: CaptureScopeContract
    fragments: Mapping[str, DeclaredApplicabilityFragment | None]


__all__ = [
    "APPLICABILITY_RULE_DDL",
    "APPLICABILITY_RULE_TABLES",
    "DeclaredApplicabilityFragment",
    "PublishedApplicabilityRules",
]
