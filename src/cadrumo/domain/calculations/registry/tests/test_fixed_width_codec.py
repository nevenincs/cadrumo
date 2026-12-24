"""Focused contract tests for canonical fixed-width coercion and shape."""

from __future__ import annotations

import calendar
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from cadrumo.core.filing_producer_key import FilingProducerKey

from .....core.decimal.fixed_width import coerce_fixed_width_decimal
from .....core.directory_scan import scan_directory
from ..errors import RegistryValidationError
from ..export_value_policy import ExportValuePolicy, ParsedExportPolicyWireValue
from ..fixed_width_codec import (
    ExportEncoding,
    ExportJustification,
    ExportPadding,
    FixedWidthRecordRenderError,
    fixed_width_field_order,
    render_fixed_width_export_field,
    render_fixed_width_export_record_body,
)
from ..fixed_width_parser import parse_fixed_width_export_field
from ..schema_exports import ExportFieldDefinition, ExportRecordDefinition
from .authored_editions import filing_year_envelope

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]

_YEAR = filing_year_envelope().horizon
_YEAR_TAIL = str(_YEAR)[-2:]
_LEAP_YEAR = next(year for year in filing_year_envelope().years if calendar.isleap(year))
_COMMON_YEAR = next(year for year in filing_year_envelope().years if not calendar.isleap(year))
_SAMPLE_DATE = date(_YEAR, 3, 14)


def _field(**overrides: object) -> ExportFieldDefinition:
    payload: dict[str, object] = {
        "id": "fixed-width-field",
        "offset": 1,
        "length": 5,
        "kind": "casilla",
        "casilla_id": "01",
        "data_type": "integer",
        "required": False,
        "padding": "left_zero",
        "justification": "right",
        "signed": False,
        "legal_refs": ("ley-27-2014:art-40",),
        "source_refs": ("aeat-dr-200-2025",),
    }
    payload.update(overrides)
    return ExportFieldDefinition.model_validate(payload)


def test_fixed_width_field_order_is_offset_then_id_with_unpositioned_fields_first() -> None:
    """Equal offsets order by id and a field without an offset leads every positioned one."""
    zeta = _field(id="zeta", offset=3, length=2)
    alpha = _field(id="alpha", offset=3, length=2)
    first = _field(id="first", offset=1, length=2)
    logical = _field(id="logical", offset=None, length=None)
    ordered = fixed_width_field_order((zeta, first, alpha, logical))
    assert [field.id for field in ordered] == ["logical", "first", "alpha", "zeta"]


def test_m369_required_complementaria_marker_keeps_the_official_negative_answer() -> None:
    """The required C-or-space marker preserves a negative answer on read-back."""
    field = _field(
        kind="header",
        casilla_id=None,
        producer_key=FilingProducerKey.AMENDMENT_IS_COMPLEMENTARIA,
        data_type="text",
        length=1,
        required=True,
        padding="right_space",
        justification="left",
        presence_marker="C",
    )
    for answer in ("C", " "):
        wire = render_fixed_width_export_field(field, answer)
        assert parse_fixed_width_export_field(field, wire) == answer
        assert render_fixed_width_export_field(field, parse_fixed_width_export_field(field, wire)) == wire
    with pytest.raises(RegistryValidationError, match="has no value"):
        render_fixed_width_export_field(field, None)
    unrelated = field.model_copy(update={"presence_marker": None})
    with pytest.raises(RegistryValidationError, match="has no value"):
        parse_fixed_width_export_field(unrelated, " ")


@pytest.mark.parametrize("marker", [" ", "CC"])
def test_presence_marker_refuses_blank_or_wrong_width(marker: str) -> None:
    with pytest.raises(ValidationError, match="presence marker"):
        _field(
            kind="header",
            casilla_id=None,
            producer_key=FilingProducerKey.AMENDMENT_IS_COMPLEMENTARIA,
            data_type="text",
            length=1,
            required=True,
            padding="right_space",
            justification="left",
            presence_marker=marker,
        )


@pytest.mark.parametrize(("kind", "literal", "expected"), (("literal", "25", "25"), ("filler", None, "  ")))
def test_retained_wire_values_do_not_override_declared_constants(kind: str, literal: str | None, expected: str) -> None:
    field = _field(
        kind=kind,
        casilla_id=None,
        literal=literal,
        data_type="text",
        length=2,
        padding="none",
        justification="none",
    )
    retained = ParsedExportPolicyWireValue(ExportValuePolicy.FOUR_DIGIT_YEAR_FINAL_TWO_DIGITS, "26")
    assert render_fixed_width_export_field(field, retained) == expected


@pytest.mark.parametrize("value", (" 1", "1 ", "+1", "1e2", "NaN", "Infinity", True, 1.0))
def test_fixed_width_decimal_coercion_refuses_noncanonical_or_lossy_values(value: object) -> None:
    with pytest.raises(ValueError):
        coerce_fixed_width_decimal(value)


def test_fixed_width_decimal_coercion_accepts_exact_finite_values() -> None:
    assert coerce_fixed_width_decimal(7) == Decimal(7)
    assert coerce_fixed_width_decimal(Decimal("7.50")) == Decimal("7.50")
    assert coerce_fixed_width_decimal("7.50") == Decimal("7.50")


def test_integer_refuses_fractional_decimal_without_truncation() -> None:
    with pytest.raises(RegistryValidationError, match="fractional"):
        render_fixed_width_export_field(_field(), Decimal("7.5"))


@pytest.mark.parametrize(
    ("padding", "justification"),
    (
        ("left_zero", "left"),
        ("left_space", "left"),
        ("right_space", "right"),
        ("none", "left"),
    ),
)
def test_schema_refuses_contradictory_padding_and_justification(padding: str, justification: str) -> None:
    with pytest.raises(ValidationError, match="requires"):
        _field(padding=padding, justification=justification)


def test_padding_and_justification_are_hydrated_as_the_public_closed_axes() -> None:
    field = _field()

    assert field.padding is ExportPadding.LEFT_ZERO
    assert field.justification is ExportJustification.RIGHT


def test_record_encoding_is_the_public_closed_axis_and_refuses_unknown_codecs() -> None:
    record = ExportRecordDefinition(
        id="encoding-proof",
        record_type="1",
        order=0,
        encoding="iso-8859-1",
        line_ending="none",
        fields=(_field(),),
    )
    assert record.encoding is ExportEncoding.ISO_8859_1

    with pytest.raises(ValidationError, match="encoding"):
        ExportRecordDefinition(
            id="invalid-encoding",
            record_type="1",
            order=0,
            encoding="utf-8",
            line_ending="none",
            fields=(_field(),),
        )


def test_parser_rejects_noncanonical_left_zero_and_accepts_declared_left_space() -> None:
    left_zero = _field()
    left_space = _field(padding="left_space", justification="right")

    with pytest.raises(RegistryValidationError, match="ASCII digits"):
        parse_fixed_width_export_field(left_zero, "   12")
    assert parse_fixed_width_export_field(left_space, "   12") == Decimal(12)
    with pytest.raises(RegistryValidationError, match="noncanonical"):
        parse_fixed_width_export_field(left_space, "00012")


def test_parser_refuses_negative_zero_inline_sign() -> None:
    field = _field(length=5, data_type="money", signed=True)

    with pytest.raises(RegistryValidationError, match="noncanonical"):
        parse_fixed_width_export_field(field, "N0000")


@pytest.mark.parametrize("raw", ("S", "1", "Y"))
def test_ordinary_boolean_wire_refuses_noncanonical_tokens(raw: str) -> None:
    field = _field(length=1, data_type="boolean", padding="right_space", justification="left")

    with pytest.raises(RegistryValidationError, match="canonical X or blank"):
        parse_fixed_width_export_field(field, raw)


@pytest.mark.parametrize(
    "overrides",
    (
        {"signed": True, "length": 1, "data_type": "money"},
        {"signed": True, "data_type": "integer"},
        {"signed": True, "data_type": "decimal", "decimals": 2},
        {"signed": True, "data_type": "money", "padding": "left_space"},
    ),
)
def test_schema_refuses_inconsistent_inline_sign_shapes(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match="signed"):
        _field(**overrides)


def test_ordinary_boolean_semantics_are_x_or_blank_not_numeric_checkbox_policy() -> None:
    field = _field(length=1, data_type="boolean", padding="right_space", justification="left")

    assert render_fixed_width_export_field(field, True) == "X"
    assert render_fixed_width_export_field(field, "true") == "X"
    assert render_fixed_width_export_field(field, False) == " "
    assert render_fixed_width_export_field(field, "false") == " "


@pytest.mark.parametrize("invalid", (["X"], {"selected": True}))
def test_boolean_refuses_unhashable_invalid_values_through_the_typed_boundary(invalid: object) -> None:
    field = _field(length=1, data_type="boolean", padding="right_space", justification="left")

    with pytest.raises(RegistryValidationError):
        render_fixed_width_export_field(field, invalid)


@pytest.mark.parametrize("invalid", ([1], {"value": 1}))
def test_numeric_refuses_unhashable_invalid_values_through_the_typed_boundary(invalid: object) -> None:
    with pytest.raises(RegistryValidationError):
        render_fixed_width_export_field(_field(), invalid)


def test_allowed_integer_domain_is_enforced_symmetrically_after_wire_normalization() -> None:
    field = _field(
        length=2,
        value_policy=ExportValuePolicy.ENUMERATED_DIGITS,
        allowed_values=("3", "1"),
    )

    assert field.allowed_values == ("1", "3")
    assert render_fixed_width_export_field(field, 1) == "01"
    assert parse_fixed_width_export_field(field, "03") == Decimal(3)
    with pytest.raises(RegistryValidationError, match="outside allowed_values"):
        render_fixed_width_export_field(field, "2")
    with pytest.raises(RegistryValidationError, match="outside allowed_values"):
        parse_fixed_width_export_field(field, "02")


def test_absent_enumerated_slot_round_trips_as_absence_when_zero_is_not_an_allowed_value() -> None:
    """AEAT zero-fills an empty numeric field, so a zero fill a rate domain excludes can only mean absence."""
    field = _field(value_policy=ExportValuePolicy.ENUMERATED_DIGITS, allowed_values=("50",))

    rendered = render_fixed_width_export_field(field, None)

    assert rendered == "00000"
    assert parse_fixed_width_export_field(field, rendered) is None
    assert parse_fixed_width_export_field(field, "00050") == Decimal(50)
    with pytest.raises(RegistryValidationError, match="outside allowed_values"):
        render_fixed_width_export_field(field, 0)
    with pytest.raises(RegistryValidationError, match="outside allowed_values"):
        parse_fixed_width_export_field(field, "00049")


def test_zero_fill_stays_a_value_where_zero_is_allowed_and_refuses_where_the_slot_is_required() -> None:
    """Only an optional slot whose domain excludes zero may read a zero fill back as absence."""
    zero_allowed = _field(value_policy=ExportValuePolicy.ENUMERATED_DIGITS, allowed_values=("0",))
    required = _field(value_policy=ExportValuePolicy.ENUMERATED_DIGITS, allowed_values=("50",), required=True)

    assert parse_fixed_width_export_field(zero_allowed, "00000") == Decimal(0)
    with pytest.raises(RegistryValidationError, match="outside allowed_values"):
        parse_fixed_width_export_field(required, "00000")


def test_schema_refuses_allowed_values_under_any_other_value_policy() -> None:
    """Enumerated digits is the one POLICY a closed domain may be paired with.

    Every other policy already fixes the slot's meaning -- a checkbox, a year, a
    calendar part -- so a domain declared beside it would either restate that
    policy or contradict it, and neither is a reviewed statement about values.
    """
    with pytest.raises(ValidationError, match="requires value_policy"):
        _field(
            length=1,
            allowed_values=("1",),
            value_policy="selected-1-unselected-0",
        )


def test_schema_refuses_a_policyless_allowed_domain_outside_the_scaled_amount_shape() -> None:
    """Without a policy, only the unsigned scaled-amount slot carries a domain.

    An integer slot declaring no policy has no reviewed spelling for a member,
    which is what the enumerated policy exists to supply; the scaled shape
    supplies it instead through its declared decimal count.
    """
    with pytest.raises(ValidationError, match="allowed_values requires an unsigned"):
        _field(length=1, allowed_values=("1",))


def test_a_scaled_amount_slot_carries_a_closed_domain_of_wire_digit_runs() -> None:
    """A member is the digit run the slot prints, so the domain reads as the design spells it.

    This is the shape of modelo 303's Tipo % slots: three integer positions and
    two decimals in five bytes, whose design closes recargo de equivalencia to
    ``"00000", "00050", "00062"``. Rendering and parsing settle the member
    identically, and a value outside the domain never reaches the wire rather
    than being coerced onto it.
    """
    field = _field(
        length=5,
        data_type="decimal",
        decimals=2,
        allowed_values=("0", "50", "62"),
    )

    assert render_fixed_width_export_field(field, Decimal("0.50")) == "00050"
    assert render_fixed_width_export_field(field, Decimal("0.62")) == "00062"
    assert render_fixed_width_export_field(field, Decimal(0)) == "00000"
    assert parse_fixed_width_export_field(field, "00050") == Decimal("0.50")
    # A units reading of the domain would admit 50 % here and refuse 0.50 %.
    with pytest.raises(RegistryValidationError, match="outside allowed_values"):
        render_fixed_width_export_field(field, Decimal(50))
    with pytest.raises(RegistryValidationError, match="outside allowed_values"):
        render_fixed_width_export_field(field, Decimal("0.51"))
    with pytest.raises(RegistryValidationError, match="outside allowed_values"):
        parse_fixed_width_export_field(field, "00051")
    with pytest.raises(RegistryValidationError, match="not one of its allowed wire values"):
        render_fixed_width_export_field(field, Decimal("0.505"))


def test_a_zero_domain_on_a_scaled_slot_refuses_any_other_amount() -> None:
    """Modelo 390's expired-rate slots: fifteen-and-two bytes mandated to zero."""
    field = _field(length=17, data_type="decimal", decimals=2, allowed_values=("0",))

    assert render_fixed_width_export_field(field, Decimal("0.00")) == "0" * 17
    assert parse_fixed_width_export_field(field, "0" * 17) == Decimal("0.00")
    with pytest.raises(RegistryValidationError, match="outside allowed_values"):
        render_fixed_width_export_field(field, Decimal("0.01"))
    with pytest.raises(RegistryValidationError, match="outside allowed_values"):
        parse_fixed_width_export_field(field, "0" * 14 + "100")


def test_a_scaled_domain_member_is_charged_the_slot_width() -> None:
    """A member longer than the slot is refused; one that fills it is admitted."""
    with pytest.raises(ValidationError, match="out-of-width"):
        _field(length=5, data_type="decimal", decimals=2, allowed_values=("123456",))

    assert _field(length=5, data_type="decimal", decimals=2, allowed_values=("12345",)).allowed_values == ("12345",)


@pytest.mark.parametrize(
    ("overrides", "value", "wire", "parsed"),
    (
        (
            {"length": 1, "value_policy": ExportValuePolicy.SELECTED_1_UNSELECTED_0},
            True,
            "1",
            Decimal(1),
        ),
        (
            {"length": 2, "value_policy": ExportValuePolicy.FOUR_DIGIT_YEAR_FINAL_TWO_DIGITS},
            _YEAR,
            _YEAR_TAIL,
            ParsedExportPolicyWireValue(
                policy=ExportValuePolicy.FOUR_DIGIT_YEAR_FINAL_TWO_DIGITS,
                raw="26",
            ),
        ),
        ({"length": 2, "value_policy": ExportValuePolicy.UNSIGNED_INTEGER}, 7, "07", Decimal(7)),
        (
            {"length": 5, "data_type": "decimal", "decimals": 2, "value_policy": ExportValuePolicy.IMPLIED_DECIMAL},
            Decimal("12.34"),
            "01234",
            Decimal("12.34"),
        ),
        (
            {
                "length": 1,
                "value_policy": ExportValuePolicy.ENUMERATED_DIGITS,
                "allowed_values": ("1", "3"),
            },
            3,
            "3",
            Decimal(3),
        ),
        (
            {
                "length": 4,
                "data_type": "text",
                "padding": "none",
                "justification": "none",
                "value_policy": ExportValuePolicy.DIGIT_STRING,
            },
            "0123",
            "0123",
            "0123",
        ),
        (
            {
                "length": 13,
                "data_type": "text",
                "padding": "none",
                "justification": "none",
                "value_policy": ExportValuePolicy.IDENTIFIER_DIGITS,
            },
            "0012345678901",
            "0012345678901",
            "0012345678901",
        ),
        ({"length": 4, "value_policy": ExportValuePolicy.FOUR_DIGIT_YEAR}, _YEAR, str(_YEAR), Decimal(_YEAR)),
        ({"length": 2, "value_policy": ExportValuePolicy.TWO_DIGIT_MONTH}, 8, "08", Decimal(8)),
        ({"length": 2, "value_policy": ExportValuePolicy.TWO_DIGIT_DAY}, "9", "09", Decimal(9)),
        (
            {
                "length": 8,
                "data_type": "date",
                "padding": "none",
                "justification": "none",
                "date_format": "aaaammdd",
                "value_policy": ExportValuePolicy.YYYYMMDD,
            },
            f"{_LEAP_YEAR}0229",
            f"{_LEAP_YEAR}0229",
            f"{_LEAP_YEAR}0229",
        ),
        (
            {
                "length": 8,
                "data_type": "date",
                "padding": "none",
                "justification": "none",
                "date_format": "ddmmaaaa",
                "value_policy": ExportValuePolicy.DDMMYYYY,
            },
            f"2902{_LEAP_YEAR}",
            f"2902{_LEAP_YEAR}",
            f"2902{_LEAP_YEAR}",
        ),
    ),
)
def test_complete_reviewed_policy_set_renders_and_parses_exact_wire_bytes(
    overrides: dict[str, object],
    value: object,
    wire: str,
    parsed: object,
) -> None:
    field = _field(**overrides)

    assert render_fixed_width_export_field(field, value) == wire
    actual = parse_fixed_width_export_field(field, wire)
    assert actual == parsed
    assert render_fixed_width_export_field(field, actual) == wire


@pytest.mark.parametrize(
    ("policy", "overrides", "value", "wire"),
    (
        (ExportValuePolicy.FRACTIONAL_DIGITS, {"length": 2}, Decimal("123.45"), "45"),
        (ExportValuePolicy.INTEGER_PART, {}, Decimal("123.45"), "00123"),
        (ExportValuePolicy.SIGNED_COMPONENT_FRACTIONAL_DIGITS, {"length": 2}, Decimal("-123.45"), "45"),
        (ExportValuePolicy.SIGNED_COMPONENT_INTEGER_PART, {}, Decimal("-123.45"), "00123"),
        (ExportValuePolicy.SIGNED_COMPONENT_MAGNITUDE, {"data_type": "money"}, Decimal("-123.45"), "12345"),
        (
            ExportValuePolicy.SIGNED_COMPONENT_SIGN,
            {"length": 1, "data_type": "text", "padding": "none", "justification": "none"},
            Decimal("-123.45"),
            "N",
        ),
        (
            ExportValuePolicy.SIGNED_COMPONENT_ZERO_SIGN,
            {"length": 1, "data_type": "text", "padding": "none", "justification": "none"},
            Decimal("-123.45"),
            "N",
        ),
        (ExportValuePolicy.YYYYMMDD_TEXT_YEAR, {"length": 4}, _SAMPLE_DATE.strftime("%Y%m%d"), str(_YEAR)),
        (ExportValuePolicy.YYYYMMDD_TEXT_MONTH, {"length": 2}, _SAMPLE_DATE.strftime("%Y%m%d"), "03"),
        (ExportValuePolicy.YYYYMMDD_TEXT_DAY, {"length": 2}, _SAMPLE_DATE.strftime("%Y%m%d"), "14"),
    ),
)
def test_noninvertible_parts_preserve_their_exact_wire_bytes(
    policy: ExportValuePolicy, overrides: dict[str, object], value: object, wire: str
) -> None:
    field = _field(value_policy=policy, **overrides)

    assert render_fixed_width_export_field(field, value) == wire
    parsed = parse_fixed_width_export_field(field, wire)
    assert parsed == ParsedExportPolicyWireValue(policy=policy, raw=wire)
    assert render_fixed_width_export_field(field, parsed) == wire


@pytest.mark.parametrize(
    ("policy", "raw"),
    (
        (ExportValuePolicy.INTEGER_PART, "45"),
        (ExportValuePolicy.FRACTIONAL_DIGITS, "4X"),
        (ExportValuePolicy.FRACTIONAL_DIGITS, "045"),
    ),
)
def test_retained_wire_cannot_bypass_policy_grammar_or_field_width(policy: ExportValuePolicy, raw: str) -> None:
    field = _field(length=2, value_policy=ExportValuePolicy.FRACTIONAL_DIGITS)

    with pytest.raises(RegistryValidationError):
        render_fixed_width_export_field(field, ParsedExportPolicyWireValue(policy=policy, raw=raw))


def test_retained_wire_requires_a_declared_matching_policy() -> None:
    with pytest.raises(RegistryValidationError):
        render_fixed_width_export_field(
            _field(), ParsedExportPolicyWireValue(policy=ExportValuePolicy.INTEGER_PART, raw="00123")
        )


@pytest.mark.parametrize("value", (None, "", Decimal(0)))
def test_negative_only_sign_writes_its_numeric_zero_state_for_an_empty_amount(value: object) -> None:
    field = _field(
        value_policy=ExportValuePolicy.SIGNED_COMPONENT_ZERO_SIGN,
        length=1,
        data_type="text",
        padding="none",
        justification="none",
    )
    assert render_fixed_width_export_field(field, value) == "0"
    assert parse_fixed_width_export_field(field, "0") == ParsedExportPolicyWireValue(
        policy=ExportValuePolicy.SIGNED_COMPONENT_ZERO_SIGN, raw="0"
    )
    with pytest.raises(RegistryValidationError):
        parse_fixed_width_export_field(field, " ")


def test_enumeration_is_the_only_policy_that_can_combine_with_allowed_values() -> None:
    field = _field(
        length=1,
        value_policy=ExportValuePolicy.ENUMERATED_DIGITS,
        allowed_values=("1", "3"),
    )
    assert render_fixed_width_export_field(field, 1) == "1"
    with pytest.raises(RegistryValidationError, match="outside allowed_values"):
        render_fixed_width_export_field(field, 2)

    with pytest.raises(ValidationError, match="requires value_policy"):
        _field(
            length=4,
            value_policy=ExportValuePolicy.FOUR_DIGIT_YEAR,
            allowed_values=(str(_YEAR),),
        )


@pytest.mark.parametrize(
    ("overrides", "raw"),
    (
        ({"length": 2, "value_policy": ExportValuePolicy.TWO_DIGIT_MONTH}, "13"),
        ({"length": 2, "value_policy": ExportValuePolicy.TWO_DIGIT_DAY, "required": True}, "00"),
        ({"length": 4, "value_policy": ExportValuePolicy.FOUR_DIGIT_YEAR}, "0999"),
        (
            {
                "length": 8,
                "data_type": "date",
                "padding": "none",
                "justification": "none",
                "date_format": "aaaammdd",
                "value_policy": ExportValuePolicy.YYYYMMDD,
            },
            f"{_COMMON_YEAR}0229",
        ),
        (
            {
                "length": 8,
                "data_type": "date",
                "padding": "none",
                "justification": "none",
                "date_format": "ddmmaaaa",
                "value_policy": ExportValuePolicy.DDMMYYYY,
            },
            f"2902{_COMMON_YEAR}",
        ),
        (
            {
                "length": 4,
                "data_type": "text",
                "padding": "none",
                "justification": "none",
                "value_policy": ExportValuePolicy.DIGIT_STRING,
            },
            "12 3",
        ),
    ),
)
def test_policy_wire_mutations_are_refused_before_generic_parsing(
    overrides: dict[str, object],
    raw: str,
) -> None:
    with pytest.raises(RegistryValidationError):
        parse_fixed_width_export_field(_field(**overrides), raw)


_CALENDAR_DATE_SLOTS = pytest.mark.parametrize(
    ("policy", "date_format"),
    ((ExportValuePolicy.YYYYMMDD, "aaaammdd"), (ExportValuePolicy.DDMMYYYY, "ddmmaaaa")),
)


def _calendar_date_field(policy: ExportValuePolicy, date_format: str, *, required: bool) -> ExportFieldDefinition:
    return _field(
        length=8,
        data_type="date",
        padding="none",
        justification="none",
        date_format=date_format,
        value_policy=policy,
        required=required,
    )


@_CALENDAR_DATE_SLOTS
def test_an_optional_date_filled_with_zeros_states_no_date(policy: ExportValuePolicy, date_format: str) -> None:
    optional = _calendar_date_field(policy, date_format, required=False)

    assert parse_fixed_width_export_field(optional, "00000000") is None


@_CALENDAR_DATE_SLOTS
def test_a_required_date_filled_with_zeros_is_refused(policy: ExportValuePolicy, date_format: str) -> None:
    with pytest.raises(RegistryValidationError):
        parse_fixed_width_export_field(_calendar_date_field(policy, date_format, required=True), "00000000")


@pytest.mark.parametrize(
    "overrides",
    (
        {"length": 2, "data_type": "text", "value_policy": ExportValuePolicy.UNSIGNED_INTEGER},
        {"length": 5, "data_type": "integer", "value_policy": ExportValuePolicy.IMPLIED_DECIMAL},
        {"length": 8, "data_type": "integer", "value_policy": ExportValuePolicy.YYYYMMDD},
        {"length": 8, "data_type": "integer", "value_policy": ExportValuePolicy.DDMMYYYY},
        {"length": 4, "value_policy": ExportValuePolicy.DIGIT_STRING},
        {"length": 13, "value_policy": ExportValuePolicy.IDENTIFIER_DIGITS},
        {"length": 3, "value_policy": ExportValuePolicy.FOUR_DIGIT_YEAR},
        {"length": 1, "value_policy": ExportValuePolicy.TWO_DIGIT_MONTH},
        {"length": 3, "value_policy": ExportValuePolicy.TWO_DIGIT_DAY},
        {"length": 1, "value_policy": ExportValuePolicy.ENUMERATED_DIGITS},
    ),
)
def test_schema_refuses_each_policy_on_an_inconsistent_shape(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _field(**overrides)


@pytest.mark.parametrize(
    "allowed_values",
    ((), ("1", "1"), ("",), ("01",), ("+1",), ("１",), ("123456",)),
)
def test_schema_refuses_empty_duplicate_noncanonical_or_out_of_width_allowed_domains(
    allowed_values: tuple[str, ...],
) -> None:
    with pytest.raises(ValidationError, match="allowed_values"):
        _field(value_policy=ExportValuePolicy.ENUMERATED_DIGITS, allowed_values=allowed_values)


@pytest.mark.parametrize(
    "overrides",
    (
        {"data_type": "text"},
        {"data_type": "decimal", "decimals": 2},
        {"data_type": "money"},
        {"signed": True, "data_type": "money"},
        {"padding": "left_space"},
        {"kind": "literal", "literal": "1"},
    ),
)
def test_schema_refuses_allowed_domains_on_incompatible_field_shapes(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _field(
            value_policy=ExportValuePolicy.ENUMERATED_DIGITS,
            allowed_values=("1", "3"),
            **overrides,
        )


@pytest.mark.parametrize("absent", (None, ""))
@pytest.mark.parametrize(
    ("overrides", "expected"),
    (
        ({"data_type": "integer"}, "00000"),
        ({"data_type": "decimal", "decimals": 2}, "00000"),
        ({"data_type": "money"}, "00000"),
    ),
)
def test_optional_numeric_slot_absent_renders_its_declared_blank_fill(
    overrides: dict[str, object],
    expected: str,
    absent: object,
) -> None:
    """An optional numeric casilla the taxpayer lacks occupies its slot as zeros.

    Grounded in the AEAT record designs bundled under
    ``_data/corpus/aeat_official/disenos_registro``: "los campos numéricos que no
    tengan contenido se rellenarán a ceros". The expected wire is the declared
    ``left_zero`` padding across the declared width, not a value invented here.
    """
    field = _field(required=False, **overrides)

    assert render_fixed_width_export_field(field, absent) == expected


@pytest.mark.parametrize("absent", (None, ""))
def test_optional_text_slot_absent_renders_its_declared_blank_fill(absent: object) -> None:
    """Optional identifier text still occupies its official fixed-width slot.

    The identifier policy validates an actual activity identifier. It does not
    invent one where the source authority has none, so an optional absent value
    renders as the schema's two blank bytes rather than reaching that policy.
    """
    field = _field(
        data_type="text",
        length=2,
        padding="none",
        justification="none",
        required=False,
        value_policy=ExportValuePolicy.IDENTIFIER_DIGITS,
    )

    assert render_fixed_width_export_field(field, absent) == "  "


@pytest.mark.parametrize("absent", (None, ""))
@pytest.mark.parametrize(
    "overrides",
    (
        {"data_type": "integer"},
        {"data_type": "decimal", "decimals": 2},
        {"data_type": "money"},
        {"data_type": "money", "signed": True},
    ),
)
def test_required_numeric_slot_absent_still_refuses(overrides: dict[str, object], absent: object) -> None:
    """A required numeric casilla has no blank representation and must refuse.

    This is the anti-weakening half of the optional-slot contract above: were an
    omitted mandatory figure to render as zeros, a filing would silently
    under-declare behind a valid digest. Modelo 180's declarante retenciones
    total and Modelo 145's perceptor birth year are declared ``required = true``
    precisely so this path refuses.
    """
    field = _field(required=True, **overrides)

    with pytest.raises(RegistryValidationError, match="has no value to render"):
        render_fixed_width_export_field(field, absent)


@pytest.mark.parametrize("absent", (None, ""))
def test_required_text_slot_absent_still_refuses(absent: object) -> None:
    """Blank padding remains an optional-slot representation, never a default."""
    field = _field(
        data_type="text",
        length=2,
        padding="none",
        justification="none",
        required=True,
        value_policy=ExportValuePolicy.IDENTIFIER_DIGITS,
    )

    with pytest.raises(RegistryValidationError, match="has no value to render"):
        render_fixed_width_export_field(field, absent)


def test_an_absent_signed_numeric_is_filled_with_zeros_and_no_sign_marker() -> None:
    """A non-negative signed slot is all digits; the sign reserves no byte.

    AEAT's "Disenos de registro" manual states that numeric fields are filled
    with zeros on the left and carried SIN SIGNOS, and that only NEGATIVE amounts
    are preceded by the character N. A blank belongs to alphanumeric fields.

    This previously asserted a leading blank, which is what the renderer used to
    emit and what AEAT does not authorise; a filing carrying it put a space where
    the official format specifies a digit.
    """
    field = _field(data_type="money", signed=True, required=False, length=17)

    rendered = render_fixed_width_export_field(field, None)

    assert rendered == "0" * 17
    assert parse_fixed_width_export_field(field, rendered) == Decimal(0)


def test_a_negative_signed_numeric_is_preceded_by_n_which_displaces_a_digit() -> None:
    """The marker takes the leading position from the magnitude, not an extra byte."""
    field = _field(data_type="money", signed=True, required=True, length=17)

    rendered = render_fixed_width_export_field(field, Decimal("-1000.50"))

    assert rendered == "N" + "100050".rjust(16, "0")
    assert parse_fixed_width_export_field(field, rendered) == Decimal("-1000.50")


def test_a_non_negative_signed_numeric_uses_its_whole_width_for_digits() -> None:
    """Fifteen integer digits fit a seventeen-byte slot when the value is positive.

    The corporate-tax design states exactly this: "15 enteros (o N + 14) y 2
    decimales". Reserving a sign byte unconditionally made the stated capacity
    unrepresentable.
    """
    field = _field(data_type="money", signed=True, required=True, length=17)

    rendered = render_fixed_width_export_field(field, Decimal("999999999999999.99"))

    assert rendered == "9" * 17
    assert parse_fixed_width_export_field(field, rendered) == Decimal("999999999999999.99")


def test_absent_optional_numeric_slot_parses_back_as_its_declared_zero() -> None:
    """The blank fill is canonical wire, so the codec round-trips it."""
    field = _field(data_type="integer", required=False)

    rendered = render_fixed_width_export_field(field, None)

    assert parse_fixed_width_export_field(field, rendered) == Decimal(0)


def test_parser_accepts_blank_optional_binding_but_refuses_required_binding() -> None:
    """Only an explicitly optional inactive row binding may round-trip blank."""
    optional_binding = _field(
        kind="binding",
        casilla_id=None,
        binding="annual-row-optional-value",
        required=False,
    )
    required_binding = _field(
        kind="binding",
        casilla_id=None,
        binding="annual-row-required-value",
        required=True,
    )

    assert parse_fixed_width_export_field(optional_binding, " " * 5) is None
    with pytest.raises(RegistryValidationError, match="ASCII digits"):
        parse_fixed_width_export_field(required_binding, " " * 5)


def _absence_record(*, required: bool) -> ExportRecordDefinition:
    return ExportRecordDefinition(
        id="absent-optional-numeric-record",
        record_type="1",
        order=0,
        encoding="iso-8859-1",
        line_ending="none",
        fields=(
            _field(id="present-year", offset=1, length=4, casilla_id="01", required=True),
            _field(id="absent-year", offset=5, length=4, casilla_id="02", required=required),
        ),
    )


def test_record_renders_when_an_optional_numeric_casilla_is_absent() -> None:
    """One unfilled optional numeric slot must not refuse the whole record.

    The refusal is raised per record, so before this contract held, a taxpayer
    with no descendants could not export a Modelo 145 communication at all.
    """
    body = render_fixed_width_export_record_body(
        _absence_record(required=False),
        field_values={"01": str(_YEAR)},
    )

    assert body == f"{_YEAR}0000".encode()


def _occurrence_block_record() -> ExportRecordDefinition:
    """Operation 1 always present; operation 2 a block anchored on its own número (DR360 página 2)."""
    return ExportRecordDefinition(
        id="occurrence-block-record",
        record_type="2",
        order=0,
        encoding="iso-8859-1",
        line_ending="none",
        fields=(
            _field(id="op1-numero", offset=1, length=2, casilla_id="01", required=True),
            _field(id="op2-numero", offset=3, length=2, casilla_id="02", required=True, required_with="02"),
            _field(id="op2-importe", offset=5, length=4, casilla_id="03", required=True, required_with="02"),
        ),
    )


@pytest.mark.parametrize(
    ("field_values", "expected"),
    [
        pytest.param({"01": "1", "02": "2", "03": "15"}, b"01020015", id="both-occurrences"),
        pytest.param({"01": "1"}, b"01000000", id="empty-second-block-renders-its-fill"),
    ],
)
def test_an_occurrence_block_is_whole_or_blank(field_values: dict[str, str], expected: bytes) -> None:
    assert render_fixed_width_export_record_body(_occurrence_block_record(), field_values=field_values) == expected


@pytest.mark.parametrize(
    ("field_values", "field_id", "reason"),
    [
        pytest.param({"01": "1", "02": "2"}, "op2-importe", "fixed_width_value", id="anchored-block-missing-campo"),
        pytest.param({"01": "1", "03": "15"}, "op2-importe", "block_anchor", id="campo-without-its-anchor"),
    ],
)
def test_an_occurrence_block_refuses_a_partial_occurrence(
    field_values: dict[str, str], field_id: str, reason: str
) -> None:
    with pytest.raises(FixedWidthRecordRenderError) as excinfo:
        render_fixed_width_export_record_body(_occurrence_block_record(), field_values=field_values)

    assert (excinfo.value.field_id, excinfo.value.reason) == (field_id, reason)


def test_record_refuses_when_a_required_numeric_casilla_is_absent() -> None:
    """The same absent slot on a required field still refuses the record.

    The refusal carries its registered identity and machine facts, never an
    authored sentence. Asserting the key and the context alone would stay green
    against re-introduced English, because message resolution prefers the key
    while ``str(exc)`` prefers a positional argument and would still carry the
    prose into tracebacks and logs; pinning ``str(exc)`` to the key is what
    makes a re-introduced sentence at any of these raise sites fail.
    """
    from .....core.errors.error_codes import get_registered_error_code, resolve_error_message

    with pytest.raises(FixedWidthRecordRenderError) as excinfo:
        render_fixed_width_export_record_body(
            _absence_record(required=True),
            field_values={"01": str(_YEAR)},
        )

    error = excinfo.value
    assert error.field_id == "absent-year"
    assert error.reason == "fixed_width_value"
    assert error.context is not None
    assert error.context["export_field_id"] == "absent-year"
    assert error.translated_message == "errors.fail.fixed_width_record_render"
    assert get_registered_error_code(error).code == "FAIL_FIXED_WIDTH_RECORD_RENDER"
    assert str(error) == error.translated_message, f"the raise site carries an authored sentence: {str(error)!r}"
    resolved = resolve_error_message(error)
    assert resolved and resolved != error.translated_message


def test_allowed_values_enforcement_has_one_canonical_codec_owner() -> None:
    production_root = Path("src/cadrumo")
    owners = tuple(
        path
        for path in scan_directory(production_root, pattern="*.py", recursive=True, prune_directories=("tests",))
        if "def require_allowed_value" in path.read_text(encoding="utf-8")
    )

    assert owners == (production_root / "domain/calculations/registry/fixed_width_codec.py",)


def _reserved_sign_field(sign_position: str, **overrides: object) -> ExportFieldDefinition:
    payload: dict[str, object] = {
        "data_type": "money",
        "length": 11,
        "signed": sign_position == "blank_or_n",
        "sign_position": sign_position,
    }
    payload.update(overrides)
    return _field(**payload)


@pytest.mark.parametrize(
    ("value", "wire"),
    (
        (Decimal("1234.56"), " " + "123456".rjust(10, "0")),
        (Decimal("-1234.56"), "N" + "123456".rjust(10, "0")),
        (Decimal(0), " " + "0" * 10),
        (Decimal("99999999.99"), " 9999999999"),
    ),
)
def test_a_reserved_blank_or_n_sign_byte_writes_a_space_unless_negative(value: Decimal, wire: str) -> None:
    """The subdivided SIGNO takes 'N' below zero and "en cualquier otro caso ... un espacio".

    A non-negative amount never writes a digit into the sign position, which is
    what the general N-displaces-a-digit rule would do.
    """
    field = _reserved_sign_field("blank_or_n")

    assert render_fixed_width_export_field(field, value) == wire
    assert parse_fixed_width_export_field(field, wire) == value


def test_an_absent_reserved_blank_or_n_amount_writes_a_space_then_zeros() -> None:
    field = _reserved_sign_field("blank_or_n")

    assert render_fixed_width_export_field(field, None) == " " + "0" * 10


def test_a_reserved_blank_or_n_sign_byte_refuses_a_digit_and_the_magnitude_overflow() -> None:
    field = _reserved_sign_field("blank_or_n")

    with pytest.raises(RegistryValidationError, match="'N' or a space"):
        parse_fixed_width_export_field(field, "0" * 11)
    with pytest.raises(RegistryValidationError, match="exceeds length"):
        render_fixed_width_export_field(field, Decimal("100000000.00"))


@pytest.mark.parametrize(
    ("value", "wire"),
    (
        (Decimal("500.25"), "N" + "50025".rjust(10, "0")),
        (Decimal(0), "0" * 11),
        (None, "0" * 11),
    ),
)
def test_an_n_unless_zero_sign_byte_writes_n_before_any_magnitude_and_zeros_otherwise(
    value: Decimal | None, wire: str
) -> None:
    """The design fixes the direction ("siempre una 'N'") and zero-fills the empty case."""
    field = _reserved_sign_field("n_unless_zero")

    assert render_fixed_width_export_field(field, value) == wire
    assert parse_fixed_width_export_field(field, wire) == (Decimal(0) if value is None else value)


def test_an_n_unless_zero_amount_refuses_a_negative_value_and_an_n_before_zero() -> None:
    """A negative value would contradict the constant 'N'; 'N' over zero is not canonical."""
    field = _reserved_sign_field("n_unless_zero")

    with pytest.raises(RegistryValidationError, match="cannot render a negative"):
        render_fixed_width_export_field(field, Decimal("-1"))
    with pytest.raises(RegistryValidationError, match="noncanonical"):
        parse_fixed_width_export_field(field, "N" + "0" * 10)


@pytest.mark.parametrize(
    ("overrides", "message"),
    (
        ({"sign_position": "blank_or_n", "signed": False}, "requires signed = true"),
        ({"sign_position": "n_unless_zero", "signed": True}, "requires signed = false"),
        ({"sign_position": "blank_or_n", "signed": True, "data_type": "integer"}, "only for money"),
        (
            {"sign_position": "blank_or_n", "signed": True, "data_type": "money", "length": 1},
            "at least two bytes",
        ),
    ),
)
def test_schema_refuses_a_sign_position_the_slot_cannot_carry(overrides: dict[str, object], message: str) -> None:
    payload: dict[str, object] = {"data_type": "money", "length": 11}
    payload.update(overrides)

    with pytest.raises(ValidationError, match=message):
        _field(**payload)


def test_schema_refuses_an_unknown_sign_position() -> None:
    with pytest.raises(ValidationError):
        _field(data_type="money", length=11, signed=True, sign_position="plus_or_minus")


def test_a_signed_money_amount_can_carry_a_mandated_value_domain() -> None:
    """A design may type an amount N and still mandate its value: both are declared, neither dropped."""
    field = _field(data_type="money", length=17, signed=True, allowed_values=("0",))

    assert render_fixed_width_export_field(field, Decimal(0)) == "0" * 17
    assert parse_fixed_width_export_field(field, "0" * 17) == Decimal(0)
    with pytest.raises(RegistryValidationError, match="outside allowed_values"):
        render_fixed_width_export_field(field, Decimal("-1"))


def test_a_signed_money_domain_member_is_a_cents_digit_run() -> None:
    """Money prints cents, so its members are cent runs and a 5-byte slot holds five digits."""
    field = _field(data_type="money", length=5, signed=True, allowed_values=("150",))

    assert render_fixed_width_export_field(field, Decimal("1.50")) == "00150"
    with pytest.raises(RegistryValidationError, match="outside allowed_values"):
        render_fixed_width_export_field(field, Decimal(150))
    with pytest.raises(ValidationError, match="out-of-width"):
        _field(data_type="money", length=5, signed=True, allowed_values=("123456",))


def test_a_signed_domain_is_refused_on_any_shape_but_money() -> None:
    with pytest.raises(ValidationError):
        _field(data_type="decimal", decimals=2, length=17, signed=True, allowed_values=("0",))


@pytest.mark.parametrize(
    ("design_type", "signed"),
    (("N", True), ("Num", False)),
)
def test_a_field_whose_sign_matches_its_design_type_loads(design_type: str, signed: bool) -> None:
    field = _field(data_type="money", length=17, signed=signed, design_type=design_type)

    assert field.design_type == design_type


@pytest.mark.parametrize(
    ("design_type", "signed", "message"),
    (
        ("N", False, "typed N"),
        ("Num", True, "typed Num"),
    ),
)
def test_a_sign_contradicting_the_design_type_is_refused_at_the_registry_boundary(
    design_type: str, signed: bool, message: str
) -> None:
    """The registry refuses the field rather than trusting its sign over the official type column."""
    with pytest.raises(ValidationError, match=message):
        _field(data_type="money", length=17, signed=signed, design_type=design_type)


def test_a_design_type_on_a_slot_without_a_sign_is_refused() -> None:
    with pytest.raises(ValidationError, match="has no sign"):
        _field(data_type="text", padding="right_space", justification="left", design_type="N")


def test_an_absent_optional_year_zero_fill_reads_back_as_absence() -> None:
    """An optional year has no zero value, so its exact zero fill represents absence."""
    optional = _field(length=4, value_policy=ExportValuePolicy.FOUR_DIGIT_YEAR)
    required = _field(length=4, value_policy=ExportValuePolicy.FOUR_DIGIT_YEAR, required=True)

    assert render_fixed_width_export_field(optional, None) == "0000"
    assert parse_fixed_width_export_field(optional, "0000") is None
    assert parse_fixed_width_export_field(optional, str(_YEAR)) == _YEAR
    with pytest.raises(RegistryValidationError, match="four-digit year"):
        parse_fixed_width_export_field(required, "0000")
    with pytest.raises(RegistryValidationError, match="four-digit year"):
        parse_fixed_width_export_field(optional, "0999")


@pytest.mark.parametrize("data_type", ("integer", "money", "decimal"))
def test_an_optional_numeric_space_fill_round_trips_without_loosening_required_slots(data_type: str) -> None:
    optional = _field(
        data_type=data_type,
        decimals=2 if data_type == "decimal" else None,
        padding="right_space",
        justification="left",
    )
    required = _field(
        data_type=data_type,
        decimals=2 if data_type == "decimal" else None,
        padding="right_space",
        justification="left",
        required=True,
    )

    assert render_fixed_width_export_field(optional, None) == " " * 5
    assert parse_fixed_width_export_field(optional, " " * 5) is None
    assert render_fixed_width_export_field(optional, parse_fixed_width_export_field(optional, " " * 5)) == " " * 5
    with pytest.raises(RegistryValidationError):
        parse_fixed_width_export_field(required, " " * 5)
    with pytest.raises(RegistryValidationError):
        parse_fixed_width_export_field(
            _field(data_type=data_type, decimals=2 if data_type == "decimal" else None), " " * 5
        )


@pytest.mark.parametrize(
    ("policy", "present", "outside", "limit"),
    (
        (ExportValuePolicy.TWO_DIGIT_MONTH, "12", "13", 12),
        (ExportValuePolicy.TWO_DIGIT_DAY, "31", "32", 31),
    ),
)
def test_optional_calendar_parts_preserve_absence_and_refuse_invalid_values(
    policy: ExportValuePolicy, present: str, outside: str, limit: int
) -> None:
    optional = _field(length=2, value_policy=policy)
    required = _field(length=2, value_policy=policy, required=True)

    assert render_fixed_width_export_field(optional, None) == "00"
    assert parse_fixed_width_export_field(optional, "00") is None
    assert parse_fixed_width_export_field(optional, present) == limit
    with pytest.raises(RegistryValidationError):
        parse_fixed_width_export_field(required, "00")
    with pytest.raises(RegistryValidationError):
        parse_fixed_width_export_field(optional, outside)
    with pytest.raises(RegistryValidationError):
        render_fixed_width_export_field(optional, 0)


def test_a_year_carried_as_an_integral_decimal_renders_and_a_fractional_one_refuses() -> None:
    """Integer casillas retain Decimal values through the filing renderer."""
    field = _field(length=4, value_policy=ExportValuePolicy.FOUR_DIGIT_YEAR)

    for year in ("1000", str(_YEAR), "9999"):
        assert render_fixed_width_export_field(field, Decimal(year)) == year
    for invalid in (f"{_YEAR}.5", "NaN", "sNaN", "Infinity", "-Infinity"):
        with pytest.raises(RegistryValidationError, match="four-digit-year export value"):
            render_fixed_width_export_field(field, Decimal(invalid))
    for outside in ("999", "10000"):
        with pytest.raises(RegistryValidationError, match="four-digit year"):
            render_fixed_width_export_field(field, Decimal(outside))
