"""Which values an export file cites, read from the layout the export builder reads.

The export builder asks only for the producer keys its edition's layout cites,
so a modelo is asked only for the facts that edition has a position for, and the
check that an exported file is still current compares exactly those values.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from ...core.filing_producer_key import FilingProducerKey

if TYPE_CHECKING:
    from ...domain.calculations.registry.schema_exports import ExportFieldDefinition
    from ..filing.runtime import RegistryModeloSubview


def export_layout_fields(subview: RegistryModeloSubview) -> Iterator[ExportFieldDefinition]:
    """Every field of every export layout the selected edition declares."""
    return (field for layout in subview.export_layouts for record in layout.records for field in record.fields)


def cited_producer_keys(subview: RegistryModeloSubview) -> frozenset[FilingProducerKey]:
    """The producer keys the selected edition's layout cites."""
    return frozenset(field.producer_key for field in export_layout_fields(subview) if field.producer_key is not None)
