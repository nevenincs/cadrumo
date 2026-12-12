"""The off-host evidence-consent audit ledger.

Persists one :class:`~domain.evidence_consent.record.EvidenceConsentLedgerEntry` per
off-host evidence dispatch that a consent token permitted, to encrypted
secure-object storage under
:data:`~adapters.persistence.storage.secure_object_namespaces.LLM_EVIDENCE_CONSENT_LEDGER_NAMESPACE`.
The entry is appended by :class:`~llm.LLMClient` at the same
choke point that HONOURS the token, before the cache read and before any
adapter exists, so a dispatch that cannot append refuses rather than
transmitting unrecorded. Completeness is therefore a property of the code path
rather than of a caller remembering to log.

**It records that a transmission was consented, never what was transmitted.**
The entry carries the evidence's SHA-256 content ADDRESS, the resolved provider
and model, the operator surface that took the acknowledgement, and the
timestamp -- never the document bytes, the prompt, or the response. That is the
same "the address, never the bytes" line
:class:`~llm.EvidenceConsentToken` already draws, and it is what keeps the audit
trail from becoming a second copy of the confidentiality problem it exists to
document.

**It also records a person's standing grants and their revocation.** A grant
entry names the lane, the task kind and the scope the person consented to; a
revocation entry withdraws one. Neither names a document or a movement. Grants
and dispatches share the ledger so that a withdrawal reads one history.

**It is deliberately not pruned.** Its three sibling LLM stores (cache, usage,
run-record) are swept by
:meth:`~llm.LLMClient._sweep_retention_stores` because they
are diagnostic and regenerable. This one is neither: a consent withdrawal reads
it to enumerate which artefacts depend on a cloud read, so an entry aged out of
existence would make that withdrawal silently incomplete.

See Also:
    :func:`~llm.cloud_evidence_read_permitted`
        The gate whose honoured decisions this ledger records.
    :class:`~llm.EvidenceConsentToken`
        The per-invocation carrier proving the gate ran; never persisted
        itself, its two fields are copied into the entry.
    :data:`~adapters.persistence.storage.secure_object_namespaces.LLM_EVIDENCE_CONSENT_LEDGER_NAMESPACE`
        Secure-object namespace used for the encrypted local store.
    :mod:`~domain.evidence_consent`
        Owns the entry's record shape and its natural key grammar, so a
        consumer inside the application layer can recover a stored row's key
        without importing this outbound adapter.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from uuid import uuid4

from ....core.external_constants import UTF_8_ENCODING
from ....core.hashing import canonical_json_bytes
from ....core.time.clock import now
from ....domain.evidence_consent.record import (
    EvidenceConsentGrantTerms,
    EvidenceConsentLedgerEntry,
    EvidenceConsentRecordKind,
    evidence_consent_grant_address,
    evidence_consent_ledger_entry_object_key,
)
from ...outbound.llm.errors import LLMConsentError
from ..storage.master_key.active_session import current_active_bucket_session
from ..storage.runtime_repository import secure_object_repository_for_active_bucket
from ..storage.secure_object_namespaces import LLM_EVIDENCE_CONSENT_LEDGER_NAMESPACE

__all__ = ["EvidenceConsentLedger"]

_NAMESPACE = LLM_EVIDENCE_CONSENT_LEDGER_NAMESPACE.namespace
_VERSION = LLM_EVIDENCE_CONSENT_LEDGER_NAMESPACE.schema_version
_SENSITIVITY = LLM_EVIDENCE_CONSENT_LEDGER_NAMESPACE.sensitivity


class EvidenceConsentLedger:
    """Append-and-read access to the off-host evidence-consent audit trail.

    :meth:`append` is called from the dispatch choke point and raises on ANY
    failure, so the caller's refusal is the only possible outcome of a failed
    write. That is the opposite of
    :meth:`~adapters.persistence.llm.run_records.LLMRunRecorder.record`'s
    best-effort posture, and deliberately: run-record losing a row costs a
    diagnostic, this losing a row costs the audit trail its completeness claim.
    """

    def __init__(
        self,
        *,
        before_save: Callable[[], None] | None = None,
        after_save: Callable[[bool], None] | None = None,
    ) -> None:
        """Optionally report exact write custody to a registered operation.

        The callbacks surround only the secure-object save, not token minting,
        model inference, or cache access. ``after_save(False)`` means the save
        raised and its committed extent is unknown; callers must retain that
        uncertainty in their effect record. Both hooks are required together.
        """
        if (before_save is None) != (after_save is None):
            raise ValueError("consent-ledger custody requires both save callbacks")
        self._before_save = before_save
        self._after_save = after_save

    def append_grant(
        self,
        *,
        provider: str,
        model: str,
        surface: str,
        grant: EvidenceConsentGrantTerms,
    ) -> EvidenceConsentLedgerEntry:
        """Record a person's grant of off-host reads of one task kind on one lane.

        Raises on any failure, as :meth:`append` does: a grant that is not
        recorded covers nothing, so the caller refuses rather than proceeding.
        """
        bucket_id = self._bound_bucket_id("grant")
        return self._save(
            EvidenceConsentLedgerEntry(
                entry_id=uuid4().hex,
                profile_bucket_id=bucket_id,
                evidence_content_address=evidence_consent_grant_address(
                    profile_bucket_id=bucket_id, provider=provider, model=model, grant=grant
                ),
                provider=provider,
                model=model,
                surface=surface,
                recorded_at=now(),
                record_kind=EvidenceConsentRecordKind.GRANT,
                grant=grant,
            )
        )

    def append_revocation(self, *, granted: EvidenceConsentLedgerEntry, surface: str) -> EvidenceConsentLedgerEntry:
        """Record that the person withdrew ``granted``; it covers no read from then on.

        Raises:
            LLMConsentError: ``granted`` is not a grant of the open profile, or
                the write fails. An unrecorded revocation leaves the grant in
                force, so the caller must not report it as withdrawn.
        """
        bucket_id = self._bound_bucket_id("revocation")
        grant = granted.grant
        if grant is None or granted.profile_bucket_id != bucket_id:
            msg = "Only a grant of the open profile can be revoked."
            raise LLMConsentError(msg)
        return self._save(
            EvidenceConsentLedgerEntry(
                entry_id=uuid4().hex,
                profile_bucket_id=bucket_id,
                evidence_content_address=granted.evidence_content_address,
                provider=granted.provider,
                model=granted.model,
                surface=surface,
                recorded_at=now(),
                record_kind=EvidenceConsentRecordKind.REVOCATION,
                revoked_grant_id=grant.grant_id,
            )
        )

    @staticmethod
    def _bound_bucket_id(record: str) -> str:
        session = current_active_bucket_session()
        if session is None:
            msg = f"Cannot record an off-host consent {record}: no profile bucket session is open."
            raise LLMConsentError(msg)
        return session.bucket_id

    def append(
        self,
        *,
        evidence_content_address: str,
        provider: str,
        model: str,
        surface: str,
    ) -> EvidenceConsentLedgerEntry:
        """Record one honoured off-host consent decision.

        Args:
            evidence_content_address: SHA-256 content address from the token.
            provider: Resolved off-host provider label.
            model: Resolved model identifier.
            surface: Operator surface that took the acknowledgement.

        Returns:
            The appended :class:`EvidenceConsentLedgerEntry`.

        Raises:
            LLMConsentError: When no bucket session is bound (nothing to record
                against) or the encrypted write fails. The caller MUST let this
                propagate: an unrecorded off-host dispatch is exactly what this
                ledger exists to make impossible.
        """
        session = current_active_bucket_session()
        if session is None:
            msg = (
                "Cannot record an off-host evidence-consent entry: no profile bucket session is open, "
                "so the consented dispatch would leave no audit trail."
            )
            raise LLMConsentError(msg)
        return self._save(
            EvidenceConsentLedgerEntry(
                entry_id=uuid4().hex,
                profile_bucket_id=session.bucket_id,
                evidence_content_address=evidence_content_address,
                provider=provider,
                model=model,
                surface=surface,
                recorded_at=now(),
            )
        )

    def _save(self, entry: EvidenceConsentLedgerEntry) -> EvidenceConsentLedgerEntry:
        """Write one entry, reporting custody around the save; any failure raises the consent refusal."""
        if self._before_save is not None:
            self._before_save()
        saved = False
        try:
            try:
                secure_object_repository_for_active_bucket().save(
                    namespace=_NAMESPACE,
                    object_key=evidence_consent_ledger_entry_object_key(entry),
                    classification=_SENSITIVITY,
                    schema_version=_VERSION,
                    written_at=entry.recorded_at,
                    payload=canonical_json_bytes({"entry": entry.model_dump(mode="json")}),
                )
            except Exception as exc:  # any storage failure must refuse the dispatch, never degrade it
                msg = (
                    "Failed to record the off-host evidence-consent entry; the dispatch is refused rather "
                    "than transmitted without an audit trail."
                )
                raise LLMConsentError(msg) from exc
            saved = True
        finally:
            if self._after_save is not None:
                self._after_save(saved)
        return entry

    def load_entries(self) -> tuple[EvidenceConsentLedgerEntry, ...]:
        """Load every consent entry for the active profile, oldest first.

        Returns:
            The profile's consent history, the enumeration a withdrawal reads.
        """
        entries = [
            _decoded_entry(stored.payload)
            for stored in secure_object_repository_for_active_bucket().list_records(
                _NAMESPACE,
                expected_class=_SENSITIVITY,
                max_supported_version=_VERSION,
            )
        ]
        return tuple(sorted(entries, key=lambda entry: (entry.recorded_at, entry.entry_id)))

    def page(self, *, before_row_id: int | None, limit: int) -> tuple[tuple[int, EvidenceConsentLedgerEntry], ...]:
        """Return at most ``limit`` entries stored before ``before_row_id``, newest stored first, with their row ids.

        Each entry is its own stored object, so only the rows returned are read.
        """
        return tuple(
            (row_id, _decoded_entry(stored.payload))
            for row_id, stored in secure_object_repository_for_active_bucket().page_records(
                _NAMESPACE,
                before_row_id=before_row_id,
                limit=limit,
                expected_class=_SENSITIVITY,
                max_supported_version=_VERSION,
            )
        )


def _decoded_entry(payload: bytes) -> EvidenceConsentLedgerEntry:
    # ``model_validate_json`` rather than ``model_validate``: the model is
    # strict, so a round-tripped ISO timestamp is a `str` the object form
    # rejects but the JSON form parses.
    return EvidenceConsentLedgerEntry.model_validate_json(
        json.dumps(json.loads(payload.decode(UTF_8_ENCODING))["entry"]),
    )
