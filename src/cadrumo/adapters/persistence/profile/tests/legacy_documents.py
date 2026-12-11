"""Write a profile store as it was kept before its records had their own rows."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel

from cadrumo.adapters.persistence.storage.envelope.contract import Envelope
from cadrumo.adapters.persistence.storage.secure_object_namespaces import SecureObjectNamespaceDefinition
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository

__all__ = ["store_legacy_document"]


def store_legacy_document(
    objects: SecureObjectRepository, definition: SecureObjectNamespaceDefinition, document: BaseModel, *, bucket_id: str
) -> None:
    """Store ``document`` as the one encrypted object its namespace held under the bucket id."""
    written_at = datetime.now(UTC)
    envelope = Envelope.for_payload_type(type(document))(
        schema_version=definition.schema_version,
        written_at=written_at,
        classification=definition.sensitivity,
        payload=document,
    )
    objects.save(
        namespace=definition.namespace,
        object_key=bucket_id,
        classification=definition.sensitivity,
        schema_version=definition.schema_version,
        written_at=written_at,
        payload=envelope.model_dump_json().encode("utf-8"),
    )
