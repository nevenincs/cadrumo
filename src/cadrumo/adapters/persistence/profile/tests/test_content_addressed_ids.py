"""Content-addressed ``evidence_id`` / ``invoice_id`` determinism.

Real-behaviour proofs that both surrogate keys were replaced by a content
digest over their identifying fields, mirroring ``derive_transaction_id``:

* the minted id equals the pure ``derive_*_id`` digest of the record's own
  fields (content-addressed, not a random surrogate);
* the record round-trips through the real encrypted ``SecureObjectRepository``
  with the content id surviving a fresh-repository reload;
* the id is content-derived, not a constant — a record differing in one
  identifying field derives a different id (the anti-tautology leg);
* the id is deterministic under a frozen clock, and the same document stated as
  the same invoice is the evidence already held: a re-add returns that record,
  while a re-add stating another fact for that invoice is refused.

No mocks: every case drives the real ``add`` service against a real bucket
runtime.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.evidence import derive_purchase_invoice_evidence_id
from cadrumo.application.ledger.evidence_errors import PurchaseInvoiceEvidenceInputError
from cadrumo.application.ledger.preconditions import LedgerPreconditionCondition
from cadrumo.application.operator_actions.models import PreconditionVerdict
from cadrumo.core.config import Settings
from cadrumo.core.time.clock import frozen_clock

from .evidence_test_support import (
    BUCKET_ID,
    isolated_settings,
    make_svc,
    pdf_file,
    secure_objects,
)
from .evidence_test_support import runtime_profile as runtime_profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]
__all__ = ["isolated_settings", "pdf_file", "runtime_profile", "secure_objects"]

_INSTANT = datetime(2026, 4, 14, 9, 30, 0, tzinfo=UTC)


class TestEvidenceIdContentAddressed:
    def test_evidence_id_equals_content_digest_and_roundtrips(
        self,
        isolated_settings: Settings,
        secure_objects: SecureObjectRepository,
        pdf_file: Path,
    ) -> None:
        svc = make_svc(isolated_settings, secure_objects)
        # Every document stamp comes from one frozen instant, exactly as replay
        # freezes the whole run; the bucket session still expires on real time.
        with frozen_clock(_INSTANT):
            record = svc.add(
                bucket_id=BUCKET_ID,
                source_path=pdf_file,
                supplier="Acme S.L.",
                invoice_number="INV-001",
                invoice_date="2026-01-15",
                taxable_base=Decimal("100.00"),
                iva_rate=Decimal("0.21"),
                iva_amount=Decimal("21.00"),
                notes="office supplies",
            ).record

            # The minted id is the content digest of the record's own fields.
            assert record.evidence_id == derive_purchase_invoice_evidence_id(
                bucket_id=record.bucket_id,
                source_sha256=record.source_sha256,
                media_kind=record.media_kind,
                supplier=record.supplier,
                invoice_number=record.invoice_number,
                invoice_date=record.invoice_date,
                taxable_base=record.taxable_base,
                iva_rate=record.iva_rate,
                iva_amount=record.iva_amount,
                notes=record.notes,
                created_at=record.created_at,
                disambiguator=0,
            )

            # The content id survives a fresh-repository reload with strict equality.
            reloaded = make_svc(isolated_settings, secure_objects).view(
                bucket_id=BUCKET_ID,
                evidence_id=record.evidence_id,
            )
        assert reloaded == record

    def test_evidence_id_is_content_derived_not_constant(
        self,
        isolated_settings: Settings,
        secure_objects: SecureObjectRepository,
        pdf_file: Path,
    ) -> None:
        svc = make_svc(isolated_settings, secure_objects)
        first = svc.add(bucket_id=BUCKET_ID, source_path=pdf_file, invoice_number="INV-A").record
        second = svc.add(bucket_id=BUCKET_ID, source_path=pdf_file, invoice_number="INV-B").record
        # A record differing only in invoice_number derives a different id, so
        # the id is bound to content rather than being a constant.
        assert first.evidence_id != second.evidence_id

    def test_evidence_same_document_and_number_is_held_once_under_frozen_clock(
        self,
        isolated_settings: Settings,
        secure_objects: SecureObjectRepository,
        pdf_file: Path,
    ) -> None:
        svc = make_svc(isolated_settings, secure_objects)
        with frozen_clock(_INSTANT):
            first = svc.add(bucket_id=BUCKET_ID, source_path=pdf_file, invoice_number="DUP")
            again = svc.add(bucket_id=BUCKET_ID, source_path=pdf_file, invoice_number="dup")
            # The same bytes stated as the same invoice (number compared in canonical
            # form) are the evidence already held: the re-add returns that record and
            # records no event, even at one frozen instant where the digests coincide.
            assert again.record == first.record
            assert again.bucket_event_ids == ()
            persisted_ids = [r.evidence_id for r in svc.list_all(bucket_id=BUCKET_ID)]
        assert persisted_ids == [first.record.evidence_id]

    def test_evidence_same_document_and_number_stating_another_fact_is_refused(
        self,
        isolated_settings: Settings,
        secure_objects: SecureObjectRepository,
        pdf_file: Path,
    ) -> None:
        svc = make_svc(isolated_settings, secure_objects)
        with frozen_clock(_INSTANT):
            first = svc.add(bucket_id=BUCKET_ID, source_path=pdf_file, invoice_number="DUP", supplier="Acme S.L.")
            with pytest.raises(PurchaseInvoiceEvidenceInputError) as refused:
                svc.add(bucket_id=BUCKET_ID, source_path=pdf_file, invoice_number="DUP", supplier="Other S.L.")
            persisted_ids = [r.evidence_id for r in svc.list_all(bucket_id=BUCKET_ID)]
        verdict = refused.value.terminal_precondition_verdict
        assert isinstance(verdict, PreconditionVerdict)
        assert verdict.failed_condition_id == LedgerPreconditionCondition.EVIDENCE_NOT_ALREADY_HELD
        # The conflicting statement is neither stored beside nor over the held evidence.
        assert persisted_ids == [first.record.evidence_id]

    def test_evidence_id_roundtrip_antitautology(
        self,
        isolated_settings: Settings,
        secure_objects: SecureObjectRepository,
        pdf_file: Path,
    ) -> None:
        """Prove the evidence roundtrip is not tautological (parity with the invoice class).

        Save a record, tamper the persisted payload on disk (re-save a mutated
        record through the real encrypted repository), reload through the service,
        and assert the reload surfaces the tampered content as strict inequality —
        so a broken save/load path could not pass this test.
        """
        from cadrumo.adapters.persistence.profile.purchase_invoice_evidence import LedgerEvidenceRepositoryAdapter

        svc = make_svc(isolated_settings, secure_objects)
        original = svc.add(
            bucket_id=BUCKET_ID,
            source_path=pdf_file,
            supplier="Acme S.L.",
            invoice_number="ANTITAUT",
            notes="original notes",
        ).record

        repository = LedgerEvidenceRepositoryAdapter(objects=secure_objects)
        assert repository.get(bucket_id=BUCKET_ID, evidence_id=original.evidence_id) == original
        tampered = original.model_copy(update={"supplier": "Tampered SL", "notes": "TAMPERED"})
        repository.commit_if_revision(
            bucket_id=BUCKET_ID,
            replaced=(tampered,),
            expected_revision_id=repository.mutation_revision(bucket_id=BUCKET_ID),
            extra_writes=(),
        )

        reloaded = make_svc(isolated_settings, secure_objects).view(
            bucket_id=BUCKET_ID,
            evidence_id=original.evidence_id,
        )
        assert reloaded != original
        assert reloaded.supplier == "Tampered SL"
        assert original.supplier == "Acme S.L."
