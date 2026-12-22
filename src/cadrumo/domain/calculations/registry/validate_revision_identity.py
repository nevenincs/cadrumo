"""Revision identity and completeness validation helpers.

Checks for duplicate ids, cross-kind primary-id collisions, and
empty-payload violations within a single :class:`ModeloRevision`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from ....core.export_layout_format import ExportLayoutFormat

if TYPE_CHECKING:
    from .schema import ModeloRevision
    from .schema_surfaces import CalculationCompletenessManifest, CasillaDefinition


def duplicates(values: Iterable[str]) -> set[str]:
    """Return the values that occur more than once."""
    seen: set[str] = set()
    dupes: set[str] = set()
    for value in values:
        if value in seen:
            dupes.add(value)
        seen.add(value)
    return dupes


_RECORD_ID_KINDS: tuple[tuple[str, str], ...] = (
    ("casilla", "casillas"),
    ("formula", "formulas"),
    ("binding", "bindings"),
    ("parameter", "parameters"),
    ("export layout", "export_layouts"),
    ("extraction profile", "extraction_profiles"),
    ("cross-reference", "live_cross_references"),
    ("workbook parity reference", "workbook_parity_refs"),
    ("verification expectation", "verification_expectations"),
    ("application link", "application_links"),
    ("deadline window", "deadline_windows"),
    ("filing schedule", "filing_schedules"),
    ("construct", "constructs"),
    ("dependency classification", "dependency_classifications"),
)


def collect_record_id_lists(revision: ModeloRevision) -> dict[str, list[str]]:
    """Return the record ids a revision declares, listed by record kind."""
    return {kind: [record.id for record in getattr(revision, attr)] for kind, attr in _RECORD_ID_KINDS}


def _emit_per_kind_duplicate_failures(
    failures: list[str],
    prefix: str,
    ids_by_kind: Mapping[str, list[str]],
) -> None:
    for kind, ids in ids_by_kind.items():
        for duplicate in sorted(duplicates(ids)):
            failures.append(f"{prefix}: duplicate {kind} id {duplicate!r}")


_PRIMARY_ID_KINDS: frozenset[str] = frozenset(kind for kind, _ in _RECORD_ID_KINDS)


def _emit_combined_primary_id_failures(
    failures: list[str],
    prefix: str,
    ids_by_kind: Mapping[str, list[str]],
) -> None:
    owners_by_id: dict[str, list[str]] = {}
    for kind, _attr in _RECORD_ID_KINDS:
        if kind not in _PRIMARY_ID_KINDS:
            continue
        for record_id in ids_by_kind[kind]:
            owners_by_id.setdefault(record_id, []).append(kind)
    for duplicate, owners in sorted(owners_by_id.items()):
        if len(owners) > 1:
            failures.append(f"{prefix}: duplicate registry id {duplicate!r} shared by {', '.join(owners)}")


def _emit_duplicate_export_ref_failures(
    failures: list[str],
    prefix: str,
    revision: ModeloRevision,
) -> None:
    owners_by_export_ref: dict[str, list[str]] = {}
    for casilla in revision.casillas:
        for export_ref in casilla.export_refs:
            owners_by_export_ref.setdefault(export_ref, []).append(casilla.id)
    for export_ref, owners in sorted(owners_by_export_ref.items()):
        if len(owners) <= 1:
            continue
        failures.append(
            f"{prefix}: export field {export_ref!r} is declared by multiple casillas {sorted(owners)!r}",
        )


def revision_reference_identity_failures(prefix: str, revision: ModeloRevision) -> tuple[str, ...]:
    """Return :class:`ModeloRevision` identity failures that make references ambiguous."""
    failures: list[str] = []
    ids_by_kind = collect_record_id_lists(revision)
    _emit_per_kind_duplicate_failures(failures, prefix, ids_by_kind)
    _emit_combined_primary_id_failures(failures, prefix, ids_by_kind)
    failures.extend(revision_casilla_identity_failures(prefix, revision))
    _emit_duplicate_export_ref_failures(failures, prefix, revision)
    return tuple(failures)


def declared_repeated_casilla_numbers(revision: ModeloRevision) -> frozenset[str]:
    """Return the segment-less casilla numbers whose repetition an XML layout declares.

    A number is declared repeated only when the official dictionary prints it
    on several rows and every casilla holding it is the declared target of a
    dictionary row in an XML layout of ``revision``. The target itself is held
    to its dictionary row, line and XSD element where the dictionary is read.

    Parameter types: ``revision`` (:class:`~cadrumo.domain.calculations.registry.schema.ModeloRevision`).
    """
    targeted = {
        target.casilla_id
        for layout in revision.export_layouts
        if layout.format is ExportLayoutFormat.XML_DICTIONARY
        for target in layout.dictionary_row_targets
    }
    holders: dict[str, list[str]] = {}
    for casilla in revision.casillas:
        if casilla.segmento is None:
            holders.setdefault(casilla.number, []).append(casilla.id)
    return frozenset(
        number for number, ids in holders.items() if len(ids) > 1 and all(casilla_id in targeted for casilla_id in ids)
    )


def manifest_record_design_metadata_failures(
    prefix: str,
    manifest: CalculationCompletenessManifest,
    *,
    declared_repeats: frozenset[str],
) -> tuple[str, ...]:
    """Return the duplicate reviewed segment/number metadata a manifest declares.

    The manifest cannot tell a number the official dictionary prints on several
    rows from a mistake, so the judgement belongs here, where the revision's
    declared repeats are known. A manifest entry is checked against the casilla
    it references, so a number repeated only by a declared repeat is not a
    duplicate.
    """
    metadata_pairs = Counter(
        casilla.record_design_metadata()
        for casilla in manifest.casillas
        if casilla.segmento is not None or casilla.number not in declared_repeats
    )
    repeated = sorted(
        (pair for pair, count in metadata_pairs.items() if count > 1), key=lambda pair: (pair[0] or "", pair[1])
    )
    if not repeated:
        return ()
    rendered = ", ".join(
        f"{number!r}" if segmento is None else f"{number!r} within segmento {segmento!r}"
        for segmento, number in repeated
    )
    return (
        f"{prefix}: calculation-completeness manifest declares duplicate casilla record-design metadata: {rendered}",
    )


def revision_casilla_identity_failures(prefix: str, revision: ModeloRevision) -> tuple[str, ...]:
    """Return :class:`ModeloRevision` casilla identity failures."""
    failures: list[str] = []
    if revision.completeness_manifest is not None:
        failures.extend(
            manifest_record_design_metadata_failures(
                prefix,
                revision.completeness_manifest,
                declared_repeats=declared_repeated_casilla_numbers(revision),
            ),
        )
    _emit_casilla_metadata_uniqueness_failures(failures, prefix, revision)
    _emit_ambiguous_bare_casilla_id_failures(failures, prefix, revision)
    _emit_ambiguous_casilla_reference_token_failures(failures, prefix, revision)
    return tuple(failures)


def _emit_ambiguous_bare_casilla_id_failures(
    failures: list[str],
    prefix: str,
    revision: ModeloRevision,
) -> None:
    """Reject bare casilla ids when a printed number is reused."""
    owners_by_printed_number: dict[str, list[tuple[str, str | None]]] = {}
    for casilla in revision.casillas:
        owners_by_printed_number.setdefault(casilla.number, []).append((casilla.id, casilla.segmento))
    declared_repeats = declared_repeated_casilla_numbers(revision)

    for number, owners in sorted(owners_by_printed_number.items()):
        if len(owners) <= 1 or number in declared_repeats:
            continue
        ambiguous_owner_ids = sorted(
            casilla_id for casilla_id, segmento in owners if segmento is None or casilla_id == number
        )
        if not ambiguous_owner_ids:
            continue
        candidate_ids = sorted(casilla_id for casilla_id, _ in owners)
        failures.append(
            f"{prefix}: casilla number {number!r} is reused by multiple casillas; "
            f"ambiguous bare casilla ids {ambiguous_owner_ids!r} must declare a "
            f"segment-qualified casilla id and segmento (candidates {candidate_ids!r})",
        )


def _primary_id_owners(revision: ModeloRevision) -> dict[str, list[str]]:
    """Index every primary record id by the record kinds that declare it."""
    ids_by_kind = collect_record_id_lists(revision)
    owners_by_id: dict[str, list[str]] = {}
    for kind, _attr in _RECORD_ID_KINDS:
        if kind not in _PRIMARY_ID_KINDS:
            continue
        for record_id in ids_by_kind[kind]:
            owners_by_id.setdefault(record_id, []).append(kind)
    return owners_by_id


def _casilla_metadata_tokens(casilla: CasillaDefinition) -> list[tuple[str, str | None]]:
    """Return the display/export tokens that may collide with a primary id."""
    tokens: list[tuple[str, str | None]] = [
        ("number", casilla.number),
        ("form_number", casilla.form_number),
    ]
    tokens.extend(("export_ref", export_ref) for export_ref in casilla.export_refs)
    return tokens


def _casilla_metadata_owners(revision: ModeloRevision) -> dict[str, list[str]]:
    """Index non-canonical casilla metadata tokens by their owning casilla."""
    metadata_owners: dict[str, list[str]] = {}
    declared_repeats = declared_repeated_casilla_numbers(revision)
    for casilla in revision.casillas:
        for kind, token in _casilla_metadata_tokens(casilla):
            if token is None or token == casilla.id:
                continue
            if kind == "number" and casilla.segmento is None and token in declared_repeats:
                continue
            metadata_owners.setdefault(token, []).append(f"{kind} metadata for casilla {casilla.id!r}")
    return metadata_owners


def _emit_ambiguous_casilla_reference_token_failures(
    failures: list[str],
    prefix: str,
    revision: ModeloRevision,
) -> None:
    """Reject a token that is a primary id and casilla display/export metadata."""
    primary_id_owners = _primary_id_owners(revision)
    metadata_owners = _casilla_metadata_owners(revision)

    for token, owners in sorted(metadata_owners.items()):
        primary_owners = primary_id_owners.get(token)
        if primary_owners is None:
            continue
        failures.append(
            f"{prefix}: casilla reference token {token!r} is ambiguous; it is "
            f"{', '.join(sorted(primary_owners))} id {token!r} and {', '.join(sorted(owners))}",
        )


def _emit_casilla_metadata_uniqueness_failures(
    failures: list[str],
    prefix: str,
    revision: ModeloRevision,
) -> None:
    """Append failures for duplicate ``(segmento, number)`` metadata pairs.

    ``casilla.id`` is canonical; ``number`` is AEAT/display metadata.
    With ``segmento`` unset, the pair preserves single-segment
    duplicate-number failures, except for a number the official dictionary
    prints on several rows, whose every casilla is the declared target of a
    row (see :func:`declared_repeated_casilla_numbers`).
    """
    declared_repeats = declared_repeated_casilla_numbers(revision)
    pairs = [
        (casilla.segmento, casilla.number)
        for casilla in revision.casillas
        if casilla.segmento is not None or casilla.number not in declared_repeats
    ]
    seen: set[tuple[str | None, str]] = set()
    reported: set[tuple[str | None, str]] = set()
    for pair in pairs:
        if pair in seen and pair not in reported:
            reported.add(pair)
        seen.add(pair)
    for segmento, number in sorted(reported, key=lambda item: (item[0] or "", item[1])):
        if segmento is None:
            failures.append(f"{prefix}: duplicate casilla number {number!r}")
        else:
            failures.append(f"{prefix}: duplicate casilla number {number!r} within segmento {segmento!r}")


def emit_revision_payload_failures(
    failures: list[str],
    prefix: str,
    revision: ModeloRevision,
) -> None:
    """Append a failure when a revision declares no casilla."""
    if revision.casillas:
        return
    failures.append(
        f"{prefix}: revision must declare at least one casilla; zero-casilla "
        "revisions are unsupported placeholder definitions",
    )
