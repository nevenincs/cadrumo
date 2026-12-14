"""Bank statements in PDF form, in any bank's layout and language.

:class:`PdfStatementProvider` holds no knowledge of any bank. It reads each
page's text layer with ``pdfplumber``; a page that carries none is transcribed
by the vision model instead. The text model then proposes the movements each
page prints, as printed strings, and
:mod:`.statement_grounding` decides deterministically which of those
proposals the page really prints and whether they reconcile with the printed
balances. Only anchored, reconciled movements are emitted.

The model-backed stages are reached through the application port
:mod:`application.ledger.statement_reading`, which an outer composition root
binds. This adapter never imports the outbound model adapter. A host that has
not bound a reader declines every PDF with a stated reason, while every other
format keeps importing. A reader whose selected lane needs the local AI, when
that is not available, declines the PDF with the reader probe's verdict.

Reading a statement costs model calls, so one provider instance reads each
distinct source once: detection's validation and the following ingest share
the result, keyed by the content address of the bytes.
"""

from __future__ import annotations

import io
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import override

from .....application.ledger.document_transcription import DocumentTranscription
from .....application.ledger.evidence_textlayer import text_layer_transcriber_identity
from .....application.ledger.import_ports import (
    LedgerImportInvalidRowsError,
    LedgerImportReaderUnavailableError,
    LedgerImportStatementProblem,
    invalid_row_count,
)
from .....application.ledger.statement_reading import (
    StatementReaderFactory,
    StatementReaderPort,
    statement_reader_factory,
)
from .....application.reader_refusal_wording import statement_reader_refusal_reason
from .....core.document_shape import pdf_header_present
from .....core.errors.error_codes import resolve_error_message
from .....core.errors.hierarchy import CadrumoError
from .....core.logging import get_logger
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.transactions.raw_transaction import SourceFormat
from ...pdf.redaction import INPUT_PDF_SOURCE_LABEL
from .base import (
    FinancialProvider,
    FinancialProviderError,
    InvalidFinancialSourceError,
    ParsedLedgerRow,
    ProviderValidation,
    build_raw_transaction,
    default_currency,
    synthesize_transaction_id,
)
from .statement_grounding import ground_statement
from .statement_grounding_support import GroundedStatement, StatementPageText

__all__ = ["PdfStatementProvider"]

_logger = get_logger(__name__)

#: Every PDF document opens with this signature.

_NOT_A_PDF = "source is not a PDF document"
_NO_READER = "no statement reader is installed for PDF statements"


@dataclass(frozen=True, slots=True)
class _StatementRead:
    """One source's grounded statement and the stamp of the reader that proposed it."""

    statement: GroundedStatement
    decided_by: str
    page_count: int


_ScannedPageTranscriber = Callable[
    [StatementReaderPort, bytes | bytearray, str, tuple[str, ...]],
    Mapping[int, DocumentTranscription],
]
_StatementReadKey = tuple[str, str]


class PdfStatementProvider(FinancialProvider):
    """Ingest bank movements from a PDF statement of any layout.

    Attributes:
        reader_factory: Builds the statement reader when a PDF needs one.
            Defaults to the factory the composition root bound; tests and
            callers holding their own reader pass it directly.
    """

    name = "PDF provider"
    source_format = SourceFormat.PDF
    # The bundled statement PDFs exercising this provider are synthetic
    # documents generated from sanitised, published statement text, and the
    # model reading them is not measured against real operator statements.
    verification_source = "synthetic_from_bank_published_text"
    provisional_pending_specimen = True

    def __init__(
        self, reader_factory: StatementReaderFactory | None = None, *, protected_content: bytearray | None = None
    ) -> None:
        """Bind the factory supplying this provider's statement reader."""
        self.reader_factory: StatementReaderFactory | None = (
            reader_factory if reader_factory is not None else statement_reader_factory()
        )
        self._reads: dict[_StatementReadKey, _StatementRead] = {}
        self._protected_content = protected_content

    @override
    def validate_source(self, path: Path) -> ProviderValidation:
        """Validate text-layer pages without asking a model for scanned pages."""
        return self._validate_source(path, read=self._read_without_operation)

    def validate_source_with_operation(self, path: Path, *, operation: PinnedAuthorityOperation) -> ProviderValidation:
        """Validate the complete statement using the caller's pinned operation."""
        return self._validate_source(
            path,
            read=lambda source_bytes: self._read_with_operation(source_bytes, operation=operation),
        )

    def _validate_source(
        self, path: Path, *, read: Callable[[bytes | bytearray], _StatementRead]
    ) -> ProviderValidation:
        """Read the statement and report every movement that was not accepted.

        Validation is the full read: every dropped proposal and every
        reconciliation finding is reported here, so the operator sees the whole
        picture before ingest. The source is valid when at least one movement
        is anchored: it is a statement this provider reads. A statement the
        grounding refuses is still valid here, so detection keeps this provider
        and ingest names every line and problem it is refused over. A statement
        whose reader could not be asked is invalid and carries the reader's
        verdict, so detection keeps this provider and the import names the setup.
        """
        try:
            source_bytes = self._load_source(path)
        except InvalidFinancialSourceError as exc:
            return ProviderValidation(is_valid=False, warnings=(resolve_error_message(exc),))
        if not pdf_header_present(source_bytes):
            return ProviderValidation(is_valid=False, warnings=(_NOT_A_PDF,))
        if self.reader_factory is None:
            return ProviderValidation(is_valid=False, warnings=(_NO_READER,))
        try:
            statement_read = read(source_bytes)
        except InvalidFinancialSourceError as exc:
            return ProviderValidation(is_valid=False, warnings=(resolve_error_message(exc),))
        except LedgerImportReaderUnavailableError as exc:
            verdict = exc.terminal_precondition_verdict
            if verdict is None:
                raise
            return ProviderValidation(
                is_valid=False,
                warnings=(statement_reader_refusal_reason(),),
                reader_unavailable_verdict=verdict,
            )
        statement = statement_read.statement
        return ProviderValidation(
            is_valid=bool(statement.movements),
            warnings=(*statement.warnings, *statement.refusals),
            detected_encoding="pdfplumber",
            detected_dialect=(
                f"pages={statement_read.page_count};movements={len(statement.movements)};"
                f"reconciliation={statement.reconciliation.value}"
            ),
        )

    @override
    def ingest(self, path: Path) -> Iterator[ParsedLedgerRow]:
        """Ingest text-layer pages without asking a model for scanned pages."""
        yield from self._ingest(path, read=self._read_without_operation)

    def ingest_with_operation(self, path: Path, *, operation: PinnedAuthorityOperation) -> Iterator[ParsedLedgerRow]:
        """Ingest the complete statement using the caller's pinned operation."""
        yield from self._ingest(
            path,
            read=lambda source_bytes: self._read_with_operation(source_bytes, operation=operation),
        )

    def _ingest(self, path: Path, *, read: Callable[[bytes | bytearray], _StatementRead]) -> Iterator[ParsedLedgerRow]:
        """Yield one :class:`ParsedLedgerRow` per anchored, reconciled movement.

        Raises:
            InvalidFinancialSourceError: The source is not a PDF, no reader is
                bound, the PDF cannot be read, or no movement on it is printed.
            LedgerImportInvalidRowsError: The statement prints movements but is
                refused; every line and statement problem it is refused over is
                named, by page and line, with no value quoted.
            LedgerImportReaderUnavailableError: The local AI the bound reader
                needs is not available; the verdict states why.
        """
        source_bytes = self._load_source(path)
        if not pdf_header_present(source_bytes):
            raise InvalidFinancialSourceError(_NOT_A_PDF)
        if self.reader_factory is None:
            raise InvalidFinancialSourceError(_NO_READER)
        source_sha256 = self._compute_sha256(source_bytes)
        statement_read = read(source_bytes)
        statement = statement_read.statement
        if not statement.importable and statement.movements:
            invalid_lines = {(finding.page, finding.row) for finding in statement.row_findings}
            raise LedgerImportInvalidRowsError(
                f"{invalid_row_count(statement.row_findings)} statement line(s) and "
                f"{len(statement.statement_problems)} statement problem(s) refuse the PDF statement",
                findings=statement.row_findings,
                statement_problems=statement.statement_problems,
                valid_row_count=sum(
                    1
                    for movement in statement.movements
                    if (movement.page_number, movement.line_number) not in invalid_lines
                ),
            )
        if not statement.importable:
            raise InvalidFinancialSourceError(
                "the PDF statement cannot be imported: " + "; ".join(statement.refusals),
            )
        for source_row_index, movement in enumerate(statement_read.statement.movements, start=1):
            yield build_raw_transaction(
                provider=self,
                path=path,
                source_sha256=source_sha256,
                source_row_index=source_row_index,
                provider_transaction_id=synthesize_transaction_id(
                    provider_name=self.name,
                    source_sha256=source_sha256,
                    source_row_index=source_row_index,
                ),
                booked_date=movement.booked_date,
                value_date=movement.value_date,
                amount=movement.signed_amount,
                currency=movement.currency,
                counterparty=movement.counterparty,
                description=movement.description,
                raw_fields={**movement.printed, "read_by": statement_read.decided_by},
                statement_reference=None,
            )

    def _load_source(self, path: Path) -> bytes | bytearray:
        """Return the borrowed original bytes or read a named source."""
        return self._read_source_bytes(path) if self._protected_content is None else self._protected_content

    def _read_without_operation(self, source_bytes: bytes | bytearray) -> _StatementRead:
        """Read only the text layer when no pinned operation is available."""
        return self._read(source_bytes, transcribe_scanned_pages=_transcribe_text_layer_only, read_mode="text-layer")

    def _read_with_operation(
        self, source_bytes: bytes | bytearray, *, operation: PinnedAuthorityOperation
    ) -> _StatementRead:
        """Read text and scanned pages through the operation supplied by the importer."""
        return self._read(
            source_bytes,
            transcribe_scanned_pages=lambda reader, data, digest, page_texts: _transcribe(
                reader, data, digest, page_texts, operation=operation
            ),
            read_mode="pinned-operation",
        )

    def _read(
        self,
        source_bytes: bytes | bytearray,
        *,
        transcribe_scanned_pages: _ScannedPageTranscriber,
        read_mode: str,
    ) -> _StatementRead:
        """Transcribe, read and ground one source once per provider instance."""
        source_sha256 = self._compute_sha256(source_bytes)
        cache_key = (source_sha256, read_mode)
        cached = self._reads.get(cache_key)
        if cached is not None:
            return cached
        factory = self.reader_factory
        if factory is None:
            raise InvalidFinancialSourceError(_NO_READER)
        page_texts = _extract_page_texts(source_bytes)
        try:
            reader = factory()
            transcriptions = transcribe_scanned_pages(reader, source_bytes, source_sha256, page_texts)
            pages = tuple(
                StatementPageText(
                    page_number=page_number,
                    text=transcription.text,
                    proposal=reader.propose_page(transcription),
                    transcribed_by=transcription.transcriber.name,
                )
                for page_number, transcription in sorted(transcriptions.items())
            )
        except (FinancialProviderError, LedgerImportReaderUnavailableError):
            raise
        except CadrumoError as exc:
            raise InvalidFinancialSourceError(
                f"the statement reader could not read the PDF: {resolve_error_message(exc)}",
            ) from exc
        statement = ground_statement(pages, default_currency=default_currency())
        unread = tuple(number for number in range(1, len(page_texts) + 1) if number not in transcriptions)
        if unread:
            statement = replace(
                statement,
                refusals=(
                    *statement.refusals,
                    f"page(s) {', '.join(str(number) for number in unread)} carry no text layer and could not be "
                    "transcribed, so the statement would be imported incomplete",
                ),
                statement_problems=(*statement.statement_problems, LedgerImportStatementProblem.PAGES_UNREAD),
            )
        read = _StatementRead(statement=statement, decided_by=reader.decided_by, page_count=len(page_texts))
        self._reads[cache_key] = read
        return read


def _transcribe(
    reader: StatementReaderPort,
    source_bytes: bytes | bytearray,
    source_sha256: str,
    page_texts: tuple[str, ...],
    *,
    operation: PinnedAuthorityOperation,
) -> Mapping[int, DocumentTranscription]:
    """Return one transcription per readable page, text layer first, vision for the rest."""
    identity = text_layer_transcriber_identity()
    transcriptions: dict[int, DocumentTranscription] = {
        page_number: DocumentTranscription(
            text=text,
            page_count=1,
            source_content_sha256=source_sha256,
            transcriber=identity,
        )
        for page_number, text in enumerate(page_texts, start=1)
        if text
    }
    scanned = tuple(number for number in range(1, len(page_texts) + 1) if number not in transcriptions)
    if scanned:
        transcriptions.update(
            reader.transcribe_scanned_pages(
                bytes(source_bytes),
                page_numbers=scanned,
                source_content_sha256=source_sha256,
                operation=operation,
            ),
        )
    return transcriptions


def _transcribe_text_layer_only(
    reader: StatementReaderPort,
    source_bytes: bytes | bytearray,
    source_sha256: str,
    page_texts: tuple[str, ...],
) -> Mapping[int, DocumentTranscription]:
    """Build text-layer transcriptions without asking a reader to use vision."""
    del reader, source_bytes
    return {
        page_number: DocumentTranscription(
            text=text,
            page_count=1,
            source_content_sha256=source_sha256,
            transcriber=text_layer_transcriber_identity(),
        )
        for page_number, text in enumerate(page_texts, start=1)
        if text
    }


def _extract_page_texts(source_bytes: bytes | bytearray) -> tuple[str, ...]:
    """Return each page's text layer in page order; a page without one keeps an empty slot."""
    try:
        import pdfplumber
    except ImportError as exc:
        raise InvalidFinancialSourceError("pdfplumber is not installed") from exc
    try:
        with pdfplumber.open(io.BytesIO(source_bytes)) as pdf:
            pages = tuple((page.extract_text() or "").strip() for page in pdf.pages)
    # pdfplumber raises OSError, ValueError and struct.error from its PDF parser,
    # and that surface grows with library versions, so every failure is
    # converted to the provider's own refusal here.
    except Exception as exc:
        _logger.debug(
            "pdf_statement_provider: failed to parse PDF file %s: %s",
            INPUT_PDF_SOURCE_LABEL,
            type(exc).__name__,
        )
        raise InvalidFinancialSourceError(
            f"could not parse PDF file: {INPUT_PDF_SOURCE_LABEL}",
            translated_message="adapters.inbound.financial.providers.pdf_statement.errors.parse_failed",
            context={"source": INPUT_PDF_SOURCE_LABEL},
        ) from exc
    if not pages:
        raise InvalidFinancialSourceError("PDF file contains no pages")
    return pages
