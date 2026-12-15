"""Canonical declaration-export receipts and read-back verification."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field, NonNegativeInt, field_validator

from ...core.casilla_id import CasillaId
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.export_layout_format import ExportLayoutFormat
from ...core.hashing import SHA256_HEX_LENGTH, hash_file, sha256_file, sha256_hex
from ...core.identity.digest import ContentDigest
from ...core.logging import get_logger
from ...core.models import STRICT_FROZEN_CONFIG, STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.period import Period
from ...core.time.clock import now
from ...domain.calculations.export_field_kind import CasillaFieldKind
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.calculations.registry.export_parse import parse_export_payload
from ...domain.calculations.registry.export_xml_dictionary import XmlDictionaryEntry
from ...domain.calculations.registry.fixed_width_codec import render_empty_block_slot, render_fixed_width_export_field
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.schema_exports import (
    ExportFieldDefinition,
    ExportLayoutDefinition,
    ExportRecordDefinition,
)
from ...domain.filing.errors import FilingExportDesignIntegrityError, FilingExportError, FilingExportValidationError
from ...domain.filing.schema import ModeloCasillaProvenance, ModeloDraft
from .export_ratio_scale import casilla_values_as_designed
from .export_refusal_doors import ExportRefusalReason, export_design_terminal, export_input_decision
from .export_xml_dictionary import (
    expected_xml_dictionary_root_identity,
    mismatched_xml_dictionary_repeated_casillas,
    read_xml_dictionary_root_identity,
    refuse_xml_dictionary_payload_outside_xsd,
    stamped_individual_return_titular,
    xml_dictionary_repeated_rows,
    xml_dictionary_value_schema,
)
from .export_xml_dictionary_modelo100 import modelo_100_sign_branch_value, registry_modelo_100_xml_declarations
from .export_xml_dictionary_rows import xml_dictionary_layout_casillas, xml_dictionary_layout_entries
from .export_xml_dictionary_values import format_xml_dictionary_value
from .export_xml_input_dictionary import declared_and_admitted_dictionary_entries
from .export_xml_value_limits import XmlValueSchema, canonical_xml_text
from .runtime import RegistryModeloSubview, RegistrySchemaAccessor, build_runtime_schema_provider

_logger = get_logger(__name__)


class DeclaracionExportFormat(StrEnum):
    """Closed catalogue of local declaration-export formats."""

    FICHERO_BOE = "fichero-boe"
    XML_DICTIONARY = "xml-dictionary"


class DeclaracionVerifyVerdict(StrEnum):
    """Closed verdict the verifier surfaces to the operator."""

    MATCH = "match"
    DRIFT = "drift"
    MISSING = "missing"


class DeclaracionExportResult(BaseModel):
    """Receipt produced by exporting an approved draft to disk."""

    model_config = STRICT_FROZEN_CONFIG

    draft_id: str = Field(min_length=1, max_length=128)
    modelo: str = Field(min_length=1, max_length=16)
    period: Period
    format: DeclaracionExportFormat
    output_path: Path
    byte_size: NonNegativeInt
    file_sha256: ContentDigest
    exported_at: datetime
    narrative: str
    casilla_provenance: tuple[ModeloCasillaProvenance, ...] = Field(default_factory=tuple)

    @field_validator("file_sha256")
    @classmethod
    @pydantic_validation_boundary
    def _validate_sha256_hex(cls, value: str) -> str:
        try:
            int(value, 16)
        except ValueError as exc:
            raise FilingExportDesignIntegrityError(
                "file_sha256 must be a hex-encoded digest",
                translated_message="errors.integrity.filing_export_result_digest_malformed",
            ) from exc
        if value != value.lower():
            raise FilingExportDesignIntegrityError(
                "file_sha256 must be lowercase hex",
                translated_message="errors.integrity.filing_export_result_digest_malformed",
            )
        return value


class FilingExportConsumedResult(BaseModel):
    """Internal receipt for a validated payload delivered without plaintext disk."""

    model_config = STRICT_FROZEN_CONFIG

    draft_id: str = Field(min_length=1, max_length=128)
    modelo: str = Field(min_length=1, max_length=16)
    period: Period
    format: DeclaracionExportFormat
    byte_size: int = Field(gt=0)
    file_sha256: ContentDigest
    exported_at: datetime
    casilla_provenance: tuple[ModeloCasillaProvenance, ...] = Field(default_factory=tuple)

    @field_validator("file_sha256")
    @classmethod
    @pydantic_validation_boundary
    def _validate_sha256_hex(cls, value: str) -> str:
        if any(character not in "0123456789abcdef" for character in value):
            raise FilingExportDesignIntegrityError(
                "file_sha256 must be lowercase hexadecimal",
                translated_message="errors.integrity.filing_export_result_digest_malformed",
            )
        return value


class FilingExportValidatedPayload(BaseModel):
    """Secret-bearing in-memory payload delivered only after validation."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    draft_id: str = Field(min_length=1, max_length=128)
    modelo: str = Field(min_length=1, max_length=16)
    period: Period
    format: DeclaracionExportFormat
    payload: bytes = Field(min_length=1)
    casilla_provenance: tuple[ModeloCasillaProvenance, ...] = Field(default_factory=tuple)


class FilingExportPayloadConsumer(Protocol):
    """Destination port for validated bytes that must not touch plaintext disk."""

    def consume_validated_payload(self, payload: FilingExportValidatedPayload) -> None:
        """Consume the payload synchronously before its in-memory owner returns."""


class DeclaracionVerifyResult(BaseModel):
    """Verdict produced by verifying an exported file against an approved draft."""

    model_config = STRICT_FROZEN_CONFIG

    draft_id: str = Field(min_length=1, max_length=128)
    file_path: Path
    verdict: DeclaracionVerifyVerdict
    mismatched_casilla_ids: tuple[CasillaId, ...] = ()
    unchecked_casilla_ids: tuple[CasillaId, ...] = ()
    mismatched_root_fields: tuple[str, ...] = ()
    casilla_provenance: tuple[ModeloCasillaProvenance, ...] = Field(default_factory=tuple)
    mismatched_casilla_provenance: tuple[ModeloCasillaProvenance, ...] = Field(default_factory=tuple)
    file_sha256: str | None = Field(default=None)
    verified_at: datetime
    narrative: str

    @field_validator("mismatched_casilla_ids", "unchecked_casilla_ids")
    @classmethod
    @pydantic_validation_boundary
    def _validate_casilla_ids(cls, value: tuple[CasillaId, ...]) -> tuple[CasillaId, ...]:
        for entry in value:
            if not entry or entry != entry.strip():
                raise FilingExportDesignIntegrityError(
                    "casilla-id entries must be non-blank, untrimmed identifiers",
                    translated_message="errors.integrity.filing_export_result_casilla_ids_malformed",
                )
        return value

    @field_validator("file_sha256")
    @classmethod
    @pydantic_validation_boundary
    def _validate_sha256_hex(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if len(value) != SHA256_HEX_LENGTH:
            raise FilingExportDesignIntegrityError(
                f"file_sha256 must be {SHA256_HEX_LENGTH} hex characters when provided",
                translated_message="errors.integrity.filing_export_result_digest_malformed",
            )
        try:
            int(value, 16)
        except ValueError as exc:
            raise FilingExportDesignIntegrityError(
                "file_sha256 must be a hex-encoded digest",
                translated_message="errors.integrity.filing_export_result_digest_malformed",
            ) from exc
        if value != value.lower():
            raise FilingExportDesignIntegrityError(
                "file_sha256 must be lowercase hex",
                translated_message="errors.integrity.filing_export_result_digest_malformed",
            )
        return value


def assert_export_artifact_matches_receipt(receipt: DeclaracionExportResult, *, artifact_path: Path) -> None:
    """Bind a disk artifact's extent and digest to its export receipt."""
    try:
        digest, byte_size = hash_file(artifact_path)
    except OSError as exc:
        raise FilingExportError(
            translated_message="application.filing.export.errors.receipt_artefact_unreadable",
            context={"artifact_path": str(artifact_path), "os_error_type": type(exc).__name__},
            precondition_verdict=export_input_decision(ExportRefusalReason.RECEIPT_ARTEFACT_UNREADABLE),
        ) from exc
    if byte_size != receipt.byte_size:
        raise FilingExportError(
            translated_message="application.filing.export.errors.receipt_byte_size_mismatch",
            context={
                "artifact_path": str(artifact_path),
                "declared_byte_size": receipt.byte_size,
                "observed_byte_size": byte_size,
            },
            precondition_verdict=export_input_decision(ExportRefusalReason.RECEIPT_ARTEFACT_DIFFERS),
        )
    if digest != receipt.file_sha256:
        raise FilingExportError(
            translated_message="application.filing.export.errors.receipt_digest_mismatch",
            context={
                "artifact_path": str(artifact_path),
                "declared_sha256": receipt.file_sha256,
                "observed_sha256": digest,
            },
            precondition_verdict=export_input_decision(ExportRefusalReason.RECEIPT_ARTEFACT_DIFFERS),
        )


def verify_export(
    draft: ModeloDraft,
    *,
    file_path: Path,
    schema_provider: RegistrySchemaAccessor | None = None,
    operation: PinnedAuthorityOperation,
) -> DeclaracionVerifyResult:
    """Verify parser-covered bytes and root identity against an approved draft.

    Core types:
    :class:`~cadrumo.domain.filing.schema.ModeloDraft`.
    """
    provider = schema_provider or build_runtime_schema_provider(
        modelos=(draft.modelo,),
        filing_year=draft.period.filing_year,
        period=draft.period,
        operation=operation,
    )
    subview = provider.get_subview(draft.modelo)
    _require_current_verify_schema(draft, subview)
    if not subview.export_layout_ids:
        return _missing_registry_layout_verification(draft, file_path)
    return _verify_export_file(draft, file_path=file_path, provider=provider, subview=subview, authority=operation)


def _require_current_verify_schema(draft: ModeloDraft, subview: RegistryModeloSubview) -> None:
    if draft.schema_version != subview.schema_version:
        raise FilingExportError(
            translated_message="application.filing.export.errors.verify_draft_snapshot_stale",
            context={
                "modelo": draft.modelo,
                "draft_schema_version": draft.schema_version,
                "active_schema_version": subview.schema_version,
            },
            precondition_verdict=export_input_decision(ExportRefusalReason.VERIFY_SNAPSHOT_STALE),
        )


def _missing_verification_result(
    draft: ModeloDraft, *, file_path: Path, narrative: str, digest: str | None = None
) -> DeclaracionVerifyResult:
    return DeclaracionVerifyResult(
        draft_id=draft.draft_id,
        file_path=file_path,
        verdict=DeclaracionVerifyVerdict.MISSING,
        file_sha256=digest,
        verified_at=now(),
        narrative=narrative,
    )


def _missing_registry_layout_verification(draft: ModeloDraft, file_path: Path) -> DeclaracionVerifyResult:
    try:
        digest = sha256_file(file_path) if file_path.exists() else None
    except OSError:
        _logger.warning("declaration export verification could not read %s", file_path, exc_info=True)
        digest = None
    return _missing_verification_result(
        draft, file_path=file_path, narrative="filing.export.missing_registry_layout", digest=digest
    )


def _read_verification_payload(file_path: Path) -> bytes | None:
    try:
        return file_path.read_bytes()
    except OSError:
        _logger.warning("declaration export verification could not read %s", file_path, exc_info=True)
        return None


def _verify_export_file(
    draft: ModeloDraft,
    *,
    file_path: Path,
    provider: RegistrySchemaAccessor,
    subview: RegistryModeloSubview,
    authority: GovernedFactSource,
) -> DeclaracionVerifyResult:
    if not file_path.exists():
        return _missing_verification_result(draft, file_path=file_path, narrative="filing.export.missing_file")
    payload = _read_verification_payload(file_path)
    if payload is None:
        return _missing_verification_result(draft, file_path=file_path, narrative="filing.export.missing_file")
    digest = sha256_hex(payload)
    try:
        mismatched, checked = mismatched_casilla_ids(
            subview.export_layouts[0], draft=draft, payload=payload, schema_provider=provider, authority=authority
        )
    except RegistryValidationError:
        _logger.warning("declaration export verification could not parse %s", file_path, exc_info=True)
        return _missing_verification_result(
            draft, file_path=file_path, narrative="filing.export.malformed_file", digest=digest
        )
    unchecked = tuple(sorted(value.casilla_id for value in draft.values if value.casilla_id not in set(checked)))
    try:
        mismatched_root = _mismatched_root_fields(
            subview.export_layouts[0], draft=draft, payload=payload, schema_provider=provider
        )
    except FilingExportValidationError:
        _logger.warning("declaration export verification could not read root identity of %s", file_path, exc_info=True)
        return _missing_verification_result(
            draft, file_path=file_path, narrative="filing.export.malformed_file", digest=digest
        )
    if subview.export_layouts[0].format is ExportLayoutFormat.XML_DICTIONARY:
        # A file can state exactly what the draft holds and still be one AEAT rejects,
        # so agreement with the draft alone is no match.
        refuse_xml_dictionary_payload_outside_xsd(subview.export_layouts[0], payload=payload, schema_provider=provider)
    return DeclaracionVerifyResult(
        draft_id=draft.draft_id,
        file_path=file_path,
        verdict=DeclaracionVerifyVerdict.MATCH
        if not mismatched and not mismatched_root
        else DeclaracionVerifyVerdict.DRIFT,
        mismatched_casilla_ids=mismatched,
        unchecked_casilla_ids=unchecked,
        mismatched_root_fields=mismatched_root,
        casilla_provenance=_provenance_for_casillas(draft, checked),
        mismatched_casilla_provenance=_provenance_for_casillas(draft, mismatched),
        file_sha256=digest,
        verified_at=now(),
        narrative="filing.export.verified",
    )


def verify_written_export(
    draft: ModeloDraft, *, file_path: Path, schema_provider: RegistrySchemaAccessor, operation: PinnedAuthorityOperation
) -> None:
    """Fail closed unless the just-written declaration re-parses as a match.

    Core types:
    :class:`~cadrumo.domain.filing.schema.ModeloDraft`.
    """
    verification = verify_export(draft, file_path=file_path, schema_provider=schema_provider, operation=operation)
    if verification.verdict is DeclaracionVerifyVerdict.MATCH:
        return
    raise FilingExportError(
        translated_message="application.filing.export.errors.post_write_verification_refused",
        context={
            "artifact_path": str(file_path),
            "verdict": verification.verdict.value,
            "mismatched_casilla_ids": tuple(verification.mismatched_casilla_ids),
            "mismatched_root_fields": tuple(verification.mismatched_root_fields),
        },
        precondition_verdict=export_design_terminal(ExportRefusalReason.WRITTEN_FILE_REFUSED),
    )


def _xml_exported_casilla_ids(
    layout: ExportLayoutDefinition,
    *,
    draft: ModeloDraft,
    schema_provider: RegistrySchemaAccessor,
) -> Iterable[CasillaId]:
    """Yield draft casillas represented by an XML dictionary layout."""
    entries = xml_dictionary_layout_entries(layout, schema_provider=schema_provider)
    draft_casillas = {value.casilla_id for value in draft.values}
    return (
        entry.casilla_id for entry in entries if entry.casilla_id is not None and entry.casilla_id in draft_casillas
    )


def _fixed_width_exported_casilla_ids(
    layout: ExportLayoutDefinition,
    *,
    draft: ModeloDraft,
) -> Iterable[CasillaId]:
    """Yield draft casillas represented by fixed-width layout fields in order."""
    draft_casillas = {value.casilla_id for value in draft.values}
    return (
        field.casilla_id
        for record in sorted(layout.records, key=lambda item: item.order)
        for field in record.fields
        if field.kind == CasillaFieldKind.CASILLA
        and field.casilla_id is not None
        and field.casilla_id in draft_casillas
    )


def exported_casilla_provenance(
    layout: ExportLayoutDefinition, *, draft: ModeloDraft, schema_provider: RegistrySchemaAccessor
) -> tuple[ModeloCasillaProvenance, ...]:
    """Return the provenance rows for the casillas the layout actually exports.

    Args:
        layout: Export layout deciding which casillas reach the artefact.
        draft: Approved :class:`ModeloDraft` supplying the casilla values.
        schema_provider: Registry accessor resolving the casilla definitions.

    Returns:
        One :class:`ModeloCasillaProvenance` per exported casilla.
    """
    if layout.format is ExportLayoutFormat.XML_DICTIONARY:
        return _provenance_for_casillas(
            draft,
            _xml_exported_casilla_ids(layout, draft=draft, schema_provider=schema_provider),
        )
    return _provenance_for_casillas(
        draft,
        _fixed_width_exported_casilla_ids(layout, draft=draft),
    )


def _export_fields_by_identity(
    layout: ExportLayoutDefinition,
) -> dict[tuple[str, str], tuple[ExportRecordDefinition, ExportFieldDefinition]]:
    return {(record.id, field.id): (record, field) for record in layout.records for field in record.fields}


def mismatched_casilla_ids(
    layout: ExportLayoutDefinition,
    *,
    draft: ModeloDraft,
    payload: bytes,
    schema_provider: RegistrySchemaAccessor,
    authority: GovernedFactSource,
) -> tuple[tuple[CasillaId, ...], tuple[CasillaId, ...]]:
    """Return the casilla ids whose export payload values differ from the draft.

    ``draft`` is a :class:`ModeloDraft`.
    """
    if layout.format is ExportLayoutFormat.XML_DICTIONARY:
        return _mismatched_xml_dictionary_casilla_ids(
            layout,
            draft=draft,
            payload=payload,
            schema_provider=schema_provider,
            authority=authority,
        )
    values = casilla_values_as_designed(
        {value.casilla_id: value.value for value in draft.values},
        revision=schema_provider.get_snapshot(draft.modelo).revision,
    )
    fields_by_identity = _export_fields_by_identity(layout)
    mismatched: list[CasillaId] = []
    checked: list[CasillaId] = []
    for parsed in parse_export_payload(
        layout, payload, sources=schema_provider.sources, source_payloads=schema_provider.source_payloads
    ).casillas:
        if parsed.casilla_id is None:
            continue
        checked.append(parsed.casilla_id)
        expected = values.get(parsed.casilla_id)
        try:
            record, field = fields_by_identity[(parsed.record_id, parsed.field_id)]
            if field.required_with is not None and values.get(field.required_with) is None:
                # An occurrence block the draft leaves empty renders its blank fill.
                expected_wire = render_empty_block_slot(field)
            else:
                expected_wire = render_fixed_width_export_field(field, expected, record=record)
        except (KeyError, RegistryValidationError) as exc:
            raise FilingExportDesignIntegrityError(
                f"export field {parsed.field_id!r} could not render its expected verification value",
                translated_message="errors.integrity.filing_export_verification_value_unrenderable",
                context={"field_id": parsed.field_id},
            ) from exc
        if expected_wire != parsed.raw:
            mismatched.append(parsed.casilla_id)
    return tuple(dict.fromkeys(mismatched)), tuple(dict.fromkeys(checked))


def _mismatched_xml_dictionary_casilla_ids(
    layout: ExportLayoutDefinition,
    *,
    draft: ModeloDraft,
    payload: bytes,
    schema_provider: RegistrySchemaAccessor,
    authority: GovernedFactSource,
) -> tuple[tuple[CasillaId, ...], tuple[CasillaId, ...]]:
    """Compare XML values through the signed dictionary's wire vocabulary.

    XML rows have no fixed-width ``ExportFieldDefinition`` record identity;
    their field id and data type are instead declared by the published
    dictionary.  Resolve that same signed projection used by both renderer and
    parser, then compare the filed token with the renderer's canonical token.
    """
    layout_casillas = xml_dictionary_layout_casillas(layout, schema_provider=schema_provider)
    declared_entries, admitted_entries = declared_and_admitted_dictionary_entries(
        layout,
        bindings=schema_provider.get_snapshot(draft.modelo).revision.bindings,
        casillas=layout_casillas,
        sources=schema_provider.sources,
        source_payloads=schema_provider.source_payloads,
    )
    entries = {entry.field_id: entry for entry in (*declared_entries, *admitted_entries)}
    repeated_rows = xml_dictionary_repeated_rows(
        layout,
        draft=draft,
        entries=(*declared_entries, *admitted_entries),
        schema_provider=schema_provider,
        authority=authority,
    )
    values = {value.casilla_id: value.value for value in draft.values}
    modelo_100_declarations = (
        registry_modelo_100_xml_declarations(authority=authority)
        if draft.modelo == form_for_role("renta.annual", authority=authority)
        else None
    )
    value_schema = xml_dictionary_value_schema(layout, schema_provider=schema_provider)
    mismatched: list[CasillaId] = list(mismatched_xml_dictionary_repeated_casillas(payload, repeated_rows))
    checked: list[CasillaId] = []
    parsed_payload = parse_export_payload(
        layout,
        payload,
        sources=schema_provider.sources,
        source_payloads=schema_provider.source_payloads,
        casillas=layout_casillas,
        admitted_entries=admitted_entries,
    )
    for parsed in parsed_payload.casillas:
        casilla_id = parsed.casilla_id
        if casilla_id is None:
            continue
        checked.append(casilla_id)
        entry = _signed_dictionary_entry(entries, parsed.field_id)
        if any(rows.holds(entry.path) and not rows.takes_box(entry.path) for rows in repeated_rows):
            continue
        expected = values.get(casilla_id)
        expected_wire = _verification_wire_value(
            entry,
            expected,
            payload=payload,
            modelo=draft.modelo,
            modelo_100_declarations=modelo_100_declarations,
            value_schema=value_schema,
            authority=authority,
        )
        if expected_wire != parsed.raw:
            mismatched.append(casilla_id)
    return tuple(dict.fromkeys(mismatched)), tuple(dict.fromkeys(checked))


def _signed_dictionary_entry(entries: Mapping[str, XmlDictionaryEntry], field_id: str) -> XmlDictionaryEntry:
    entry = entries.get(field_id)
    if entry is None:
        raise FilingExportDesignIntegrityError(
            f"XML dictionary field {field_id!r} could not resolve its signed entry for verification",
            translated_message="errors.integrity.filing_export_verification_signed_entry_unresolved",
            context={"field_id": field_id},
        )
    return entry


def _verification_wire_value(
    entry: XmlDictionaryEntry,
    expected: object,
    *,
    payload: bytes,
    modelo: str,
    modelo_100_declarations: Mapping[str, str] | None,
    value_schema: XmlValueSchema,
    authority: GovernedFactSource,
) -> str:
    """Return the token the payload should carry: the stamped titular when no value was filed, else the render."""
    stamped = stamped_individual_return_titular(entry, payload, authority=authority) if expected is None else None
    return stamped or _xml_dictionary_checked_wire_value(
        entry,
        expected,
        modelo=modelo,
        modelo_100_declarations=modelo_100_declarations,
        value_schema=value_schema,
        authority=authority,
    )


def _xml_dictionary_checked_wire_value(
    entry: XmlDictionaryEntry,
    value: object,
    *,
    modelo: str,
    modelo_100_declarations: Mapping[str, str] | None,
    value_schema: XmlValueSchema,
    authority: GovernedFactSource,
) -> str:
    """Attach the signed field identity to an expected-value rendering refusal."""
    try:
        expected = xml_dictionary_expected_wire_value(
            entry, value, modelo=modelo, modelo_100_declarations=modelo_100_declarations, authority=authority
        )
        return canonical_xml_text(value_schema, entry.path, expected)
    except FilingExportValidationError as exc:
        raise FilingExportDesignIntegrityError(
            f"XML dictionary field {entry.field_id!r} could not render its expected verification value",
            translated_message="errors.integrity.filing_export_verification_value_unrenderable",
            context={"field_id": entry.field_id},
        ) from exc


def xml_dictionary_expected_wire_value(
    entry: XmlDictionaryEntry,
    value: object,
    *,
    modelo: str,
    modelo_100_declarations: Mapping[str, str] | None,
    authority: GovernedFactSource,
) -> str:
    """Render one verifier expectation through the same Modelo 100 branch rule.

    The signed dictionary can map one casilla to paired XML fields.  Modelo 100
    casilla 0695 uses that shape for its amount-to-pay and refund branches, so
    verification must project the raw draft value before comparing either wire
    token.  The renderer owns the projection; this reader reuses it.
    """
    if modelo == form_for_role("renta.annual", authority=authority):
        if modelo_100_declarations is None:
            raise FilingExportDesignIntegrityError(
                "Modelo 100 XML verification declarations were not resolved",
                translated_message="errors.integrity.filing_export_verification_modelo100_declarations_unresolved",
            )
        value = modelo_100_sign_branch_value(
            entry,
            value,
            declarations=modelo_100_declarations,
        )
        if value is None:
            return ""
    return format_xml_dictionary_value(entry.data_type, value, authority=authority)


def _mismatched_root_fields(
    layout: ExportLayoutDefinition, *, draft: ModeloDraft, payload: bytes, schema_provider: RegistrySchemaAccessor
) -> tuple[str, ...]:
    if layout.format is not ExportLayoutFormat.XML_DICTIONARY:
        return ()
    expected = expected_xml_dictionary_root_identity(layout, draft=draft, schema_provider=schema_provider)
    actual = read_xml_dictionary_root_identity(payload)
    return tuple(sorted(name for name, value in expected.items() if actual.get(name) != value))


def _provenance_for_casillas(
    draft: ModeloDraft, casilla_ids: Iterable[CasillaId]
) -> tuple[ModeloCasillaProvenance, ...]:
    provenance_by_id = {entry.casilla_id: entry for entry in draft.casilla_provenance}
    return tuple(
        provenance_by_id[casilla_id] for casilla_id in dict.fromkeys(casilla_ids) if casilla_id in provenance_by_id
    )
