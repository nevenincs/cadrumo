"""Valid payer-communication field values and create command shared by the M145 tests."""

from __future__ import annotations

from .....application.modelo.m145_communication_records import (
    M145CommunicationCreateCommand,
    M145CommunicationRecord,
    derive_m145_communication_record_id,
)
from ..m145_communication_records import build_m145_communication_records_ports

__all__ = ["communication_command", "store_unchecked_record", "valid_field_values"]


def valid_field_values(**overrides: str) -> dict[str, str]:
    values = {
        "perceptor.nif": "12345678Z",
        "perceptor.primer-apellido": "Garcia",
        "perceptor.segundo-apellido": "Lopez",
        "perceptor.nombre": "Ana",
        "perceptor.anio-nacimiento": "1981",
    }
    values.update(overrides)
    return values


def communication_command(*, field_values: dict[str, str] | None = None) -> M145CommunicationCreateCommand:
    return M145CommunicationCreateCommand(
        communication_year=2026,
        field_values=field_values if field_values is not None else valid_field_values(),
    )


def store_unchecked_record(created: M145CommunicationRecord, values: dict[str, str]) -> M145CommunicationRecord:
    """Persist ``created`` with ``values`` added, as a version that did not check amounts on entry stored it."""
    field_values = dict(sorted({**created.field_values, **values}.items()))
    stored = created.model_copy(
        update={
            "field_values": field_values,
            "communication_record_id": derive_m145_communication_record_id(
                bucket_id=created.bucket_id,
                communication_year=created.communication_year,
                period_token=created.period_token,
                revision_id=created.revision_id,
                field_values=field_values,
            ),
        }
    )
    ports = build_m145_communication_records_ports(bucket_id=created.bucket_id)
    ports.record_repository.save_with_secure_object_writes(stored, ())
    return stored
