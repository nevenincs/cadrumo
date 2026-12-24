"""Filed-declaration observation and registry interpretation helpers.

The Sede capture path resolves a
:class:`RegistrySnapshot` through
:class:`ValidatedRegistryAuthority`,
interprets its :class:`ModeloRevision`, and
materialises filed rows as provenance-bearing
:class:`CasillaObservation` records.

See Also:
    :meth:`~adapters.outbound.aeat.sede.declarations.DeclaracionesRegisterSession.capture_observation`
        Browser capture surface that produces filed-declaration observations.
    :func:`registry_observation_from_filed_declaration`
        Conversion boundary from Sede observations to registry observations.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal, Protocol
from urllib.parse import urlsplit

from pydantic import AnyHttpUrl

from .....application.live.expedientes_ports import ExpedientesDeclaration
from .....application.modelo.reconciliation_parsing import reconciliation_evidence_parser
from .....core.casilla_id import CasillaId
from .....core.casilla_value_kind import CasillaValueKind
from .....core.config import Settings
from .....core.export_layout_format import ExportLayoutFormat
from .....core.external_constants import JSON_MIME_TYPE
from .....core.hashing import canonical_json_bytes, sha256_hex
from .....core.i18n.render import tr
from .....core.logging import get_logger
from .....core.modelo import Modelo
from .....core.observed_header_fact import ObservedHeaderFact
from .....core.period import Period
from .....core.time.clock import now
from .....domain.calculations.registry.binding_targets import revision_bindings_by_id
from .....domain.calculations.registry.bindings import CasillaObservation, RegistryModeloObservation
from .....domain.calculations.registry.casilla_membership import casillas_by_id
from .....domain.calculations.registry.errors import (
    RegistrySnapshotError,
    RegistryValidationError,
)
from .....domain.calculations.registry.export import resolve_export_layout
from .....domain.calculations.registry.export_parse import parse_filed_payload
from .....domain.calculations.registry.export_parse_models import ParsedExportFieldValue
from .....domain.calculations.registry.filing_kind_marker import FilingKindMarkerRole, filing_kind_marker_role
from .....domain.calculations.registry.form_codes import form_for_role
from .....domain.calculations.registry.iva_compensation_annual_partition_bindings import (
    M303_COMPENSATION_AVAILABLE_CASILLA,
    M303_COMPENSATION_GENERADA_CASILLA,
    M303_COMPENSATION_POSTERIOR_CASILLA,
    M303_COMPENSATION_RESULTADO_CASILLA,
)
from .....domain.calculations.registry.remote_state_guard import (
    RemoteStateGuardPolicy,
    remote_state_policy_from_cross_reference,
)
from .....domain.calculations.registry.runtime_graph import expression_casilla_refs
from .....domain.calculations.registry.schema import RegistrySnapshot
from .....domain.calculations.registry.schema_exports import ExportFieldDefinition
from .....domain.calculations.registry.schema_surfaces import CasillaDefinition
from .....domain.filing.reconciliation.errors import ReconciliationDeclaracionParseError
from .....domain.iva_compensation.filed_derivation import (
    CompensationCasillaDeclarations,
    M303CompensationAvailableDerivation,
    derive_m303_compensation_available_from_casillas,
)
from .....domain.modelos.filing_kind_evidence import (
    SubmittedFileFilingKindMarker,
    submitted_file_marker_reading,
)
from ....inbound.declaracion.filed_fichero import (
    observed_header_facts_from_submitted_file,
    observed_value_kind,
    published_layout_source_payloads,
    read_filed_fichero,
)
from .errors import SedeParseError, SedeValidationError
from .schema import (
    FiledDeclaracionArtefact,
    FiledDeclaracionObservation,
    ObservedCasillaSkip,
    ObservedCasillaValue,
)

if TYPE_CHECKING:
    from .....domain.calculations.registry.authority import PinnedAuthorityOperation

log = get_logger(__name__)

__all__ = [
    "FiledDeclaracionArtefactSink",
    "_submitted_file_extraction_coverage",
    "declaration_pdf_extraction_profile_provisional",
    "non_numeric_observed_casillas",
    "observed_casillas_from_declaration_pdf",
    "observed_casillas_from_submitted_file",
    "observed_filing_kind_marker_from_submitted_file",
    "read_guard_policy_from_snapshot",
    "register_read_guard_policy",
    "register_row_artefact",
    "registry_observation_from_filed_declaration",
    "registry_snapshot_for_declaration",
    "store_artefact",
    "submitted_file_coverage_for_casillas",
    "submitted_file_layout_refusal",
    "with_derived_303_compensation_available_observation",
]

EXTERNAL = Settings.external_constants()
SEDE_BASE = EXTERNAL.aeat.domains.www6


# This URL is never requested. Only its HOSTNAME is read, and it is a LOOKUP
# KEY: _read_guard_policy_from_snapshot below matches it against the registry's
# declared allowed_hosts for the declarations read surface and requires exactly
# one match, so this constant selects the safety policy every capture runs
# under. Point it at a different host, or make it follow the host a navigation
# actually landed on, and the lookup matches zero declarations and raises --
# failing every capture at the guard's own resolution step rather than
# degrading. The reader in _declarations.py builds the same string from the
# same two constants for its navigation; that copy is the one that is merely a
# URL. Changing either alone silently separates where a read goes from which
# policy adjudicates it.
_LISTING_URL = f"{SEDE_BASE}{EXTERNAL.aeat.sede_paths.declarations_listing}"

type FiledDeclaracionArtefactSink = Callable[
    [tuple[str, int, Period, str], FiledDeclaracionArtefact, bytes],
    FiledDeclaracionArtefact,
]


def register_row_artefact(
    declaration: ExpedientesDeclaration,
    *,
    source_url: AnyHttpUrl,
) -> tuple[FiledDeclaracionArtefact, bytes]:
    """Build the register-row artefact and its canonical JSON bytes for a declaration."""
    payload = canonical_json_bytes(declaration.model_dump(mode="json"))
    captured_at = now()
    return (
        FiledDeclaracionArtefact(
            kind="register_row",
            source_url=source_url,
            content_type=JSON_MIME_TYPE,
            byte_count=len(payload),
            sha256=sha256_hex(payload),
            captured_at=captured_at,
        ),
        payload,
    )


def store_artefact(
    artefact_sink: FiledDeclaracionArtefactSink | None,
    *,
    observation_key: tuple[str, int, Period, str],
    artefact: FiledDeclaracionArtefact,
    body: bytes,
) -> FiledDeclaracionArtefact:
    """Pass an artefact and body to the sink when one is supplied, else return the artefact."""
    if artefact_sink is None:
        return artefact
    return artefact_sink(observation_key, artefact, body)


class FiledDeclarationIdentity(Protocol):
    """What names one filed declaration: a register row and a held observation both carry it."""

    @property
    def modelo(self) -> str:
        """Return the modelo code."""
        ...

    @property
    def ejercicio(self) -> int:
        """Return the fiscal year."""
        ...

    @property
    def period(self) -> Period:
        """Return the filing period."""
        ...

    @property
    def expediente_id(self) -> str:
        """Return the AEAT expediente identifier."""
        ...


def registry_snapshot_for_declaration(
    declaration: FiledDeclarationIdentity,
    *,
    operation: PinnedAuthorityOperation,
) -> RegistrySnapshot:
    """Return the registry snapshot a declaration the AEAT holds is read with.

    What the register lists is observed, not claimed for filing. A return is
    read in the design of its own year and period where that edition carries a
    file layout, and otherwise from the nearest edition at the grade that
    edition reaches for it. The edition is named in the log, and the stored
    observation names it in its registry reference.
    """
    try:
        snapshot = operation.filed_document_snapshot(
            declaration.modelo,
            filing_year=declaration.ejercicio,
            period=declaration.period.registry_token,
        )
    except RegistrySnapshotError as exc:
        raise SedeParseError(f"registry has no snapshot for AEAT declaration {declaration.modelo!r}") from exc
    supported_year = operation.supported_filing_years().clamp_coordinate(declaration.ejercicio)
    if declaration.ejercicio != supported_year or snapshot.authored_filing_year != declaration.ejercicio:
        log.info(
            "filed declaration edition modelo=%s ejercicio=%d edition=%s authored_year=%d direction=%s",
            declaration.modelo,
            declaration.ejercicio,
            snapshot.revision.id,
            snapshot.authored_filing_year,
            snapshot.revision_projection_direction.value,
        )
    return snapshot


def register_read_guard_policy(
    declaration: FiledDeclarationIdentity,
    *,
    operation: PinnedAuthorityOperation,
) -> RemoteStateGuardPolicy:
    """Derive the guard policy the register is read under for ``declaration``.

    The register is a page of the portal as it stands today, whatever year the
    return belongs to, so its policy comes from the edition the registry reads
    that year with and not from the design the return was written in.
    """
    return read_guard_policy_from_snapshot(
        operation.reading_snapshot(
            declaration.modelo,
            filing_year=declaration.ejercicio,
            period=declaration.period.registry_token,
        )
    )


def read_guard_policy_from_snapshot(snapshot: RegistrySnapshot) -> RemoteStateGuardPolicy:
    """Derive the declarations read guard policy from the snapshot's live cross reference.

    ``snapshot`` is a :class:`RegistrySnapshot`.
    """
    listing_host = urlsplit(_LISTING_URL).hostname
    if listing_host is None:
        raise RegistryValidationError(f"invalid declarations listing URL: {_LISTING_URL!r}")
    filed_read_id = _filed_declarations_read_surface_id(snapshot)
    decision = snapshot.live_cross_references.get(filed_read_id)
    if decision is None:
        raise RegistryValidationError(
            f"declarations read surface {filed_read_id!r} is not present in the selected registry snapshot",
        )
    if decision.surface != "authenticated_read_surface" or listing_host.lower() not in {
        host.lower() for host in decision.allowed_hosts
    }:
        raise RegistryValidationError(
            f"declarations read surface {decision.id!r} does not authorize host {listing_host!r}",
        )
    return remote_state_policy_from_cross_reference(decision).model_copy(
        update={"allowed_browser_action_patterns": EXTERNAL.aeat.live_safety.declarations_browser_action_patterns},
    )


def observed_filing_kind_marker_from_submitted_file(
    *,
    snapshot: RegistrySnapshot,
    body: bytes,
    operation: PinnedAuthorityOperation,
) -> SubmittedFileFilingKindMarker | None:
    """Return the filing-kind readings AEAT's submitted fichero states, blank included.

    Unlike :func:`observed_header_facts_from_submitted_file`, a blank marker is
    recorded: the record design gives the blank a meaning (not a
    complementaria), so dropping it would make "blank" and "not read" the same.
    ``None`` means the marker was not read: the payload did not parse against
    the pinned layout, or the layout declares no single declaration-level marker.

    Core types:
    :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
    """
    resolved = resolve_export_layout(snapshot)
    source_payloads = published_layout_source_payloads(snapshot=snapshot, operation=operation)
    try:
        parsed = parse_filed_payload(
            resolved.layout,
            body,
            sources=snapshot.sources,
            source_payloads=source_payloads,
            casillas=snapshot.revision.casillas,
        )
    except RegistryValidationError:
        return None
    bindings_by_id = revision_bindings_by_id(snapshot.revision)
    markers: list[ParsedExportFieldValue] = []
    for field_value in parsed.fields:
        definition = resolved.fields_by_id.get(field_value.field_id)
        if definition is None:
            continue
        role = filing_kind_marker_role(definition, bindings_by_id=bindings_by_id)
        if role is FilingKindMarkerRole.DECLARATION_MARKER:
            markers.append(field_value)
    if len(markers) != 1:
        return None
    (marker,) = markers
    return SubmittedFileFilingKindMarker(
        declaration_marker=submitted_file_marker_reading(marker.raw, source_locator=marker.source_locator),
    )


def observed_casillas_from_submitted_file(
    *,
    snapshot: RegistrySnapshot,
    declaration: FiledDeclarationIdentity,
    body: bytes,
    artefact: FiledDeclaracionArtefact,
    operation: PinnedAuthorityOperation,
) -> tuple[ObservedCasillaValue, ...]:
    """Read the casilla values a submitted fichero actually carries.

    Core types:
    :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
    """
    try:
        reading = read_filed_fichero(snapshot=snapshot, body=body, operation=operation)
    except RegistryValidationError as exc:
        raise submitted_file_layout_refusal(
            snapshot=snapshot,
            declaration=declaration,
            artefact=artefact,
            reason=str(exc),
        ) from exc
    _require_declaration_draft_values(reading.draft_values, declaration=declaration)
    observations = [
        ObservedCasillaValue(
            casilla_id=casilla.casilla_id,
            value=casilla.token,
            value_kind=casilla.value_kind,
            source_artefact_kind="submitted_file",
            source_locator=casilla.source_locator,
            confidence=1.0,
        )
        for casilla in reading.casillas
    ]
    if not observations:
        raise SedeParseError(f"submitted-file artefact {artefact.sha256[:16]} did not yield casilla observations")
    return tuple(observations)


def submitted_file_layout_refusal(
    *,
    snapshot: RegistrySnapshot,
    declaration: FiledDeclarationIdentity,
    artefact: FiledDeclaracionArtefact,
    reason: str,
) -> SedeParseError:
    """Build the refusal for a submitted fichero the export layout cannot read.

    This path used to degrade to a positional Modelo 303 page-03 reader, which
    guessed five result casillas from hardcoded byte offsets and returned them
    with no signal that the layout had refused the payload. That silence hid a
    real defect for as long as it existed: the layout declared the refund-only
    DID record required, so for the compensacion, ingreso and negativa
    dispositions NO field of a real fichero parsed, and every casilla an
    operator saw came from the positional guess. A reader cannot tell a guessed
    value from a read one, so the failure is surfaced instead of absorbed.

    The refusal names the modelo, the resolved revision and the parser's own
    reason -- which identifies the record the parse stopped on -- so the next
    reader can act on it rather than rediscover it.

    ``snapshot`` is a :class:`RegistrySnapshot`.
    """
    return SedeParseError(
        f"submitted-file artefact {artefact.sha256[:16]} for modelo {snapshot.modelo.id} "
        f"revision {snapshot.revision.id} ({declaration.ejercicio} {declaration.period.registry_token}) "
        f"could not be read through its export layout: {reason}",
        context={
            "operation": "submitted_file_layout_parse",
            "modelo": snapshot.modelo.id,
            "revision": snapshot.revision.id,
            "ejercicio": str(declaration.ejercicio),
            "period": declaration.period.registry_token,
            "expediente_id": declaration.expediente_id,
            "raw_sha256": artefact.sha256,
            "reason": reason,
        },
        translated_message=tr("adapters.sede.errors.submitted_file_layout_parse_failed"),
    )


def record_submitted_file_extraction_error(
    metadata: dict[str, str],
    error: RegistryValidationError | SedeParseError,
) -> None:
    """Persist the adapter's own submitted-file parser refusal verbatim."""
    metadata["submitted_file_extraction_error"] = str(error)


def read_submitted_file(
    *,
    snapshot: RegistrySnapshot,
    declaration: FiledDeclarationIdentity,
    body: bytes,
    artefact: FiledDeclaracionArtefact,
    operation: PinnedAuthorityOperation,
) -> tuple[
    tuple[ObservedCasillaValue, ...],
    tuple[ObservedHeaderFact, ...],
    SubmittedFileFilingKindMarker | None,
    dict[str, float],
]:
    """Read a submitted file's figures, header facts, filing-kind marker and coverage through its layout."""
    casillas = observed_casillas_from_submitted_file(
        snapshot=snapshot,
        declaration=declaration,
        body=body,
        artefact=artefact,
        operation=operation,
    )
    try:
        coverage = submitted_file_coverage_for_casillas(
            snapshot=snapshot,
            body=body,
            casillas=casillas,
            operation=operation,
        )
    except RegistryValidationError as exc:
        raise submitted_file_layout_refusal(
            snapshot=snapshot,
            declaration=declaration,
            artefact=artefact,
            reason=str(exc),
        ) from exc
    headers = observed_header_facts_from_submitted_file(snapshot=snapshot, body=body, operation=operation)
    marker = observed_filing_kind_marker_from_submitted_file(snapshot=snapshot, body=body, operation=operation)
    return casillas, headers, marker, {"submitted_file": coverage}


_UNREAD_METADATA_KEYS = ("submitted_file_extraction_error", "declaration_pdf_extraction_profile_provisional")


def reread_held_filed_declaration(
    observation: FiledDeclaracionObservation,
    *,
    load_artefact: Callable[[str], bytes],
    operation: PinnedAuthorityOperation,
) -> FiledDeclaracionObservation:
    """Read a held declaration's figures again from the documents in custody.

    Nothing is asked of the AEAT: the submitted file and the declaration copy
    are the bytes already held, read with the registry as it is now, so a
    layout that has since learnt the document's design reads it. Refuses when
    the held documents still yield no figure.
    """
    snapshot = registry_snapshot_for_declaration(observation, operation=operation)
    metadata = {key: value for key, value in observation.metadata.items() if key not in _UNREAD_METADATA_KEYS}
    casillas: tuple[ObservedCasillaValue, ...] = ()
    headers: tuple[ObservedHeaderFact, ...] = ()
    filing_kind_marker: SubmittedFileFilingKindMarker | None = None
    extraction_coverage: dict[str, float] = {}
    held = {artefact.kind: artefact for artefact in observation.artefacts if artefact.storage_ref is not None}
    submitted = held.get("submitted_file")
    if submitted is not None and submitted.storage_ref is not None:
        try:
            casillas, headers, filing_kind_marker, extraction_coverage = read_submitted_file(
                snapshot=snapshot,
                declaration=observation,
                body=load_artefact(submitted.storage_ref),
                artefact=submitted,
                operation=operation,
            )
        except (RegistryValidationError, SedeParseError) as exc:
            record_submitted_file_extraction_error(metadata, exc)
    copy = held.get("declaration_pdf")
    if not casillas and copy is not None and copy.storage_ref is not None:
        casillas = observed_casillas_from_declaration_pdf(
            snapshot=snapshot, declaration=observation, body=load_artefact(copy.storage_ref), operation=operation
        )
        extraction_coverage["declaration_pdf"] = 1.0
        if declaration_pdf_extraction_profile_provisional(snapshot):
            metadata["declaration_pdf_extraction_profile_provisional"] = "true"
    if not casillas:
        raise SedeParseError(
            f"held declaration {observation.modelo!r}/{observation.ejercicio}/{observation.period.registry_token!r} "
            "still yields no figures from the documents in custody",
        )
    return observation.model_copy(
        update={
            "casillas": casillas,
            "headers": headers,
            "filing_kind_marker": filing_kind_marker,
            "metadata": metadata,
            "extraction_coverage": extraction_coverage,
            "registry_snapshot_ref": snapshot.snapshot_ref,
        }
    )


def _submitted_file_extraction_coverage(
    *,
    parsed_field_ids: frozenset[str],
    observed_casillas: frozenset[CasillaId],
    fields_by_casilla: Mapping[CasillaId, tuple[ExportFieldDefinition, ...]],
) -> float:
    expected = {
        casilla_id
        for casilla_id, fields in fields_by_casilla.items()
        if any(field.id in parsed_field_ids for field in fields)
    }
    return len(observed_casillas.intersection(expected)) / len(expected) if expected else 0.0


def submitted_file_coverage_for_casillas(
    *,
    snapshot: RegistrySnapshot,
    body: bytes,
    casillas: tuple[ObservedCasillaValue, ...],
    operation: PinnedAuthorityOperation,
) -> float:
    """Compute the submitted-file extraction coverage for observed ``casillas``.

    Resolves the export layout for the snapshot and derives the fraction of
    registry-expected casillas that the parsed submitted file actually yielded.
    An ``xml_dictionary`` layout is treated as fully covered (1.0), because it
    omits an absent optional element rather than reserving a slot for it;
    otherwise the parsed export fields are scored against the resolved layout's
    ``fields_by_casilla`` map. A layout that will not resolve raises rather than
    scoring, so a modelo whose layout is missing cannot report full coverage.

    ``snapshot`` is a :class:`RegistrySnapshot`.
    """
    resolved_layout = resolve_export_layout(snapshot)
    if resolved_layout.layout.format is ExportLayoutFormat.XML_DICTIONARY:
        return 1.0
    parsed = parse_filed_payload(
        resolved_layout.layout,
        body,
        sources=snapshot.sources,
        source_payloads=published_layout_source_payloads(snapshot=snapshot, operation=operation),
    )
    return _submitted_file_extraction_coverage(
        # Optional blank slots have been parsed successfully but carry no
        # value to observe. Required fields remain in the denominator even
        # if a parser ever returns a missing value for them.
        parsed_field_ids=frozenset(
            field.field_id
            for field in parsed.fields
            if field.value is not None or resolved_layout.fields_by_id[field.field_id].required
        ),
        observed_casillas=frozenset(casilla.casilla_id for casilla in casillas),
        fields_by_casilla=resolved_layout.fields_by_casilla,
    )


def declaration_pdf_extraction_profile_provisional(snapshot: RegistrySnapshot) -> bool:
    """Report whether any ``declaracion_pdf`` profile in ``snapshot`` is unconfirmed.

    A profile with ``provisional_pending_specimen = true`` has its
    ``bbox_anchored`` anchor positions guessed from the bundled AEAT-published
    Diseño de Registro rather than confirmed against a real filed PDF (see
    ``aeat-quality-gates``). The parser's coverage gate
    (``min_coverage``) still fails hard when the anchor pattern matches nowhere
    on a real PDF's page, but a real PDF whose layout coincidentally matches the
    guessed anchor position at the wrong casilla would extract silently with no
    disclosure that the layout itself is unconfirmed. Callers stamp this signal
    into observation metadata (never silently) so an operator inspecting a live
    filed-declaration capture can see the extraction is not yet specimen-backed.

    ``snapshot`` is a :class:`RegistrySnapshot`.
    """
    return any(
        profile.provisional_pending_specimen
        for profile in snapshot.extraction_profiles.values()
        if profile.surface == "declaracion_pdf"
    )


def observed_casillas_from_declaration_pdf(
    *,
    snapshot: RegistrySnapshot,
    declaration: FiledDeclarationIdentity,
    body: bytes,
    operation: PinnedAuthorityOperation,
) -> tuple[ObservedCasillaValue, ...]:
    """Parse a declaration PDF in memory into observed casilla values against a snapshot.

    ``snapshot`` is a :class:`RegistrySnapshot`.
    """
    declaration_period = declaration.period.registry_token
    try:
        # The decrypted declaration bytes are parsed entirely in memory, including
        # bbox-anchored word-position extraction; they are never written to a
        # plaintext scratch file.
        filing = reconciliation_evidence_parser().parse_declaracion_bytes(
            body,
            modelo=declaration.modelo,
            filing_year=declaration.ejercicio,
            period=declaration_period,
            registry_snapshot=snapshot,
            operation=operation,
        )
    except ReconciliationDeclaracionParseError:
        filing = None
    if filing is None:
        # Raised outside the handler so neither `__cause__` nor `__context__`
        # links the parser failure: its chain carries PDF internals, and a
        # suppressed context still travels with the exception object.
        raise SedeParseError(
            "declaration PDF did not yield registry casilla observations",
            context={
                "operation": "declaration_pdf_parse",
                "modelo": declaration.modelo,
                "ejercicio": str(declaration.ejercicio),
                "period": declaration_period,
            },
            translated_message=tr("adapters.sede.errors.parse_failed"),
        )

    observations: list[ObservedCasillaValue] = []
    for casilla in filing.values:
        if casilla.printed_value is None:
            continue
        observations.append(
            ObservedCasillaValue(
                casilla_id=casilla.casilla_id,
                value=str(casilla.printed_value),
                value_kind=observed_value_kind(casilla.printed_value),
                source_artefact_kind="declaration_pdf",
                source_locator=f"page:{casilla.source_page}:casilla:{casilla.casilla_id}",
                confidence=casilla.extraction_confidence,
            ),
        )
    if not observations:
        raise SedeParseError(
            "declaration PDF did not yield casilla observations",
            context={
                "operation": "declaration_pdf_extract_observations",
                "modelo": declaration.modelo,
                "ejercicio": str(declaration.ejercicio),
                "period": declaration.period.registry_token,
            },
            translated_message=tr("adapters.sede.errors.parse_failed"),
        )
    return tuple(observations)


def _require_declaration_draft_values(
    draft_values: Mapping[str, str],
    *,
    declaration: FiledDeclarationIdentity,
) -> None:
    """Refuse a fichero whose printed modelo, year or period is not the declaration's."""
    expected = {
        "modelo": declaration.modelo,
        "filing_year": str(declaration.ejercicio),
        "period_code": declaration.period.registry_token,
    }
    for draft_attribute, observed in draft_values.items():
        if draft_attribute in expected and observed != expected[draft_attribute]:
            raise SedeParseError(
                f"submitted-file field {draft_attribute!r} does not match declaration {declaration.expediente_id!r}",
            )


def non_numeric_observed_casillas(
    observation: FiledDeclaracionObservation,
    *,
    operation: PinnedAuthorityOperation,
) -> tuple[ObservedCasillaSkip, ...]:
    """Return every casilla the Decimal-only registry channel cannot carry.

    Returns an empty tuple when every observed casilla is readable as an amount.
    A non-empty tuple enumerates the casillas that are not: a declared kind that
    is not numeric, or a numeric casilla whose token will not parse.

    Caller-opt-in: this is a query, not a step in enrolment. It performs no
    side effects and can be called before or
    after
    :func:`registry_observation_from_filed_declaration`, so a caller with an
    operator surface can report the gap while a caller without one is unaffected
    and unchanged.

    Rows carry no value, deliberately -- see
    :class:`~adapters.outbound.aeat.sede.schema.ObservedCasillaSkip`.
    """
    period_token = observation.period.registry_token
    snapshot = operation.filed_document_snapshot(
        observation.modelo,
        filing_year=observation.ejercicio,
        period=period_token,
    )
    revision_casillas_by_id = casillas_by_id(snapshot.revision)
    skips: list[ObservedCasillaSkip] = []
    for casilla in observation.casillas:
        if casilla.source_artefact_kind == "justificante_pdf":
            continue
        registry_casilla = revision_casillas_by_id.get(casilla.casilla_id)
        if registry_casilla is None:
            continue
        if casilla.value_kind is not CasillaValueKind.NUMERIC:
            reason: Literal["not_numeric", "unreadable_numeric_token"] = "not_numeric"
        else:
            try:
                casilla.decimal_value()
            except InvalidOperation:
                reason = "unreadable_numeric_token"
            else:
                continue
        skips.append(
            ObservedCasillaSkip(
                casilla_id=casilla.casilla_id,
                label=registry_casilla.label,
                value_kind=casilla.value_kind,
                reason=reason,
            ),
        )
    return tuple(skips)


def _validate_filed_observation_extraction_coverage(
    observation: FiledDeclaracionObservation,
    *,
    period_token: str,
) -> None:
    if not observation.extraction_coverage:
        raise SedeParseError(
            f"filed declaration {observation.modelo!r}/{observation.ejercicio}/{period_token!r} "
            "has no extraction coverage",
        )
    incomplete = {
        artefact_kind: coverage for artefact_kind, coverage in observation.extraction_coverage.items() if coverage < 1.0
    }
    if incomplete:
        raise SedeParseError(
            f"filed declaration {observation.modelo!r}/{observation.ejercicio}/{period_token!r} "
            "has incomplete extraction coverage",
        )


def _numeric_registry_observation_value(
    *,
    observation: FiledDeclaracionObservation,
    casilla: ObservedCasillaValue,
    snapshot: RegistrySnapshot,
    revision_casillas_by_id: Mapping[CasillaId, CasillaDefinition],
) -> tuple[CasillaId, Decimal] | None:
    if casilla.source_artefact_kind == "justificante_pdf":
        raise SedeParseError("justificante metadata cannot populate registry casilla values")
    registry_casilla = revision_casillas_by_id.get(casilla.casilla_id)
    if registry_casilla is None:
        raise SedeParseError(
            f"observed casilla {casilla.casilla_id!r} is not a canonical casilla.id for "
            f"modelo {observation.modelo} revision {snapshot.revision.id}",
        )
    if not registry_casilla.legal_refs or not registry_casilla.source_refs:
        raise SedeParseError(
            f"observed casilla {casilla.casilla_id!r} in modelo {observation.modelo} "
            f"revision {snapshot.revision.id} has incomplete registry legal_refs/source_refs",
        )
    # Ask what the casilla IS, never what its token parses as. A free-text
    # Modelo 100 casilla can hold a token that converts cleanly to a plausible
    # wrong number -- `0065` (clave) reads as 15, `0167` (epígrafe IAE) as 22 --
    # so a conversion attempt admits exactly the values it needed to reject.
    #
    # A casilla this channel cannot carry is skipped rather than fatal: a modelo
    # whose schema declares free-text or boolean casillas has them on EVERY
    # filing, so refusing here discarded a whole return's numeric evidence over
    # fields that were never destined for a Decimal map. The skipped set is not
    # lost -- non_numeric_observed_casillas enumerates it for the operator, and
    # a return with no numeric casilla at all still refuses below.
    if casilla.value_kind is not CasillaValueKind.NUMERIC:
        return None
    try:
        value = casilla.decimal_value()
    except InvalidOperation:
        return None
    return casilla.casilla_id, value


def _build_registry_observation(
    *,
    observation: FiledDeclaracionObservation,
    period_token: str,
    revision_casillas_by_id: Mapping[CasillaId, CasillaDefinition],
    casilla_values: Mapping[CasillaId, Decimal],
) -> RegistryModeloObservation:
    if not casilla_values:
        raise SedeParseError(
            f"filed declaration {observation.modelo!r}/{observation.ejercicio}/{period_token!r} "
            "has no registry casilla observations",
        )
    return RegistryModeloObservation(
        modelo=observation.modelo,
        filing_year=observation.ejercicio,
        period=period_token,
        observations=tuple(
            CasillaObservation(
                casilla_id=cid,
                value=val,
                legal_refs=revision_casillas_by_id[cid].legal_refs,
                source_refs=revision_casillas_by_id[cid].source_refs,
            )
            for cid, val in casilla_values.items()
        ),
    )


def registry_observation_from_filed_declaration(
    observation: FiledDeclaracionObservation,
    *,
    operation: PinnedAuthorityOperation,
) -> RegistryModeloObservation:
    """Convert a filed-declaration observation into registry observation rows.

    The :class:`~adapters.outbound.aeat.sede.schema.FiledDeclaracionObservation`
    is checked against the selected
    :class:`RegistrySnapshot`; each accepted
    :class:`~adapters.outbound.aeat.sede.schema.ObservedCasillaValue` becomes a
    provenance-bearing :class:`CasillaObservation`
    inside the returned
    :class:`~domain.calculations.registry.bindings.RegistryModeloObservation`.
    """
    period_token = observation.period.registry_token
    snapshot = operation.filed_document_snapshot(
        observation.modelo,
        filing_year=observation.ejercicio,
        period=period_token,
    )
    revision_casillas_by_id = casillas_by_id(snapshot.revision)
    _validate_filed_observation_extraction_coverage(observation, period_token=period_token)
    casilla_values: dict[CasillaId, Decimal] = {}
    for casilla in observation.casillas:
        numeric_value = _numeric_registry_observation_value(
            observation=observation,
            casilla=casilla,
            snapshot=snapshot,
            revision_casillas_by_id=revision_casillas_by_id,
        )
        if numeric_value is None:
            continue
        casilla_id, value = numeric_value
        previous = casilla_values.get(casilla_id)
        if previous is not None and previous != value:
            raise SedeParseError(f"observed casilla {casilla_id!r} has contradictory values")
        casilla_values[casilla_id] = value
    return _build_registry_observation(
        observation=observation,
        period_token=period_token,
        revision_casillas_by_id=revision_casillas_by_id,
        casilla_values=casilla_values,
    )


def _m303_compensation_source_values(
    observation: FiledDeclaracionObservation,
) -> dict[CasillaId, Decimal]:
    source_casilla_ids = {
        M303_COMPENSATION_POSTERIOR_CASILLA,
        M303_COMPENSATION_RESULTADO_CASILLA,
        M303_COMPENSATION_GENERADA_CASILLA,
    }
    values: dict[CasillaId, Decimal] = {}
    for casilla in observation.casillas:
        if casilla.casilla_id not in source_casilla_ids or casilla.source_artefact_kind == "justificante_pdf":
            continue
        try:
            values[casilla.casilla_id] = casilla.decimal_value()
        except (InvalidOperation, SedeValidationError) as exc:
            raise SedeParseError(f"observed casilla {casilla.casilla_id!r} is not decimal-valued") from exc
    return values


def _m303_compensation_source_metadata(
    *,
    observation: FiledDeclaracionObservation,
    derivation: M303CompensationAvailableDerivation,
    operation: PinnedAuthorityOperation,
) -> tuple[Literal["derived_registry_formula", "derived_carry_policy"], str]:
    if derivation.basis == "generated":
        snapshot = operation.reading_snapshot(
            Modelo("303"),
            filing_year=observation.ejercicio,
            period=observation.period.registry_token,
        )
        formula = next(
            item for item in snapshot.revision.formulas if item.target_casilla_id == M303_COMPENSATION_AVAILABLE_CASILLA
        )
        expected_operand_refs = expression_casilla_refs(formula.expression)
        if derivation.operand_refs != expected_operand_refs:
            raise SedeParseError(
                f"Modelo 303 derived compensation available operands {derivation.operand_refs!r} do not match "
                f"registry formula {formula.id!r} projection {expected_operand_refs!r}",
            )
        return (
            "derived_registry_formula",
            f"formula:{M303_COMPENSATION_POSTERIOR_CASILLA}+{M303_COMPENSATION_GENERADA_CASILLA}",
        )
    return (
        "derived_carry_policy",
        f"carry-policy:compensacion-assumed:{M303_COMPENSATION_POSTERIOR_CASILLA}+max(0,-{M303_COMPENSATION_RESULTADO_CASILLA})",
    )


def with_derived_303_compensation_available_observation(
    observation: FiledDeclaracionObservation,
    *,
    operation: PinnedAuthorityOperation,
) -> FiledDeclaracionObservation:
    """Add Modelo 303 carry-forward availability derived from canonical filed casillas."""
    target_id = M303_COMPENSATION_AVAILABLE_CASILLA
    if observation.modelo != form_for_role("iva.periodic", authority=operation) or any(
        casilla.casilla_id == target_id for casilla in observation.casillas
    ):
        return observation
    values = _m303_compensation_source_values(observation)
    # A fetched AEAT filing carries casillas only, and the compensación /
    # devolución election is not one: Modelo 303 has no devolución casilla, so
    # the fichero header that records it is not in what we observe here. The
    # standard compensación disposition is therefore ASSUMED, which is right for
    # the common case and over-states the carry for a period the taxpayer had
    # refunded. Stated rather than defaulted, and stamped into the locator below
    # so an operator auditing the carry can see the assumption that produced it.
    derivation = derive_m303_compensation_available_from_casillas(
        values,
        declarations=CompensationCasillaDeclarations(
            posterior=M303_COMPENSATION_POSTERIOR_CASILLA,
            generated=M303_COMPENSATION_GENERADA_CASILLA,
            result=M303_COMPENSATION_RESULTADO_CASILLA,
        ),
        refunded=False,
    )
    if derivation is None:
        return observation
    source_artefact_kind, source_locator = _m303_compensation_source_metadata(
        observation=observation,
        derivation=derivation,
        operation=operation,
    )
    derived = ObservedCasillaValue(
        casilla_id=target_id,
        value=str(derivation.available),
        value_kind=observed_value_kind(derivation.available),
        source_artefact_kind=source_artefact_kind,
        source_locator=source_locator,
        confidence=1.0,
    )
    return observation.model_copy(update={"casillas": (*observation.casillas, derived)})


def _filed_declarations_read_surface_id(snapshot: RegistrySnapshot) -> str:
    """Require one enrolled declarations-read surface before resolving its host policy."""
    filed_read_ids = tuple(
        decision.id
        for decision in snapshot.revision.live_cross_references
        if decision.id.endswith("-filed-declarations-read")
    )
    if len(filed_read_ids) != 1:
        decision_ids = ", ".join(sorted(str(reference_id) for reference_id in filed_read_ids)) or "none"
        raise RegistryValidationError(
            f"expected exactly one authenticated declarations read surface for modelo "
            f"{snapshot.modelo.id} revision {snapshot.revision.id}; found {decision_ids}",
        )
    return filed_read_ids[0]
