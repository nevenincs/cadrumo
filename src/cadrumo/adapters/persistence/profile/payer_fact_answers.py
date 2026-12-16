"""Encrypted custody of the payer-fact answers the invoice ledger gives one profile.

One object per profile, under the profile's key like the invoices it is
computed from, holds :class:`~cadrumo.application.overview.payer_fact_answers.StoredPayerFactAnswers`.
Nothing derived from an invoice is stored outside the encrypted payload.

The object is read and written through the profile's
:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Final

from ....application.overview.payer_fact_answers import PayerFactAnswer, StoredPayerFactAnswers
from ....core.secure_object_write import SecureObjectWrite
from ....domain.invoices.errors import InvoicePersistenceError
from ..storage.secure_object_namespaces import PAYER_FACT_ANSWERS_NAMESPACE

if TYPE_CHECKING:
    from ..storage.sql.secure_objects import SecureObjectRepository

_NAMESPACE: Final = PAYER_FACT_ANSWERS_NAMESPACE.namespace
_FORMAT: Final = 1


def payer_fact_answers_object_key(bucket_id: str) -> str:
    """Return the storage key of one profile's answers."""
    return f"payer-fact-answers:{bucket_id}"


def _malformed() -> InvoicePersistenceError:
    return InvoicePersistenceError("stored payer fact answers cannot be read")


def _encode(bucket_id: str, answers: StoredPayerFactAnswers) -> bytes:
    return json.dumps(
        {
            "format": _FORMAT,
            "bucket_id": bucket_id,
            "logical_generation": answers.logical_generation,
            "profile_digest": answers.profile_digest,
            "invoice_revision": answers.invoice_revision,
            "years": {
                str(year): {
                    token: [
                        None if answer.record_count is None else str(answer.record_count),
                        answer.diagnosed,
                        answer.observed,
                        answer.profile_refused,
                    ]
                    for token, answer in sorted(facts.items())
                }
                for year, facts in sorted(answers.years.items())
            },
        },
        separators=(",", ":"),
    ).encode("utf-8")


def _decode_answer(raw: object) -> PayerFactAnswer:
    if not isinstance(raw, list) or len(raw) != 4:
        raise _malformed()
    count, diagnosed, observed, refused = raw
    if not (isinstance(diagnosed, bool) and isinstance(observed, bool) and isinstance(refused, bool)):
        raise _malformed()
    if count is not None and not isinstance(count, str):
        raise _malformed()
    try:
        record_count = None if count is None else Decimal(count)
    except InvalidOperation as exc:
        raise _malformed() from exc
    return PayerFactAnswer(record_count=record_count, diagnosed=diagnosed, observed=observed, profile_refused=refused)


def _decode(payload: bytes, *, bucket_id: str) -> StoredPayerFactAnswers | None:
    """Return the stored answers, or ``None`` for a format this version does not write."""
    try:
        document = json.loads(payload)
    except ValueError as exc:
        raise _malformed() from exc
    if not isinstance(document, dict):
        raise _malformed()
    if document.get("format") != _FORMAT:
        return None
    generation, digest, revision, years = (
        document.get("logical_generation"),
        document.get("profile_digest"),
        document.get("invoice_revision"),
        document.get("years"),
    )
    if (
        document.get("bucket_id") != bucket_id
        or not isinstance(generation, str)
        or not isinstance(digest, str)
        or not isinstance(revision, str)
        or not isinstance(years, dict)
    ):
        raise _malformed()
    decoded: dict[int, dict[str, PayerFactAnswer]] = {}
    for year, facts in years.items():
        if not (isinstance(year, str) and year.isdigit() and isinstance(facts, dict)):
            raise _malformed()
        decoded[int(year)] = {str(token): _decode_answer(raw) for token, raw in facts.items()}
    return StoredPayerFactAnswers(
        logical_generation=generation, profile_digest=digest, invoice_revision=revision, years=decoded
    )


def _refuse_legacy(_object_keys: tuple[str, ...]) -> None:
    raise _malformed()


class PayerFactAnswerRepository:
    """Read and replace one profile's encrypted payer-fact answers."""

    def __init__(self, objects: SecureObjectRepository, bucket_id: str) -> None:
        """Bind to ``bucket_id``'s answers in ``objects``."""
        self._objects = objects
        self._bucket_id = bucket_id

    def read(self) -> StoredPayerFactAnswers | None:
        """Return the stored answers, or ``None`` when none are stored in this version's format."""
        records = self._objects.load_many_current(
            _NAMESPACE,
            (payer_fact_answers_object_key(self._bucket_id),),
            expected_class=PAYER_FACT_ANSWERS_NAMESPACE.sensitivity,
            current_version=PAYER_FACT_ANSWERS_NAMESPACE.schema_version,
            refuse_legacy=_refuse_legacy,
        )
        for record in records:
            return _decode(record.payload, bucket_id=self._bucket_id)
        return None

    def store(self, answers: StoredPayerFactAnswers) -> None:
        """Replace the stored answers with ``answers``, in one transaction."""
        self._objects.apply_batch(
            (
                SecureObjectWrite(
                    namespace=_NAMESPACE,
                    object_key=payer_fact_answers_object_key(self._bucket_id),
                    classification=PAYER_FACT_ANSWERS_NAMESPACE.sensitivity,
                    schema_version=PAYER_FACT_ANSWERS_NAMESPACE.schema_version,
                    written_at=datetime.now(UTC),
                    payload=_encode(self._bucket_id, answers),
                ),
            )
        )


__all__ = ["PayerFactAnswerRepository", "payer_fact_answers_object_key"]
