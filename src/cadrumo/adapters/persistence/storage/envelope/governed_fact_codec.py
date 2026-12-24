"""Explicit-authority JSON and envelope codecs for encrypted persistence.

Repositories storing Pydantic models whose invariants depend on governed facts
decode structural JSON first, enforce envelope classification and schema-version
gates, and then validate or normalize the payload against an explicit
:class:`~cadrumo.domain.calculations.registry.governed_fact_scope.GovernedFactSource`.
On write, serialization passes that authority explicitly in Pydantic's
serialization context so coded enums and tokens never read ambient state.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from pydantic import BaseModel

from .....core.classification.policies import SensitivityClass
from .....core.external_constants import UTF_8_ENCODING
from .....core.time.clock import now
from .....domain.calculations.registry.governed_fact_boundary import (
    GovernedDefaultsProvider,
    GovernedModelValidator,
    authority_context,
    dump_governed_model_json,
    load_governed_model_json,
    require_explicit_authority,
    validate_governed_model,
)
from .....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ..errors import ClassificationError, EnvelopeVersionError
from ..schema_lineage import inner_envelope_classification_is_expected, inner_envelope_version_is_current
from .contract import Envelope, parameterized_envelope_type


def decode_governed_json[ModelT: BaseModel](
    model_type: type[ModelT],
    payload: bytes | str,
    *,
    authority: GovernedFactSource,
    defaults: GovernedDefaultsProvider | None = None,
    validator: GovernedModelValidator[ModelT] | None = None,
    recursive: bool = True,
    strict: bool | None = None,
    extra_context: Mapping[str, object] | None = None,
) -> ModelT:
    """Decode one bare JSON document structurally, then validate against ``authority``."""
    return load_governed_model_json(
        model_type,
        payload,
        authority=authority,
        defaults=defaults,
        validator=validator,
        recursive=recursive,
        strict=strict,
        extra_context=extra_context,
    )


def encode_governed_json[ModelT: BaseModel](
    document: ModelT,
    *,
    authority: GovernedFactSource,
    validate_before_encode: bool = False,
    validator: GovernedModelValidator[ModelT] | None = None,
    recursive: bool = True,
    by_alias: bool = False,
    exclude_none: bool = False,
    extra_context: Mapping[str, object] | None = None,
) -> bytes:
    """Serialize one bare document to UTF-8 JSON with ``authority`` in serialization context."""
    selected = require_explicit_authority(authority, subject=f"encode_governed_json({type(document).__name__})")
    ready = (
        validate_governed_model(document, authority=selected, validator=validator, recursive=recursive)
        if validate_before_encode
        else document
    )
    return dump_governed_model_json(
        ready,
        authority=selected,
        by_alias=by_alias,
        exclude_none=exclude_none,
        extra_context=extra_context,
    ).encode(UTF_8_ENCODING)


def decode_governed_envelope_payload[ModelT: BaseModel](
    payload: bytes,
    *,
    namespace: str,
    object_key: str,
    expected_classification: SensitivityClass,
    expected_schema_version: int,
    model_type: type[ModelT],
    authority: GovernedFactSource,
    validator: GovernedModelValidator[ModelT] | None = None,
    recursive: bool = True,
    extra_context: Mapping[str, object] | None = None,
    governed_validation: GovernedModelValidator[ModelT] | None = None,
) -> ModelT:
    """Decode an ``Envelope[ModelT]``, enforce metadata gates, and validate against ``authority``.

    ``expected_classification`` is the :class:`~cadrumo.core.classification.policies.SensitivityClass` the stored
    envelope must carry.

    ``governed_validation`` is the model's own governed validation, called in
    place of :func:`validate_governed_model` when the caller must run it with
    more than the authority, such as the registry memo of a batch read. It
    must perform every check ``validate_governed_model`` would; ``validator``
    and ``recursive`` are then not used.
    """
    selected = require_explicit_authority(
        authority,
        subject=f"decode_governed_envelope_payload({namespace}/{object_key})",
    )
    envelope_cls = parameterized_envelope_type(model_type)
    envelope = envelope_cls.model_validate_json(payload, context=authority_context(selected, extra=extra_context))
    if not inner_envelope_classification_is_expected(envelope.classification, expected_classification):
        raise ClassificationError(
            f"{namespace}/{object_key} has classification {envelope.classification}; "
            f"consumer expected {expected_classification}",
            context={
                "reason": "classification_mismatch",
                "expected_classification": expected_classification.value,
                "actual_classification": envelope.classification.value,
            },
        )
    if not inner_envelope_version_is_current(envelope.schema_version, expected_schema_version):
        raise EnvelopeVersionError(
            f"{namespace}/{object_key} is at version {envelope.schema_version}; "
            f"consumer supports up to {expected_schema_version}",
            context={
                "reason": "unsupported_envelope_version",
                "stored_schema_version": envelope.schema_version,
                "max_supported_version": expected_schema_version,
            },
        )
    decoded = envelope.payload
    if not isinstance(decoded, model_type):
        raise TypeError(f"{namespace}/{object_key} envelope payload has an unexpected type")
    if governed_validation is not None:
        validated = governed_validation(decoded, selected)
        return decoded if validated is None else validated
    return validate_governed_model(decoded, authority=selected, validator=validator, recursive=recursive)


def encode_governed_envelope_payload[ModelT: BaseModel](
    document: ModelT,
    *,
    classification: SensitivityClass,
    schema_version: int,
    authority: GovernedFactSource,
    written_at: datetime | None = None,
    validate_before_encode: bool = False,
    validator: GovernedModelValidator[ModelT] | None = None,
    recursive: bool = True,
    extra_context: Mapping[str, object] | None = None,
) -> bytes:
    """Wrap ``document`` in an :class:`Envelope` and serialize with ``authority`` in context.

    ``classification`` is the :class:`~cadrumo.core.classification.policies.SensitivityClass` the envelope records.
    """
    selected = require_explicit_authority(
        authority,
        subject=f"encode_governed_envelope_payload({type(document).__name__})",
    )
    ready = (
        validate_governed_model(document, authority=selected, validator=validator, recursive=recursive)
        if validate_before_encode
        else document
    )
    envelope_cls = parameterized_envelope_type(type(ready))
    envelope: Envelope[ModelT] = envelope_cls(
        schema_version=schema_version,
        written_at=now() if written_at is None else written_at,
        classification=classification,
        payload=ready,
    )
    return dump_governed_model_json(envelope, authority=selected, extra_context=extra_context).encode(UTF_8_ENCODING)


__all__ = [
    "decode_governed_envelope_payload",
    "decode_governed_json",
    "encode_governed_envelope_payload",
    "encode_governed_json",
]
