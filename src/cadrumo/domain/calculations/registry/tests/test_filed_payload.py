"""Downloaded evidence has distinct framing and reserved-slot rules from export."""

from decimal import Decimal

import pytest

from ...export_field_kind import CasillaFieldKind
from ..authority import bundled_indexed_authority
from ..errors import RegistryValidationError
from ..export_parse import parse_export_payload, parse_filed_payload
from ..export_value_policy import ExportValuePolicy
from ..fixed_width_codec import render_empty_block_slot
from ..schema_exports import ExportFieldDefinition, ExportLayoutDefinition, ExportRecordDefinition
from .authored_editions import filing_year_envelope

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_YEAR = filing_year_envelope().floor
_PREFIX = f"<T3030{_YEAR}1T0000>".encode() + b" " * (328 - 17)
_CLOSER = f"</T3030{_YEAR}1T0000>".encode()
_FIRST = b"A01234SIGZ"
_SECOND = b"B00056   Z"


@pytest.fixture
def layout() -> ExportLayoutDefinition:
    with bundled_indexed_authority().operation() as operation:
        source = operation.snapshot("303", filing_year=_YEAR, period="1T").revision.export_layouts[0]
        assert source.filing_envelope is not None
        records = []
        for index, marker in enumerate(("A", "B")):
            common = dict(
                required=True,
                padding="none",
                justification="none",
                signed=False,
                source_refs=source.source_refs,
                legal_refs=source.legal_refs,
            )
            fields = (
                ExportFieldDefinition.model_validate(
                    dict(
                        **common,
                        id=f"{marker}.start",
                        kind=CasillaFieldKind.LITERAL,
                        literal=marker,
                        offset=1,
                        length=1,
                        data_type="text",
                    )
                ),
                ExportFieldDefinition.model_validate(
                    dict(
                        **{**common, "padding": "left_zero", "justification": "right"},
                        id=f"{marker}.amount",
                        kind=CasillaFieldKind.CASILLA,
                        casilla_id=f"0{index + 1}",
                        offset=2,
                        length=5,
                        data_type="decimal",
                        decimals=2,
                    )
                ),
                ExportFieldDefinition.model_validate(
                    dict(
                        **common,
                        id=f"{marker}.reserved",
                        kind=CasillaFieldKind.FILLER,
                        offset=7,
                        length=3,
                        data_type="text",
                    )
                ),
                ExportFieldDefinition.model_validate(
                    dict(
                        **common,
                        id=f"{marker}.end",
                        kind=CasillaFieldKind.LITERAL,
                        literal="Z",
                        offset=10,
                        length=1,
                        data_type="text",
                    )
                ),
            )
            records.append(
                ExportRecordDefinition(
                    id=f"record-{marker.lower()}",
                    record_type=marker,
                    order=index,
                    encoding="iso-8859-1",
                    line_ending="crlf",
                    fields=fields,
                )
            )
        return ExportLayoutDefinition(
            id="filed-framing-proof",
            records=tuple(records),
            source_refs=source.source_refs,
            legal_refs=source.legal_refs,
            filing_envelope=source.filing_envelope.model_copy(update={"body_record_ids": tuple(r.id for r in records)}),
        )


@pytest.mark.parametrize("separator", [b"", b"\r\n"])
def test_filed_payload_preserves_reserved_bytes_without_promoting_them(
    layout: ExportLayoutDefinition, separator: bytes
) -> None:
    body = _PREFIX + _FIRST + separator + _SECOND + separator + _CLOSER
    parsed = parse_filed_payload(layout, body)
    assert [row.value for row in parsed.casillas] == [Decimal("12.34"), Decimal("0.56")]
    reserved = next(row for row in parsed.fields if row.field_id == "A.reserved")
    assert (reserved.raw, reserved.value, reserved.casilla_id) == ("SIG", None, None)
    with pytest.raises(RegistryValidationError):
        parse_export_payload(layout, body)
    assert all(record.line_ending.value == "crlf" for record in layout.records)


def test_strict_export_still_requires_declared_terminators(layout: ExportLayoutDefinition) -> None:
    blank = _FIRST.replace(b"SIG", b"   ")
    parsed = parse_export_payload(layout, _PREFIX + blank + b"\r\n" + _SECOND + b"\r\n" + _CLOSER)
    assert parsed.casillas[0].value == Decimal("12.34")
    with pytest.raises(RegistryValidationError, match="missing declared line ending"):
        parse_export_payload(layout, _PREFIX + blank + _SECOND + _CLOSER)


@pytest.mark.parametrize(
    "body",
    [
        _FIRST[:-1] + _SECOND,
        _FIRST.replace(b"Z", b"X") + _SECOND,
        _SECOND + _FIRST,
        _FIRST + b"\r\n" + _SECOND,
        _FIRST + _SECOND + b"\r\n",
        _FIRST.replace(b"01234", b"01X34") + _SECOND,
    ],
)
def test_filed_payload_refuses_bad_width_literal_order_framing_and_numeric_data(
    layout: ExportLayoutDefinition, body: bytes
) -> None:
    with pytest.raises(RegistryValidationError):
        parse_filed_payload(layout, _PREFIX + body + _CLOSER)


def test_filed_payload_requires_matching_envelope_closer(layout: ExportLayoutDefinition) -> None:
    with pytest.raises(RegistryValidationError, match="relative closer"):
        parse_filed_payload(layout, _PREFIX + _FIRST + _SECOND + _CLOSER.replace(b"1T", b"2T"))


def test_compact_admission_requires_a_declared_envelope(layout: ExportLayoutDefinition) -> None:
    with pytest.raises(RegistryValidationError, match="missing declared line ending"):
        parse_filed_payload(layout.model_copy(update={"filing_envelope": None}), _FIRST + _SECOND)


def _with_a_third_page(layout: ExportLayoutDefinition) -> ExportLayoutDefinition:
    """Add a page C after page B, laid out like it."""
    page_b = layout.records[1]
    fields = tuple(
        field.model_copy(
            update={
                "id": field.id.replace("B.", "C."),
                "literal": "C" if field.literal == "B" else field.literal,
                "casilla_id": "03" if field.casilla_id is not None else None,
            }
        )
        for field in page_b.fields
    )
    page_c = page_b.model_copy(update={"id": "record-c", "record_type": "C", "order": 2, "fields": fields})
    return layout.model_copy(update={"records": (*layout.records, page_c)})


@pytest.mark.parametrize("separator", [b"", b"\r\n"])
@pytest.mark.parametrize(
    ("pages", "read"),
    [
        ((_FIRST, b"C00099   Z"), {"01": Decimal("12.34"), "03": Decimal("0.99")}),
        ((_FIRST, _SECOND), {"01": Decimal("12.34"), "02": Decimal("0.56")}),
        ((_FIRST,), {"01": Decimal("12.34")}),
    ],
)
def test_a_page_the_filed_return_leaves_out_is_absent_and_the_others_are_read(
    layout: ExportLayoutDefinition, pages: tuple[bytes, ...], read: dict[str, Decimal], separator: bytes
) -> None:
    body = _PREFIX + b"".join(page + separator for page in pages) + _CLOSER
    parsed = parse_filed_payload(_with_a_third_page(layout), body)
    assert {row.casilla_id: row.value for row in parsed.casillas} == read


@pytest.mark.parametrize("body", [b"C00099   Z", _FIRST + b"D00099   Z", _FIRST + b"C00099   Z" + _SECOND, b""])
def test_only_a_known_later_page_or_the_end_lets_a_page_be_absent(layout: ExportLayoutDefinition, body: bytes) -> None:
    with pytest.raises(RegistryValidationError):
        parse_filed_payload(_with_a_third_page(layout), _PREFIX + body + _CLOSER)


def test_an_export_still_carries_every_page(layout: ExportLayoutDefinition) -> None:
    blank = _FIRST.replace(b"SIG", b"   ")
    with pytest.raises(RegistryValidationError, match="payload ended before export record"):
        parse_export_payload(layout, _PREFIX + blank + b"\r\n" + _CLOSER)


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_every_edition_of_the_annual_return_reads_past_each_page_left_out(year: int) -> None:
    """Each page after the first is known by its own marker, whatever its length."""
    with bundled_indexed_authority().operation() as operation:
        (layout,) = operation.filed_document_snapshot("390", filing_year=year, period="0A").revision.export_layouts
    envelope = layout.filing_envelope
    assert envelope is not None
    pages = [(record.id, _empty_page(record)) for record in sorted(layout.records, key=lambda item: item.order)]
    prefix = f"<T3900{year}0A0000>".encode().ljust(envelope.prefix_extent)
    closer = envelope.closer_for(prefix[: envelope.opening_tag_extent])
    for absent, _page in pages[1:]:
        kept = [(page_id, page) for page_id, page in pages if page_id != absent]
        parsed = parse_filed_payload(layout, prefix + b"".join(page for _id, page in kept) + closer)
        assert list(dict.fromkeys(row.record_id for row in parsed.fields)) == [page_id for page_id, _page in kept]


def _empty_page(record: ExportRecordDefinition) -> bytes:
    """Return a page of the design with its constants and nothing else filled in."""
    text = [" "] * max((field.offset or 0) + (field.length or 0) - 1 for field in record.fields)
    for field in record.fields:
        assert field.offset is not None and field.length is not None
        if field.kind is CasillaFieldKind.LITERAL:
            slot = field.literal
        elif field.id.endswith("-tax-id"):
            slot = "12345678Z"
        elif field.data_type == "date":
            slot = "0" * field.length
        elif field.value_policy is ExportValuePolicy.FOUR_DIGIT_YEAR:
            slot = str(_YEAR)
        elif field.required and field.data_type == "text" and field.kind is not CasillaFieldKind.FILLER:
            slot = "A"
        else:
            slot = render_empty_block_slot(field)
        assert slot is not None
        text[field.offset - 1 : field.offset - 1 + field.length] = slot.ljust(field.length)
    return "".join(text).encode(record.encoding)
