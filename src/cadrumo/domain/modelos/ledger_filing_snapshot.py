"""Immutable ledger snapshot backing a modelo filing revision.

A modelo calculation revision that reaches a verified or filed state carries a
content-addressed snapshot of the ledger state it was computed from: a
fingerprint over each contributing transaction's tax-relevant facts plus an
aggregate snapshot fingerprint. This is the audit + staleness layer that sits
on top of the write-time blocking guard.

This module holds the pure records and the pure fingerprint diff. The
Transaction-aware capture (which reads the live catalogue to produce row
fingerprints) lives in the application aggregation layer so the domain stays
free of the ledger-read dependency, per the hexagonal boundary.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, Field, NonNegativeInt, field_validator

from ...core.casilla_id import CasillaId
from ...core.country_code import CountryCodeAlpha2
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.hashing import sha256_hex
from ...core.identity.hex_ids import SnapshotId
from ...core.identity.transaction_ids import TransactionId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.parsing.codes import IsoCurrencyCode
from ...core.time.utc import UtcInstant
from ...core.unit_proportion import UnitProportion
from ..calculations.registry.form_codes import require_form_width_for
from ..calculations.registry.governed_fact_boundary import (
    load_governed_model,
    require_explicit_authority,
    validate_governed_model,
)
from ..calculations.registry.governed_fact_scope import GovernedFactSource
from ..calculations.registry.ids import LegalRefId, SourceRefId


class LedgerRowFingerprint(BaseModel):
    """Content fingerprint of one contributing ledger transaction.

    Attributes:
        transaction_id: The contributor's stable ledger transaction id.
        fingerprint: SHA-256 hex over the transaction's tax-relevant facts
            (the fields that can move a casilla), computed by the application
            capture helper.
    """

    model_config = STRICT_FROZEN_CONFIG

    transaction_id: TransactionId
    fingerprint: SnapshotId


class LedgerFilingSnapshot(BaseModel):
    """Immutable snapshot of the ledger state behind one filing revision.

    Empty ``rows`` is valid and expected for a non-ledger modelo (no
    contributing transactions); its ``snapshot_fingerprint`` is the digest of
    the empty contributor set, so every modelo carries a uniform, comparable
    snapshot regardless of whether it is ledger-fed.

    Attributes:
        rows: Per-contributor fingerprints, sorted by transaction id.
        snapshot_fingerprint: SHA-256 hex over the sorted ``(id, fingerprint)``
            pairs; the content address of the whole ledger state.
        captured_at: UTC timestamp the snapshot was taken.
        fingerprint_field_set_version: Which set of tax facts the stored
            fingerprints cover. A stored hash is only comparable against a
            hash recomputed over the SAME fields, so this records which set
            was in force when the snapshot was sealed. It defaults to ``1``
            so a snapshot written before the field set was versioned reads
            back as what it is, rather than being silently reinterpreted
            under a wider set and reported stale.
    """

    model_config = STRICT_FROZEN_CONFIG

    rows: tuple[LedgerRowFingerprint, ...] = ()
    snapshot_fingerprint: SnapshotId
    captured_at: UtcInstant
    fingerprint_field_set_version: int = 1


class FiledRegisterState(StrEnum):
    """How a sealed revision's recorded state of one store compares with that store now.

    The store is the asset register or, for the invoices a revision read, the invoice
    catalogue and the movements paying those invoices.

    ``UNAVAILABLE`` means the comparison could not run, which proves neither drift
    nor currency.
    """

    CURRENT = "current"
    CHANGED = "changed"
    UNAVAILABLE = "unavailable"


class LedgerFilingStalenessVerdict(BaseModel):
    """Drift between a filed snapshot and the current ledger, asset-register and invoice state.

    Attributes:
        is_stale: True when any contributor changed or was removed, the asset
            register no longer yields what the revision recorded, or an invoice
            the revision read moved.
        changed: Contributor ids whose live fingerprint differs from the snapshot.
        removed: Contributor ids absent from the live catalogue.
        unchanged: Contributor ids whose live fingerprint matches the snapshot.
        covers_current_fact_set: Whether the compared fingerprints span every
            tax fact this build knows can move a casilla. False means the
            comparison was sound but NARROWER than today's: the snapshot was
            sealed under an older field set and was compared under that set,
            so ``unchanged`` means "unchanged in the facts that were being
            watched", not "unchanged in every fact". Deliberately separate
            from ``is_stale`` and non-blocking -- a narrow comparison is not
            evidence of drift, and reporting it as drift would restate every
            historical filing at once.
        register_state: The asset-register comparison, read as a state: the
            sealed revision itself never changes.
        register_change_count: Claims, schedules and bajas that differ between
            the revision's record and the register now.
        invoice_state: The comparison of the invoices the revision read, and the
            movements paying them, with the revision's invoice fingerprint.
        invoice_change_count: Invoices that changed, left the revision's scope
            or entered it.
    """

    model_config = STRICT_FROZEN_CONFIG

    is_stale: bool
    changed: tuple[TransactionId, ...] = ()
    removed: tuple[TransactionId, ...] = ()
    unchanged: tuple[TransactionId, ...] = ()
    covers_current_fact_set: bool = True
    register_state: FiledRegisterState = FiledRegisterState.CURRENT
    register_change_count: NonNegativeInt = 0
    invoice_state: FiledRegisterState = FiledRegisterState.CURRENT
    invoice_change_count: NonNegativeInt = 0


def snapshot_fingerprint(rows: tuple[LedgerRowFingerprint, ...]) -> SnapshotId:
    """Return the aggregate content address over sorted contributor fingerprints."""
    canonical = "\n".join(f"{row.transaction_id}={row.fingerprint}" for row in _sorted_rows(rows))
    return sha256_hex(canonical.encode("utf-8"))


def _sorted_rows(rows: tuple[LedgerRowFingerprint, ...]) -> tuple[LedgerRowFingerprint, ...]:
    return tuple(sorted(rows, key=lambda row: row.transaction_id))


def diff_ledger_fingerprints(
    snapshot: LedgerFilingSnapshot,
    current_fingerprints: Mapping[TransactionId, SnapshotId],
) -> LedgerFilingStalenessVerdict:
    """Compare a filed snapshot against live per-contributor fingerprints.

    ``current_fingerprints`` maps each contributor's transaction id to its
    freshly-recomputed fingerprint (a contributor missing from the mapping is
    treated as removed). Pure: no ledger read happens here.

    Returns:
        The computed :class:`LedgerFilingStalenessVerdict` detail.
    """
    changed: list[str] = []
    removed: list[str] = []
    unchanged: list[str] = []
    for row in snapshot.rows:
        live = current_fingerprints.get(row.transaction_id)
        if live is None:
            removed.append(row.transaction_id)
        elif live != row.fingerprint:
            changed.append(row.transaction_id)
        else:
            unchanged.append(row.transaction_id)
    return LedgerFilingStalenessVerdict(
        is_stale=bool(changed or removed),
        changed=tuple(sorted(changed)),
        removed=tuple(sorted(removed)),
        unchanged=tuple(sorted(unchanged)),
    )


class LedgerEvidenceRow(BaseModel):
    """Typed evidence projection of one contributing ledger transaction.

    Where :class:`LedgerRowFingerprint` records only the content hash (for
    staleness detection), this record carries the tax-relevant facts themselves,
    plus regulatory grounding and evidence references, so the fact basis can be
    reconstituted from the revision and rendered into a filing artefact.
    ``fingerprint`` binds this row to the matching
    :class:`LedgerRowFingerprint`, so an evidence/fingerprint mismatch is
    detectable.

    The field set deliberately mirrors the fingerprint's rather than the
    transaction's, so evidence and staleness always describe the same facts.
    The two therefore move together, and they did: ``recargo_amount``,
    ``usage_ratio_id``, ``deduction_fact_kind`` and the prorrata declarations
    were absent from both, so the exported evidence for a
    recargo-de-equivalencia purchase showed base and IVA with no surcharge.
    They are present in both now, under fingerprint field-set version 2 (see
    ``_FINGERPRINT_FIELDS_V2`` in the application capture module).

    A row bundled under version 1 carries them as ``None``, which is honest
    rather than lossy: that capture genuinely did not record them, and
    ``fingerprint_field_set_version`` on the owning bundle says so. The same
    holds for ``investment_asset_id`` and ``counterparty_identification_state``,
    which version 3 adds and which rows bundled under versions 1 and 2 carry as
    ``None``. ``operation_date`` and ``deduction_evidence_digest`` arrive with
    version 5 on the same terms.

    Enum-valued facts are stored as their canonical string ``value`` (and dates as
    ISO-8601 strings) so the record roundtrips cleanly through the strict
    persistence boundary and the domain stays free of the ledger-read dependency;
    the application capture layer projects the typed ``Transaction`` into this
    primitive shape.
    """

    model_config = STRICT_FROZEN_CONFIG

    transaction_id: TransactionId
    fingerprint: SnapshotId
    booked_date: str = Field(min_length=1)
    value_date: str | None = None
    # Non-negative magnitude in the row's native currency; flow is carried by
    # ``direction``, never by the sign (the amount mirrors the already-absolute
    # ``value_in_eur`` projection).
    amount: Decimal
    currency: IsoCurrencyCode
    direction: str = Field(min_length=1)
    business_classification: str = Field(min_length=1)
    business_pct: Decimal | None = None
    taxable_base: Decimal | None = None
    iva_rate: Decimal | None = None
    iva_amount: Decimal | None = None
    # The recargo de equivalencia surcharge, carried beside base and cuota
    # because it is a third settled amount on the same operation, not a
    # derivation of them: a purchase from a retailer under the regime shows
    # all three on the invoice, and evidence that omits it cannot explain the
    # gross the row asserts.
    recargo_amount: Decimal | None = None
    iva_category: str | None = None
    # Deduction and prorrata declarations. Each moves a casilla in its own
    # right -- the deduction fact kind decides whether input IVA is deductible
    # at all, the art. 104.Tres exclusions decide what leaves the prorrata
    # ratio, and the sector/reference pair says which regime a row was
    # deducted under. Stored as canonical string values like the other enums.
    usage_ratio_id: str | None = None
    deduction_fact_kind: str | None = None
    iva_vehicle_use: str | None = None
    # The earlier ejercicio a RETA payment or refund regularises: it moves the row to
    # the edition's regularisation box.
    regularized_year: int | None = None
    exemption_article: str | None = None
    art_104_tres_exclusion: str | None = None
    input_classification: str | None = None
    prorrata_sector_id: str | None = None
    prorrata_reference: str | None = None
    category_id: str | None = None
    irpf_category: str | None = None
    source_jurisdiction: CountryCodeAlpha2 | None = None
    m210_official_tipo_renta_code: str | None = Field(default=None, min_length=1, max_length=16)
    m210_gross_income_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    m210_applicable_rate: UnitProportion | None = None
    m210_payer_mode: str | None = None
    m210_payer_id: str | None = None
    m210_asset_or_right_id: str | None = None
    counterparty_country: CountryCodeAlpha2 | None = None
    # Admission facts added under field-set version 3: the bienes de inversion
    # link the deduction admission reconciles, and the Member State that
    # identified the customer of an intra-community supply (its registry token
    # text). Optional so a row bundled before version 3 loads unchanged.
    investment_asset_id: str | None = None
    counterparty_identification_state: str | None = None
    operation_date: str | None = None
    # The operator-stated LIRPF art. 14 accrual date, present from field-set
    # version 7; a row bundled earlier carries ``None`` and loads unchanged.
    accrual_date: str | None = None
    deduction_evidence_digest: str | None = None
    fx_rate: Decimal | None = None
    value_in_eur: Decimal | None = None
    lifecycle_state: str = Field(min_length=1)
    counterparty: str | None = None
    description: str = ""
    purchase_invoice_evidence_id: str | None = None
    # A row's reconciliation-catalogue Invoice foreign key, mirroring
    # Transaction.invoice_id. Carried alongside purchase_invoice_evidence_id,
    # not instead of it, for the same reason the two are separate evidence
    # axes on Transaction: a validated Invoice is a distinct, and stronger,
    # evidence class from a bare PurchaseInvoiceEvidence blob. Without this
    # field, a row credited only through a linked Invoice at verify time
    # would still read as evidence-less once bundled here, and the
    # export/local-filing gate (application/modelo/_ledger_evidence_gate.py)
    # would block a revision verify had just granted -- a regression proven
    # by test_modelo_303_verify_and_file_credit_a_linked_validated_invoice.
    invoice_id: str | None = None
    attachment_ids: tuple[str, ...] = ()
    document_link_ids: tuple[str, ...] = ()
    legal_refs: tuple[LegalRefId, ...] = Field(min_length=1)
    source_refs: tuple[SourceRefId, ...] = Field(min_length=1)

    @field_validator("amount", "value_in_eur")
    @classmethod
    @pydantic_validation_boundary
    def _reject_negative_magnitude(cls, value: Decimal | None) -> Decimal | None:
        """Reject a negative ``amount`` / ``value_in_eur``; both are magnitudes.

        Flow is carried by :attr:`direction`, never by the sign of the amount.
        The evidence row mirrors the already-absolute EUR projection so a
        reader never has to reconcile which field is signed.
        """
        if value is not None and value < Decimal("0"):
            raise ValueError("ledger evidence amount must be a non-negative magnitude; flow is carried by direction")
        return value

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate form-declared field widths against ``authority``."""
        selected = require_explicit_authority(authority, subject="LedgerEvidenceRow.validate_governed_facts")
        require_form_width_for(self.m210_official_tipo_renta_code, "m210.tipo_renta_digits", authority=selected)
        return self


class ManualFactBasisEntry(BaseModel):
    """One operator-entered fact behind a revision that is not ledger-derived.

    Manual casilla inputs and binding overrides have no contributing ledger row;
    they are nonetheless part of the fact basis a filing artefact must explain.
    ``casilla_id`` is the canonical registry casilla id and ``value`` is the
    rendered canonical string of the operator-entered value.
    """

    model_config = STRICT_FROZEN_CONFIG

    casilla_id: CasillaId
    value: str = Field(min_length=1)
    kind: str = Field(default="casilla_input", min_length=1)
    note: str = ""
    legal_refs: tuple[LegalRefId, ...] = Field(min_length=1)
    source_refs: tuple[SourceRefId, ...] = Field(min_length=1)


class LedgerFilingEvidence(BaseModel):
    """The bundled fact basis behind one ledger-derived filing revision.

    Pegged to the revision's :class:`LedgerFilingSnapshot` via
    ``snapshot_fingerprint`` so evidence and the staleness fingerprint share one
    content address. Empty ``rows`` + empty ``manual_entries`` is valid for a
    non-ledger, non-manual revision; a ledger-derived revision MUST carry one
    ``LedgerEvidenceRow`` per fingerprint contributor (the application capture
    asserts the sets match, so no contributor is silently dropped from the
    evidence).
    """

    model_config = STRICT_FROZEN_CONFIG

    snapshot_fingerprint: SnapshotId
    rows: tuple[LedgerEvidenceRow, ...] = ()
    manual_entries: tuple[ManualFactBasisEntry, ...] = ()
    captured_at: UtcInstant
    #: Mirrors the paired snapshot's field-set version. Carried here too
    #: because this record is what an audit reader renders, and the fact
    #: basis it shows is only as wide as the set that produced it.
    fingerprint_field_set_version: int = 1

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate nested evidence rows against ``authority``."""
        selected = require_explicit_authority(authority, subject="LedgerFilingEvidence.validate_governed_facts")
        for row in self.rows:
            row.validate_governed_facts(selected)
        return self


def create_ledger_evidence_row(*, authority: GovernedFactSource, **fields: object) -> LedgerEvidenceRow:
    """Construct and validate one :class:`LedgerEvidenceRow` against ``authority``."""
    return load_governed_model(LedgerEvidenceRow, fields, authority=authority)


def load_ledger_evidence_row(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> LedgerEvidenceRow:
    """Validate serialized ``data`` into a :class:`LedgerEvidenceRow` under ``authority``."""
    return load_governed_model(LedgerEvidenceRow, data, authority=authority, strict=strict)


def validate_ledger_evidence_row(
    row: LedgerEvidenceRow,
    *,
    authority: GovernedFactSource,
) -> LedgerEvidenceRow:
    """Validate an existing :class:`LedgerEvidenceRow` against ``authority``."""
    return validate_governed_model(row, authority=authority)


def create_ledger_filing_evidence(*, authority: GovernedFactSource, **fields: object) -> LedgerFilingEvidence:
    """Construct and validate one :class:`LedgerFilingEvidence` against ``authority``."""
    return load_governed_model(LedgerFilingEvidence, fields, authority=authority)


def load_ledger_filing_evidence(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> LedgerFilingEvidence:
    """Validate serialized ``data`` into a :class:`LedgerFilingEvidence` under ``authority``."""
    return load_governed_model(LedgerFilingEvidence, data, authority=authority, strict=strict)


def validate_ledger_filing_evidence(
    evidence: LedgerFilingEvidence,
    *,
    authority: GovernedFactSource,
) -> LedgerFilingEvidence:
    """Validate an existing :class:`LedgerFilingEvidence` against ``authority``."""
    return validate_governed_model(evidence, authority=authority)


__all__ = [
    "LedgerEvidenceRow",
    "LedgerFilingEvidence",
    "LedgerFilingSnapshot",
    "LedgerFilingStalenessVerdict",
    "LedgerRowFingerprint",
    "ManualFactBasisEntry",
    "create_ledger_evidence_row",
    "create_ledger_filing_evidence",
    "diff_ledger_fingerprints",
    "load_ledger_evidence_row",
    "load_ledger_filing_evidence",
    "snapshot_fingerprint",
    "validate_ledger_evidence_row",
    "validate_ledger_filing_evidence",
]
