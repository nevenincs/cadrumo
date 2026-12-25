"""Adapter boundary for application-owned ledger import capabilities.

Concrete statement providers remain in :mod:`.providers`.  This module is the
translation point that makes their DTOs and failure hierarchy invisible to the
application ledger action, and it binds the storage-facing catalogue location
without exporting storage namespace metadata inward.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import override

from ....application.ledger.import_ports import (
    LedgerImportPorts,
    LedgerImportRowFinding,
    LedgerParsedRow,
    LedgerProviderValidation,
    ProtectedStatementProvider,
    TransactionCatalogueLocationProtocol,
)
from ....application.ledger.protocols import FinancialProviderProtocol
from ....core.decimal.grammar import DecimalSeparatorValue
from ....core.errors.error_codes import resolve_error_message
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.transactions.errors import TransactionValidationError
from ...persistence.storage.secure_object_namespaces import TRANSACTION_CATALOGUE_NAMESPACE
from .providers.base import FinancialProvider, FinancialProviderError
from .providers.csv import CsvProvider
from .providers.detection import detect_provider
from .providers.ofx import OfxProvider
from .providers.pdf_statement import PdfStatementProvider
from .providers.xls import XlsProvider
from .providers.xlsx import XlsxProvider


class FinancialProviderBoundary(FinancialProviderProtocol):
    """Translate one concrete parser to the application provider protocol."""

    def __init__(self, provider: FinancialProvider) -> None:
        self._provider = provider

    @override
    def ingest(self, path: Path, *, operation: PinnedAuthorityOperation) -> Iterator[LedgerParsedRow]:
        """Yield application rows while translating provider failures."""
        try:
            rows = (
                self._provider.ingest_with_operation(path, operation=operation)
                if isinstance(self._provider, PdfStatementProvider)
                else self._provider.ingest(path)
            )
            for row in rows:
                yield LedgerParsedRow(raw=row.raw, direction=row.direction, operation_date=row.operation_date)
        except FinancialProviderError as exc:
            raise _translate_provider_error(exc, operation="ingest", path=path) from exc

    @override
    def statement_account(self, path: Path, *, source_sha256: str) -> str | None:
        """Return the one account the statement names, translating provider failures."""
        try:
            return self._provider.statement_account(path, source_sha256=source_sha256)
        except FinancialProviderError as exc:
            raise _translate_provider_error(exc, operation="statement_account", path=path) from exc

    @override
    def set_aside_rows(self) -> tuple[LedgerImportRowFinding, ...]:
        """Return the rows the last ingest set aside because they move no money."""
        return self._provider.set_aside_rows()

    @override
    def mixed_decimal_separator(self) -> DecimalSeparatorValue | None:
        """Return the separator the last ingest chose for a table that prints both."""
        return self._provider.mixed_decimal_separator()

    @override
    def validate_source(self, path: Path, *, operation: PinnedAuthorityOperation) -> LedgerProviderValidation:
        """Return application validation facts while translating failures."""
        try:
            result = (
                self._provider.validate_source_with_operation(path, operation=operation)
                if isinstance(self._provider, PdfStatementProvider)
                else self._provider.validate_source(path)
            )
        except FinancialProviderError as exc:
            raise _translate_provider_error(exc, operation="validate", path=path) from exc
        return LedgerProviderValidation(
            is_valid=result.is_valid,
            warnings=tuple(result.warnings),
            detected_encoding=result.detected_encoding,
            detected_dialect=result.detected_dialect,
            unavailable_optional_extra=(
                None if result.unavailable_optional_extra is None else dict(result.unavailable_optional_extra)
            ),
            reader_unavailable_verdict=result.reader_unavailable_verdict,
            columns_unrecognised=result.columns_unrecognised,
            statement_problem=result.statement_problem,
        )


class FinancialProviderResolverAdapter:
    """Resolve the supported provider IDs using the concrete parser registry."""

    def resolve(
        self, *, provider_id: str, path: Path, operation: PinnedAuthorityOperation
    ) -> FinancialProviderProtocol | None:
        """Return a translated provider for ``provider_id`` and ``path``."""
        try:
            provider = self.resolve_concrete_provider(provider_id=provider_id, path=path, operation=operation)
        except FinancialProviderError as exc:
            raise _translate_provider_error(exc, operation="resolve", path=path) from exc
        return None if provider is None else FinancialProviderBoundary(provider)

    @staticmethod
    def resolve_concrete_provider(
        *, provider_id: str, path: Path, operation: PinnedAuthorityOperation
    ) -> FinancialProvider | None:
        """Select and construct the parser owned by this adapter package."""
        if provider_id == "auto":
            return detect_provider(path, operation=operation)
        if provider_id == "csv":
            return CsvProvider()
        if provider_id in {"ofx", "qfx"}:
            return OfxProvider()
        if provider_id == "xlsx":
            return XlsxProvider()
        if provider_id == "xls":
            return XlsProvider()
        if provider_id == "pdf":
            return PdfStatementProvider()
        raise TransactionValidationError(
            translated_message="errors.transaction.unknown_ledger_provider",
            context={"provider": provider_id},
        )


class SecureTransactionCatalogueLocationAdapter(TransactionCatalogueLocationProtocol):
    """Translate the transaction catalogue namespace to its public URI form."""

    @override
    def path_for(self, *, bucket_id: str) -> str:
        """Return the stable URI used in application import summaries."""
        return f"db://secure_objects/{TRANSACTION_CATALOGUE_NAMESPACE.namespace}/transaction-catalogue:{bucket_id}"


def build_ledger_import_ports() -> LedgerImportPorts:
    """Compose the provider and catalogue-location capabilities for import."""
    return LedgerImportPorts(
        provider_resolver=FinancialProviderResolverAdapter(),
        catalogue_location=SecureTransactionCatalogueLocationAdapter(),
        protected_statement_provider=_protected_statement_provider,
    )


def _protected_statement_provider(
    provider: ProtectedStatementProvider, content: bytearray
) -> FinancialProviderBoundary:
    if provider is ProtectedStatementProvider.PDF:
        return FinancialProviderBoundary(PdfStatementProvider(protected_content=content))
    return FinancialProviderBoundary(CsvProvider(protected_content=content))


def _translate_provider_error(
    error: FinancialProviderError,
    *,
    operation: str,
    path: Path,
) -> TransactionValidationError:
    """Translate adapter-specific provider errors at the application boundary."""
    return TransactionValidationError(
        translated_message="errors.transaction.ledger_import_failed",
        context={
            "operation": operation,
            "path": str(path),
            "reason": resolve_error_message(error),
        },
    )


__all__ = ["build_ledger_import_ports"]
