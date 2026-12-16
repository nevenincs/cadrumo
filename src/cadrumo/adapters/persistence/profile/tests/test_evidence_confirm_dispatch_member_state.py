"""A stated sale dispatch survives confirmation, encrypted storage and currentness."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from .....application.aggregation.invoice_filing_fingerprint import invoice_row_fingerprint
from .....application.invoices.catalogue_read_projection import CatalogueInvoiceSnapshot, InvoiceDocumentIndex
from .....application.ledger.confirmation_record_repository import confirmation_record_repository
from .....core.config import Settings
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from .....domain.invoices.errors import InvoiceValidationError
from .....domain.iva.schema import EUMemberState, InvoiceKind, require_eu_member_state
from ...storage.sql.secure_objects import SecureObjectRepository
from ..invoices import InvoiceCatalogueRepository
from .confirm_from_evidence_support import confirm_invoice_draft_from_evidence
from .invoice_confirmation_test_support import (
    BUCKET_ID,
    EVIDENCE_CORPUS,
    InvoiceAuthorityFixture,
    invoice_confirmation_kwargs,
    isolated_settings,
    make_svc,
    secure_objects,
)
from .invoice_confirmation_test_support import runtime_profile as runtime_profile
from .invoice_confirmation_test_support import seeded_filer_profile as seeded_filer_profile


def _pinned_operation() -> PinnedAuthorityOperation:
    """The leased authority operation this test runs under."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


pytestmark = [pytest.mark.unit, pytest.mark.hex_application]
__all__ = ["isolated_settings", "runtime_profile", "secure_objects", "seeded_filer_profile"]


@pytest.mark.parametrize("dispatch", [None, "ES", "DE"])
def test_dispatch_is_persisted_and_attributed_to_the_operator(
    dispatch: str | None,
    isolated_settings: Settings,
    secure_objects: SecureObjectRepository,
    tmp_path: Path,
    invoice_authority: InvoiceAuthorityFixture,
) -> None:
    source = tmp_path / "invoice.xml"
    source.write_bytes((EVIDENCE_CORPUS / "en16931_ubl_reverse_charge_invoice.xml").read_bytes())
    evidence = make_svc(isolated_settings, secure_objects).add(bucket_id=BUCKET_ID, source_path=source).record
    stated = None if dispatch is None else require_eu_member_state(dispatch, authority=invoice_authority.operation)
    ports = invoice_confirmation_kwargs(
        bucket_id=BUCKET_ID, authority=invoice_authority, operation=pinned_operation_for_tests()
    )
    result = confirm_invoice_draft_from_evidence(
        bucket_id=BUCKET_ID,
        kind=InvoiceKind.RECEIVED,
        counterparty_country="ES",
        evidence_id=evidence.evidence_id,
        dispatch_member_state=stated,
        settings=isolated_settings,
        **ports,
    )

    stored = (
        InvoiceCatalogueRepository(bucket_id=BUCKET_ID)
        .load(operation=pinned_operation_for_tests())
        .get(result.invoice.invoice_id)
    )
    assert stored is not None
    assert stored.dispatch_member_state == stated
    projection = CatalogueInvoiceSnapshot.from_invoice(
        stored,
        documents=InvoiceDocumentIndex.from_manifests(
            ports["invoice_confirmation_ports"].attachment_store.iter_manifests()
        ),
        authority=_pinned_operation(),
    )
    assert projection.dispatch_member_state == (None if stated is None else str(stated))
    assert result.confirmation_id is not None
    confirmation = confirmation_record_repository(BUCKET_ID, isolated_settings).get(result.confirmation_id)
    assert confirmation is not None
    assertions = [assertion for assertion in confirmation.assertions if assertion.field == "dispatch_member_state"]
    if stated is None:
        assert assertions == []
    else:
        assert len(assertions) == 1
        assert assertions[0].asserted_value == str(stated)
        assert assertions[0].prior_value is None
        assert assertions[0].prior_origin is None

    repeated = confirm_invoice_draft_from_evidence(
        bucket_id=BUCKET_ID,
        kind=InvoiceKind.RECEIVED,
        counterparty_country="ES",
        evidence_id=evidence.evidence_id,
        dispatch_member_state=stated,
        settings=isolated_settings,
        **ports,
    )
    assert repeated.created is False
    changed = require_eu_member_state("FR", authority=invoice_authority.operation)
    with pytest.raises(InvoiceValidationError) as refusal:
        confirm_invoice_draft_from_evidence(
            bucket_id=BUCKET_ID,
            kind=InvoiceKind.RECEIVED,
            counterparty_country="ES",
            evidence_id=evidence.evidence_id,
            dispatch_member_state=changed,
            settings=isolated_settings,
            **ports,
        )
    assert "dispatch_member_state" in str(refusal.value.context)
    after_refusal = (
        InvoiceCatalogueRepository(bucket_id=BUCKET_ID)
        .load(operation=pinned_operation_for_tests())
        .get(stored.invoice_id)
    )
    assert after_refusal is not None
    assert after_refusal.dispatch_member_state == stated
    changed_invoice = stored.model_copy(update={"dispatch_member_state": changed})
    assert invoice_row_fingerprint(stored, authority=pinned_operation_for_tests()) != invoice_row_fingerprint(
        changed_invoice, authority=pinned_operation_for_tests()
    )
    # Earlier stored fingerprints retain their historical field sets.
    for version in range(1, 6):
        assert invoice_row_fingerprint(
            stored, field_set_version=version, authority=pinned_operation_for_tests()
        ) == invoice_row_fingerprint(changed_invoice, field_set_version=version, authority=pinned_operation_for_tests())


def test_non_member_dispatch_refuses_before_invoice_persistence(
    isolated_settings: Settings,
    secure_objects: SecureObjectRepository,
    tmp_path: Path,
    invoice_authority: InvoiceAuthorityFixture,
) -> None:
    source = tmp_path / "invoice.xml"
    source.write_bytes((EVIDENCE_CORPUS / "en16931_ubl_reverse_charge_invoice.xml").read_bytes())
    evidence = make_svc(isolated_settings, secure_objects).add(bucket_id=BUCKET_ID, source_path=source).record
    with pytest.raises(InvoiceValidationError, match="dispatch_member_state"):
        confirm_invoice_draft_from_evidence(
            bucket_id=BUCKET_ID,
            kind=InvoiceKind.RECEIVED,
            counterparty_country="ES",
            evidence_id=evidence.evidence_id,
            dispatch_member_state=EUMemberState.from_registry("us"),
            settings=isolated_settings,
            **invoice_confirmation_kwargs(
                bucket_id=BUCKET_ID, authority=invoice_authority, operation=pinned_operation_for_tests()
            ),
        )
    assert len(InvoiceCatalogueRepository(bucket_id=BUCKET_ID).load(operation=pinned_operation_for_tests())) == 0
