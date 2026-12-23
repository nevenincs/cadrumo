"""The fingerprint field set is versioned, append-only, and never back-applied.

A stored fingerprint is only comparable against one recomputed over the same
fields. Widening the set in place would therefore change every recomputed hash
and report every already-sealed snapshot as fully changed -- a mass false alarm
rather than a discovery. So each snapshot records the set it was sealed under
and is compared under that set forever.

The facts V2 adds are the ones that moved a casilla and were invisible: the
deduction and prorrata declarations, ``usage_ratio_id``, and the recargo. Of
those, a declaration moves without moving any amount V1 already watched, and so
does a surcharge the movement's amount does not include.

V3 adds the two admission facts the manual edit path can change without moving
any V2 fact: the bienes de inversion link and the customer's identifying Member
State. Snapshots and evidence stored under V1 or V2 keep loading and keep their
own answer.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ....core.hashing import sha256_hex
from ....core.iva_deduction_fact import IvaDeductionEvidenceAuthority, IvaDeductionFactKind
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.iva.deduction_facts import IvaDeductionClassificationProvenance
from ....domain.iva.prorrata import InputClassification
from ....domain.iva.schema import EUMemberState, IvaExemptionArticle
from ....domain.iva.vehicle_use import IvaVehicleUse
from ....domain.modelos.errors import ModeloValidationError
from ....domain.modelos.ledger_filing_snapshot import LedgerEvidenceRow, LedgerFilingEvidence, LedgerFilingSnapshot
from ....domain.transactions.amount_consistency import amount_inconsistency
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.gross_validation import GROSS_DOES_NOT_RECONSTITUTE_LOCALE_KEY
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ....domain.transactions.tests.savings_link_rows import savings_row
from ..ledger_filing_snapshot import (
    ACCRUAL_DATE_FIELD_SET_VERSION,
    CURRENT_FINGERPRINT_FIELD_SET_VERSION,
    FINGERPRINT_FIELDS_V1,
    FINGERPRINT_FIELDS_V2,
    FINGERPRINT_FIELDS_V3,
    FINGERPRINT_FIELDS_V5,
    FINGERPRINT_FIELDS_V6,
    FINGERPRINT_FIELDS_V7,
    FINGERPRINT_FIELDS_V8,
    FINGERPRINT_FIELDS_V9,
    FINGERPRINT_FIELDS_V10,
    FINGERPRINT_FIELDS_V11,
    FINGERPRINT_FIELDS_V12,
    compute_ledger_filing_evidence,
    compute_ledger_filing_snapshot,
    evaluate_ledger_filing_staleness,
    row_fingerprint,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_CAPTURED_AT = datetime(2026, 1, 1, tzinfo=UTC)
_LEGAL_REFS = ("ley-37-1992-art-97",)
_SOURCE_REFS = ("aeat-modelo-303",)


def _iva_transaction(transaction_id: str, *, direction: TransactionDirection, taxable_base: Decimal) -> Transaction:
    """Build the minimal transaction needed by the fingerprint contract tests."""
    booked_date = date(2026, 2, 10)
    iva_amount = (taxable_base * Decimal("0.21")).quantize(Decimal("0.01"))
    fields: dict[str, object] = {
        "raw": RawTransaction(
            provider_transaction_id=transaction_id,
            booked_date=booked_date,
            value_date=booked_date,
            amount=taxable_base + iva_amount,
            currency="EUR",
            counterparty="Cliente o proveedor",
            description=f"fingerprint row {transaction_id}",
            provenance=RawProvenance(
                source_path=Path(__file__),
                source_sha256="e" * 64,
                source_row_index=1,
                source_format=SourceFormat.MANUAL,
                ingested_at=_CAPTURED_AT,
                provider_name="manual-ledger",
            ),
            raw_fields={"source_kind": "ledger_transaction"},
        ),
        "direction": direction,
        "group_label": None,
        "source_jurisdiction": "ES",
        "business_classification": BusinessClassification.BUSINESS,
        "category_id": "material_oficina",
        "taxable_base": taxable_base,
        "iva_rate": Decimal("0.21"),
        "iva_amount": iva_amount,
        "classified_at": _CAPTURED_AT,
        "classified_by": "manual",
    }
    if direction is TransactionDirection.OUTGOING:
        fields["deduction_fact_kind"] = IvaDeductionFactKind.from_registry("domestic_current")
        fields["deduction_provenance"] = IvaDeductionClassificationProvenance(
            authority=IvaDeductionEvidenceAuthority.from_registry("invoice_evidence"),
            source_locator=f"invoice:{transaction_id}",
            evidence_digest="a" * 64,
        )
    return Transaction.model_validate(fields)


def _purchase() -> Transaction:
    """A deductible business purchase carrying no prorrata declaration yet."""
    return _iva_transaction("versioning-probe", direction=TransactionDirection.OUTGOING, taxable_base=Decimal("200.00"))


def _catalogue(*transactions: Transaction, authority: GovernedFactSource) -> TransactionCatalogue:
    return TransactionCatalogue.from_transactions(transactions, authority=authority)


def _snapshot_of(transaction: Transaction, *, authority: GovernedFactSource) -> LedgerFilingSnapshot:
    return compute_ledger_filing_snapshot(
        source_transaction_ids=[transaction.transaction_id],
        catalogue=_catalogue(transaction, authority=authority),
        captured_at=_CAPTURED_AT,
    )


def _sealed_under_v1(transaction: Transaction, *, authority: GovernedFactSource) -> LedgerFilingSnapshot:
    """A snapshot as an older build wrote them: V1 hashes under a V1 stamp."""
    live = _snapshot_of(transaction, authority=authority)
    return live.model_copy(
        update={
            "fingerprint_field_set_version": 1,
            "rows": tuple(
                row.model_copy(update={"fingerprint": row_fingerprint(transaction, field_set_version=1)})
                for row in live.rows
            ),
        },
    )


def test_a_row_is_fingerprinted_without_splitting_a_field_path_again() -> None:
    """Each field set's dotted paths are split once, not once for every row the month totals hash."""
    purchase = _purchase()
    splits = 0

    def count_splits(_frame: object, event: str, called: object) -> None:
        nonlocal splits
        if (
            event == "c_call"
            and getattr(called, "__name__", None) == "split"
            and type(getattr(called, "__self__", None)) is str
        ):
            splits += 1

    sys.setprofile(count_splits)
    try:
        fingerprints = [
            row_fingerprint(purchase, field_set_version=version)
            for version in (1, CURRENT_FINGERPRINT_FIELD_SET_VERSION)
        ]
    finally:
        sys.setprofile(None)

    assert splits == 0
    assert fingerprints[1] == row_fingerprint(purchase)
    assert fingerprints[0] != fingerprints[1], "the field sets still hash different facts"


def test_v2_appends_to_v1_and_never_reorders_it() -> None:
    """The order feeds the hashed string, so a version cannot rescue a reshuffle."""
    assert FINGERPRINT_FIELDS_V2[: len(FINGERPRINT_FIELDS_V1)] == FINGERPRINT_FIELDS_V1
    assert len(FINGERPRINT_FIELDS_V2) == len(FINGERPRINT_FIELDS_V1) + 7


def test_v3_appends_exactly_the_two_admission_facts_to_v2() -> None:
    assert FINGERPRINT_FIELDS_V3[: len(FINGERPRINT_FIELDS_V2)] == FINGERPRINT_FIELDS_V2
    assert FINGERPRINT_FIELDS_V3[len(FINGERPRINT_FIELDS_V2) :] == (
        ("investment_asset_id", "investment_asset_id"),
        ("counterparty_identification_state", "counterparty_identification_state"),
    )


def test_v5_appends_the_operation_date_and_the_evidence_facts_and_is_current() -> None:
    assert FINGERPRINT_FIELDS_V5[: len(FINGERPRINT_FIELDS_V3)] == FINGERPRINT_FIELDS_V3
    assert [label for label, _path in FINGERPRINT_FIELDS_V5[len(FINGERPRINT_FIELDS_V3) :]] == [
        "operation_date",
        "purchase_invoice_evidence_id",
        "deduction_authority",
        "deduction_source_locator",
        "deduction_evidence_digest",
    ]


@pytest.mark.parametrize("version", [1, 2, 3])
def test_the_older_field_sets_do_not_see_a_new_operation_date_or_a_detached_evidence(version: int) -> None:
    purchase = _purchase()
    moved = purchase.model_copy(update={"operation_date": date(2026, 3, 30), "deduction_provenance": None})
    assert row_fingerprint(moved, field_set_version=version) == row_fingerprint(purchase, field_set_version=version)
    assert row_fingerprint(moved, field_set_version=5) != row_fingerprint(purchase, field_set_version=5)


def test_v6_appends_exactly_the_stated_vehicle_use_to_v5() -> None:
    assert FINGERPRINT_FIELDS_V6[: len(FINGERPRINT_FIELDS_V5)] == FINGERPRINT_FIELDS_V5
    assert FINGERPRINT_FIELDS_V6[len(FINGERPRINT_FIELDS_V5) :] == (("iva_vehicle_use", "iva_vehicle_use"),)


def test_v7_appends_exactly_the_stated_accrual_date_to_v6() -> None:
    assert FINGERPRINT_FIELDS_V7[: len(FINGERPRINT_FIELDS_V6)] == FINGERPRINT_FIELDS_V6
    assert FINGERPRINT_FIELDS_V7[len(FINGERPRINT_FIELDS_V6) :] == (("accrual_date", "accrual_date"),)
    assert ACCRUAL_DATE_FIELD_SET_VERSION == 7


def test_v8_appends_exactly_the_stated_exemption_article_to_v7() -> None:
    assert FINGERPRINT_FIELDS_V8[: len(FINGERPRINT_FIELDS_V7)] == FINGERPRINT_FIELDS_V7
    assert FINGERPRINT_FIELDS_V8[len(FINGERPRINT_FIELDS_V7) :] == (("exemption_article", "exemption_article"),)


def test_v9_appends_exactly_the_savings_link_to_v8() -> None:
    assert FINGERPRINT_FIELDS_V9[: len(FINGERPRINT_FIELDS_V8)] == FINGERPRINT_FIELDS_V8
    assert FINGERPRINT_FIELDS_V9[len(FINGERPRINT_FIELDS_V8) :] == (
        ("posicion_ref", "posicion_ref"),
        ("concepto_capital_mobiliario", "concepto_capital_mobiliario"),
    )


def test_v10_appends_exactly_the_declared_euro_figures_to_v9() -> None:
    assert FINGERPRINT_FIELDS_V10[: len(FINGERPRINT_FIELDS_V9)] == FINGERPRINT_FIELDS_V9
    assert FINGERPRINT_FIELDS_V10[len(FINGERPRINT_FIELDS_V9) :] == (
        ("taxable_base_eur", "eur_tax_substrate.taxable_base_eur"),
        ("iva_amount_eur", "eur_tax_substrate.iva_amount_eur"),
    )


def test_v11_appends_exactly_the_declared_euro_recargo_to_v10() -> None:
    assert FINGERPRINT_FIELDS_V11[: len(FINGERPRINT_FIELDS_V10)] == FINGERPRINT_FIELDS_V10
    assert FINGERPRINT_FIELDS_V11[len(FINGERPRINT_FIELDS_V10) :] == (
        ("recargo_amount_eur", "eur_tax_substrate.recargo_amount_eur"),
    )


def test_v12_appends_exactly_the_regularised_year_to_v11_and_is_current() -> None:
    assert FINGERPRINT_FIELDS_V12[: len(FINGERPRINT_FIELDS_V11)] == FINGERPRINT_FIELDS_V11
    assert FINGERPRINT_FIELDS_V12[len(FINGERPRINT_FIELDS_V11) :] == (("regularized_year", "regularized_year"),)
    assert CURRENT_FINGERPRINT_FIELD_SET_VERSION == 12


@pytest.mark.parametrize("version", [1, 2, 3, 5, 6, 7, 8])
def test_a_savings_link_is_drift_under_v9_and_quiet_under_every_older_field_set(version: int) -> None:
    plain = savings_row(provider_id="savings-fingerprint", direction=TransactionDirection.INCOMING)
    linked = savings_row(
        provider_id="savings-fingerprint",
        direction=TransactionDirection.INCOMING,
        posicion_ref="0",
        concepto_capital_mobiliario="intereses",
    )
    other_concept = savings_row(
        provider_id="savings-fingerprint",
        direction=TransactionDirection.INCOMING,
        posicion_ref="0",
        concepto_capital_mobiliario="dividendos",
    )
    assert row_fingerprint(linked, field_set_version=version) == row_fingerprint(plain, field_set_version=version)
    assert row_fingerprint(linked, field_set_version=9) != row_fingerprint(plain, field_set_version=9)
    assert row_fingerprint(other_concept, field_set_version=9) != row_fingerprint(linked, field_set_version=9)


@pytest.mark.parametrize("version", [1, 2, 3, 5, 6])
def test_a_stated_accrual_date_is_drift_under_v7_and_quiet_under_every_older_field_set(version: int) -> None:
    purchase = _purchase()
    stated = purchase.model_copy(update={"accrual_date": date(2026, 3, 30)})
    assert row_fingerprint(stated, field_set_version=version) == row_fingerprint(purchase, field_set_version=version)
    assert row_fingerprint(stated, field_set_version=7) != row_fingerprint(purchase, field_set_version=7)


@pytest.mark.parametrize("version", [1, 2, 3, 5, 6, 7])
def test_a_stated_exemption_article_is_drift_under_v8_and_quiet_under_every_older_field_set(version: int) -> None:
    purchase = _purchase()
    stated = purchase.model_copy(update={"exemption_article": IvaExemptionArticle("art_20_uno_9")})
    assert row_fingerprint(stated, field_set_version=version) == row_fingerprint(purchase, field_set_version=version)
    assert row_fingerprint(stated, field_set_version=8) != row_fingerprint(purchase, field_set_version=8)


def _evidence_row_of(transaction: Transaction, *, authority: GovernedFactSource) -> LedgerEvidenceRow:
    evidence = compute_ledger_filing_evidence(
        source_transaction_ids=[transaction.transaction_id],
        catalogue=_catalogue(transaction, authority=authority),
        snapshot_fingerprint=_snapshot_of(transaction, authority=authority).snapshot_fingerprint,
        captured_at=_CAPTURED_AT,
        legal_refs=_LEGAL_REFS,
        source_refs=_SOURCE_REFS,
    )
    return evidence.rows[0]


def test_an_iva_operation_date_change_alone_leaves_the_accrual_date_alone(operation: PinnedAuthorityOperation) -> None:
    """The two dates are separate facts: moving the IVA devengo never rewrites the Renta one."""
    stated = _purchase().model_copy(update={"accrual_date": date(2026, 3, 30)})
    moved = stated.model_copy(update={"operation_date": date(2026, 4, 2)})
    assert moved.accrual_date == stated.accrual_date == date(2026, 3, 30)
    assert row_fingerprint(moved, field_set_version=6) != row_fingerprint(stated, field_set_version=6)
    assert row_fingerprint(moved) != row_fingerprint(stated)

    before_row = _evidence_row_of(stated, authority=operation)
    after_row = _evidence_row_of(moved, authority=operation)
    assert before_row.accrual_date == after_row.accrual_date == "2026-03-30"
    assert before_row.operation_date is None
    assert after_row.operation_date == "2026-04-02"


def test_the_evidence_row_carries_the_stated_accrual_date_and_an_older_row_loads_without_it(
    operation: PinnedAuthorityOperation,
) -> None:
    purchase = _purchase()
    stated = purchase.model_copy(update={"accrual_date": date(2026, 3, 30)})
    assert _evidence_row_of(purchase, authority=operation).accrual_date is None
    assert _evidence_row_of(stated, authority=operation).accrual_date == "2026-03-30"
    older = {
        key: value
        for key, value in _evidence_row_of(purchase, authority=operation).model_dump().items()
        if key != "accrual_date"
    }
    assert LedgerEvidenceRow.model_validate(older).accrual_date is None


def test_a_v6_snapshot_stays_quiet_on_an_accrual_date_and_a_current_one_drifts(
    operation: PinnedAuthorityOperation,
) -> None:
    before = _purchase()
    stated = before.model_copy(update={"accrual_date": date(2026, 3, 30)})
    v6 = _sealed_under_v6(before, authority=operation)
    assert v6.fingerprint_field_set_version == 6
    narrower = evaluate_ledger_filing_staleness(v6, _catalogue(stated, authority=operation))
    assert narrower.is_stale is False
    assert narrower.covers_current_fact_set is False
    current = evaluate_ledger_filing_staleness(
        _snapshot_of(before, authority=operation), _catalogue(stated, authority=operation)
    )
    assert current.is_stale is True
    assert current.changed == (before.transaction_id,)


def _sealed_under_v6(transaction: Transaction, *, authority: GovernedFactSource) -> LedgerFilingSnapshot:
    live = _snapshot_of(transaction, authority=authority)
    return live.model_copy(
        update={
            "fingerprint_field_set_version": 6,
            "rows": tuple(
                row.model_copy(update={"fingerprint": row_fingerprint(transaction, field_set_version=6)})
                for row in live.rows
            ),
        },
    )


@pytest.mark.parametrize("version", [1, 2, 3, 5])
def test_a_stated_vehicle_use_is_drift_under_v6_and_quiet_under_every_older_field_set(version: int) -> None:
    purchase = _purchase()
    stated = purchase.model_copy(update={"iva_vehicle_use": IvaVehicleUse.SURVEILLANCE})
    assert row_fingerprint(stated, field_set_version=version) == row_fingerprint(purchase, field_set_version=version)
    assert row_fingerprint(stated, field_set_version=6) != row_fingerprint(purchase, field_set_version=6)


def _sealed_under_v5(transaction: Transaction, *, authority: GovernedFactSource) -> LedgerFilingSnapshot:
    """A snapshot as the V5 build wrote it: V5 hashes under a V5 stamp."""
    live = _snapshot_of(transaction, authority=authority)
    return live.model_copy(
        update={
            "fingerprint_field_set_version": 5,
            "rows": tuple(
                row.model_copy(update={"fingerprint": row_fingerprint(transaction, field_set_version=5)})
                for row in live.rows
            ),
        },
    )


def test_a_v5_snapshot_stays_quiet_on_a_vehicle_use_and_on_an_untouched_row(
    operation: PinnedAuthorityOperation,
) -> None:
    """Stored V5 anchors are compared under V5 forever: no false drift, no rehash."""
    before = _purchase()
    stated = before.model_copy(update={"iva_vehicle_use": IvaVehicleUse.SURVEILLANCE})

    untouched = evaluate_ledger_filing_staleness(
        _sealed_under_v5(before, authority=operation), _catalogue(before, authority=operation)
    )
    assert untouched.is_stale is False
    assert untouched.unchanged == (before.transaction_id,)

    narrower = evaluate_ledger_filing_staleness(
        _sealed_under_v5(before, authority=operation), _catalogue(stated, authority=operation)
    )
    assert narrower.is_stale is False
    assert narrower.covers_current_fact_set is False


def test_a_v5_snapshot_still_detects_drift_in_a_v5_fact(operation: PinnedAuthorityOperation) -> None:
    before = _purchase()
    after = before.model_copy(update={"operation_date": date(2026, 3, 30)})
    verdict = evaluate_ledger_filing_staleness(
        _sealed_under_v5(before, authority=operation), _catalogue(after, authority=operation)
    )
    assert verdict.is_stale is True
    assert verdict.changed == (before.transaction_id,)


def test_a_current_snapshot_drifts_when_the_stated_vehicle_use_changes(operation: PinnedAuthorityOperation) -> None:
    before = _purchase()
    stated = before.model_copy(update={"iva_vehicle_use": IvaVehicleUse.SURVEILLANCE})
    verdict = evaluate_ledger_filing_staleness(
        _snapshot_of(before, authority=operation), _catalogue(stated, authority=operation)
    )
    assert verdict.is_stale is True
    assert verdict.changed == (before.transaction_id,)
    assert verdict.covers_current_fact_set is True


def _with_admission_facts(transaction: Transaction) -> Transaction:
    return transaction.model_copy(
        update={
            "investment_asset_id": "bien-inversion-0001",
            "counterparty_identification_state": EUMemberState.from_registry("fr"),
        },
    )


def _rendered(transaction: Transaction, path: str) -> str:
    """Render one field the way stored V1/V2 hashes rendered it, written out independently."""
    target: object = transaction
    for attr in path.split("."):
        target = None if target is None else getattr(target, attr)
    if target is None:
        return ""
    if isinstance(target, date):
        return target.isoformat()
    inner = getattr(target, "value", None)
    return inner if isinstance(inner, str) else str(target)


def test_v2_was_not_widened_in_place_so_its_hashes_ignore_the_v3_facts() -> None:
    """A V2 hash recomputed today must equal the one an older build sealed."""
    before = _purchase()
    after = _with_admission_facts(before)
    v2_canonical = "|".join(f"{label}={_rendered(before, path)}" for label, path in FINGERPRINT_FIELDS_V2)
    assert row_fingerprint(after, field_set_version=2) == sha256_hex(v2_canonical.encode("utf-8"))
    assert row_fingerprint(before, field_set_version=2) == row_fingerprint(after, field_set_version=2)
    assert row_fingerprint(before, field_set_version=1) == row_fingerprint(after, field_set_version=1)
    assert row_fingerprint(before, field_set_version=3) != row_fingerprint(after, field_set_version=3)


def test_the_v3_canonical_string_renders_each_admission_fact_by_its_value() -> None:
    """The hashed form is the V2 string plus two ``label=value`` pairs, in order."""
    transaction = _with_admission_facts(_purchase())
    v2_canonical = "|".join(f"{label}={_rendered(transaction, path)}" for label, path in FINGERPRINT_FIELDS_V2)
    expected = sha256_hex(
        f"{v2_canonical}|investment_asset_id=bien-inversion-0001|counterparty_identification_state=fr".encode(),
    )
    assert row_fingerprint(transaction, field_set_version=3) == expected


def _sealed_under_v2(transaction: Transaction, *, authority: GovernedFactSource) -> LedgerFilingSnapshot:
    """A snapshot as the previous build wrote them: V2 hashes under a V2 stamp."""
    live = _snapshot_of(transaction, authority=authority)
    return live.model_copy(
        update={
            "fingerprint_field_set_version": 2,
            "rows": tuple(
                row.model_copy(update={"fingerprint": row_fingerprint(transaction, field_set_version=2)})
                for row in live.rows
            ),
        },
    )


@pytest.mark.parametrize(
    "update",
    [
        {"investment_asset_id": "bien-inversion-0001"},
        {"counterparty_identification_state": EUMemberState.from_registry("fr")},
    ],
    ids=["investment_asset_id", "counterparty_identification_state"],
)
def test_a_v2_snapshot_stays_quiet_on_a_v3_fact_and_says_it_is_narrower(
    update: dict[str, object], operation: PinnedAuthorityOperation
) -> None:
    """Stored V2 anchors are compared under V2 forever: no false drift, no rehash."""
    before = _purchase()
    after = before.model_copy(update=update)

    historical = evaluate_ledger_filing_staleness(
        _sealed_under_v2(before, authority=operation), _catalogue(after, authority=operation)
    )
    assert historical.is_stale is False
    assert historical.unchanged == (before.transaction_id,)
    assert historical.covers_current_fact_set is False

    current = evaluate_ledger_filing_staleness(
        _snapshot_of(before, authority=operation), _catalogue(after, authority=operation)
    )
    assert current.is_stale is True
    assert current.changed == (before.transaction_id,)
    assert current.covers_current_fact_set is True


def test_a_v2_snapshot_still_detects_drift_in_a_v2_fact(operation: PinnedAuthorityOperation) -> None:
    before = _purchase()
    after = before.model_copy(
        update={"input_classification": InputClassification.from_registry("exclusively_non_deductible")},
    )
    verdict = evaluate_ledger_filing_staleness(
        _sealed_under_v2(before, authority=operation), _catalogue(after, authority=operation)
    )
    assert verdict.is_stale is True
    assert verdict.changed == (before.transaction_id,)
    assert verdict.covers_current_fact_set is False


def test_a_version_this_build_does_not_know_is_refused_not_approximated() -> None:
    """A snapshot from a newer build must not be compared under a narrower set."""
    with pytest.raises(ModeloValidationError, match="unknown to this build"):
        row_fingerprint(_purchase(), field_set_version=99)
    with pytest.raises(ModeloValidationError, match="unknown to this build"):
        row_fingerprint(_purchase(), field_set_version=13)


def test_a_stored_snapshot_stamped_with_an_unknown_version_is_refused_at_comparison(
    operation: PinnedAuthorityOperation,
) -> None:
    purchase = _purchase()
    unknown = _snapshot_of(purchase, authority=operation).model_copy(update={"fingerprint_field_set_version": 13})
    with pytest.raises(ModeloValidationError, match=r"known versions are \[1, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12\]"):
        evaluate_ledger_filing_staleness(unknown, _catalogue(purchase, authority=operation))


def test_a_reclassified_deduction_is_drift_under_v2_and_invisible_under_v1(operation: PinnedAuthorityOperation) -> None:
    """The closed gap, and the deliberate preservation of the old answer.

    ``input_classification`` decides what a row deducts and carries no
    arithmetic identity, so it can move while every amount stays put. That is
    the shape V1 could not see and V2 can. The V1 snapshot keeps answering as
    it always did, because restating it would claim the wider facts had been
    checked when the filing was sealed, which nobody knows.
    """
    before = _purchase()
    assert before.input_classification is None
    after = before.model_copy(
        update={"input_classification": InputClassification.from_registry("exclusively_non_deductible")}
    )
    live = _catalogue(after, authority=operation)

    current = evaluate_ledger_filing_staleness(_snapshot_of(before, authority=operation), live)
    assert current.is_stale is True
    assert current.changed == (before.transaction_id,)
    assert current.covers_current_fact_set is True

    historical = evaluate_ledger_filing_staleness(_sealed_under_v1(before, authority=operation), live)
    assert historical.is_stale is False
    assert historical.covers_current_fact_set is False


def test_an_untouched_ledger_does_not_restate_a_v1_snapshot(operation: PinnedAuthorityOperation) -> None:
    """The mass-false-alarm case: versioning exists to make this stay quiet."""
    purchase = _purchase()
    verdict = evaluate_ledger_filing_staleness(
        _sealed_under_v1(purchase, authority=operation), _catalogue(purchase, authority=operation)
    )
    assert verdict.is_stale is False
    assert verdict.changed == ()
    assert verdict.removed == ()
    assert verdict.unchanged == (purchase.transaction_id,)
    assert verdict.covers_current_fact_set is False


def test_a_surcharge_that_drifts_alone_is_seen_by_v2_and_marks_the_row(operation: PinnedAuthorityOperation) -> None:
    """The ledger holds a surcharge the amount does not include, so only V1 is blind to it.

    Carved out of the cuota, the surcharge moves an amount V1 already watched.
    Added beside an unchanged cuota it moves nothing V1 watches; V2 sees it, and
    the row carries the mark that keeps it out of a declaration.
    """
    before = _purchase()
    carved = before.model_copy(update={"iva_amount": Decimal("31.60"), "recargo_amount": Decimal("10.40")})
    assert row_fingerprint(before, field_set_version=2) != row_fingerprint(carved, field_set_version=2)
    assert row_fingerprint(before, field_set_version=1) != row_fingerprint(carved, field_set_version=1)

    added = before.model_copy(update={"recargo_amount": Decimal("10.40")})
    live = _catalogue(added, authority=operation)
    assert row_fingerprint(before, field_set_version=1) == row_fingerprint(added, field_set_version=1)
    assert evaluate_ledger_filing_staleness(_snapshot_of(before, authority=operation), live).is_stale is True
    found = amount_inconsistency(live.transactions[added.transaction_id], authority=operation)
    assert found is not None
    assert (found.field, found.locale_key) == ("taxable_base", GROSS_DOES_NOT_RECONSTITUTE_LOCALE_KEY)
    # 200.00 + 42.00 + 10.40 against the 242.00 that moved.
    assert (found.context["reconstituted"], found.context["expected"]) == (Decimal("252.40"), Decimal("242.00"))


def test_a_new_capture_stamps_the_current_version_on_snapshot_and_evidence(operation: PinnedAuthorityOperation) -> None:
    """Evidence and snapshot must agree, or the bundle explains the wrong facts."""
    purchase = _purchase()
    snapshot = _snapshot_of(purchase, authority=operation)
    evidence = compute_ledger_filing_evidence(
        source_transaction_ids=[purchase.transaction_id],
        catalogue=_catalogue(purchase, authority=operation),
        snapshot_fingerprint=snapshot.snapshot_fingerprint,
        captured_at=_CAPTURED_AT,
        legal_refs=_LEGAL_REFS,
        source_refs=_SOURCE_REFS,
    )
    assert snapshot.fingerprint_field_set_version == CURRENT_FINGERPRINT_FIELD_SET_VERSION
    assert evidence.fingerprint_field_set_version == CURRENT_FINGERPRINT_FIELD_SET_VERSION


def test_the_widened_facts_reach_the_exported_evidence_row(operation: PinnedAuthorityOperation) -> None:
    """The record mirrors the fingerprint, so widening one widens both."""
    declared = _purchase().model_copy(
        update={"input_classification": InputClassification.from_registry("exclusively_non_deductible")},
    )
    evidence = compute_ledger_filing_evidence(
        source_transaction_ids=[declared.transaction_id],
        catalogue=_catalogue(declared, authority=operation),
        snapshot_fingerprint="f" * 64,
        captured_at=_CAPTURED_AT,
        legal_refs=_LEGAL_REFS,
        source_refs=_SOURCE_REFS,
    )
    assert (
        evidence.rows[0].input_classification == InputClassification.from_registry("exclusively_non_deductible").value
    )


def test_the_v3_admission_facts_reach_the_exported_evidence_row(operation: PinnedAuthorityOperation) -> None:
    declared = _with_admission_facts(_purchase())
    evidence = compute_ledger_filing_evidence(
        source_transaction_ids=[declared.transaction_id],
        catalogue=_catalogue(declared, authority=operation),
        snapshot_fingerprint="f" * 64,
        captured_at=_CAPTURED_AT,
        legal_refs=_LEGAL_REFS,
        source_refs=_SOURCE_REFS,
    )
    (row,) = evidence.rows
    assert row.investment_asset_id == "bien-inversion-0001"
    assert row.counterparty_identification_state == "fr"
    assert row.fingerprint == row_fingerprint(declared, field_set_version=CURRENT_FINGERPRINT_FIELD_SET_VERSION)


@pytest.mark.parametrize("version", [1, 2])
def test_a_bundle_stored_before_v3_hydrates_unchanged_and_compares_under_its_own_version(
    version: int, operation: PinnedAuthorityOperation
) -> None:
    """A persisted pre-V3 bundle carries no V3 keys; it must load and keep its answer."""
    purchase = _purchase()
    fingerprint = row_fingerprint(purchase, field_set_version=version)
    stored_json = json.dumps(
        {
            "snapshot_fingerprint": "f" * 64,
            "captured_at": _CAPTURED_AT.isoformat(),
            "fingerprint_field_set_version": version,
            "rows": [
                {
                    "transaction_id": purchase.transaction_id,
                    "fingerprint": fingerprint,
                    "booked_date": "2026-02-10",
                    "value_date": "2026-02-10",
                    "amount": "242.00",
                    "currency": "EUR",
                    "direction": purchase.direction.value,
                    "business_classification": purchase.business_classification.value,
                    "taxable_base": "200.00",
                    "iva_rate": "0.21",
                    "iva_amount": "42.00",
                    "lifecycle_state": purchase.lifecycle_state.value,
                    "legal_refs": list(_LEGAL_REFS),
                    "source_refs": list(_SOURCE_REFS),
                },
            ],
        },
    )
    stored = LedgerFilingEvidence.model_validate_json(stored_json)
    (row,) = stored.rows
    assert stored.fingerprint_field_set_version == version
    assert row.investment_asset_id is None
    assert row.counterparty_identification_state is None

    stored_snapshot = LedgerFilingSnapshot.model_validate_json(
        json.dumps(
            {
                "rows": [{"transaction_id": row.transaction_id, "fingerprint": row.fingerprint}],
                "snapshot_fingerprint": "f" * 64,
                "captured_at": _CAPTURED_AT.isoformat(),
                "fingerprint_field_set_version": version,
            },
        ),
    )
    verdict = evaluate_ledger_filing_staleness(
        stored_snapshot, _catalogue(_with_admission_facts(purchase), authority=operation)
    )
    assert verdict.is_stale is False
    assert verdict.unchanged == (purchase.transaction_id,)
    assert verdict.covers_current_fact_set is False
