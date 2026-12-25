"""A return filed the year before the supported years is read with that year's design.

The files are synthetic. Their record lengths and the position of each amount
are those the official record designs print, written out here, so they do not
follow the layout under test. The layout supplies only what an empty field of a
record looks like.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import AnyHttpUrl

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority

from ......core.period import Period
from ......domain.calculations.export_field_kind import CasillaFieldKind
from ......domain.calculations.registry.fixed_width_codec import render_empty_block_slot
from ......domain.calculations.registry.schema_references import TemporalProjectionDirection
from ......domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..declarations_observations import (
    register_read_guard_policy,
    registry_observation_from_filed_declaration,
    registry_snapshot_for_declaration,
    reread_held_filed_declaration,
)
from ..errors import SedeParseError
from ..schema import FiledDeclaracionArtefact, FiledDeclaracionObservation
from .declarations_support import DECLARATIONS_LISTING_URL

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]

YEAR = filing_year_envelope().floor - 1
_ENVELOPE_PREFIX_LENGTH = 328
_STORAGE_REF = "held:submitted-file"
_M303_RECORDS = {"01000": 1464, "03000": 1079}
_M390_RECORDS = {
    "01000": 1175,
    "02000": 1211,
    "03000": 1398,
    "04000": 378,
    "05000": 1364,
    "06000": 828,
    "07000": 776,
    "08000": 1092,
}


# What the first page of every return states of the person and the period, at its official position.
_IDENTITY = {
    "303": {13: "C", 14: "12345678Z", 23: "PERSONA SINTETICA", 103: str(YEAR), 107: "{period}"},
    # The dates of the powers of a legal person's representatives are numeric fields, empty as zeros.
    "390": {
        14: "12345678Z",
        23: "PERSONA SINTETICA",
        103: str(YEAR),
        722: "00000000",
        831: "00000000",
        940: "00000000",
    },
}


@dataclass(frozen=True)
class _Amount:
    """One amount: its record, its printed box, its official position, and its cents."""

    record: str
    box: str
    position: int
    cents: int


@dataclass(frozen=True)
class Filed:
    modelo: str
    period: str
    records: dict[str, int]
    amounts: tuple[_Amount, ...]


_QUARTER = (
    _Amount("01000", "28", 517, 123_456),
    _Amount("01000", "45", 806, 25_926),
    _Amount("03000", "61", 46, 70_001),
    _Amount("03000", "110", 289, 60_000),
    _Amount("03000", "78", 306, 20_000),
    _Amount("03000", "87", 323, 40_000),
    _Amount("03000", "69", 357, -4_250),
    _Amount("03000", "71", 391, -4_250),
)
_ANNUAL = (
    _Amount("02000", "47", 1033, 210_000),
    _Amount("03000", "49", 132, 40_000),
    _Amount("04000", "64", 183, 40_000),
    _Amount("04000", "65", 200, 170_000),
    _Amount("06000", "86", 81, 170_000),
    _Amount("06000", "108", 650, 1_000_000),
)
# A return carries only the pages that correspond to it.
_M390_PAGES_THAT_APPLY = {page: _M390_RECORDS[page] for page in ("01000", "02000", "03000", "04000", "06000")}
RETURNS = (
    Filed("303", "2T", _M303_RECORDS, _QUARTER),
    Filed("303", "3T", _M303_RECORDS, (*_QUARTER, _Amount("03000", "120", 63, 9_900))),
    Filed("303", "4T", _M303_RECORDS, (*_QUARTER, _Amount("03000", "120", 63, 9_900))),
    Filed("390", "0A", _M390_RECORDS, _ANNUAL),
    Filed("390", "0A", _M390_PAGES_THAT_APPLY, _ANNUAL),
)
EACH_RETURN = pytest.mark.parametrize(
    "filed", RETURNS, ids=lambda item: f"{item.modelo}_{item.period}_{len(item.records)}_pages"
)


def _wire(cents: int) -> str:
    return f"N{-cents:016d}" if cents < 0 else f"{cents:017d}"


def filed_file(filed: Filed, operation: PinnedAuthorityOperation) -> bytes:
    snapshot = operation.filed_document_snapshot(filed.modelo, filing_year=YEAR, period=filed.period)
    (layout,) = snapshot.revision.export_layouts
    tag = f"T{filed.modelo}0{YEAR}{filed.period}0000>"
    pages: list[str] = []
    for page, length in filed.records.items():
        opening = f"<T{filed.modelo}{page}>"
        (record,) = (
            item
            for item in layout.records
            if any(field.literal == page for field in item.fields if field.kind is CasillaFieldKind.LITERAL)
        )
        text = [" "] * length
        for field in record.fields:
            assert field.offset is not None and field.length is not None
            start = field.offset - 1
            slot = field.literal if field.kind is CasillaFieldKind.LITERAL else render_empty_block_slot(field)
            assert slot is not None and start + field.length <= length, field.id
            text[start : start + field.length] = slot.ljust(field.length)
        if page == "01000":
            for position, stated in _IDENTITY[filed.modelo].items():
                value = stated.format(period=filed.period)
                text[position - 1 : position - 1 + len(value)] = value
        for amount in filed.amounts:
            if amount.record == page:
                text[amount.position - 1 : amount.position + 16] = _wire(amount.cents)
        rendered = "".join(text)
        assert len(rendered) == length and rendered.startswith(opening) and rendered.endswith(f"</{opening[1:]}")
        pages.append(rendered)
    return (f"<{tag}".ljust(_ENVELOPE_PREFIX_LENGTH) + "".join(pages) + f"</{tag}").encode("iso-8859-1")


def held_unread(filed: Filed, body: bytes, operation: PinnedAuthorityOperation) -> FiledDeclaracionObservation:
    """Return an observation as a sync kept it when it read the file with another year's design."""
    presented = datetime(YEAR + 1, 1, 20, 10, tzinfo=UTC)
    return FiledDeclaracionObservation(
        modelo=filed.modelo,
        ejercicio=YEAR,
        period=Period.from_year_and_code(YEAR, filed.period),
        expediente_id=f"{YEAR}{filed.modelo}00000001A",
        status="ALTA",
        presented_at=presented,
        authenticated_identity="12345678Z",
        artefacts=(
            FiledDeclaracionArtefact(
                kind="submitted_file",
                source_url=AnyHttpUrl(DECLARATIONS_LISTING_URL),
                content_type="application/octet-stream",
                byte_count=len(body),
                sha256=hashlib.sha256(body).hexdigest(),
                captured_at=presented,
                storage_ref=_STORAGE_REF,
            ),
        ),
        metadata={"tipo_solicitud": "", "submitted_file_extraction_error": "read with another year's design"},
        registry_snapshot_ref=operation.reading_snapshot(
            filed.modelo, filing_year=YEAR, period=filed.period
        ).snapshot_ref,
    )


@EACH_RETURN
def test_a_held_return_without_figures_is_read_from_its_kept_bytes(filed: Filed) -> None:
    loaded: list[str] = []
    with bundled_indexed_authority().operation() as operation:
        body = filed_file(filed, operation)
        held = held_unread(filed, body, operation)

        def load(storage_ref: str) -> bytes:
            loaded.append(storage_ref)
            return body

        read = reread_held_filed_declaration(held, load_artefact=load, operation=operation)
        snapshot = registry_snapshot_for_declaration(held, operation=operation)
        enrolled = registry_observation_from_filed_declaration(read, operation=operation)

    # Every figure comes from the bytes in custody: nothing else is asked for.
    assert loaded == [_STORAGE_REF]
    assert read.extraction_coverage == {"submitted_file": 1.0}
    assert read.metadata == {"tipo_solicitud": ""}
    values = {item.casilla_id: Decimal(item.value) for item in read.casillas if item.value_kind == "numeric"}
    boxes = {str(casilla.number): casilla.id for casilla in snapshot.revision.casillas}
    for amount in filed.amounts:
        expected = Decimal(amount.cents) / 100
        assert values[boxes[amount.box]] == expected, amount
        assert enrolled.casilla_values[boxes[amount.box]] == expected, amount
    # What is stored names the edition whose design read it.
    assert read.registry_snapshot_ref == snapshot.snapshot_ref
    assert read.registry_snapshot_ref != held.registry_snapshot_ref


@EACH_RETURN
def test_the_edition_that_reads_the_return_is_that_of_its_own_year(filed: Filed) -> None:
    with bundled_indexed_authority().operation() as operation:
        read_with = operation.filed_document_snapshot(filed.modelo, filing_year=YEAR, period=filed.period)

    assert read_with.revision_projection_direction is TemporalProjectionDirection.AUTHORED
    assert (read_with.filing_year, read_with.authored_filing_year) == (YEAR, YEAR)
    assert not read_with.revision.formulas


@EACH_RETURN
def test_a_file_one_byte_short_is_still_refused(filed: Filed) -> None:
    with bundled_indexed_authority().operation() as operation:
        body = filed_file(filed, operation)
        cut = body[: _ENVELOPE_PREFIX_LENGTH + 200] + body[_ENVELOPE_PREFIX_LENGTH + 201 :]
        with pytest.raises(SedeParseError, match="still yields no figures"):
            reread_held_filed_declaration(
                held_unread(filed, cut, operation), load_artefact=lambda _ref: cut, operation=operation
            )


@EACH_RETURN
def test_reading_the_return_opens_no_other_page_of_the_aeat(filed: Filed) -> None:
    """The pages a read may open are those of the edition the portal is described in."""
    with bundled_indexed_authority().operation() as operation:
        held = held_unread(filed, b"", operation)
        policy = register_read_guard_policy(held, operation=operation)
        assert policy.allowed_hosts
