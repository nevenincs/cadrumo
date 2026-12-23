"""Capture and staleness for the modelo filing ledger snapshot.

Used by: :mod:`application.modelo.ledger_drift_gate` for the calculate-time
staleness refusal, :mod:`entrypoints.cli.ledger_read_commands` for the stale-revision
listing, and :mod:`application.modelo.verification_actions` for the Modelo 303
deductible-evidence verify gate.

That list names the callers as they stand and is not a guarantee that no other
site reaches these functions; grep before relying on it.

The pure records live in :mod:`domain.modelos.ledger_filing_snapshot`.
This application module holds the Transaction-aware halves:
computing a contributor's content fingerprint from the live
:class:`~domain.transactions.models.TransactionCatalogue`, building a
:class:`~domain.modelos.ledger_filing_snapshot.LedgerFilingSnapshot` for a
:class:`~domain.modelos.calculation_revision.CalculationRevision`'s ``source_transaction_ids``,
and evaluating drift between a filed snapshot and the current ledger state.

The fingerprint covers exactly the transaction facts that can move a casilla --
dates, amount magnitude, currency, direction, business classification and
proportionality, the IVA base/rate/amount/category, the spending and IRPF
categories, the M210 source-jurisdiction/classification facts, the EU member
state, the FX conversion, the lifecycle state, and (from field-set version 3)
the bienes de inversion link and the customer's identifying Member State, and
(from version 5) the operation date and the deduction evidence behind the row,
and (from version 7) the operator-stated accrual date, (from version 8) the
stated exemption article, and (from version 9) the savings-position link and
its capital-mobiliario concept.
Cosmetic fields (description, counterparty, notes) are deliberately excluded so
staleness fires on material change, not on a relabel.

This module uses
:class:`~domain.modelos.ledger_filing_snapshot.LedgerFilingStalenessVerdict`
for drift evaluation.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime
from typing import Final

from pydantic import ValidationError

from ...core.hashing import sha256_hex
from ...domain.calculations.registry.ids import LEGAL_REFS_ADAPTER, SOURCE_REFS_ADAPTER, LegalRefId, SourceRefId
from ...domain.modelos.calculation_revision import SEALED_REVISION_STATES, CalculationRevision
from ...domain.modelos.calculation_revision_sources import ActivityAssetConsumption
from ...domain.modelos.errors import ModeloValidationError
from ...domain.modelos.invoice_fingerprint import InvoiceFingerprintVerdict
from ...domain.modelos.ledger_filing_snapshot import (
    FiledRegisterState,
    LedgerEvidenceRow,
    LedgerFilingEvidence,
    LedgerFilingSnapshot,
    LedgerFilingStalenessVerdict,
    LedgerRowFingerprint,
    ManualFactBasisEntry,
    diff_ledger_fingerprints,
    snapshot_fingerprint,
)
from ...domain.transactions.models import Transaction, TransactionCatalogue

# Tax-relevant projection: (label, accessor). Order is fixed and canonical.
#
# The field set is VERSIONED and append-only, and both halves of that matter.
#
# Append-only, because the accessor order feeds the canonical string that is
# hashed: reordering or removing an entry silently changes every fingerprint a
# version produces, which is the one thing a version number cannot rescue.
#
# Versioned, because a stored hash is only comparable against a hash recomputed
# over the SAME fields. Widening the set in place would change every recomputed
# hash, so every already-sealed snapshot would report every row as changed and
# every historical filing as stale at once -- a mass false alarm, not a
# discovery. Each snapshot therefore records the version it was sealed under
# and is compared under that version forever.
#
# V1 is the original set, kept verbatim. V2 adds the seven facts that move a
# casilla and were absent: ``recargo_amount`` (M303 recargo de equivalencia),
# ``usage_ratio_id``, ``deduction_fact_kind``, and the prorrata declarations
# (``art_104_tres_exclusion``, ``input_classification``, ``prorrata_sector_id``,
# ``prorrata_reference``).
#
# The declaration fields are narrower in effect than they first look. ``Transaction``
# enforces ``taxable_base + iva_amount + recargo_amount == gross``, so a
# surcharge cannot move without moving an amount V1 already covered; a
# recargo-only drift is invisible to a V1 hash but cannot exist in a valid
# catalogue. The declarations carry no such identity: reclassifying a row's
# ``input_classification`` changes what it deducts while every amount stays put,
# so a V1 comparison would file it under ``unchanged``, reporting that a filed
# return still matched a ledger whose deduction had changed.
#
# A V1 snapshot is NOT upgraded by recomputation. Rehashing it under V2 would
# assert that the wider facts were checked when the filing was sealed, which
# nobody knows; the honest report is that its comparison is sound but narrower,
# which is what ``covers_current_fact_set`` carries.
FINGERPRINT_FIELDS_V1: tuple[tuple[str, str], ...] = (
    ("booked_date", "raw.booked_date"),
    ("value_date", "raw.value_date"),
    ("amount", "raw.amount"),
    ("currency", "raw.currency"),
    ("direction", "direction"),
    ("business_classification", "business_classification"),
    ("business_pct", "business_pct"),
    ("taxable_base", "taxable_base"),
    ("iva_rate", "iva_rate"),
    ("iva_amount", "iva_amount"),
    ("iva_category", "iva_category"),
    ("category_id", "category_id"),
    ("irpf_category", "irpf_category"),
    ("source_jurisdiction", "source_jurisdiction"),
    ("m210_official_tipo_renta_code", "m210_income_classification.official_tipo_renta_code"),
    ("m210_gross_income_amount", "m210_income_classification.gross_income_amount"),
    ("m210_applicable_rate", "m210_income_classification.applicable_rate"),
    ("m210_payer_mode", "m210_income_classification.payer_mode"),
    ("m210_payer_id", "m210_income_classification.payer_id"),
    ("m210_asset_or_right_id", "m210_income_classification.asset_or_right_id"),
    ("counterparty_country", "counterparty_country"),
    ("fx_rate", "fx_rate"),
    ("value_in_eur", "value_in_eur"),
    ("lifecycle_state", "lifecycle_state"),
)

FINGERPRINT_FIELDS_V2: tuple[tuple[str, str], ...] = (
    *FINGERPRINT_FIELDS_V1,
    ("recargo_amount", "recargo_amount"),
    ("usage_ratio_id", "usage_ratio_id"),
    ("deduction_fact_kind", "deduction_fact_kind"),
    ("art_104_tres_exclusion", "art_104_tres_exclusion"),
    ("input_classification", "input_classification"),
    ("prorrata_sector_id", "prorrata_sector_id"),
    ("prorrata_reference", "prorrata_reference"),
)

# V3 adds the two IVA facts an operator can still change through the manual
# ledger edit path without moving anything V2 watches. ``investment_asset_id``
# links a row to the bienes de inversion register, and the deduction admission
# checks that link; ``counterparty_identification_state`` is the Member State
# that identified the customer, and an intra-community supply is admitted only
# when it validates. Neither moves an amount, so an edit to either on a
# BORRADOR contributor left a V2 anchor unchanged and verify sealed values
# computed under the old admission outcome.
#
# Both are scalars (an opaque identifier and a registry token whose canonical
# text is its ``value``), so ``_normalise`` already renders them
# deterministically and without a repr.
#
# The non-writable facts the IVA resolvers also read (the criterio de caja
# fields, ``rectifies_ledger_id``) stay out until a write
# path can change them; the write-path coverage test fails the moment one can,
# which forces the next version rather than a silent gap.
FINGERPRINT_FIELDS_V3: tuple[tuple[str, str], ...] = (
    *FINGERPRINT_FIELDS_V2,
    ("investment_asset_id", "investment_asset_id"),
    ("counterparty_identification_state", "counterparty_identification_state"),
)

# Version 4 is unassigned: V5 follows V3 directly.
# V5 adds what a calculation reads and V3 could not see: the operation date, which
# picks the row's period and rate, and the evidence behind the deduction. Without
# the provenance a row yields no input-IVA observation, so a draft holding a 21.00
# cuota read as current after the evidence went while recalculating it refused.
# The purchase evidence link is hashed because a recalculation takes the row's
# figures from that invoice, so attaching one now asks for a recalculation too.
# Supplementary ``attachment_ids`` feed no calculation and stay out.
FINGERPRINT_FIELDS_V5: tuple[tuple[str, str], ...] = (
    *FINGERPRINT_FIELDS_V3,
    ("operation_date", "operation_date"),
    ("purchase_invoice_evidence_id", "purchase_invoice_evidence_id"),
    ("deduction_authority", "deduction_provenance.authority"),
    ("deduction_source_locator", "deduction_provenance.source_locator"),
    ("deduction_evidence_digest", "deduction_provenance.evidence_digest"),
)

# V6 adds ``iva_vehicle_use``: the statement moves a vehicle row's deducted cuota
# (LIVA art. 95.Tres.2.ª) without moving any amount V5 watches.
FINGERPRINT_FIELDS_V6: tuple[tuple[str, str], ...] = (
    *FINGERPRINT_FIELDS_V5,
    ("iva_vehicle_use", "iva_vehicle_use"),
)

# V7 adds ``accrual_date``: the operator-stated LIRPF art. 14 date moves the Renta
# year or period an income or expense falls in without moving any amount or IVA
# fact V6 watches.
FINGERPRINT_FIELDS_V7: tuple[tuple[str, str], ...] = (
    *FINGERPRINT_FIELDS_V6,
    ("accrual_date", "accrual_date"),
)

# V8 adds ``exemption_article``: the operator-stated LIVA art. 20.Uno exemption
# decides whether a DOMESTIC_EXEMPT row enters the prorrata volume as an operation
# without the right to deduct (art. 104.Dos), without moving any amount V7 watches.
FINGERPRINT_FIELDS_V8: tuple[tuple[str, str], ...] = (
    *FINGERPRINT_FIELDS_V7,
    ("exemption_article", "exemption_article"),
)

# V9 adds the savings-position link: ``posicion_ref`` and ``concepto_capital_mobiliario``
# decide whether a row feeds the interest and dividend boxes of the position it names
# or an activity aggregation, and which detail record it feeds, without moving any
# amount or date V8 watches.
FINGERPRINT_FIELDS_V9: tuple[tuple[str, str], ...] = (
    *FINGERPRINT_FIELDS_V8,
    ("posicion_ref", "posicion_ref"),
    ("concepto_capital_mobiliario", "concepto_capital_mobiliario"),
)

# V10 adds a foreign-currency row's own euro base and cuota (LIVA art. 79.Once):
# a Modelo 303 declares them, and stating, deriving or replacing them moves no
# native amount or rate V9 watches.
FINGERPRINT_FIELDS_V10: tuple[tuple[str, str], ...] = (
    *FINGERPRINT_FIELDS_V9,
    ("taxable_base_eur", "eur_tax_substrate.taxable_base_eur"),
    ("iva_amount_eur", "eur_tax_substrate.iva_amount_eur"),
)

# V11 adds the euro recargo de equivalencia a foreign-currency row declares with
# its euro base and cuota, which moves nothing V10 watches.
FINGERPRINT_FIELDS_V11: tuple[tuple[str, str], ...] = (
    *FINGERPRINT_FIELDS_V10,
    ("recargo_amount_eur", "eur_tax_substrate.recargo_amount_eur"),
)

# V12 adds ``regularized_year``: stating that a RETA payment or refund regularises an
# earlier ejercicio moves it from the ordinary cuota box to the edition's
# regularisation box (Modelo 100 2025 boxes 0196/0197) without moving any amount V11
# watches.
FINGERPRINT_FIELDS_V12: tuple[tuple[str, str], ...] = (
    *FINGERPRINT_FIELDS_V11,
    ("regularized_year", "regularized_year"),
)

_FINGERPRINT_FIELD_SETS: Final[Mapping[int, tuple[tuple[str, str], ...]]] = {
    1: FINGERPRINT_FIELDS_V1,
    2: FINGERPRINT_FIELDS_V2,
    3: FINGERPRINT_FIELDS_V3,
    5: FINGERPRINT_FIELDS_V5,
    6: FINGERPRINT_FIELDS_V6,
    7: FINGERPRINT_FIELDS_V7,
    8: FINGERPRINT_FIELDS_V8,
    9: FINGERPRINT_FIELDS_V9,
    10: FINGERPRINT_FIELDS_V10,
    11: FINGERPRINT_FIELDS_V11,
    12: FINGERPRINT_FIELDS_V12,
}

#: Each field set's paths as the attribute names they walk, split once rather than for every row hashed.
_FINGERPRINT_ATTRIBUTE_PATHS: Final[Mapping[int, tuple[tuple[str, tuple[str, ...]], ...]]] = {
    version: tuple((label, tuple(path.split("."))) for label, path in fields)
    for version, fields in _FINGERPRINT_FIELD_SETS.items()
}

#: The version every NEW snapshot is sealed under.
CURRENT_FINGERPRINT_FIELD_SET_VERSION: Final = 12

#: The first version whose hash sees a row's operation date.
OPERATION_DATE_FIELD_SET_VERSION: Final = 5

#: The first version whose hash sees a row's stated accrual date.
ACCRUAL_DATE_FIELD_SET_VERSION: Final = 7


def fingerprint_fields(field_set_version: int) -> tuple[tuple[str, str], ...]:
    """Return the field set a given version fingerprints over.

    Refuses an unknown version rather than falling back to the current one: a
    snapshot claiming a version this build does not have was written by a
    newer build, and comparing it under a narrower set would silently report
    "unchanged" for facts this build cannot even see.
    """
    fields = _FINGERPRINT_FIELD_SETS.get(field_set_version)
    if fields is None:
        raise ModeloValidationError(
            f"ledger fingerprint field-set version {field_set_version} is unknown to this build; "
            f"known versions are {sorted(_FINGERPRINT_FIELD_SETS)}",
        )
    return fields


def _normalise(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    enum_value = getattr(value, "value", None)
    if isinstance(enum_value, str):
        return enum_value
    return str(value)


def _resolve(transaction: Transaction, attributes: tuple[str, ...]) -> object:
    target: object = transaction
    for attr in attributes:
        if target is None:
            return None
        target = getattr(target, attr)
    return target


def row_fingerprint(
    transaction: Transaction,
    *,
    field_set_version: int = CURRENT_FINGERPRINT_FIELD_SET_VERSION,
) -> str:
    """Return the SHA-256 content fingerprint of one transaction's tax facts.

    Args:
        transaction: The contributing row to fingerprint.
        field_set_version: Which field set to hash over. Defaults to the
            current one, which is what a NEW capture wants. A comparison
            against a stored snapshot must pass that snapshot's own version
            instead, or it compares two different questions and calls the
            difference drift.
    """
    fingerprint_fields(field_set_version)
    canonical = "|".join(
        f"{label}={_normalise(_resolve(transaction, attributes))}"
        for label, attributes in _FINGERPRINT_ATTRIBUTE_PATHS[field_set_version]
    )
    return sha256_hex(canonical.encode("utf-8"))


def _index(catalogue: TransactionCatalogue) -> dict[str, Transaction]:
    return {transaction.transaction_id: transaction for transaction in catalogue.values()}


def compute_ledger_filing_snapshot(
    *,
    source_transaction_ids: Iterable[str],
    catalogue: TransactionCatalogue,
    captured_at: datetime,
) -> LedgerFilingSnapshot:
    """Capture an immutable :class:`LedgerFilingSnapshot` over a revision's contributing rows.

    Contributor ids absent from the catalogue are skipped (a snapshot records
    the rows that exist at capture time); an empty contributor set yields a
    valid empty snapshot, which is the uniform shape for non-ledger modelos.

    Args:
        source_transaction_ids: Contributor identifiers.
        catalogue: The live :class:`TransactionCatalogue`.
        captured_at: Captured timestamp.
    """
    index = _index(catalogue)
    rows = tuple(
        LedgerRowFingerprint(transaction_id=tx_id, fingerprint=row_fingerprint(index[tx_id]))
        for tx_id in sorted(set(source_transaction_ids))
        if tx_id in index
    )
    return LedgerFilingSnapshot(
        rows=rows,
        snapshot_fingerprint=snapshot_fingerprint(rows),
        captured_at=captured_at,
        fingerprint_field_set_version=CURRENT_FINGERPRINT_FIELD_SET_VERSION,
    )


def _enum_value(value: object) -> str | None:
    """Return an enum member's canonical string value, or None."""
    if value is None:
        return None
    inner = getattr(value, "value", None)
    return inner if isinstance(inner, str) else str(value)


def _normalised_ref_values(refs: Iterable[object], *, field_name: str) -> tuple[str, ...]:
    normalised: list[str] = []
    seen: set[str] = set()
    for ref in refs:
        value = str(ref).strip()
        if not value:
            raise ModeloValidationError(f"ledger filing evidence requires non-empty {field_name}")
        if value not in seen:
            normalised.append(value)
            seen.add(value)
    if not normalised:
        raise ModeloValidationError(f"ledger filing evidence requires non-empty {field_name}")
    return tuple(normalised)


def _normalised_legal_refs(refs: Iterable[LegalRefId], *, field_name: str) -> tuple[LegalRefId, ...]:
    normalised = _normalised_ref_values(refs, field_name=field_name)
    try:
        return LEGAL_REFS_ADAPTER.validate_python(normalised)
    except ValidationError as exc:
        raise ModeloValidationError(f"ledger filing evidence has invalid {field_name}") from exc


def _normalised_source_refs(refs: Iterable[SourceRefId], *, field_name: str) -> tuple[SourceRefId, ...]:
    normalised = _normalised_ref_values(refs, field_name=field_name)
    try:
        return SOURCE_REFS_ADAPTER.validate_python(normalised)
    except ValidationError as exc:
        raise ModeloValidationError(f"ledger filing evidence has invalid {field_name}") from exc


def _iso_date(value: date | None) -> str | None:
    return None if value is None else value.isoformat()


def _evidence_row(
    transaction: Transaction,
    *,
    legal_refs: tuple[LegalRefId, ...],
    source_refs: tuple[SourceRefId, ...],
) -> LedgerEvidenceRow:
    """Project a typed transaction into a primitive evidence row.

    Carries the same tax-relevant facts the fingerprint covers (so evidence and
    fingerprint stay consistent) plus the readability + attachment references a
    filing artefact needs. Enum members are stored as their ``value``; dates as
    ISO-8601 strings.
    """
    raw = transaction.raw
    m210_classification = transaction.m210_income_classification
    deduction_provenance = transaction.deduction_provenance
    return LedgerEvidenceRow(
        transaction_id=transaction.transaction_id,
        fingerprint=row_fingerprint(transaction),
        booked_date=raw.booked_date.isoformat(),
        value_date=_iso_date(raw.value_date),
        operation_date=_iso_date(transaction.operation_date),
        accrual_date=_iso_date(transaction.accrual_date),
        deduction_evidence_digest=deduction_provenance.evidence_digest if deduction_provenance is not None else None,
        amount=raw.amount,
        currency=raw.currency,
        direction=transaction.direction.value,
        business_classification=transaction.business_classification.value,
        business_pct=transaction.business_pct,
        taxable_base=transaction.taxable_base,
        iva_rate=transaction.iva_rate,
        iva_amount=transaction.iva_amount,
        recargo_amount=transaction.recargo_amount,
        iva_category=_enum_value(transaction.iva_category),
        usage_ratio_id=transaction.usage_ratio_id,
        deduction_fact_kind=_enum_value(transaction.deduction_fact_kind),
        art_104_tres_exclusion=_enum_value(transaction.art_104_tres_exclusion),
        input_classification=_enum_value(transaction.input_classification),
        prorrata_sector_id=transaction.prorrata_sector_id,
        prorrata_reference=transaction.prorrata_reference,
        category_id=transaction.category_id,
        irpf_category=transaction.irpf_category,
        source_jurisdiction=transaction.source_jurisdiction,
        m210_official_tipo_renta_code=(
            m210_classification.official_tipo_renta_code if m210_classification is not None else None
        ),
        m210_gross_income_amount=(m210_classification.gross_income_amount if m210_classification is not None else None),
        m210_applicable_rate=(m210_classification.applicable_rate if m210_classification is not None else None),
        m210_payer_mode=(_enum_value(m210_classification.payer_mode) if m210_classification is not None else None),
        m210_payer_id=m210_classification.payer_id if m210_classification is not None else None,
        m210_asset_or_right_id=(m210_classification.asset_or_right_id if m210_classification is not None else None),
        counterparty_country=transaction.counterparty_country,
        investment_asset_id=transaction.investment_asset_id,
        iva_vehicle_use=_enum_value(transaction.iva_vehicle_use),
        regularized_year=transaction.regularized_year,
        exemption_article=_enum_value(transaction.exemption_article),
        counterparty_identification_state=_enum_value(transaction.counterparty_identification_state),
        fx_rate=transaction.fx_rate,
        value_in_eur=transaction.value_in_eur,
        lifecycle_state=transaction.lifecycle_state.value,
        counterparty=raw.counterparty,
        description=raw.description,
        purchase_invoice_evidence_id=transaction.purchase_invoice_evidence_id,
        invoice_id=transaction.invoice_id,
        attachment_ids=transaction.attachment_ids,
        legal_refs=legal_refs,
        source_refs=source_refs,
    )


def compute_ledger_filing_evidence(
    *,
    source_transaction_ids: Iterable[str],
    catalogue: TransactionCatalogue,
    snapshot_fingerprint: str,
    captured_at: datetime,
    legal_refs: Iterable[LegalRefId],
    source_refs: Iterable[SourceRefId],
    manual_entries: tuple[ManualFactBasisEntry, ...] = (),
) -> LedgerFilingEvidence:
    """Capture the bundled :class:`LedgerFilingEvidence` fact basis behind one filing revision.

    Projects every contributor in ``source_transaction_ids`` present in the
    catalogue into a typed :class:`LedgerEvidenceRow`, binding the bundle to the
    revision's ``snapshot_fingerprint``. ``manual_entries`` carries the
    operator-entered fact basis (casilla inputs / binding overrides) that has no
    contributing ledger row. Contributor ids absent from the catalogue are
    skipped (mirroring :func:`compute_ledger_filing_snapshot`); the caller's
    no-silent-omission guard cross-checks the evidence set against the fingerprint
    set.

    Args:
        source_transaction_ids: Contributor identifiers.
        catalogue: The live :class:`TransactionCatalogue`.
        snapshot_fingerprint: The fingerprinted snapshot identifier.
        captured_at: Captured timestamp.
        legal_refs: Registry legal references grounding this evidence bundle.
        source_refs: Official source references grounding this evidence bundle.
        manual_entries: The manual entries basis.
    """
    index = _index(catalogue)
    source_ids = tuple(sorted(set(source_transaction_ids)))
    evidence_legal_refs = _normalised_legal_refs(legal_refs, field_name="legal_refs") if source_ids else ()
    evidence_source_refs = _normalised_source_refs(source_refs, field_name="source_refs") if source_ids else ()
    rows = tuple(
        _evidence_row(
            index[tx_id],
            legal_refs=evidence_legal_refs,
            source_refs=evidence_source_refs,
        )
        for tx_id in source_ids
        if tx_id in index
    )
    return LedgerFilingEvidence(
        snapshot_fingerprint=snapshot_fingerprint,
        rows=rows,
        manual_entries=manual_entries,
        captured_at=captured_at,
        fingerprint_field_set_version=CURRENT_FINGERPRINT_FIELD_SET_VERSION,
    )


def assert_evidence_covers_snapshot(snapshot: LedgerFilingSnapshot, evidence: LedgerFilingEvidence) -> None:
    """Raise when bundled evidence omits or invents fingerprinted contributors."""
    snapshot_ids = {row.transaction_id for row in snapshot.rows}
    evidence_ids = {row.transaction_id for row in evidence.rows}
    if snapshot_ids != evidence_ids:
        missing = sorted(snapshot_ids - evidence_ids)
        extra = sorted(evidence_ids - snapshot_ids)
        raise ModeloValidationError(
            f"ledger filing evidence does not cover the fingerprint snapshot: missing={missing} extra={extra}",
        )


def evaluate_ledger_filing_staleness(
    snapshot: LedgerFilingSnapshot,
    catalogue: TransactionCatalogue,
) -> LedgerFilingStalenessVerdict:
    """Compare a filed snapshot against the current ledger state, returning a :class:`LedgerFilingStalenessVerdict`.

    The comparator is selected HERE rather than inside
    :func:`~domain.modelos.ledger_filing_snapshot.diff_ledger_fingerprints`,
    which stays a pure equality diff over fingerprints it is handed. This is
    the layer that knows which question a stored snapshot was asking, so it is
    the layer that recomputes under the same one.

    Args:
        snapshot: The filed ledger snapshot.
        catalogue: The live :class:`TransactionCatalogue`.
    """
    return _evaluate_over_index(snapshot, _index(catalogue))


def stale_verdict_from_fingerprints(
    snapshot: LedgerFilingSnapshot, fingerprints: Mapping[str, str]
) -> LedgerFilingStalenessVerdict:
    """Compare a filed snapshot against every live row's current fingerprint, as the store keeps them.

    Equal to :func:`evaluate_ledger_filing_staleness` over the rows themselves
    when the snapshot was taken under the current field set; an earlier one
    needs the rows, to fingerprint them that way.
    """
    if snapshot.fingerprint_field_set_version != CURRENT_FINGERPRINT_FIELD_SET_VERSION:
        raise ValueError("a snapshot taken under an earlier field set is compared over the rows themselves")
    return _verdict(
        snapshot,
        {
            row.transaction_id: fingerprints[row.transaction_id]
            for row in snapshot.rows
            if row.transaction_id in fingerprints
        },
    )


def _evaluate_over_index(
    snapshot: LedgerFilingSnapshot,
    index: Mapping[str, Transaction],
) -> LedgerFilingStalenessVerdict:
    current = {
        row.transaction_id: row_fingerprint(
            index[row.transaction_id],
            field_set_version=snapshot.fingerprint_field_set_version,
        )
        for row in snapshot.rows
        if row.transaction_id in index
    }
    return _verdict(snapshot, current)


def _verdict(snapshot: LedgerFilingSnapshot, current: Mapping[str, str]) -> LedgerFilingStalenessVerdict:
    verdict = diff_ledger_fingerprints(snapshot, current)
    return verdict.model_copy(
        update={
            "covers_current_fact_set": (
                snapshot.fingerprint_field_set_version == CURRENT_FINGERPRINT_FIELD_SET_VERSION
            ),
        },
    )


type FiledRegisterReader = Callable[[CalculationRevision], ActivityAssetConsumption | None]
"""Read what the asset register yields now for a revision's coordinates; ``None`` when that cannot be read."""

type FiledInvoiceReader = Callable[[CalculationRevision], InvoiceFingerprintVerdict | None]
"""Compare a revision's invoice fingerprint with the invoices now; ``None`` when that cannot be read."""


def _register_change_count(recorded: ActivityAssetConsumption, current: ActivityAssetConsumption) -> int:
    return (
        len(set(recorded.claim_ids) ^ set(current.claim_ids))
        + len(set(recorded.schedule_fingerprints) ^ set(current.schedule_fingerprints))
        + current.disposals_changed_from(recorded)
    )


def stale_filed_revisions(
    *,
    revisions: Mapping[str, CalculationRevision],
    catalogue: TransactionCatalogue,
    register_reader: FiledRegisterReader,
    invoice_reader: FiledInvoiceReader,
    fingerprints: Mapping[str, str] | None = None,
) -> tuple[tuple[CalculationRevision, LedgerFilingStalenessVerdict], ...]:
    """Return finalized revisions whose ledger, asset register or invoices moved, or that cannot be compared.

    Each item pairs a :class:`CalculationRevision` with its
    :class:`LedgerFilingStalenessVerdict`. The ledger is compared when the revision
    carries a ``ledger_filing_snapshot``. The register is compared for every sealed
    revision, because a filing that rested on no claim goes stale when one is recorded.
    The invoices are compared through the revision's invoice fingerprint, which also
    holds the movements paying an invoice whose IVA the revision declared: those
    movements are no ledger source, so the ledger snapshot cannot see them.
    Nothing is written: a sealed revision stays as filed and the difference is a state
    of this read.

    Args:
        revisions: A mapping of :class:`CalculationRevision` files.
        catalogue: The live :class:`TransactionCatalogue`; with ``fingerprints``,
            only the rows of snapshots fingerprinted under an earlier field set.
        register_reader: The current register view of one revision.
        invoice_reader: The invoice comparison of one revision.
        fingerprints: Every live row's fingerprint under the current field set,
            as the store keeps them, read instead of fingerprinting ``catalogue``.
    """
    findings: list[tuple[CalculationRevision, LedgerFilingStalenessVerdict]] = []
    index = _index(catalogue)
    for revision in revisions.values():
        if revision.state not in SEALED_REVISION_STATES:
            continue
        snapshot = revision.ledger_filing_snapshot
        verdict = (
            LedgerFilingStalenessVerdict(is_stale=False)
            if snapshot is None
            else _evaluate_over_index(snapshot, index)
            if fingerprints is None or snapshot.fingerprint_field_set_version != CURRENT_FINGERPRINT_FIELD_SET_VERSION
            else stale_verdict_from_fingerprints(snapshot, fingerprints)
        )
        unavailable = False
        current = register_reader(revision)
        if current is None:
            verdict = verdict.model_copy(update={"register_state": FiledRegisterState.UNAVAILABLE})
            unavailable = True
        elif changes := _register_change_count(revision.activity_asset_consumption, current):
            verdict = verdict.model_copy(
                update={
                    "is_stale": True,
                    "register_state": FiledRegisterState.CHANGED,
                    "register_change_count": changes,
                },
            )
        invoices = invoice_reader(revision)
        if invoices is None:
            verdict = verdict.model_copy(update={"invoice_state": FiledRegisterState.UNAVAILABLE})
            unavailable = True
        elif invoices.is_stale:
            verdict = verdict.model_copy(
                update={
                    "is_stale": True,
                    "invoice_state": FiledRegisterState.CHANGED,
                    "invoice_change_count": len(invoices.changed) + len(invoices.removed) + len(invoices.added),
                },
            )
        if verdict.is_stale or unavailable:
            findings.append((revision, verdict))
    return tuple(findings)


__all__ = [
    "ACCRUAL_DATE_FIELD_SET_VERSION",
    "OPERATION_DATE_FIELD_SET_VERSION",
    "FiledInvoiceReader",
    "FiledRegisterReader",
    "assert_evidence_covers_snapshot",
    "compute_ledger_filing_evidence",
    "compute_ledger_filing_snapshot",
    "evaluate_ledger_filing_staleness",
    "row_fingerprint",
    "stale_filed_revisions",
    "stale_verdict_from_fingerprints",
]
