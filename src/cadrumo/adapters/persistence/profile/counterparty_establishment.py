"""Encrypted profile adapter for counterparty-establishment facts.

Core types:
:class:`~cadrumo.core.classification.policies.SensitivityClass`.

The facts are stored through the profile's
:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar, override

from pydantic import BaseModel

from ....application.ledger.counterparty_establishment import ConfirmedCounterpartyFacts
from ....application.ledger.counterparty_establishment_ports import (
    CounterpartyEstablishmentPersistenceError,
    CounterpartyEstablishmentRepositoryProtocol,
)
from ....core.classification.policies import SensitivityClass
from ....core.config import Settings
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ..storage.envelope.governed_fact_codec import decode_governed_envelope_payload
from ..storage.envelope.secure_bound_repository import SecureBoundRepository
from ..storage.secure_object_namespaces import LEDGER_CONFIRMED_COUNTERPARTY_FACTS_NAMESPACE
from ..storage.sql.secure_objects import SecureObjectRepository


def _translate_storage[T](operation: str, action: Callable[[], T]) -> T:
    """Expose only the application persistence error at this boundary."""
    try:
        return action()
    except CounterpartyEstablishmentPersistenceError:
        raise
    except Exception as exc:
        raise CounterpartyEstablishmentPersistenceError(operation) from exc


class _CounterpartyRows(SecureBoundRepository[ConfirmedCounterpartyFacts]):
    """Envelope rows of the confirmed counterparty facts namespace.

    Only the row storage, key binding and identity check are used from here: a
    governed token cannot be decoded without an authority, so the public
    repository decodes through the governed envelope codec instead of this
    class's authority-free ``load``.
    """

    namespace: ClassVar[str] = LEDGER_CONFIRMED_COUNTERPARTY_FACTS_NAMESPACE.namespace
    sensitivity: ClassVar[SensitivityClass] = LEDGER_CONFIRMED_COUNTERPARTY_FACTS_NAMESPACE.sensitivity
    schema_version: ClassVar[int] = LEDGER_CONFIRMED_COUNTERPARTY_FACTS_NAMESPACE.schema_version
    payload_type: ClassVar[type[BaseModel]] = ConfirmedCounterpartyFacts

    @override
    def extract_identifier(self, payload: ConfirmedCounterpartyFacts) -> str:
        return payload.counterparty_key


class CounterpartyEstablishmentRepository(CounterpartyEstablishmentRepositoryProtocol):
    """Bind confirmed counterparty facts to the encrypted profile store."""

    def __init__(
        self,
        *,
        bucket_id: str | None = None,
        objects: SecureObjectRepository | None = None,
        settings: Settings | None = None,
    ) -> None:
        """Bind the repository to one secure-object store, as the envelope repositories do."""
        self._rows = _CounterpartyRows(bucket_id=bucket_id, objects=objects, settings=settings)

    @classmethod
    def payload_model(cls) -> type[ConfirmedCounterpartyFacts]:
        """Return the payload type wrapped by the repository."""
        return ConfirmedCounterpartyFacts

    def extract_identifier(self, payload: ConfirmedCounterpartyFacts) -> str:
        """Return the natural identifier a fact is filed under."""
        return payload.counterparty_key

    @override
    def load(self, identifier: str, *, operation: PinnedAuthorityOperation) -> ConfirmedCounterpartyFacts | None:
        """Load a fact under ``operation``'s pinned generation, translating secure-object failures."""
        return _translate_storage("load", lambda: self._decoded(identifier, operation))

    def _decoded(self, identifier: str, operation: PinnedAuthorityOperation) -> ConfirmedCounterpartyFacts | None:
        """Decode the stored row through the governed envelope codec, then check its filed identity."""
        record = self._rows.stored_record(identifier)
        if record is None:
            return None
        facts = decode_governed_envelope_payload(
            record.payload,
            namespace=_CounterpartyRows.namespace,
            object_key=identifier,
            expected_classification=_CounterpartyRows.sensitivity,
            expected_schema_version=_CounterpartyRows.schema_version,
            model_type=ConfirmedCounterpartyFacts,
            authority=operation,
        )
        return self._rows.payload_filed_under(facts, identifier)

    @override
    def save(self, payload: ConfirmedCounterpartyFacts) -> None:
        """Persist a fact while translating secure-object failures."""
        _translate_storage("save", lambda: self._rows.save(payload))

    @override
    def delete(self, identifier: str) -> bool:
        """Delete a fact while translating secure-object failures."""
        return _translate_storage("delete", lambda: self._rows.delete(identifier))


def build_counterparty_establishment_repository(
    *,
    bucket_id: str,
) -> CounterpartyEstablishmentRepositoryProtocol:
    """Bind the encrypted counterparty-facts store to one profile bucket."""
    return CounterpartyEstablishmentRepository(bucket_id=bucket_id)


__all__ = [
    "CounterpartyEstablishmentRepository",
    "build_counterparty_establishment_repository",
]
