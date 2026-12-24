"""Per-calculation :class:`InvoiceCatalogue` read-through caching."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from ..invoices.catalogue_reads_ports import BucketBoundCatalogueReader

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.invoices.catalogue import InvoiceCatalogue
    from ..invoices.catalogue_reads_ports import InvoiceCatalogueReader
    from .calculation_action_ports import CalculationActionPorts


class MemoizedInvoiceCatalogueReader:
    """Read the immutable invoice catalogue once across one calculation.

    Every enrolled resolver, screen and fingerprint of a calculation asks for
    the whole catalogue, and each read decrypts and validates every invoice.
    """

    __slots__ = ("_bucket_id", "_catalogue", "_operation", "_reader")

    def __init__(self, reader: InvoiceCatalogueReader, *, bucket_id: str | None) -> None:
        """Wrap ``reader``, bound to ``bucket_id``, with nothing read yet."""
        self._reader = reader
        self._bucket_id = bucket_id
        self._catalogue: InvoiceCatalogue | None = None
        self._operation: PinnedAuthorityOperation | None = None

    @property
    def bucket_id(self) -> str | None:
        """Return the bucket the wrapped reader is bound to."""
        return self._bucket_id

    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        """Load the :class:`InvoiceCatalogue` at most once per ``operation``; a failed read is asked again."""
        if self._catalogue is None or self._operation is not operation:
            self._catalogue = self._reader.load(operation=operation)
            self._operation = operation
        return self._catalogue

    def forget(self) -> None:
        """Drop the kept catalogue, so the next load reads the store."""
        self._catalogue = None
        self._operation = None


def with_shared_invoice_read(ports: CalculationActionPorts) -> CalculationActionPorts:
    """Return ``ports`` for one calculation, whose invoice readers share a single catalogue read.

    A reader bound to no bucket is left as it is, so the checks that compare a
    reader's bucket with the calculation's answer as before.
    """
    reads = ports.invoice_catalogue_read_ports
    reader = reads.invoice_reader
    if isinstance(reader, MemoizedInvoiceCatalogueReader) or not isinstance(reader, BucketBoundCatalogueReader):
        return ports
    shared = MemoizedInvoiceCatalogueReader(reader, bucket_id=reader.bucket_id)
    return replace(ports, invoice_catalogue_read_ports=replace(reads, invoice_reader=shared))


__all__ = ["MemoizedInvoiceCatalogueReader", "with_shared_invoice_read"]
