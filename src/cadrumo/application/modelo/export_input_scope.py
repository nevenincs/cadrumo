"""Which stores an export file is rendered from, read from the layout the export builder reads.

The export builder asks only for the producer keys its edition's layout cites,
and a dictionary layout also reads the profile's export bindings. A file whose
layout cites nothing beyond the taxpayer's identity, the presenter and the result
disposition is rendered from the calculation revision alone: the own-accounts
register, the IVA wallet decision, the prior-domiciliation baseline, an M360
solicitud, an amendment's filing record and the declaration contact are never
read for it. The identity keys are taken from the profile the revision was
calculated for, as the revision's own read fingerprint tracks it.

Anything else the layout cites is a store read the revision does not pin, so a
recalculation to the same figures cannot show that such a file still matches.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, Final

from ...core.export_layout_format import ExportLayoutFormat
from ...core.filing_producer_key import FilingProducerKey

if TYPE_CHECKING:
    from ...domain.calculations.registry.schema_exports import ExportFieldDefinition
    from ..filing.runtime import RegistryModeloSubview

#: The producer keys a revision, its taxpayer identity and its result disposition supply.
REVISION_DERIVED_PRODUCER_KEYS: Final[frozenset[FilingProducerKey]] = frozenset(
    {
        FilingProducerKey.PRESENTER_TAX_ID,
        FilingProducerKey.FILING_RESULT_DISPOSITION,
        FilingProducerKey.TAXPAYER_TAX_ID,
        FilingProducerKey.TAXPAYER_LEGAL_NAME,
        FilingProducerKey.TAXPAYER_GIVEN_NAME,
        FilingProducerKey.TAXPAYER_SURNAMES,
        FilingProducerKey.TAXPAYER_FULL_NAME,
        FilingProducerKey.TAXPAYER_SURNAMES_OR_LEGAL_NAME,
    }
)


def export_layout_fields(subview: RegistryModeloSubview) -> Iterator[ExportFieldDefinition]:
    """Every field of every export layout the selected edition declares."""
    return (field for layout in subview.export_layouts for record in layout.records for field in record.fields)


def cited_producer_keys(subview: RegistryModeloSubview) -> frozenset[FilingProducerKey]:
    """The producer keys the selected edition's layout cites."""
    return frozenset(field.producer_key for field in export_layout_fields(subview) if field.producer_key is not None)


def export_file_depends_on_revision_alone(subview: RegistryModeloSubview) -> bool:
    """Whether a file of this edition is rendered from the calculation revision and the taxpayer identity only."""
    if any(layout.format is ExportLayoutFormat.XML_DICTIONARY for layout in subview.export_layouts):
        return False
    return cited_producer_keys(subview) <= REVISION_DERIVED_PRODUCER_KEYS
