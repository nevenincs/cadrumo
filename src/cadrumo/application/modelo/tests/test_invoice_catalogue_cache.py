"""One calculation reads the invoice catalogue once, however many resolvers ask for it."""

from __future__ import annotations

import pytest

from ....domain.invoices.catalogue import InvoiceCatalogue
from ...invoices.catalogue_reads_ports import BucketBoundCatalogueReader, InvoiceCatalogueReadPersistenceError
from ..invoice_catalogue_cache import MemoizedInvoiceCatalogueReader

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


class _CountingReader:
    def __init__(self, *, failures: int = 0) -> None:
        self.reads = 0
        self._failures = failures

    def load(self) -> InvoiceCatalogue:
        self.reads += 1
        if self.reads <= self._failures:
            raise InvoiceCatalogueReadPersistenceError("invoice_catalogue_load")
        return InvoiceCatalogue()


def test_the_catalogue_is_read_once_and_keeps_the_bucket_it_is_bound_to() -> None:
    inner = _CountingReader()
    reader = MemoizedInvoiceCatalogueReader(inner, bucket_id="a-bucket")

    assert reader.load() is reader.load()
    assert inner.reads == 1
    assert isinstance(reader, BucketBoundCatalogueReader)
    assert reader.bucket_id == "a-bucket"


def test_a_failed_read_is_raised_and_asked_again() -> None:
    inner = _CountingReader(failures=1)
    reader = MemoizedInvoiceCatalogueReader(inner, bucket_id=None)

    with pytest.raises(InvoiceCatalogueReadPersistenceError):
        reader.load()
    reader.load()
    reader.load()

    assert inner.reads == 2
