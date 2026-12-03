"""The ledger payment an acceptance machine is registered against, with the invoice it holds."""

from __future__ import annotations

import re
from dataclasses import dataclass

_HEX64 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class SeededAcquisition:
    """A payment, the purchase evidence attached to it, and the digest the store holds for that evidence.

    The fingerprint is the one ``actividad-asset acquisition-candidates`` serves for the
    payment, so the register's create check compares it with the stored evidence.
    """

    transaction_id: str
    evidence_id: str
    evidence_fingerprint: str

    def __post_init__(self) -> None:
        """Refuse a lineage that is not a ledger payment holding a registered invoice."""
        if _HEX64.fullmatch(self.transaction_id) is None:
            raise ValueError("the acquisition payment is not a ledger transaction identity")
        if not self.evidence_id.strip():
            raise ValueError("the acquisition payment holds no purchase evidence")
        if _HEX64.fullmatch(self.evidence_fingerprint) is None:
            raise ValueError("the purchase evidence fingerprint is not a content digest")

    def lineage(self) -> dict[str, str]:
        """The acquisition lineage a revision states for this payment."""
        return {
            "observed_transaction_id": self.transaction_id,
            "invoice_evidence_id": self.evidence_id,
            "evidence_fingerprint": self.evidence_fingerprint,
        }
