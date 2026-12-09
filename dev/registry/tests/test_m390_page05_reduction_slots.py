"""Each Modelo 390 edition fills its página 5 reduction slots as its own diseño de registro declares.

Two exported 390 files of the same length differ only in three página 5 spans:
the edition whose diseño still carries the Lorca and DANA reductions of the
régimen simplificado writes zeros there, and the edition whose diseño retired
them writes blanks. The difference belongs to the official designs, not to the
writer, and this test holds every filing-grade edition to its own design:

* The general notes of every DR390 edition (``Los campos numéricos (Num) sólo
  admiten números ... rellenando con ceros por la izquierda``) leave a Num slot
  no blank state, so an absent value and a stated zero both fill it with zeros.
  DR390 declares no absent-blank rule like the one DR369 notes 6-7 do.
* A slot the design rows as ``RESERVADO PARA LA A.E.A.T. (Dejar en blanco)`` is
  blank whatever the declaration carries.

The expected shape of each slot is read from the bundled extract of the record
design the edition's export layout cites (``aeat-dr-390-<ejercicio>``), not from
the layout, so the layout and the writer are both checked against the design.
The slots are those at posiciones 223 and 543 (Lorca, actividades 1 and 2) and
1205 (DANA and reducciones totales) of página 5.

Real behaviour: the published registry layout, the real fixed-width writer and
parser. No doubles.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

import pytest

from cadrumo.core.export_layout_format import ExportLayoutFormat
from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.domain.calculations.registry.fixed_width_codec import render_fixed_width_export_field
from cadrumo.domain.calculations.registry.fixed_width_parser import parse_fixed_width_export_field
from cadrumo.domain.calculations.registry.schema_exports import ExportFieldDefinition
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_grade_exercises
from cadrumo.domain.calculations.registry.tests.published_authority import (
    published_snapshot,
    published_source_reference,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_MODELO = "390"
_PAGE = "modelo-390-page-05"
_DESIGN_POSITIONS = (223, 543, 1205)
_ROW = re.compile(
    r"^\d+ \| (?P<posicion>\d+) \| (?P<longitud>\d+) \| (?P<tipo>[A-Za-z]+) \|[^|]*\| (?P<descripcion>[^|]*)"
)
#: A zero-activity declaration and one with a positive result: the shape of a slot must not depend on which.
_DECLARATION_AMOUNTS = (None, Decimal("0"), Decimal("197.50"))


@dataclass(frozen=True, slots=True)
class _DesignRow:
    longitud: int
    tipo: str
    descripcion: str

    @property
    def reserved_blank(self) -> bool:
        return "RESERVADO" in self.descripcion.upper() and "BLANCO" in self.descripcion.upper()


def _design_page_five(source_id: str) -> dict[int, _DesignRow]:
    source = published_source_reference(source_id)
    assert source.corpus_path is not None, f"{source_id} names no bundled design"
    extract = bundled_path(*f"{source.corpus_path}.extracted.md".split("/")).read_text(encoding="utf-8")
    page = extract.split("# Pág. 5", 1)[1].split("# Pág. 6", 1)[0]
    rows: dict[int, _DesignRow] = {}
    for line in page.splitlines():
        match = _ROW.match(line.strip())
        if match is not None:
            rows[int(match["posicion"])] = _DesignRow(
                longitud=int(match["longitud"]), tipo=match["tipo"], descripcion=match["descripcion"].strip()
            )
    return rows


def _edition_slots(exercise: int) -> tuple[tuple[int, ExportFieldDefinition, _DesignRow], ...]:
    snapshot = published_snapshot(_MODELO, filing_year=exercise, period="0A")
    [layout] = [item for item in snapshot.revision.export_layouts if item.format is ExportLayoutFormat.FIXED_WIDTH]
    designs = [
        source_id for source_id in layout.source_refs if published_source_reference(source_id).kind == "record_design"
    ]
    assert len(designs) == 1, f"the {exercise} layout must cite exactly one record design, cites {designs}"
    rows = _design_page_five(designs[0])
    [record] = [item for item in layout.records if item.id == _PAGE]
    by_offset = {field.offset: field for field in record.fields}
    return tuple((position, by_offset[position], rows[position]) for position in _DESIGN_POSITIONS)


@pytest.mark.parametrize("exercise", filing_grade_exercises(_MODELO))
def test_page_five_reduction_slots_follow_the_edition_design(exercise: int) -> None:
    for position, field, design in _edition_slots(exercise):
        assert field.length == design.longitud, f"posición {position}: layout width differs from the design"
        if design.reserved_blank:
            assert field.kind == "filler", f"posición {position} is reserved by the design"
            for amount in _DECLARATION_AMOUNTS:
                wire = render_fixed_width_export_field(field, amount)
                assert wire == " " * design.longitud
                assert parse_fixed_width_export_field(field, wire) is None
            continue
        assert design.tipo == "Num", f"posición {position}: unexpected design type {design.tipo!r}"
        assert field.kind != "filler"
        assert not field.required, "the design marks no reduction slot obligatorio"
        assert field.absent_fill is None, "DR390 has no absent-blank rule; a Num slot keeps its zeros"
        zeros = "0" * design.longitud
        assert render_fixed_width_export_field(field, None) == zeros
        assert render_fixed_width_export_field(field, Decimal("0")) == zeros
        positive = render_fixed_width_export_field(field, Decimal("197.50"))
        assert positive == "19750".rjust(design.longitud, "0")
        for wire in (zeros, positive):
            assert render_fixed_width_export_field(field, parse_fixed_width_export_field(field, wire)) == wire
        assert parse_fixed_width_export_field(field, positive) == Decimal("197.50")
