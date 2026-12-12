"""The published capture scope: registry answers that publication derives once per generation.

Which modelos the filed-declarations register read serves for a filing year,
which years a Borrador 100 import can read, and whether a declaration's
filing-grade revision reads earlier filings depend only on the published
registry and on the code that derives them. Publication derives them for the
generation's whole selector space and records them, with the source closure of
that code, in the published database, covered by its physical digest.

At runtime an answer is used only when the database was admitted by physical
digest and this process runs exactly the recorded closure. A database without
the tables, a closure that changed or a question outside the swept space falls
back to deriving the answer from the registry through the same functions.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from threading import Lock
from typing import Final

from ....core.hashing import canonical_json_bytes, sha256_hex
from .snapshot_proof import ValidatorSource, sources_match

CAPTURE_SCOPE_DDL: Final[tuple[str, ...]] = (
    "CREATE TABLE capture_scope_contract (singleton INTEGER PRIMARY KEY CHECK (singleton = 1), "
    "derivation_digest TEXT NOT NULL CHECK (length(derivation_digest) = 64)) STRICT",
    "CREATE TABLE capture_scope_sources (module TEXT PRIMARY KEY, "
    "sha256 TEXT NOT NULL CHECK (length(sha256) = 64)) STRICT",
    "CREATE TABLE capture_scope_years (filing_year INTEGER PRIMARY KEY, "
    "borrador_import INTEGER NOT NULL CHECK (borrador_import IN (0, 1))) STRICT",
    "CREATE TABLE capture_scope_filed_register (filing_year INTEGER NOT NULL "
    "REFERENCES capture_scope_years(filing_year), modelo_id TEXT NOT NULL, "
    "PRIMARY KEY (filing_year, modelo_id)) STRICT, WITHOUT ROWID",
    "CREATE TABLE capture_scope_previous_filing_reads (modelo_id TEXT NOT NULL, filing_year INTEGER NOT NULL, "
    "period TEXT NOT NULL, declares INTEGER NOT NULL CHECK (declares IN (0, 1)), "
    "PRIMARY KEY (modelo_id, filing_year, period)) STRICT, WITHOUT ROWID",
)
"""The capture-scope tables of a ``cadrumo-authority-sqlite-v7`` database, one statement each."""

CAPTURE_SCOPE_TABLES: Final[tuple[str, ...]] = (
    "capture_scope_contract",
    "capture_scope_sources",
    "capture_scope_years",
    "capture_scope_filed_register",
    "capture_scope_previous_filing_reads",
)
"""The table names :data:`CAPTURE_SCOPE_DDL` creates, in the same order."""

_DERIVATION_DIGEST_SCHEMA: Final = "cadrumo-capture-scope-derivation-closure/v1"

type DeclarationCoordinate = tuple[str, int, str]
"""A declaration's modelo, filing year and registry period token."""


def derivation_digest(sources: Iterable[ValidatorSource]) -> str:
    """Return the digest naming one derivation closure, independent of source order."""
    ordered = sorted((source.module, source.sha256) for source in sources)
    return sha256_hex(
        canonical_json_bytes({"schema": _DERIVATION_DIGEST_SCHEMA, "sources": [list(item) for item in ordered]})
    )


@dataclass(frozen=True, slots=True)
class CaptureScopeContract:
    """The derivation code under which a database's capture scope holds."""

    sources: tuple[ValidatorSource, ...]
    digest: str


@dataclass(frozen=True, slots=True)
class CaptureScope:
    """The registry's capture answers for every swept filing year and declared selector cell."""

    filed_register_modelos: Mapping[int, frozenset[str]]
    """Per swept filing year, the modelos whose covering revision declares the filed-declarations read."""
    borrador_import_years: frozenset[int]
    """The swept filing years whose annual Modelo 100 revision declares one draft-PDF extraction profile."""
    previous_filing_reads: Mapping[DeclarationCoordinate, bool]
    """Per swept declaration coordinate, whether its filing-grade revision reads earlier filings."""

    def covers_years(self, years: Iterable[int]) -> bool:
        """Say whether every one of ``years`` was swept."""
        return all(year in self.filed_register_modelos for year in years)

    def filed_register_modelos_for(self, years: Iterable[int], *, registry_order: Sequence[str]) -> tuple[str, ...]:
        """Name, in ``registry_order``, each modelo served for at least one of the swept ``years``."""
        served: frozenset[str] = frozenset[str]().union(*(self.filed_register_modelos[year] for year in years))
        return tuple(modelo for modelo in registry_order if modelo in served)


@dataclass(frozen=True, slots=True)
class CaptureScopeSet:
    """Everything publication writes into the capture-scope tables."""

    contract: CaptureScopeContract
    scope: CaptureScope


_contract_matches: dict[str, bool] = {}
_contract_matches_lock = Lock()


def runtime_derivation_matches(contract: CaptureScopeContract) -> bool:
    """Return whether this process runs exactly the derivation code that produced ``contract``.

    Only the recorded modules are re-hashed, once per process for each
    digest: a new import can enter the closure only through an edit to a
    module already in it. A contract whose digest does not name its own
    sources, and any missing, unreadable or differing module, say no.
    """
    if not contract.sources or derivation_digest(contract.sources) != contract.digest:
        return False
    with _contract_matches_lock:
        known = _contract_matches.get(contract.digest)
        if known is None:
            known = sources_match(contract.sources)
            _contract_matches[contract.digest] = known
        return known


__all__ = [
    "CAPTURE_SCOPE_DDL",
    "CAPTURE_SCOPE_TABLES",
    "CaptureScope",
    "CaptureScopeContract",
    "CaptureScopeSet",
    "DeclarationCoordinate",
    "derivation_digest",
    "runtime_derivation_matches",
]
