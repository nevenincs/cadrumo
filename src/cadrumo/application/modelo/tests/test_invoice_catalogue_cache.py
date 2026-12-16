"""One calculation reads the invoice catalogue once, however many resolvers ask for it."""

from __future__ import annotations

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.invoices.catalogue import InvoiceCatalogue
from ...invoices.catalogue_reads_ports import BucketBoundCatalogueReader, InvoiceCatalogueReadPersistenceError
from ..invoice_catalogue_cache import MemoizedInvoiceCatalogueReader

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


class _CountingReader:
    def __init__(self, *, failures: int = 0) -> None:
        self.reads = 0
        self._failures = failures

    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        del operation
        self.reads += 1
        if self.reads <= self._failures:
            raise InvoiceCatalogueReadPersistenceError("invoice_catalogue_load")
        return InvoiceCatalogue()


def test_the_catalogue_is_read_once_and_keeps_the_bucket_it_is_bound_to(operation: PinnedAuthorityOperation) -> None:
    inner = _CountingReader()
    reader = MemoizedInvoiceCatalogueReader(inner, bucket_id="a-bucket")

    assert reader.load(operation=operation) is reader.load(operation=operation)
    assert inner.reads == 1
    assert isinstance(reader, BucketBoundCatalogueReader)
    assert reader.bucket_id == "a-bucket"


def test_a_failed_read_is_raised_and_asked_again(operation: PinnedAuthorityOperation) -> None:
    inner = _CountingReader(failures=1)
    reader = MemoizedInvoiceCatalogueReader(inner, bucket_id=None)

    with pytest.raises(InvoiceCatalogueReadPersistenceError):
        reader.load(operation=operation)
    reader.load(operation=operation)
    reader.load(operation=operation)

    assert inner.reads == 2
