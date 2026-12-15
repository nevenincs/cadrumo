"""Visible gaps, complete captured facts and explicit review navigation."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest

from .....core.external_constants import OutputLanguage
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....export.review_snapshot import ReviewSnapshot, ReviewSnapshotContent, ReviewSourceKind, seal_review_snapshot
from ..records import SheetExportPlan, SheetReviewMetadata, TabName
from ..review_workbook import build_review_workbook
from .review_fixture import review_snapshot

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _render(snapshot: ReviewSnapshot, *, authority: PinnedAuthorityOperation) -> SheetExportPlan[SheetReviewMetadata]:
    return build_review_workbook(
        snapshot,
        publication_id=UUID(int=2),
        exported_at=datetime(2026, 10, 5, tzinfo=UTC),
        label=lambda key: key,
        language=OutputLanguage.ES,
        authority=authority,
    )


def _row(plan: SheetExportPlan[SheetReviewMetadata], tab: TabName, row: int) -> dict[str, object]:
    headers = {
        cell.address.column: str(cell.value)
        for cell in plan.value_cells
        if cell.address.tab is tab and cell.address.row == 4
    }
    return {
        headers[cell.address.column]: cell.value
        for cell in plan.value_cells
        if cell.address.tab is tab and cell.address.row == row
    }


def test_optional_uncaptured_facts_stay_distinct_from_zero_and_empty_text(operation: PinnedAuthorityOperation) -> None:
    snapshot = review_snapshot()
    original = snapshot.ledger_rows[0]
    ledger = type(original).model_validate(
        {**original.model_dump(), "value_in_eur": Decimal("0.00"), "recargo_amount": Decimal("0.000")}
    )
    content = ReviewSnapshotContent.model_validate(
        {**snapshot.model_dump(exclude={"snapshot_digest"}), "ledger_rows": (ledger,)}
    )
    plan = _render(seal_review_snapshot(content), authority=operation)
    row = _row(plan, TabName.DETALLE, 5)
    assert row["value_date"] is None
    assert row["fx_rate"] is None
    assert row["eur_value"] == Decimal("0.00")
    assert row["recargo_amount"] == Decimal("0.000")
    assert row["description"] == ""
    assert all(
        cell.value is None
        for cell in plan.value_cells
        if cell.address.tab is TabName.ENTRADAS and cell.address.row >= 5
    )


def test_ledger_details_say_tokens_in_words_and_carry_no_identifiers(operation: PinnedAuthorityOperation) -> None:
    snapshot = review_snapshot()
    original = snapshot.ledger_rows[0]
    ledger = type(original).model_validate(
        {
            **original.model_dump(),
            "description": "=external text",
            "usage_ratio_id": "ratio-1",
            "deduction_fact_kind": "domestic_current",
            "prorrata_sector_id": "sector-1",
            "fx_rate": Decimal("1.12345678901234567890"),
            "business_pct": Decimal("0.6000"),
            "iva_rate": Decimal("0.2100"),
            "iva_category": "domestic_general",
            "m210_payer_id": "payer-1",
            "purchase_invoice_evidence_id": "purchase-evidence-1",
        }
    )
    content = ReviewSnapshotContent.model_validate(
        {**snapshot.model_dump(exclude={"snapshot_digest"}), "ledger_rows": (ledger,)}
    )
    plan = _render(seal_review_snapshot(content), authority=operation)
    row = _row(plan, TabName.DETALLE, 5)
    assert row["description"] == "=external text"
    assert row["direction"] == "value:direction:outflow"
    assert row["classification"] == "value:classification:business"
    assert row["deduction_fact_kind"] == "value:deduction_fact_kind:domestic_current"
    assert row["iva_category"] == "value:iva_category:domestic_general"
    assert row["lifecycle_state"] == "value:lifecycle:confirmed"
    assert row["fx_rate"] == Decimal("1.12345678901234567890")
    assert row["iva_rate"] == Decimal("0.2100")
    assert row["documents"] == Decimal(2)
    visible = {str(cell.value) for cell in plan.value_cells}
    for identifier in ("1" * 64, "f" * 64, "ratio-1", "sector-1", "payer-1", "purchase-evidence-1", "invoice-1"):
        assert not any(identifier in text for text in visible)
    assert not plan.formula_cells


def test_a_saved_decimal_is_the_saved_number_with_no_technical_text_beside_it(
    operation: PinnedAuthorityOperation,
) -> None:
    plan = _render(review_snapshot(amount="1E+3"), authority=operation)
    row = _row(plan, TabName.CALCULOS, 5)
    assert row["result_amount"] == Decimal("1E+3")
    assert "1E+3" not in row.values()


def test_unreferenced_ledger_contribution_does_not_claim_result_support(operation: PinnedAuthorityOperation) -> None:
    snapshot = review_snapshot(ledger_only=True)
    plan = _render(snapshot, authority=operation)
    assert _row(plan, TabName.DETALLE, 5)["results"] == "unattributed"
    assert _row(plan, TabName.PROVENANCE, 5)["results"] == "unattributed"
    assert TabName.CALCULOS not in plan.tabs


def test_movement_names_the_casillas_it_feeds_and_documents_name_their_movement(
    operation: PinnedAuthorityOperation,
) -> None:
    plan = _render(review_snapshot(), authority=operation)
    assert _row(plan, TabName.DETALLE, 5)["results"] == "casilla 29"
    source = _row(plan, TabName.PROVENANCE, 5)
    assert source["results"] == "casilla 29"
    assert source["source_kind"] == "source_kind_ledger_row"
    assert source["movement"] == '2026-01-12 · =IMPORTXML("https://example.invalid", "x")'
    inventory = _row(plan, TabName.EVIDENCIA, 5)
    assert inventory["document"] == "document 1"
    assert inventory["movement"] == '2026-01-12 · =IMPORTXML("https://example.invalid", "x")'
    assert inventory["availability"] == "evidence_missing"


def test_linked_invoice_is_named_by_number_and_counterparty_or_said_to_have_none(
    operation: PinnedAuthorityOperation,
) -> None:
    snapshot = review_snapshot()
    original = snapshot.ledger_rows[0]
    ledger = type(original).model_validate({**original.model_dump(), "invoice_id": "invoice-1"})
    content = ReviewSnapshotContent.model_validate(
        {**snapshot.model_dump(exclude={"snapshot_digest"}), "ledger_rows": (ledger,)}
    )
    sealed = seal_review_snapshot(content)
    named = build_review_workbook(
        sealed,
        publication_id=UUID(int=2),
        exported_at=datetime.fromtimestamp(1_780_000_000, UTC),
        label=lambda key: key,
        language=OutputLanguage.ES,
        invoice_names={"invoice-1": "F-12 · Proveedora SL · 2026-01-10"},
        authority=operation,
    )
    assert _row(named, TabName.DETALLE, 5)["linked_invoice"] == "F-12 · Proveedora SL · 2026-01-10"
    assert _row(_render(sealed, authority=operation), TabName.DETALLE, 5)["linked_invoice"] == "linked_invoice_unnamed"


@pytest.mark.parametrize("kind", (ReviewSourceKind.MANUAL_INPUT, ReviewSourceKind.ADJUSTMENT, ReviewSourceKind.INVOICE))
def test_non_ledger_sources_say_their_kind_and_keep_the_saved_value(
    kind: ReviewSourceKind, operation: PinnedAuthorityOperation
) -> None:
    snapshot = review_snapshot()
    original = snapshot.contributions[0]
    contribution = type(original).model_validate(
        {**original.model_dump(), "kind": kind, "source_id": "captured-non-ledger", "source_revision": None}
    )
    content = ReviewSnapshotContent.model_validate(
        {**snapshot.model_dump(exclude={"snapshot_digest"}), "contributions": (contribution,)}
    )
    plan = _render(seal_review_snapshot(content), authority=operation)
    source = _row(plan, TabName.PROVENANCE, 5)
    assert source["source_kind"] == "source_kind_" + kind.value
    assert source["movement"] == "not_ledger_source"
    assert source["results"] == "casilla 29"
    assert _row(plan, TabName.CALCULOS, 5)["source_kind"] == "source_kind_" + kind.value
    assert _row(plan, TabName.DETALLE, 5)["results"] == "unattributed"
    assert _row(plan, TabName.CALCULOS, 5)["result_amount"] == Decimal("25.20")
    assert not any("captured-non-ledger" in str(cell.value) for cell in plan.value_cells)


def test_empty_sections_disclose_empty_snapshot_without_dummy_data_rows(operation: PinnedAuthorityOperation) -> None:
    original = review_snapshot(ledger_only=True)
    plan = _render(seal_review_snapshot(ReviewSnapshotContent(selection=original.selection)), authority=operation)
    for tab in (TabName.DETALLE, TabName.PROVENANCE, TabName.EVIDENCIA):
        notice = next(cell.value for cell in plan.value_cells if cell.address.tab is tab and cell.address.row == 2)
        assert isinstance(notice, str) and "no_captured_rows" in notice
        assert not [cell for cell in plan.value_cells if cell.address.tab is tab and cell.address.row >= 5]
    assert _row(plan, TabName.ENTRADAS, 5)["finding"] is None


def test_dense_output_refuses_instead_of_dropping_captured_rows(operation: PinnedAuthorityOperation) -> None:
    snapshot = review_snapshot(ledger_only=True)
    original = snapshot.ledger_rows[0]
    rows = tuple(
        type(original)(**{**original.model_dump(), "transaction_id": f"{index:064x}"}) for index in range(10_000)
    )
    content = ReviewSnapshotContent(selection=snapshot.selection, ledger_rows=rows)
    with pytest.raises(ValueError, match="output limits"):
        _render(seal_review_snapshot(content), authority=operation)
