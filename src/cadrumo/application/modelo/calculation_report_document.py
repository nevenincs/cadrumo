"""Serialise one modelo calculation report into an operator-chosen document.

The report decides what a document says; this module decides only how those
facts are laid out. Nothing here reads the registry, the ledger or a repository,
and nothing here derives a value: a serialiser that computed anything would be a
second place where a report's content is decided, and two formats of one revision
could then disagree.

The CSV document is written for a person opening it in a spreadsheet: a block of
labelled facts (modelo, period, state, taxpayer, export time, the local
calculation notice), then the casillas in printed order with their part, label,
worded value and how each figure was obtained, then what the calculation rests
on, then any accepted disagreement, each block with headings in the report's
language and a blank line between them. It carries no id, digest or registry
token: those travel only in the report JSON the summary PDF embeds. Every block
is produced by the product's one tabular serialiser rather than a second CSV
writer, so quoting, formula neutralisation, line terminator and encoding match
every other delimited export the product emits.

The PDF document is the calculation summary. It embeds the report's canonical
bytes and exactly the CSV document above, presents the strings
:mod:`~cadrumo.application.modelo.calculation_summary_presentation` decides, and
is signed through the profile key the caller supplies. Its pages are drawn by an
outbound adapter the caller supplies too, because writing one needs the optional
``pdf`` extra and this module must import without it.

See Also:
    :mod:`cadrumo.application.modelo.calculation_report`:
        Builds the typed report this module renders.
    :func:`~cadrumo.application.export.tabular.serialize_tabular_rows`:
        The one tabular serialiser the row table is produced by.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel, Field, NonNegativeInt, model_validator

from ...core.calculation_report_format import CalculationReportDocumentFormat
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.external_constants import CSV_MIME_TYPE, PDF_MIME_TYPE, OutputLanguage
from ...core.hashing import sha256_hex
from ...core.identity.digest import ContentDigest
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.optional_extras import PDF_EXTRA, MissingOptionalExtraError, require_optional_extra
from ...core.product_identity import PRODUCT_IDENTITY
from ...domain.modelos.errors import ModeloExportError
from ..export.errors import ExportFormatError
from ..export.tabular import ExportSerializationFormat, serialize_tabular_rows
from .calculation_report import ModeloCalculationReport, report_catalogue_text
from .calculation_report_certification import (
    CalculationReportCertification,
    certify_calculation_report,
    signing_key_fingerprint,
)
from .calculation_summary_pdf_ports import CalculationSummaryPdfRequest, CalculationSummaryPdfWriter
from .calculation_summary_presentation import (
    COLUMN_ACCEPTED_LOCALE_KEY,
    COLUMN_AMOUNT_LOCALE_KEY,
    COLUMN_CASILLA_LOCALE_KEY,
    COLUMN_CONCEPT_LOCALE_KEY,
    COLUMN_DATE_LOCALE_KEY,
    COLUMN_DETAIL_LOCALE_KEY,
    COLUMN_FACT_LOCALE_KEY,
    COLUMN_FACT_VALUE_LOCALE_KEY,
    COLUMN_ORIGIN_LOCALE_KEY,
    COLUMN_REASON_LOCALE_KEY,
    COLUMN_SECTION_LOCALE_KEY,
    COLUMN_SOURCES_SAID_LOCALE_KEY,
    RESOLUTIONS_HEADING_LOCALE_KEY,
    build_calculation_summary_presentation,
    calculation_summary_document_facts,
    calculation_summary_row_origin,
    calculation_summary_sources,
)
from .refusal_door_verdicts import caller_defect_verdict, operator_choice_verdict

if TYPE_CHECKING:
    from .review_package_signing import ReviewPackageSigningKeypair

_CSV_BLOCK_SEPARATOR: Final[bytes] = b"\n"
"""The blank line between the CSV's blocks, in the tabular serialiser's own line ending."""

_FORMAT_WIRE_NAMES: Final[Mapping[CalculationReportDocumentFormat, tuple[str, str]]] = {
    CalculationReportDocumentFormat.CSV: (CSV_MIME_TYPE, "csv"),
    CalculationReportDocumentFormat.PDF: (PDF_MIME_TYPE, "pdf"),
}
"""Media type and filename extension each document format is named by on the wire."""

_REFUSED_DOCUMENT_FORMAT_MESSAGE = "errors.refused.refused_export_format"


class CalculationSummaryPdfUnavailableError(ModeloExportError):
    """This installation cannot write a calculation summary PDF.

    Raised when the optional ``pdf`` extra is not installed, before any profile
    state is read, so an operator learns the destination is unavailable -- and
    how to make it available -- rather than meeting a late import failure after
    taxpayer figures were assembled. Verifying a summary needs no extra and is
    never refused for this reason.
    """


def require_calculation_summary_pdf_available() -> None:
    """Refuse the summary PDF destination when its optional extra is absent.

    Raises:
        CalculationSummaryPdfUnavailableError: The ``pdf`` extra is not installed.
    """
    try:
        require_optional_extra(PDF_EXTRA)
    except MissingOptionalExtraError as exc:
        raise CalculationSummaryPdfUnavailableError(
            translated_message="application.modelo.errors.calculation_summary_pdf_unavailable",
            context={"extra": PDF_EXTRA.extra, "import_name": PDF_EXTRA.import_name},
            precondition_verdict=caller_defect_verdict("report_pdf_extra"),
        ) from exc


@dataclass(frozen=True, slots=True)
class CalculationSummaryPdfRendering:
    """What producing a summary PDF needs beyond the report itself.

    ``writer`` is the outbound adapter that draws and assembles the pages;
    ``keypair`` is the profile's signing keypair, held in memory for the one
    signature the summary carries and never passed to the writer.
    """

    writer: CalculationSummaryPdfWriter
    keypair: ReviewPackageSigningKeypair


class CalculationReportDocument(BaseModel):
    """One serialised calculation report and the facts that identify its bytes.

    The facts are validated against the payload they describe, so a caller that
    logs or publishes the digest cannot report the digest of something else. The
    payload carries taxpayer figures and the filer's own identity: it is returned
    to the caller, never written or logged here.
    """

    model_config = STRICT_FROZEN_CONFIG

    document_format: CalculationReportDocumentFormat
    media_type: str = Field(min_length=1)
    filename_extension: str = Field(min_length=1)
    payload: bytes
    byte_size: NonNegativeInt
    sha256: ContentDigest
    #: Rows of the report the payload carries, excluding any header or preamble.
    row_count: NonNegativeInt
    #: Fingerprint of the key the document's integrity statement is signed with,
    #: for the formats that carry one; ``None`` for a format that is not signed.
    signing_key_fingerprint: ContentDigest | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _facts_describe_the_payload(self) -> CalculationReportDocument:
        if self.byte_size != len(self.payload):
            raise ValueError(
                f"calculation report byte_size {self.byte_size} does not match the payload length {len(self.payload)}",
            )
        if self.sha256 != sha256_hex(self.payload):
            raise ValueError("calculation report sha256 does not match the payload digest")
        wire_names = _FORMAT_WIRE_NAMES.get(self.document_format)
        if wire_names is None:
            raise ValueError(f"calculation report format {self.document_format.value!r} declares no wire names")
        expected_media_type, expected_extension = wire_names
        if self.media_type != expected_media_type:
            raise ValueError("calculation report media type does not match its document format")
        if self.filename_extension != expected_extension:
            raise ValueError("calculation report filename extension does not match its document format")
        return self


def _csv_block(fieldnames: tuple[str, ...], rows: list[dict[str, str]]) -> bytes:
    return serialize_tabular_rows(rows, fieldnames=fieldnames, export_format=ExportSerializationFormat.CSV).payload


def _text(translation_key: str, language: OutputLanguage) -> str:
    return report_catalogue_text(translation_key, language)


def _facts_block(report: ModeloCalculationReport) -> bytes:
    language = report.header.report_language
    fieldnames = (_text(COLUMN_FACT_LOCALE_KEY, language), _text(COLUMN_FACT_VALUE_LOCALE_KEY, language))
    return _csv_block(
        fieldnames,
        [
            dict(zip(fieldnames, (fact.label, fact.value), strict=True))
            for fact in calculation_summary_document_facts(report)
        ],
    )


def _casillas_block(report: ModeloCalculationReport) -> bytes:
    language = report.header.report_language
    fieldnames = tuple(
        _text(key, language)
        for key in (
            COLUMN_SECTION_LOCALE_KEY,
            COLUMN_CASILLA_LOCALE_KEY,
            COLUMN_CONCEPT_LOCALE_KEY,
            COLUMN_AMOUNT_LOCALE_KEY,
            COLUMN_ORIGIN_LOCALE_KEY,
        )
    )
    return _csv_block(
        fieldnames,
        [
            dict(
                zip(
                    fieldnames,
                    (
                        row.section_heading,
                        row.number,
                        row.label,
                        row.value_text,
                        calculation_summary_row_origin(row, language),
                    ),
                    strict=True,
                )
            )
            for row in report.rows
        ],
    )


def _sources_block(report: ModeloCalculationReport) -> bytes:
    language = report.header.report_language
    fieldnames = (_text(COLUMN_DATE_LOCALE_KEY, language), _text(COLUMN_DETAIL_LOCALE_KEY, language))
    rows: list[dict[str, str]] = []
    for group in calculation_summary_sources(report):
        rows.append(dict(zip(fieldnames, ("", group.intro), strict=True)))
        rows.extend(dict(zip(fieldnames, (item.label, item.value), strict=True)) for item in group.items)
    return _csv_block(fieldnames, rows)


def _resolutions_block(report: ModeloCalculationReport) -> bytes:
    language = report.header.report_language
    fieldnames = tuple(
        _text(key, language)
        for key in (
            RESOLUTIONS_HEADING_LOCALE_KEY,
            COLUMN_ACCEPTED_LOCALE_KEY,
            COLUMN_SOURCES_SAID_LOCALE_KEY,
            COLUMN_REASON_LOCALE_KEY,
        )
    )
    return _csv_block(
        fieldnames,
        [
            dict(
                zip(
                    fieldnames,
                    (item.subject, item.accepted_text, item.sources_text, " ".join(item.reason.split())),
                    strict=True,
                )
            )
            for item in report.credit_resolutions
        ],
    )


def _serialize_csv(report: ModeloCalculationReport) -> bytes:
    """Lay the report out as readable blocks: its facts, its casillas, its sources and any acceptances."""
    blocks = [_facts_block(report), _casillas_block(report), _sources_block(report)]
    if report.credit_resolutions:
        blocks.append(_resolutions_block(report))
    return _CSV_BLOCK_SEPARATOR.join(blocks)


def serialize_calculation_report_csv(report: ModeloCalculationReport) -> bytes:
    """Return the CSV document's bytes: its facts, casillas, sources and acceptances as readable blocks.

    Public because the summary PDF embeds exactly these bytes, and a verifier
    proves an embedded CSV was derived from the embedded report by re-running it.
    """
    return _serialize_csv(report)


def _serialize_pdf(report: ModeloCalculationReport, rendering: CalculationSummaryPdfRendering) -> bytes:
    """Render the summary PDF, embedding the report and its CSV and signing both."""
    csv_bytes = _serialize_csv(report)
    csv_sha256 = sha256_hex(csv_bytes)
    keypair = rendering.keypair

    def certify(visible_layer_sha256: str, /) -> CalculationReportCertification:
        return certify_calculation_report(
            report,
            csv_sha256=csv_sha256,
            visible_layer_sha256=visible_layer_sha256,
            keypair=keypair,
        )

    request = CalculationSummaryPdfRequest(
        presentation=build_calculation_summary_presentation(report, brand=PRODUCT_IDENTITY.display_name),
        report_bytes=report.canonical_bytes(),
        report_sha256=report.report_sha256,
        csv_bytes=csv_bytes,
        exported_at=report.header.exported_at,
    )
    return rendering.writer(request, certify=certify)


def _csv_document(report: ModeloCalculationReport, _rendering: CalculationSummaryPdfRendering | None) -> bytes:
    return _serialize_csv(report)


def _pdf_document(report: ModeloCalculationReport, rendering: CalculationSummaryPdfRendering | None) -> bytes:
    if rendering is None:
        # A surface that offers the PDF must supply its writer and the profile
        # key; one that does not is refused as not offering the format.
        raise ExportFormatError(
            translated_message=_REFUSED_DOCUMENT_FORMAT_MESSAGE,
            context={"export_format": str(CalculationReportDocumentFormat.PDF)},
            precondition_verdict=operator_choice_verdict("report_document_format"),
        )
    return _serialize_pdf(report, rendering)


DOCUMENT_SERIALIZERS: Final[
    Mapping[
        CalculationReportDocumentFormat,
        Callable[[ModeloCalculationReport, CalculationSummaryPdfRendering | None], bytes],
    ]
] = {
    CalculationReportDocumentFormat.CSV: _csv_document,
    CalculationReportDocumentFormat.PDF: _pdf_document,
}
"""The serialiser enrolled for each document format.

Declared as a table rather than a chain of branches so a format without a
serialiser is a missing enrolment the owning test detects, not a branch a reader
has to find.
"""


def serialize_calculation_report(
    report: ModeloCalculationReport,
    *,
    document_format: CalculationReportDocumentFormat,
    pdf_rendering: CalculationSummaryPdfRendering | None = None,
) -> CalculationReportDocument:
    """Serialise ``report`` into ``document_format``.

    Args:
        report: The typed calculation report to render. Its content is rendered
            as-is; nothing is added, derived or omitted here.
        document_format: The serialisation the operator asked for.
        pdf_rendering: The writer and signing keypair a PDF needs; ignored by
            every other format.

    Returns:
        :class:`CalculationReportDocument`: The payload with the byte size,
        digest and row count it carries.

    Raises:
        ExportFormatError: ``document_format`` has no serialiser, or is the PDF
            and no rendering was supplied.
    """
    serializer = DOCUMENT_SERIALIZERS.get(document_format)
    wire_names = _FORMAT_WIRE_NAMES.get(document_format)
    if serializer is None or wire_names is None:
        raise ExportFormatError(
            translated_message=_REFUSED_DOCUMENT_FORMAT_MESSAGE,
            context={"export_format": str(document_format)},
            precondition_verdict=operator_choice_verdict("report_document_format"),
        )
    payload = serializer(report, pdf_rendering)
    media_type, extension = wire_names
    return CalculationReportDocument(
        document_format=document_format,
        media_type=media_type,
        filename_extension=extension,
        payload=payload,
        byte_size=len(payload),
        sha256=sha256_hex(payload),
        row_count=len(report.rows),
        signing_key_fingerprint=(
            None
            if pdf_rendering is None or document_format is not CalculationReportDocumentFormat.PDF
            else signing_key_fingerprint(pdf_rendering.keypair.public_key_hex)
        ),
    )


__all__ = [
    "DOCUMENT_SERIALIZERS",
    "CalculationReportDocument",
    "CalculationSummaryPdfRendering",
    "CalculationSummaryPdfUnavailableError",
    "require_calculation_summary_pdf_available",
    "serialize_calculation_report",
    "serialize_calculation_report_csv",
]
