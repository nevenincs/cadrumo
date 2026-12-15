"""Neutral parser boundary for modelo reconciliation evidence.

Application reconciliation consumes parsed filing observations. Inbound adapters
own PDF extraction and bind one parser implementation at the executable host.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from ...core.errors.hierarchy import InternalInvariantError
from ..operator_actions.invariant_verdicts import internal_invariant_verdict

if TYPE_CHECKING:
    from ...core.casilla_value_kind import CasillaValueKind
    from ...core.observed_header_fact import ObservedHeaderFact
    from ...core.period import Period
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.calculations.registry.schema import RegistrySnapshot
    from ...domain.justificante.schema import Justificante


class ReconciliationCasillaObservation(Protocol):
    """The numeric-or-text casilla facts reconciliation reads from a PDF."""

    @property
    def casilla_id(self) -> str:
        """Return the canonical casilla identifier."""
        ...

    @property
    def printed_value(self) -> object:
        """Return the parsed printed value, if any."""
        ...

    @property
    def source_page(self) -> int:
        """Return the one-based page carrying the observation."""
        ...

    @property
    def extraction_confidence(self) -> float:
        """Return the parser's bounded extraction confidence."""
        ...


class ReconciliationDeclaracionObservation(Protocol):
    """Minimal filed-declaración observation consumed by reconciliation."""

    @property
    def modelo(self) -> str:
        """Return the observed modelo code."""
        ...

    @property
    def period(self) -> Period:
        """Return the observed filing period."""
        ...

    @property
    def ejercicio(self) -> str:
        """Return the printed filing year."""
        ...

    @property
    def tax_id(self) -> str:
        """Return the printed taxpayer identifier."""
        ...

    @property
    def values(self) -> Sequence[ReconciliationCasillaObservation]:
        """Return the parsed casilla observations."""
        ...

    @property
    def extraction_profile_id(self) -> str:
        """Return the registry extraction-profile identifier."""
        ...

    @property
    def extraction_profile_provisional(self) -> bool:
        """Return whether the selected extraction profile is provisional."""
        ...

    @property
    def source_pdf_sha256(self) -> str:
        """Return the lowercase hex SHA-256 of the PDF bytes that were parsed."""
        ...


class FiledFicheroCasillaObservation(Protocol):
    """One casilla a filed fichero states, as the record design reads it."""

    @property
    def casilla_id(self) -> str:
        """Return the canonical casilla identifier."""
        ...

    @property
    def value(self) -> object:
        """Return the value the layout parsed."""
        ...

    @property
    def value_kind(self) -> CasillaValueKind:
        """Return whether the value is an amount, a yes/no or text."""
        ...


class FiledFicheroObservation(Protocol):
    """Every casilla, header fact and draft coordinate one filed fichero states."""

    @property
    def casillas(self) -> Sequence[FiledFicheroCasillaObservation]:
        """Return the casillas the fichero carries."""
        ...

    @property
    def headers(self) -> Sequence[ObservedHeaderFact]:
        """Return the header facts the fichero states, such as the tipo de declaración."""
        ...

    @property
    def draft_values(self) -> Mapping[str, str]:
        """Return the modelo, filing year and period code the fichero prints."""
        ...


class ReconciliationEvidenceParserPort(Protocol):
    """Inbound parsing capabilities required by reconciliation."""

    def parse_justificante(self, source: Path, *, operation: PinnedAuthorityOperation) -> Justificante:
        """Parse one local justificante PDF."""
        ...

    def parse_justificante_bytes(self, source: bytes, *, operation: PinnedAuthorityOperation) -> Justificante:
        """Parse one in-memory justificante PDF."""
        ...

    def parse_declaracion(
        self, source: Path, *, modelo: str, filing_year: int, period: str, operation: PinnedAuthorityOperation
    ) -> ReconciliationDeclaracionObservation:
        """Parse one local declaración PDF against its addressed work unit."""
        ...

    def parse_declaracion_bytes(
        self,
        source: bytes,
        *,
        modelo: str,
        filing_year: int,
        period: str,
        registry_snapshot: RegistrySnapshot | None,
        operation: PinnedAuthorityOperation,
    ) -> ReconciliationDeclaracionObservation:
        """Parse declaration bytes against a validated snapshot.

        Without a snapshot, the parser selects the registry design from the
        addressed modelo, filing year and period, as the path entry does.

        Core types:
        :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
        """
        ...

    def read_filed_fichero_bytes(
        self,
        source: bytes,
        *,
        registry_snapshot: RegistrySnapshot,
        operation: PinnedAuthorityOperation,
    ) -> FiledFicheroObservation:
        """Read a filed fichero through the snapshot's export layout.

        Raises :class:`~cadrumo.domain.calculations.registry.errors.RegistryValidationError`
        when the layout cannot read the bytes.

        ``registry_snapshot`` is the :class:`RegistrySnapshot` that supplies the layout.
        """
        ...


_BOUND_RECONCILIATION_EVIDENCE_PARSER: ContextVar[ReconciliationEvidenceParserPort] = ContextVar(
    "cadrumo_reconciliation_evidence_parser"
)


@contextmanager
def bind_reconciliation_evidence_parser(
    parser: ReconciliationEvidenceParserPort,
) -> Generator[ReconciliationEvidenceParserPort]:
    """Bind the inbound parser implementation for one host lifetime."""
    token = _BOUND_RECONCILIATION_EVIDENCE_PARSER.set(parser)
    try:
        yield parser
    finally:
        _BOUND_RECONCILIATION_EVIDENCE_PARSER.reset(token)


def reconciliation_evidence_parser() -> ReconciliationEvidenceParserPort:
    """Resolve the explicitly composed reconciliation parser."""
    try:
        return _BOUND_RECONCILIATION_EVIDENCE_PARSER.get()
    except LookupError as error:
        raise InternalInvariantError(
            "reconciliation evidence parsing has not been composed",
            precondition_verdict=internal_invariant_verdict("reconciliation_evidence_parser.composed"),
        ) from error


__all__ = [
    "FiledFicheroCasillaObservation",
    "FiledFicheroObservation",
    "ReconciliationCasillaObservation",
    "ReconciliationDeclaracionObservation",
    "ReconciliationEvidenceParserPort",
    "bind_reconciliation_evidence_parser",
    "reconciliation_evidence_parser",
]
