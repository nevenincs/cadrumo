"""The retencion invariant must still hold on the way back off disk.

The rich :class:`Invoice` gained a consistency validator tying its two retencion
fields to each other and to the base they withhold from. A validator is only
worth what it enforces at the boundaries a record actually crosses, and the one
that matters here is persistence: an invoice reaches the retencion routing after
a save and a load, not straight from construction.

The sibling ``test_secure_storage_roundtrip`` already persists both retencion
fields at non-default values and reads them back, so the plain roundtrip is
covered and is not repeated. What nothing covered is the invariant itself
surviving the round trip. That gap is not cosmetic: if a stored invoice could
load carrying a ``retention_rate`` with no ``retention_amount``, the routing
step would read the missing amount as "this invoice declares no retencion" and
exclude the liability -- a real withholding dropped from Modelo 111, arriving
through a state the validator claims cannot exist.

Two directions are pinned, because the invariant has two halves and they fail
differently:

* a dropped ``retention_amount`` beside a surviving rate must REFUSE the load,
  since a rate alone declares no withheld figure and inferring one would
  manufacture the number the document never stated;
* a retencion mutated ABOVE the base must refuse too -- RIRPF art. 95.1
  withholds "sobre los ingresos integros satisfechos", so a figure exceeding
  the base imponible is not a rounding artefact but a corrupted record.

Each carries a positive control: the same bytes re-persisted unmodified load
back equal, so a refusal caused by the mutation procedure rather than by the
mutation itself could not be mistaken for the property under test.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository, invoice_object_key
from cadrumo.adapters.persistence.storage.secure_object_namespaces import INVOICE_CATALOGUE_NAMESPACE
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource
from cadrumo.domain.calculations.registry.iva_category_catalogue import require_iva_category
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.invoices.catalogue import InvoiceCatalogue
from cadrumo.domain.invoices.enums import InvoiceClass, PaymentStatus, iva_rate_percentage, resolve_iva_rate_token
from cadrumo.domain.invoices.errors import InvoiceValidationError
from cadrumo.domain.invoices.models import Invoice, InvoiceLine
from cadrumo.domain.iva.schema import InvoiceKind

FILING_YEAR = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("governed_fact_scope")]

# The persistence contract is read from its canonical owners, not restated. A
# literal copy here would keep passing after the real namespace, row key, or
# schema version moved, which would leave these proofs mutating bytes nothing
# reads. Each invoice is stored as its own row, keyed by
# :func:`invoice_object_key`.
_INVOICE_NAMESPACE = INVOICE_CATALOGUE_NAMESPACE.namespace
_INVOICE_CATALOGUE_VERSION = INVOICE_CATALOGUE_NAMESPACE.schema_version

_BASE = Decimal("1000.00")
_RETENCION = Decimal("150.00")
_RETENCION_RATE = Decimal("0.15")


def _retention_invoice(authority: GovernedFactSource) -> Invoice:
    """A received professional invoice declaring both retencion fields."""
    rate_date = date(FILING_YEAR, 1, 1)
    issued_at = date(FILING_YEAR, 3, 15)
    with bundled_indexed_authority().operation() as operation:
        rate_token = resolve_iva_rate_token("RATE_21", rate_date, authority=operation)
        rate = iva_rate_percentage(rate_token, rate_date, authority=authority)
        assert rate is not None
        line = InvoiceLine(
            description="Servicios profesionales",
            quantity=Decimal("1"),
            unit_price=_BASE,
            subtotal=_BASE,
            iva_rate=rate_token,
            iva_amount=_BASE * rate,
        )
        return Invoice.model_validate(
            {
                "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
                "kind": InvoiceKind.RECEIVED,
                "invoice_number": "F-PROV-901",
                "issued_at": issued_at,
                "counterparty_name": "Asesoria Profesional Martinez SL",
                "counterparty_tax_id": "B00015016",
                "counterparty_country": "ES",
                "iva_category": require_iva_category(
                    "domestic_general",
                    effective_date=issued_at,
                    authority=operation,
                ),
                "lines": (line,),
                "base_total": _BASE,
                "iva_total": _BASE * rate,
                "grand_total": _BASE + _BASE * rate,
                "retention_rate": _RETENCION_RATE,
                "retention_amount": _RETENCION,
                "currency": "EUR",
                "payment_status": PaymentStatus.PAID,
            },
        )


def _persist_and_mutate(
    tmp_path: Path,
    mutate,
    *,
    names: tuple[str, ...],
    authority: GovernedFactSource,
    operation: PinnedAuthorityOperation,
) -> None:
    """Persist the fixture, prove the untouched bytes reload, then apply *mutate*.

    The control runs inside the same profile as the mutation, so the two share
    every condition except the edit under test.

    ``names`` is what makes the refusal discriminating rather than merely
    present. Asserting only that some ``InvoiceValidationError`` fired would stay green
    if the retencion contract were deleted and the mutated payload happened to
    trip an unrelated invoice validator -- the grand-total identity or a
    line-tolerance check -- while the invariant these tests exist for was gone.
    Every name is a FIELD IDENTIFIER the failing invariant is about, never a
    sentence from it: identifiers are structure and survive rewording, and no
    unrelated invoice validator names ``retention_amount``.
    """
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        invoice = _retention_invoice(authority=authority)
        InvoiceCatalogueRepository().save(InvoiceCatalogue(invoices={invoice.invoice_id: invoice}), operation=operation)

        record = profile.repository.load(
            _INVOICE_NAMESPACE,
            invoice_object_key(invoice.invoice_id),
            expected_class=INVOICE_CATALOGUE_NAMESPACE.sensitivity,
            max_supported_version=_INVOICE_CATALOGUE_VERSION,
        )
        assert record is not None

        # Positive control: the stored bytes load back to the same record.
        loaded = InvoiceCatalogueRepository().load(operation=operation)
        assert loaded is not None
        assert loaded.invoices[invoice.invoice_id] == invoice

        envelope = json.loads(record.payload.decode("utf-8"))
        stored = envelope["payload"]
        assert stored["retention_amount"] == str(_RETENCION), (
            "the fixture must serialise retention_amount for these proofs to mean anything"
        )
        assert stored["retention_rate"] == str(_RETENCION_RATE)
        mutate(stored)
        profile.repository.save(
            namespace=_INVOICE_NAMESPACE,
            object_key=invoice_object_key(invoice.invoice_id),
            classification=record.classification,
            schema_version=record.schema_version,
            written_at=record.written_at,
            payload=json.dumps(envelope).encode("utf-8"),
        )

        with pytest.raises(InvoiceValidationError) as exc_info:
            InvoiceCatalogueRepository().load(operation=operation)

    decode_failure = exc_info.value.__cause__
    assert isinstance(decode_failure, ValidationError), "the refusal must carry the decode failure it names"
    errors = decode_failure.errors()
    assert len(errors) == 1, f"expected one refusal, got {[error['type'] for error in errors]}"
    assert exc_info.value.context is not None
    assert exc_info.value.context.get("invoice_id"), "the load refusal must name the stored invoice"
    raised = str(exc_info.value)
    for name in names:
        assert name in raised, f"the refusal must name {name!r}; a different invariant fired: {raised!r}"


def test_a_stored_rate_without_its_amount_refuses_on_load(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    """A rate alone declares no withheld figure, on disk as in memory.

    Were this to load, the routing step would read the absent amount as "no
    retencion declared" and drop a real liability out of Modelo 111 -- through
    a record shape the validator asserts is impossible.

    Both retencion fields are named in the expected refusal because this
    invariant is precisely about their pairing; a refusal naming neither would
    be some other validator catching the mutation incidentally.
    """

    def _drop_amount(stored: dict[str, object]) -> None:
        del stored["retention_amount"]

    _persist_and_mutate(
        tmp_path, _drop_amount, names=("retention_rate", "retention_amount"), authority=operation, operation=operation
    )


def test_a_stored_retencion_above_its_base_refuses_on_load(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    """The base imponible bounds the withholding after persistence too.

    RIRPF art. 95.1 withholds on the ingresos integros, so a stored figure
    exceeding the base is a corrupted record rather than a rounding artefact.

    The expected refusal is the base bound specifically, and the stored rate is
    removed alongside the inflated amount to make that exclusive by
    construction. Two clauses of this contract mention both ``retention_amount``
    and ``base_total`` -- the bound, and the rate-agreement check that follows
    it -- so an inflated amount sitting beside its rate would be rejected by
    either, and naming those two fields could not say which. The rate-agreement
    clause applies only when a rate is present, so deleting the rate leaves the
    bound as the only clause able to answer.

    Exclusivity by inapplicability rather than by clause ORDER is the deliberate
    choice. Ordering would be true today and silently worthless after a reorder,
    which is the same shape of argument-that-outlives-its-reason this module's
    own history has already been caught on once. As written, deleting the bound
    makes this test red rather than letting a neighbouring clause answer for it.
    """

    def _inflate_amount(stored: dict[str, object]) -> None:
        stored["retention_amount"] = str(_BASE + Decimal("0.01"))
        del stored["retention_rate"]

    _persist_and_mutate(
        tmp_path, _inflate_amount, names=("retention_amount", "base_total"), authority=operation, operation=operation
    )
