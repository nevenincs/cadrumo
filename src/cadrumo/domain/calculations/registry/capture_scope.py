"""Derive the registry's AEAT capture answers, at publication and on any runtime miss.

The functions here are the one derivation of each answer the published capture
scope records (:mod:`.capture_scope_contract`): publication runs them over the
generation's whole selector space, and runtime runs them only for a question
the published scope cannot answer. They read nothing but the pinned authority.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Final

from ....core.errors.hierarchy import CadrumoError
from ....core.period import StandardPeriodCode
from .authority_store import SQLiteAuthorityReader, unretained_authority_loads
from .bindings_previous_filing import previous_filing_observation_requirements
from .capture_scope_contract import (
    CaptureScope,
    CaptureScopeContract,
    CaptureScopeSet,
    DeclarationCoordinate,
    derivation_digest,
)
from .errors import RegistrySnapshotError, RegistryValidationError
from .schema_extraction import ExtractionProfileDefinition, ExtractionSurface
from .snapshot_proof import module_source_closure

if TYPE_CHECKING:
    from .authority import PinnedAuthorityOperation
    from .schema import ModeloRevision, RegistrySnapshot

_DERIVATION_ROOT: Final = __name__
"""The module whose import closure publication records as the derivation code."""

_FILED_DECLARATIONS_READ_SURFACE: Final = "authenticated_read_surface"
_BORRADOR_MODELO: Final = "100"


def declares_filed_declarations_read_surface(revisions: Iterable[ModeloRevision]) -> bool:
    """Whether a covering registry revision authorizes the declarations-register read.

    ``revisions`` are the covering :class:`~cadrumo.domain.calculations.registry.schema.ModeloRevision` entries.
    """
    return any(
        ref.surface == _FILED_DECLARATIONS_READ_SURFACE and ref.id.endswith("filed-declarations-read")
        for revision in revisions
        for ref in revision.live_cross_references
    )


def filed_register_read_modelos(operation: PinnedAuthorityOperation, years: Sequence[int]) -> tuple[str, ...]:
    """Name, in registry order, each modelo the declarations register is read for in one of ``years``.

    A modelo is named when a revision whose directory selector covers one of
    ``years`` declares the filed-declarations read; only those revisions are
    hydrated. A modelo the registry cannot list or load is left out.
    """
    support = operation.supported_filing_years()
    keyed_years = tuple(support.projection_coordinate(year) for year in years)
    found: list[str] = []
    for modelo in operation.modelo_ids():
        try:
            directory = operation.modelo_directory(modelo)
            covering = (
                metadata.id
                for metadata in directory.revisions
                if any(metadata.period_selector.includes_year(year) for year in keyed_years)
            )
            if any(
                declares_filed_declarations_read_surface((operation.revision(modelo, revision_id),))
                for revision_id in covering
            ):
                found.append(modelo)
        except (RegistrySnapshotError, ValueError):
            continue
    return tuple(found)


def borrador_pdf_extraction_profile(snapshot: RegistrySnapshot) -> ExtractionProfileDefinition | None:
    """The one extraction profile ``snapshot`` declares for reading the AEAT draft PDF, or ``None``.

    ``None`` when the revision declares none, or more than one, so no draft
    can be read for it: an import refuses, and a comparison has nothing to
    compare.

    ``snapshot`` is the :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot` of the revision read.
    """
    profiles = tuple(
        profile
        for profile in snapshot.extraction_profiles.values()
        if profile.surface == ExtractionSurface.BORRADOR_PDF
    )
    return profiles[0] if len(profiles) == 1 else None


def borrador_import_profile(
    operation: PinnedAuthorityOperation, *, filing_year: int, period: str
) -> tuple[ModeloRevision, ExtractionProfileDefinition] | None:
    """The revision and draft-PDF extraction profile an import for ``filing_year`` reads with, or ``None``.

    ``None`` when the revision read for the year declares no single draft-PDF
    extraction profile, so an import for that year refuses. A year the
    registry cannot resolve at all raises its registry error.
    """
    snapshot = operation.reading_snapshot(_BORRADOR_MODELO, filing_year=filing_year, period=period)
    profile = borrador_pdf_extraction_profile(snapshot)
    return None if profile is None else (snapshot.revision, profile)


def borrador_import_year(operation: PinnedAuthorityOperation, filing_year: int) -> bool:
    """Whether an annual draft import can be read for ``filing_year``; a year the registry cannot resolve cannot."""
    try:
        resolved = borrador_import_profile(operation, filing_year=filing_year, period=StandardPeriodCode.ANNUAL.value)
    except (RegistrySnapshotError, RegistryValidationError):
        return False
    return resolved is not None


def declares_previous_filing_reads(
    operation: PinnedAuthorityOperation, modelo: str, filing_year: int, period: str
) -> bool:
    """Whether the filing-grade revision of one declaration takes values from earlier filings.

    The same filing-grade snapshot a source capture selects is asked, so the
    answer holds exactly where that capture has dependencies to read. A
    declaration the registry selects no filing-grade revision for reads none.
    """
    try:
        revision = operation.snapshot(modelo, filing_year=filing_year, period=period).revision
    except (RegistrySnapshotError, RegistryValidationError):
        return False
    return bool(previous_filing_observation_requirements(revision, filing_year=filing_year, period=period))


def _declared_cells(operation: PinnedAuthorityOperation, modelo: str, years: Sequence[int]) -> list[tuple[int, str]]:
    """The modelo's selectable ``(filing_year, period)`` cells: each declared period token of each year."""
    from .temporal import select_revision_metadata

    directory = operation.modelo_directory(modelo)
    periods = sorted({token for revision in directory.revisions for token in revision.period_selector.declared_periods})
    cells: list[tuple[int, str]] = []
    for filing_year in years:
        for period in periods:
            try:
                select_revision_metadata(directory, filing_year=filing_year, period=period, on=None)
            except CadrumoError:
                continue
            cells.append((filing_year, period))
    return cells


def derive_capture_scope(operation: PinnedAuthorityOperation) -> CaptureScopeSet:
    """Derive the capture answers for every supported filing year and declared selector cell.

    The years are the generation's support envelope; the cells are each
    modelo's declared period tokens in those years that the canonical temporal
    selection admits. A cell whose answer raises anything but the registry
    refusals the answer itself absorbs is not recorded, so runtime derives it
    and meets the same error. Components loaded here are not retained in the
    shared budget, one modelo at a time, so the sweep does not hold the whole
    registry decoded.
    """
    years = tuple(sorted(operation.supported_filing_years().years))
    with unretained_authority_loads(operation.reader):
        filed = {year: frozenset(filed_register_read_modelos(operation, (year,))) for year in years}
    with unretained_authority_loads(operation.reader):
        borrador = frozenset(year for year in years if borrador_import_year(operation, year))
    reads: dict[DeclarationCoordinate, bool] = {}
    for modelo in operation.modelo_ids():
        with unretained_authority_loads(operation.reader):
            for filing_year, period in _declared_cells(operation, modelo, years):
                try:
                    reads[(modelo, filing_year, period)] = declares_previous_filing_reads(
                        operation, modelo, filing_year, period
                    )
                except CadrumoError:
                    continue
    sources = module_source_closure((_DERIVATION_ROOT,))
    return CaptureScopeSet(
        contract=CaptureScopeContract(sources=sources, digest=derivation_digest(sources)),
        scope=CaptureScope(filed_register_modelos=filed, borrador_import_years=borrador, previous_filing_reads=reads),
    )


def published_capture_scope(operation: PinnedAuthorityOperation) -> CaptureScope | None:
    """Return the capture scope the operation's admitted database publishes, when this process may use it.

    ``None`` for a reader that is not an admitted published database, a
    database published without the scope, or one whose derivation code
    differs from this process's: the caller then derives the answer.
    """
    reader = operation.reader
    if not isinstance(reader, SQLiteAuthorityReader):
        return None
    reader.require_pin(operation.generation)
    return reader.capture_scope()


__all__ = [
    "borrador_import_profile",
    "borrador_import_year",
    "borrador_pdf_extraction_profile",
    "declares_filed_declarations_read_surface",
    "declares_previous_filing_reads",
    "derive_capture_scope",
    "filed_register_read_modelos",
    "published_capture_scope",
]
