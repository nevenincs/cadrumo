"""Canonical filing-envelope contracts and declared prefix mechanics.

Core types:
:class:`~cadrumo.domain.filing.schema.ModeloDraft`,
:class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Self

from pydantic import BaseModel, Field, model_validator

from ...core.casilla_id import CasillaId
from ...core.declaracion_idioma import DeclaracionIdioma
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.hashing import sha256_hex
from ...core.identity.digest import ContentDigest
from ...core.modelo import Modelo
from ...core.models import STRICT_FROZEN_CONFIG, STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.period import Period
from ...core.prior_domiciliation_election import PriorDomiciliationElection
from ...domain.calculations.registry.form_codes import resolve_form_codes
from ...domain.calculations.registry.governed_fact_boundary import require_explicit_authority
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource, require_governed_fact_authority
from ...domain.calculations.registry.ids import RecordId
from ...domain.calculations.registry.schema import RegistrySnapshot
from ...domain.calculations.registry.schema_exports import (
    ExportLayoutDefinition,
    FilingEnvelopeDefinition,
    FilingEnvelopePrefixFieldDeclaration,
    FilingEnvelopePrefixRole,
)
from ...domain.filing.errors import FilingExportDesignIntegrityError, FilingExportValidationError
from ...domain.filing.schema import ModeloDraft, registry_schema_version
from ...domain.filing.software_identity import AeatProductSoftwareIdentity
from ...domain.submission.models import ModeloDraftStatus
from .envelope_modelo_policy import filing_envelope_modelo_policy
from .errors import casilla_value_refusal
from .export_refusal_doors import ExportRefusalReason, export_design_terminal
from .producer_snapshot import FilingProducerSnapshot

#: The governed fact holding the envelope's declared extents.
_FORM_ROW_CODES_FACT = "form-row-codes"

_ENVELOPE_GRAMMAR_LITERALS: Mapping[FilingEnvelopePrefixRole, str] = {
    FilingEnvelopePrefixRole.OPENING_TAG: "<T",
    FilingEnvelopePrefixRole.DISCRIMINANT: "0",
    FilingEnvelopePrefixRole.RECORD_TYPE: "0000>",
    FilingEnvelopePrefixRole.AUX_OPENING_TAG: "<AUX>",
    FilingEnvelopePrefixRole.AUX_CLOSING_TAG: "</AUX>",
}
_ENVELOPE_FILLER_ROLES: frozenset[FilingEnvelopePrefixRole] = frozenset(
    {
        FilingEnvelopePrefixRole.PRE_PROGRAM_FILLER,
        FilingEnvelopePrefixRole.BETWEEN_LANGUAGE_PROGRAM_FILLER,
        FilingEnvelopePrefixRole.BETWEEN_IDENTITIES_FILLER,
        FilingEnvelopePrefixRole.POST_DEVELOPER_FILLER,
        FilingEnvelopePrefixRole.PRE_DECLARANT_FILLER,
        FilingEnvelopePrefixRole.POST_DECLARANT_FILLER,
    },
)


class FilingEnvelopeOccurrence(BaseModel):
    """One source-ordered occurrence emitted through the canonical record renderer."""

    model_config = STRICT_FROZEN_CONFIG

    record_id: RecordId
    occurrence: int = Field(gt=0)
    payload: bytes = Field(min_length=1)
    payload_sha256: ContentDigest

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_payload_digest(self) -> FilingEnvelopeOccurrence:
        if self.payload_sha256 != sha256_hex(self.payload):
            raise ValueError("filing-envelope occurrence digest must be derived from its emitted bytes")
        return self


class FilingEnvelopeRenderRequest(BaseModel):
    """Closed authority required to render one modelo's filing envelope."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    registry_snapshot: RegistrySnapshot
    layout: ExportLayoutDefinition
    draft: ModeloDraft
    producer_snapshot: FilingProducerSnapshot
    prior_domiciliation_election: PriorDomiciliationElection
    product_software_identity: AeatProductSoftwareIdentity | None

    @property
    def modelo(self) -> Modelo:
        """Return the modelo named by the registry snapshot."""
        return Modelo(self.registry_snapshot.modelo.id)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_one_coherent_filing_instance(self) -> FilingEnvelopeRenderRequest:
        snapshot = self.registry_snapshot
        _validate_envelope_filing_draft(self.draft, snapshot)
        _validate_envelope_filing_snapshot(self.draft, snapshot)
        _validate_envelope_filing_layout(self.layout, snapshot)
        envelope = self.layout.filing_envelope
        if envelope is None:
            raise ValueError("filing-envelope layout must carry its declaration")
        if (self.product_software_identity is not None) != (envelope.product_identity_requirement is not None):
            raise ValueError("filing-envelope software identity must match the source-declared prefix requirement")
        _validate_envelope_filing_producer(self.draft, snapshot, self.producer_snapshot)
        policy = filing_envelope_modelo_policy(self.modelo)
        if policy.requiresprior_domiciliation_election and (
            self.producer_snapshot.elections.prior_domiciliation is not self.prior_domiciliation_election
        ):
            raise ValueError("filing-envelope election must match the immutable producer snapshot election")
        policy.validate_applicability(
            period=self.draft.period,
            registry_snapshot=snapshot,
            layout=self.layout,
            producer_snapshot=self.producer_snapshot,
            authority=require_governed_fact_authority(None, subject="filing envelope render request"),
        )
        return self


def _validate_envelope_filing_draft(draft: ModeloDraft, snapshot: RegistrySnapshot) -> None:
    if draft.modelo != snapshot.modelo.id:
        raise ValueError("filing-envelope draft modelo must match the selected registry snapshot")
    if draft.status is not ModeloDraftStatus.APROBADO:
        raise ValueError("filing-envelope rendering requires an approved draft")


def _validate_envelope_filing_snapshot(draft: ModeloDraft, snapshot: RegistrySnapshot) -> None:
    if snapshot.filing_period is None:
        raise ValueError("filing-envelope rendering requires a concrete registry snapshot period")
    if snapshot.filing_period != draft.period:
        raise ValueError("filing-envelope draft period must match the selected registry snapshot")
    if (
        draft.snapshot_ref.modelo != snapshot.modelo.id
        or draft.snapshot_ref.revision_id != snapshot.revision.id
        or draft.snapshot_ref.modelo_year != snapshot.filing_year
        or draft.snapshot_ref.period != snapshot.period
    ):
        raise ValueError("filing-envelope draft snapshot reference must match the selected registry snapshot")
    expected_schema_version = registry_schema_version(modelo=snapshot.modelo.id, revision_id=snapshot.revision.id)
    if draft.schema_version != expected_schema_version:
        raise ValueError("filing-envelope draft schema marker must match the selected registry revision")


def _validate_envelope_filing_layout(layout: ExportLayoutDefinition, snapshot: RegistrySnapshot) -> None:
    if not any(candidate is layout for candidate in snapshot.revision.export_layouts):
        raise ValueError("filing-envelope layout must be owned by the selected registry snapshot")
    envelope = layout.filing_envelope
    if envelope is None:
        raise ValueError("filing-envelope layout must carry a typed envelope declaration")
    if envelope.source_ref not in snapshot.revision.source_refs:
        raise ValueError("filing-envelope source must belong to the selected registry revision")
    try:
        source = snapshot.sources[envelope.source_ref]
    except KeyError as exc:
        raise ValueError("filing-envelope source is absent from the selected registry snapshot") from exc
    if source.sha256 != envelope.source_sha256:
        raise ValueError("filing-envelope source SHA-256 must match the selected registry snapshot source")


def _validate_envelope_filing_producer(
    draft: ModeloDraft,
    snapshot: RegistrySnapshot,
    producer_snapshot: FilingProducerSnapshot,
) -> None:
    if producer_snapshot.modelo.value != snapshot.modelo.id:
        raise ValueError("filing-envelope producer snapshot must be the selected snapshot's modelo")
    if producer_snapshot.taxpayer_tax_id != draft.subject_tax_id:
        raise ValueError("filing-envelope producer taxpayer must match the approved draft subject")


def envelope_period_token(period: Period, *, authority: GovernedFactSource | None = None) -> str:
    """Return the two-character ``PP`` token the envelope grammar prints for ``period``.

    A filing period whose registry token is two characters prints itself. Every
    other period has no place in the two-character span and is refused rather
    than truncated.

    Raises:
        FilingExportValidationError: When ``period`` has no two-character
            envelope representation.
    """
    token = period.registry_token
    #: The envelope grammar prints the filing period as the fixed ``PP`` span of its
    #: record identifier ``<T{modelo}0{AAAA}{PP}0000>``, in the prefix and the relative closer.
    selected = require_governed_fact_authority(authority, subject="envelope_period_token")
    extent = resolve_form_codes(_FORM_ROW_CODES_FACT, authority=selected).integer("aeat.envelope.period_extent")
    if len(token) != extent:
        raise FilingExportDesignIntegrityError(
            f"filing period {period!s} has no {extent}-character envelope representation",
            translated_message="errors.integrity.filing_export_envelope_period_not_representable",
            context={"period": str(period), "extent": extent},
        )
    return token


def _declared_envelope_period_token(
    period: Period,
    *,
    envelope: FilingEnvelopeDefinition | None,
    authority: GovernedFactSource,
) -> str:
    """Interpret a scheme-qualified quarter only under an envelope that declares printing it bare."""
    scheme_quarter = period.scheme_quarter
    if scheme_quarter is None:
        return envelope_period_token(period, authority=authority)
    if envelope is None or envelope.scheme_period_form != "bare_quarter":
        raise FilingExportDesignIntegrityError(
            "a scheme quarter requires an envelope that declares its bare quarter",
            translated_message="errors.integrity.filing_export_envelope_quarter_token_undeclared",
        )
    return scheme_quarter.value


def envelope_closer_bytes(
    *,
    modelo: Modelo,
    period: Period,
    envelope: FilingEnvelopeDefinition | None = None,
    authority: GovernedFactSource,
) -> bytes:
    """Derive the declared relative closing identifier."""
    discriminant = _ENVELOPE_GRAMMAR_LITERALS[FilingEnvelopePrefixRole.DISCRIMINANT]
    record_type = _ENVELOPE_GRAMMAR_LITERALS[FilingEnvelopePrefixRole.RECORD_TYPE]
    period_token = _declared_envelope_period_token(period, envelope=envelope, authority=authority)
    closer = f"</T{modelo.value}{discriminant}{period.filing_year:04d}{period_token}{record_type}".encode("ascii")
    if len(closer) != (
        extent := resolve_form_codes(_FORM_ROW_CODES_FACT, authority=authority).integer("aeat.envelope.closer_extent")
    ):
        raise FilingExportDesignIntegrityError(
            f"filing-envelope closer must render to the declared {extent}-byte extent",
            translated_message="errors.integrity.filing_export_envelope_closer_extent",
            context={"extent": extent},
        )
    return closer


def assemble_filing_envelope_payload(
    envelope: FilingEnvelopeDefinition,
    *,
    prefix: bytes,
    occurrences: Sequence[FilingEnvelopeOccurrence],
    closer: bytes,
) -> tuple[bytes, bytes]:
    """Compose the source-declared byte tail after rendered record occurrences."""
    terminator = b"\r\n" if envelope.record_terminator == "crlf" else b""
    payload = prefix + b"".join(item.payload for item in occurrences) + closer + terminator
    return terminator, payload


class FilingEnvelopeRenderResult(BaseModel):
    """Measured bytes and ordered occurrence evidence for one filing envelope."""

    model_config = STRICT_FROZEN_CONFIG

    draft_id: str = Field(min_length=1)
    revision_id: str = Field(min_length=1)
    layout_id: str = Field(min_length=1)
    modelo: Modelo
    period: Period
    envelope: FilingEnvelopeDefinition
    occurrences: tuple[FilingEnvelopeOccurrence, ...]
    prefix: bytes = Field(min_length=1)
    closer: bytes = Field(min_length=1)
    terminator: bytes = b""
    payload: bytes = Field(min_length=1)
    payload_sha256: ContentDigest
    total_length: int = Field(gt=0)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_exact_envelope_byte_derivation(self) -> FilingEnvelopeRenderResult:
        _require_envelope_occurrence_order(self.envelope, self.occurrences)
        if len(self.prefix) != self.envelope.prefix_extent:
            raise ValueError(
                f"filing-envelope prefix must retain its declared {self.envelope.prefix_extent}-byte extent"
            )
        expected_terminator = b"\r\n" if self.envelope.record_terminator == "crlf" else b""
        if self.terminator != expected_terminator:
            raise ValueError("filing-envelope terminator must match the source-declared record marker")
        body = b"".join(item.payload for item in self.occurrences)
        if self.payload != self.prefix + body + self.closer + self.terminator:
            raise ValueError(
                "filing-envelope payload must be the exact prefix, occurrences, closer, and terminator bytes"
            )
        if self.payload_sha256 != sha256_hex(self.payload):
            raise ValueError("filing-envelope payload digest must be derived from emitted bytes")
        if self.total_length != len(self.payload):
            raise ValueError("filing-envelope total must be derived from emitted bytes")
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate envelope closer derivation against ``authority``."""
        selected = require_explicit_authority(authority, subject="FilingEnvelopeRenderResult")
        if self.closer != envelope_closer_bytes(
            modelo=self.modelo,
            period=self.period,
            envelope=self.envelope,
            authority=selected,
        ):
            raise ValueError("filing-envelope closer must be derived from the selected modelo and filing period")
        return self


def _require_envelope_occurrence_order(
    envelope: FilingEnvelopeDefinition,
    occurrences: tuple[FilingEnvelopeOccurrence, ...],
) -> None:
    """Preserve zero/one/many record families in reviewed layout order."""
    declaration_order = {record_id: index for index, record_id in enumerate(envelope.body_record_ids)}
    last_family = -1
    next_occurrence: dict[RecordId, int] = {}
    for item in occurrences:
        try:
            family = declaration_order[item.record_id]
        except KeyError as exc:
            raise ValueError(f"filing envelope emitted an undeclared record family {item.record_id!r}") from exc
        if family < last_family:
            raise ValueError("filing-envelope occurrences must retain reviewed record-family order")
        expected_occurrence = next_occurrence.get(item.record_id, 1)
        if item.occurrence != expected_occurrence:
            raise ValueError(
                f"filing-envelope occurrences for {item.record_id!r} must be positive, contiguous, and uncollapsed"
            )
        next_occurrence[item.record_id] = expected_occurrence + 1
        last_family = family


def render_declared_prefix(
    prefix_fields: Sequence[FilingEnvelopePrefixFieldDeclaration],
    *,
    prefix_extent: int,
    modelo: Modelo,
    period: Period,
    product_software_identity: AeatProductSoftwareIdentity | None,
    declarant_tax_id: str | None = None,
    envelope: FilingEnvelopeDefinition | None = None,
    casilla_values: Mapping[CasillaId, object] | None = None,
    authority: GovernedFactSource,
) -> bytes:
    """Render the declared prefix fields to their exact byte extent, or raise."""
    if any(field.role is FilingEnvelopePrefixRole.DECLARANT_TAX_ID for field in prefix_fields):
        token = _declared_envelope_period_token(period, envelope=envelope, authority=authority)
        if envelope is None or envelope.period_tokens is None or token not in envelope.period_tokens:
            raise FilingExportDesignIntegrityError(
                "declarant envelope period is outside the range its design lists",
                translated_message="errors.integrity.filing_export_envelope_period_outside_range",
            )
    prefix = b"".join(
        render_envelope_prefix_field(
            field.role,
            length=field.length,
            modelo=modelo,
            period=period,
            product_software_identity=product_software_identity,
            declarant_tax_id=declarant_tax_id,
            envelope=envelope,
            casilla_id=field.casilla_id,
            casilla_values=casilla_values,
            authority=authority,
        )
        for field in prefix_fields
    )
    if len(prefix) != prefix_extent:
        raise FilingExportDesignIntegrityError(
            f"envelope prefix must render to its declared {prefix_extent}-byte extent",
            translated_message="errors.integrity.filing_export_envelope_prefix_extent",
            context={"extent": prefix_extent},
        )
    return prefix


def _envelope_prefix_structural_value(
    role: FilingEnvelopePrefixRole,
    *,
    modelo: Modelo,
    period: Period,
    envelope: FilingEnvelopeDefinition | None,
    authority: GovernedFactSource,
) -> str | None:
    match role:
        case FilingEnvelopePrefixRole.MODELO:
            return modelo.value
        case FilingEnvelopePrefixRole.FILING_YEAR:
            return f"{period.filing_year:04d}"
        case FilingEnvelopePrefixRole.PERIOD:
            return _declared_envelope_period_token(period, envelope=envelope, authority=authority)
        case FilingEnvelopePrefixRole.COMPOSED_OPENING_TAG:
            period_token = _declared_envelope_period_token(period, envelope=envelope, authority=authority)
            return (
                f"{_ENVELOPE_GRAMMAR_LITERALS[FilingEnvelopePrefixRole.OPENING_TAG]}"
                f"{modelo.value}"
                f"{_ENVELOPE_GRAMMAR_LITERALS[FilingEnvelopePrefixRole.DISCRIMINANT]}"
                f"{period.filing_year:04d}{period_token}"
                f"{_ENVELOPE_GRAMMAR_LITERALS[FilingEnvelopePrefixRole.RECORD_TYPE]}"
            )
        case _:
            return None


def _envelope_prefix_identity_value(
    role: FilingEnvelopePrefixRole,
    *,
    product_software_identity: AeatProductSoftwareIdentity | None,
    declarant_tax_id: str | None,
) -> str | None:
    if role is FilingEnvelopePrefixRole.PROGRAM_IDENTIFIER:
        if product_software_identity is None:
            raise FilingExportValidationError(
                "program identifier requires explicit software identity",
                translated_message="application.filing.export.errors.product_identity_required",
                precondition_verdict=export_design_terminal(ExportRefusalReason.PRODUCT_IDENTITY_UNSUPPLIED),
            )
        return product_software_identity.program_identifier
    if role is FilingEnvelopePrefixRole.DEVELOPER_TAX_ID:
        if product_software_identity is None:
            raise FilingExportValidationError(
                "developer tax ID requires explicit software identity",
                translated_message="application.filing.export.errors.product_identity_required",
                precondition_verdict=export_design_terminal(ExportRefusalReason.PRODUCT_IDENTITY_UNSUPPLIED),
            )
        return product_software_identity.developer_tax_id
    if role is FilingEnvelopePrefixRole.DECLARANT_TAX_ID:
        if declarant_tax_id is None:
            raise FilingExportDesignIntegrityError(
                "declarant tax ID requires the approved filing subject",
                translated_message="errors.integrity.filing_export_envelope_declarant_tax_id_absent",
            )
        return declarant_tax_id
    return None


def _envelope_prefix_language_value(
    role: FilingEnvelopePrefixRole,
    *,
    casilla_id: CasillaId | None,
    casilla_values: Mapping[CasillaId, object] | None,
) -> str | None:
    if role is not FilingEnvelopePrefixRole.LANGUAGE:
        return None
    if casilla_id != "decl.idioma" or casilla_values is None:
        raise FilingExportDesignIntegrityError(
            "envelope language requires its declared casilla value",
            translated_message="errors.integrity.filing_export_envelope_language_casilla_absent",
        )
    value = casilla_values.get(casilla_id)
    if not isinstance(value, str) or value not in {member.value for member in DeclaracionIdioma}:
        raise casilla_value_refusal(
            str(casilla_id),
            translated_message="errors.refused.refused_filing_export_casilla_value",
            context={},
        )
    return value


def _envelope_prefix_role_value(
    role: FilingEnvelopePrefixRole,
    *,
    length: int,
    modelo: Modelo,
    period: Period,
    product_software_identity: AeatProductSoftwareIdentity | None,
    declarant_tax_id: str | None,
    envelope: FilingEnvelopeDefinition | None,
    casilla_id: CasillaId | None,
    casilla_values: Mapping[CasillaId, object] | None,
    authority: GovernedFactSource,
) -> str:
    if (literal := _ENVELOPE_GRAMMAR_LITERALS.get(role)) is not None:
        return literal
    if role in _ENVELOPE_FILLER_ROLES:
        return " " * length
    structural = _envelope_prefix_structural_value(
        role, modelo=modelo, period=period, envelope=envelope, authority=authority
    )
    if structural is not None:
        return structural
    identity = _envelope_prefix_identity_value(
        role,
        product_software_identity=product_software_identity,
        declarant_tax_id=declarant_tax_id,
    )
    if identity is not None:
        return identity
    language = _envelope_prefix_language_value(role, casilla_id=casilla_id, casilla_values=casilla_values)
    if language is not None:
        return language
    raise FilingExportDesignIntegrityError(
        f"filing-envelope prefix role {role.value!r} has no declared value authority",
        translated_message="errors.integrity.filing_export_envelope_prefix_role_authority",
        context={"role": role.value},
    )


def render_envelope_prefix_field(
    role: FilingEnvelopePrefixRole,
    *,
    length: int,
    modelo: Modelo,
    period: Period,
    product_software_identity: AeatProductSoftwareIdentity | None,
    declarant_tax_id: str | None = None,
    envelope: FilingEnvelopeDefinition | None = None,
    casilla_id: CasillaId | None = None,
    casilla_values: Mapping[CasillaId, object] | None = None,
    authority: GovernedFactSource,
) -> bytes:
    """Render one declared prefix field's ASCII value to its declared byte length, or raise."""
    value = _envelope_prefix_role_value(
        role,
        length=length,
        modelo=modelo,
        period=period,
        product_software_identity=product_software_identity,
        declarant_tax_id=declarant_tax_id,
        envelope=envelope,
        casilla_id=casilla_id,
        casilla_values=casilla_values,
        authority=authority,
    )
    try:
        payload = value.encode("ascii")
    except UnicodeEncodeError as exc:
        raise FilingExportDesignIntegrityError(
            f"filing-envelope prefix role {role.value!r} is not ASCII",
            translated_message="errors.integrity.filing_export_envelope_prefix_role_not_ascii",
            context={"role": role.value},
        ) from exc
    if len(payload) != length:
        raise FilingExportDesignIntegrityError(
            f"filing-envelope prefix role {role.value!r} renders to {len(payload)} bytes, expected {length}",
            translated_message="errors.integrity.filing_export_envelope_prefix_role_width",
            context={"role": role.value, "actual": len(payload), "expected": length},
        )
    return payload
