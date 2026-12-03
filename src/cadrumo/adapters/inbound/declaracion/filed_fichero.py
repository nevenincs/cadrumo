"""Read a filed AEAT fichero into typed casilla values and header facts.

The fichero is the declaration file AEAT holds for a presentation, in the
modelo's official record design. Its bytes are read through the pinned
registry export layout by the domain codec; this module turns the parsed fields
into provenance-bearing observations. Both the authenticated Sede capture and a
person's local import of a filed fichero read through here, so a fichero means
the same thing whichever door it came in by.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

from ....core.casilla_id import CasillaId
from ....core.casilla_value_kind import CasillaValueKind
from ....core.observed_header_fact import ObservedHeaderFact
from ....domain.calculations.export_field_kind import CasillaFieldKind
from ....domain.calculations.registry.errors import RegistryValidationError
from ....domain.calculations.registry.export import resolve_export_layout, row_binding_casilla_ids_by_field
from ....domain.calculations.registry.export_parse import parse_filed_payload
from ....domain.calculations.registry.export_parse_models import ParsedExportFieldValue
from ....domain.calculations.registry.schema import RegistrySnapshot
from ....domain.calculations.registry.source_byte_availability import layout_embedded_source_ids

if TYPE_CHECKING:
    from ....domain.calculations.registry.authority import PinnedAuthorityOperation
    from ....domain.calculations.registry.export_value_policy import ParsedExportPolicyWireValue

__all__ = [
    "FiledFicheroCasilla",
    "FiledFicheroReading",
    "observed_header_facts_from_submitted_file",
    "observed_value_kind",
    "published_layout_source_payloads",
    "read_filed_fichero",
]


@dataclass(frozen=True, slots=True)
class FiledFicheroCasilla:
    """One casilla a filed fichero carries, with the token it wrote and where."""

    casilla_id: CasillaId
    value: Decimal | str | bool | int | ParsedExportPolicyWireValue
    token: str
    value_kind: CasillaValueKind
    source_locator: str


@dataclass(frozen=True, slots=True)
class FiledFicheroReading:
    """What one filed fichero states: its casillas, header facts and draft coordinate.

    ``draft_values`` maps each draft attribute the record design prints
    (``modelo``, ``filing_year``, ``period_code``) to the token the fichero
    carries, so a reader can refuse a fichero filed for another declaration.
    """

    casillas: tuple[FiledFicheroCasilla, ...]
    headers: tuple[ObservedHeaderFact, ...]
    draft_values: Mapping[str, str]


def published_layout_source_payloads(
    *,
    snapshot: RegistrySnapshot,
    operation: PinnedAuthorityOperation,
) -> Mapping[str, bytes]:
    """Return the embedded source bytes the resolved layout's parser reads.

    Citation-only sources such as the record design stay in the layout's
    ``source_refs`` and in every casilla's provenance; their bytes are never
    requested because a published generation does not hold them.

    Raises:
        RegistryValidationError: The layout cites a source the snapshot does not
            catalogue, or an XML dictionary layout has no embedded dictionary.
        LookupError: The generation lacks bytes for a source the contract embeds.

    Core types:
    :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
    """
    layout = resolve_export_layout(snapshot).layout
    source_ids = layout_embedded_source_ids((layout,), sources=snapshot.sources)
    return {source_id: operation.source_evidence(source_id).payload for source_id in source_ids}


def observed_value_kind(value: object) -> CasillaValueKind:
    """Classify an already-parsed casilla value by how a reader should treat it.

    This is the same dispatch :func:`_observed_value_token` makes when it decides
    whether to keep the artefact's spelling, and the two MUST agree: the token
    rule and the kind are two answers to one question the parser already settled.
    Splitting them would let a value be spelled as a boolean while being labelled
    numeric, which is precisely the disagreement the kind exists to prevent.

    The ``bool`` test comes first and must stay first, because ``bool`` is a
    subclass of ``int``: testing for a number first would classify every yes/no
    marker as an amount, which is the defect in its purest form.

    Accepts ``object`` because it serves both artefact readers, whose parsed
    types differ -- the export parser yields ``Decimal | str | bool``, while the
    declaration-PDF extractor can also yield ``int`` and ``date``. A ``date`` is
    text: it is a token that identifies a day, never a quantity.
    """
    if isinstance(value, bool):
        return CasillaValueKind.BOOLEAN
    if isinstance(value, Decimal | int):
        return CasillaValueKind.NUMERIC
    return CasillaValueKind.TEXT


def _observed_value_token(casilla: ParsedExportFieldValue) -> str:
    """Return what the filed artefact said for ``casilla``, as a string.

    An :class:`ObservedCasillaValue` is evidence of the ARTEFACT, so a boolean
    field records the token AEAT actually wrote -- ``S`` / ``N`` for the XML
    dictionary's ``LGC`` rows -- rather than ``str(True)``. ``"True"`` is a
    Python repr that appears on no AEAT surface, and it was reaching the
    evidence boundary for every ``LGC`` row.

    Only the boolean case reads ``raw``, and that narrowness is load-bearing
    rather than timidity. ``raw`` and ``str(value)`` agree for XML-dictionary
    rows (measured: 75 of 77 on a real Modelo 100 artefact, the two exceptions
    being exactly the ``LGC`` bools), but they disagree for EVERY fixed-width
    casilla, because that format carries money zero-padded and scaled by 100:
    Modelo 130 casilla ``01`` is ``raw='00000000000010000'`` against
    ``str(value)='100'``. Since the registry-enrollment consumer reads these
    back through ``Decimal(...)``, recording ``raw`` for a fixed-width money
    field would enrol 10000 where the taxpayer filed 100. The typed value is
    the faithful reading there, and the raw token is the faithful reading only
    where the parser's own conversion discards the artefact's spelling.
    """
    if observed_value_kind(casilla.value) is CasillaValueKind.BOOLEAN:
        return casilla.raw
    return str(casilla.value)


def observed_header_facts_from_submitted_file(
    *,
    snapshot: RegistrySnapshot,
    body: bytes,
    operation: PinnedAuthorityOperation,
) -> tuple[ObservedHeaderFact, ...]:
    """Return the header facts AEAT states in the submitted fichero, with provenance.

    The disposition is one of these. AEAT models the tipo de declaración as a
    header field in its diseño de registro, the export layout models it as a
    header, and the parser returns it as a header -- the only place it stopped
    being a header was this module, which read ``parsed.casillas`` and discarded
    ``parsed.fields`` entirely. The code was already in the bytes and already
    decoded before being dropped.

    Deliberately NOT projected as an :class:`ObservedCasillaValue`. A header is
    not a casilla, and the boxes AEAT prints for these elections are absent from
    the record design precisely because AEAT encodes them here instead; giving
    them a synthetic casilla id would put this registry and the official
    structure in disagreement about the concept's kind.

    This is the canonical projection and it is TYPED. Each fact carries the
    export parser's own ``source_locator`` alongside the token, because a bare
    ``key -> value`` pair cannot answer where the value was read from, and a
    header fact that reaches persisted evidence without its record-design
    position is not auditable back to the bytes.
    Returns an empty tuple rather than raising when the payload cannot be parsed
    against the layout. The casilla projection is the caller's primary result and
    reports its own failure loudly; a header read that fails must not take the
    casillas down with it. A registry that cannot resolve the layout or its
    source bytes is a different failure and raises, so it never reads as a
    fichero without headers.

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
        return ()

    facts: list[ObservedHeaderFact] = []
    for field_value in parsed.fields:
        definition = resolved.fields_by_id.get(field_value.field_id)
        if definition is None or definition.kind is not CasillaFieldKind.HEADER:
            continue
        producer_key = definition.producer_key
        if producer_key is None or field_value.value is None:
            continue
        token = str(field_value.value).strip()
        if not token:
            # An unset one-byte flag is blank. Recording it empty would be
            # indistinguishable from AEAT stating a value, so it is omitted --
            # the same honesty the register's request-type projection applies.
            continue
        facts.append(
            ObservedHeaderFact(
                header_key=producer_key.value,
                value=token,
                source_artefact_kind="submitted_file",
                source_locator=field_value.source_locator,
            ),
        )
    return tuple(facts)


def read_filed_fichero(
    *,
    snapshot: RegistrySnapshot,
    body: bytes,
    operation: PinnedAuthorityOperation,
) -> FiledFicheroReading:
    """Read every casilla, header fact and draft coordinate a filed fichero states.

    A fichero the pinned export layout cannot read raises
    :class:`RegistryValidationError` rather than yielding a partial reading:
    a value guessed from a layout that refused the payload cannot be told
    apart from one that was read.

    Core types:
    :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
    """
    resolved = resolve_export_layout(snapshot)
    parsed = parse_filed_payload(
        resolved.layout,
        body,
        sources=snapshot.sources,
        source_payloads=published_layout_source_payloads(snapshot=snapshot, operation=operation),
        casillas=snapshot.revision.casillas,
    )
    row_casilla_ids = row_binding_casilla_ids_by_field(snapshot.revision, resolved.layout)
    casillas: list[FiledFicheroCasilla] = []
    draft_values: dict[str, str] = {}
    for field_value in parsed.fields:
        definition = resolved.fields_by_id.get(field_value.field_id)
        if (
            definition is not None
            and definition.kind is CasillaFieldKind.DRAFT
            and definition.draft_attribute is not None
        ):
            draft_values[definition.draft_attribute] = "" if field_value.value is None else str(field_value.value)
        casilla_id = field_value.casilla_id or row_casilla_ids.get(field_value.field_id)
        if casilla_id is None or field_value.value is None:
            continue
        casillas.append(
            FiledFicheroCasilla(
                casilla_id=casilla_id,
                value=field_value.value,
                token=_observed_value_token(field_value),
                value_kind=observed_value_kind(field_value.value),
                source_locator=field_value.source_locator,
            ),
        )
    return FiledFicheroReading(
        casillas=tuple(casillas),
        headers=observed_header_facts_from_submitted_file(snapshot=snapshot, body=body, operation=operation),
        draft_values=draft_values,
    )
