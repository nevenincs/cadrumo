"""Encrypted persistence adapter for the ledger of AEAT register answers."""

from __future__ import annotations

from typing import ClassVar, override

from pydantic import BaseModel

from ....application.live.filed_register_ledger import (
    FILED_REGISTER_LEDGER_KEY,
    FiledRegisterLedger,
    FiledRegisterLedgerPort,
)
from ....core.classification.policies import SensitivityClass
from ..storage.envelope.secure_bound_repository import SecureBoundRepository
from ..storage.secure_object_namespaces import LIVE_FILED_REGISTER_LEDGER_NAMESPACE
from ..storage.sql.secure_objects import SecureObjectRepository


class _FiledRegisterLedgerRecords(SecureBoundRepository[FiledRegisterLedger]):
    """The one encrypted record a profile keeps its register ledger in."""

    namespace: ClassVar[str] = LIVE_FILED_REGISTER_LEDGER_NAMESPACE.namespace
    sensitivity: ClassVar[SensitivityClass] = LIVE_FILED_REGISTER_LEDGER_NAMESPACE.sensitivity
    schema_version: ClassVar[int] = LIVE_FILED_REGISTER_LEDGER_NAMESPACE.schema_version
    payload_type: ClassVar[type[BaseModel]] = FiledRegisterLedger

    @override
    def extract_identifier(self, payload: FiledRegisterLedger) -> str:
        del payload
        return FILED_REGISTER_LEDGER_KEY


class FiledRegisterLedgerRepository(FiledRegisterLedgerPort):
    """Keep one profile's register ledger in its encrypted secure-object store."""

    def __init__(self, *, bucket_id: str | None = None, objects: SecureObjectRepository | None = None) -> None:
        """Name the store of ``bucket_id``, or of the active profile when neither is given.

        The store is opened by the first read or write, so composing an
        operation that never reads the register opens nothing.
        """
        self._bucket_id = bucket_id
        self._objects = objects
        self._opened: _FiledRegisterLedgerRecords | None = None

    def _records(self) -> _FiledRegisterLedgerRecords:
        if self._opened is None:
            self._opened = _FiledRegisterLedgerRecords(bucket_id=self._bucket_id, objects=self._objects)
        return self._opened

    @override
    def load(self) -> FiledRegisterLedger:
        """Return the stored ledger, empty when the profile has none."""
        stored = self._records().load(FILED_REGISTER_LEDGER_KEY)
        return FiledRegisterLedger() if stored is None else stored

    @override
    def store(self, ledger: FiledRegisterLedger) -> None:
        """Replace the stored ledger."""
        self._records().save(ledger)


__all__ = ["FiledRegisterLedgerRepository"]
