"""Typed ``--json`` payload schemas for ledger import and export commands.

Split from :mod:`ledger_results` along the interchange seam: the import
result with its nested validation, source and diagnostic reports, and the
export envelope. Each class is a strict
:class:`OutputSchema` subclass referenced as a deferred public schema target
by the ledger command specs. The application layer remains authoritative for
:class:`LedgerSourceImportResult` and :class:`LedgerExportResult`; these
envelopes project their JSON-coerced fields.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import NonNegativeInt, PositiveInt, field_validator

from ...application.ledger.import_stream_operation import LedgerImportStreamProjection
from ...application.ledger.models import (
    DiagnosticKind,
    DiagnosticMessage,
    DiagnosticSeverity,
    LedgerImportDuplicateRule,
)
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.identity.bucket import BucketId
from ...core.identity.hex_ids import SnapshotId
from ...core.identity.transaction_ids import TransactionId
from ...core.json_contract import OutputSchema
from ...core.period import Period

if TYPE_CHECKING:
    from ...application.ledger.models import LedgerExportResult, LedgerSourceImportResult


class LedgerImportStreamPayload(LedgerImportStreamProjection, OutputSchema):
    """The protected statement's safe counts and digest."""


class LedgerImportTransactionRefPayload(OutputSchema):
    """One bucket-qualified transaction reference nested in the import result.

    Mirrors :class:`BucketTransactionRef`'s
    ``model_dump(mode="json")`` — replaces the former bare ``dict[str, object]``
    on the imported / skipped / likely-duplicate ref lists.
    """

    bucket_id: BucketId
    transaction_id: TransactionId


class LedgerImportLikelyDuplicateMatchPayload(OutputSchema):
    """What one likely duplicate matched, and by which rule.

    ``matched_row`` is the earlier row of the same file it matched; without
    one, ``matched_transaction_id`` was already in the ledger.
    """

    file_index: NonNegativeInt = 0
    row: PositiveInt
    transaction_id: TransactionId
    matched_transaction_id: TransactionId
    matched_row: PositiveInt | None = None
    rule: LedgerImportDuplicateRule

    @field_validator("rule", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _coerce_rule(cls, value: object) -> object:
        """Hydrate the closed rule token from the import result's JSON rendering, which the strict base does not."""
        if isinstance(value, str) and not isinstance(value, LedgerImportDuplicateRule):
            return LedgerImportDuplicateRule(value)
        return value


class LedgerImportValidationPayload(OutputSchema):
    """Source-file validation details from :class:`LedgerSourceValidationReport`."""

    valid: bool
    warnings: list[str] = []
    encoding: str | None = None
    dialect: str | None = None


class LedgerImportSourcePayload(OutputSchema):
    """Source-file verification details from :class:`LedgerSourceVerificationReport`."""

    requested: bool
    path: str | None = None
    sha256: str | None = None


class LedgerImportDiagnosticPayload(OutputSchema):
    """One :class:`LedgerImportDiagnosticReport` entry."""

    kind: DiagnosticKind
    severity: DiagnosticSeverity
    message: DiagnosticMessage
    source_path: str | None = None
    source_locator: str | None = None
    affected_transaction_ids: list[str] = []


class LedgerExportPayload(OutputSchema):
    """JSON envelope for ``aeat app ledger export``.

    Distinct from the application
    :class:`LedgerExportResult`: the backend
    result carries the raw ``payload`` bytes and typed members (``BucketId``,
    ``ExportSerializationFormat``); this envelope projects the JSON-coerced
    file metadata, never the rows, and appends the operator-facing ``output_path``. Derive instances via
    :meth:`LedgerExportPayload.from_result`.
    """

    bucket_id: BucketId
    export_id: SnapshotId
    export_format: str
    media_type: str
    filename_extension: str
    row_count: NonNegativeInt
    byte_size: NonNegativeInt
    sha256: SnapshotId
    fieldnames: list[str]
    bucket_event_ids: list[str] = []
    output_path: str

    @classmethod
    def from_result(cls, result: LedgerExportResult, *, output_path: str) -> LedgerExportPayload:
        """Project the application export result into this CLI envelope.

        The raw ``payload`` bytes are excluded — the JSON envelope carries
        export metadata, not the rows or the binary artefact (that
        is written to ``output_path``). ``model_dump(mode="json")`` performs the
        typed-id/enum coercion so the envelope's loosened field types
        stay exactly consistent with the backend contract.

        Returns:
            :class:`LedgerExportPayload` ready for the CLI JSON envelope.
        """
        data = result.model_dump(mode="json", exclude={"payload"})
        data["output_path"] = output_path
        return cls.model_validate(data)


class LedgerImportPayload(OutputSchema):
    """JSON envelope for ``aeat app ledger import``.

    Distinct from the application
    :class:`LedgerSourceImportResult`: this
    envelope projects that result's JSON-coerced fields; non-blocking import
    advisories use the shared envelope ``notices`` channel.
    """

    rows: NonNegativeInt
    imported: NonNegativeInt
    skipped: NonNegativeInt
    likely_duplicates: NonNegativeInt = 0
    dry_run: bool
    verify: bool
    period: Period | None = None
    bucket_id: BucketId | None = None
    import_batch_id: str | None = None
    bucket_event_ids: list[str] = []
    imported_transaction_refs: list[LedgerImportTransactionRefPayload] = []
    skipped_transaction_refs: list[LedgerImportTransactionRefPayload] = []
    likely_duplicate_transaction_refs: list[LedgerImportTransactionRefPayload] = []
    likely_duplicate_matches: list[LedgerImportLikelyDuplicateMatchPayload] = []
    # Tuples, mirroring the record: a DIRECTORY import produces one report per
    # file and the application fold now keeps them all. A single-file import
    # carries a one-element list.
    validations: list[LedgerImportValidationPayload]
    sources: list[LedgerImportSourcePayload]
    diagnostics: list[LedgerImportDiagnosticPayload] = []

    @classmethod
    def from_result(cls, result: LedgerSourceImportResult) -> LedgerImportPayload:
        """Project the application import result into this CLI envelope.

        ``model_dump(mode="json")`` coerces the typed members (typed-ids, nested
        validation/source/diagnostic reports) to the JSON shape this envelope
        declares. Advisories are intentionally excluded because the shared
        envelope notice schema is their canonical transport.

        Returns:
            :class:`LedgerImportPayload` ready for the CLI JSON envelope.
        """
        data = result.model_dump(mode="json")
        return cls.model_validate(data)
