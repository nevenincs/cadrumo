"""A quarter's open boxes are the ones its failures start at, never a box that failed only reading another open one."""

from __future__ import annotations

import pytest

from ....core.casilla_id import validated_casilla_id
from ..projection_quarter_inputs import _open_fields
from ..work_form_field_vocabulary import (
    ModeloFormCasillaAddressV1,
    ModeloFormEditability,
    ModeloFormOrigin,
    ModeloFormText,
    ModeloFormTextDisclosure,
)
from ..work_form_models import ModeloFormField

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _field(box: str, origin: ModeloFormOrigin, operands: tuple[str, ...] = ()) -> ModeloFormField:
    return ModeloFormField(
        address=ModeloFormCasillaAddressV1(casilla_id=validated_casilla_id(box)),
        box=box,
        label=ModeloFormText(text=f"Box {box}", disclosure=ModeloFormTextDisclosure.LOCALIZED),
        help=None,
        data_type="money",
        value=None,
        origin=origin,
        editability=ModeloFormEditability.EDITABLE_VALUE,
        required=True,
        formula_operands=operands,
    )


def _open_boxes(*fields: ModeloFormField) -> tuple[str | None, ...]:
    return tuple(field.box for field in _open_fields(fields))


def test_a_box_that_failed_reading_a_value_the_filer_still_owes_is_left_to_that_value() -> None:
    assert _open_boxes(
        _field("01", ModeloFormOrigin.NEEDS_INPUT),
        _field("03", ModeloFormOrigin.CALCULATION_FAILED, ("01", "02")),
    ) == ("01",)


def test_a_box_that_failed_reading_another_failed_box_is_left_to_it() -> None:
    assert _open_boxes(
        _field("02", ModeloFormOrigin.CALCULATION_FAILED),
        _field("03", ModeloFormOrigin.CALCULATION_FAILED, ("01", "02")),
    ) == ("02",)


def test_a_box_that_failed_reading_only_settled_figures_is_open_itself() -> None:
    assert _open_boxes(
        _field("01", ModeloFormOrigin.CALCULATED),
        _field("03", ModeloFormOrigin.CALCULATION_FAILED, ("01", "02")),
    ) == ("03",)
