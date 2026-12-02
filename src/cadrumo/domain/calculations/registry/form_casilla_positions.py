"""Where a declared form layout shows each casilla of its :class:`ModeloRevision`."""

from __future__ import annotations

from collections.abc import Iterator

from .schema import ModeloRevision
from .schema_form_layouts import (
    FormBlockDefinition,
    FormFieldBlock,
    FormGridBlock,
    FormLayoutDefinition,
    FormRepeatingGroupBlock,
)

type FormSectionPosition = tuple[str, str]
"""A ``(page id, section id)`` pair of one form layout."""


def _block_casilla_references(block: FormBlockDefinition) -> Iterator[str]:
    """Yield the casillas one block addresses as the box itself."""
    if isinstance(block, FormFieldBlock) and block.casilla_id is not None:
        yield block.casilla_id
    elif isinstance(block, FormGridBlock):
        yield from (cell.casilla_id for row in block.rows for cell in row.cells if cell.casilla_id is not None)
    elif isinstance(block, FormRepeatingGroupBlock):
        yield from (
            column.casilla_id for column in block.columns if column.casilla_id is not None and column.binding_id is None
        )


def _row_value_positions(
    layout: FormLayoutDefinition, revision: ModeloRevision, shown: set[str]
) -> Iterator[tuple[str, FormSectionPosition]]:
    """Yield each row-set column that is its box's only position.

    A row-set column beside a total box shows that box's rows, not the box. A box
    no other block shows, whose column reads the binding the box is bound to,
    holds one value per row, so that column is where the box is shown.
    """
    own_bindings = {casilla.id: casilla.binding for casilla in revision.casillas if casilla.binding is not None}
    for page in layout.pages:
        for section in page.sections:
            for block in section.blocks:
                if not isinstance(block, FormRepeatingGroupBlock):
                    continue
                for column in block.columns:
                    casilla_id = column.casilla_id
                    if (
                        casilla_id is not None
                        and column.binding_id is not None
                        and casilla_id not in shown
                        and own_bindings.get(casilla_id) == column.binding_id
                    ):
                        yield casilla_id, (page.id, section.id)


def form_casilla_positions(
    layout: FormLayoutDefinition, revision: ModeloRevision
) -> dict[str, list[FormSectionPosition]]:
    """Map each casilla the layout shows to the sections showing it, once per showing block.

    Takes ``revision`` as the :class:`ModeloRevision` the layout belongs to. A
    repeating column reading a row-set binding lists the rows behind a box and is
    a position of that box only when no other block shows it.
    """
    positions: dict[str, list[FormSectionPosition]] = {}
    for page in layout.pages:
        for section in page.sections:
            for block in section.blocks:
                for casilla_id in _block_casilla_references(block):
                    positions.setdefault(casilla_id, []).append((page.id, section.id))
    for casilla_id, position in tuple(_row_value_positions(layout, revision, set(positions))):
        positions.setdefault(casilla_id, []).append(position)
    return positions
