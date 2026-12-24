"""A period's IVA aggregation from kept months is the aggregation a reading of every row gives.

The kept months are read and written over real encrypted storage, and each
test compares the two aggregations of the same stored ledger as their whole
serialized form. The ledger holds what a kept row cannot answer for on its
own: a cash-accounting purchase whose devengo falls in another quarter than
its filing month, an issued row whose box turns on the one-stop-shop
statement, the parts of a split payment, a bien de inversión and its register
record, a movement an invoice names and a movement an unlinked invoice
already declares. The months derived again are recorded, so a read that should
derive none, or one, is seen to.
"""

from __future__ import annotations

import json
import logging
import zlib
from collections.abc import Callable, Iterable
from datetime import date
from decimal import Decimal
from typing import Any, override

import pytest
from pydantic import TypeAdapter

from .....application.aggregation.iva_ledger import (
    aggregate_iva_ledger_observations_from_repositories,
    iva_ledger_aggregation_from_every_row,
)
from .....application.aggregation.iva_one_stop_shop_gate import OneStopShopUnregisteredOn
from .....application.aggregation.iva_row_months import (
    IVA_ROW_MONTHS_DERIVATION,
    KeptIvaRow,
    iva_row_months_inputs,
    kept_iva_row,
    prepare_iva_row_months,
)
from .....application.aggregation.source_mesh import CalculationSourceDiagnostic
from .....application.modelo.diagnostic_row_subjects import with_row_subjects
from .....application.modelo.transaction_catalogue_cache import MemoizedTransactionCatalogueRepository
from .....core.config import override_settings
from .....core.hashing import content_hash_hex
from .....core.period import Period
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.transactions.models import TransactionCatalogue
from ...storage.sql.secure_objects import SecureObjectRepository
from ..prorrata_register import ProrrataRegisterRepository
from ..transactions import TransactionCatalogueRepository
from .kept_row_months_support import (
    RecordingRows,
    StoredLedger,
    cash_accounting_purchase,
    investment_register,
    month_of,
    monthly_purchase,
    monthly_sale,
    newest_year,
    refused_deduction,
    row_with,
    synthetic_invoices,
    synthetic_ledger,
)
from .ledger_action_persistence_support import BUCKET_ID

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_ROWS: TypeAdapter[tuple[KeptIvaRow, ...]] = TypeAdapter(tuple[KeptIvaRow, ...])
_KEPT_LOGGER = "cadrumo.application.ledger.kept_row_months"


class _World(StoredLedger):
    """The stored ledger, aggregated from kept months and from every row."""

    def __init__(self, objects: SecureObjectRepository, operation: PinnedAuthorityOperation) -> None:
        super().__init__(objects, operation)
        self.register = investment_register(self.year)

    def kind(self, code: str) -> str:
        return f"iva-rows-{self.period(code).code}"

    def from_months(
        self, period: Period, *, unregistered_on: OneStopShopUnregisteredOn | None = None
    ) -> dict[str, Any]:
        return aggregate_iva_ledger_observations_from_repositories(
            bucket_id=BUCKET_ID,
            period=period,
            prorrata_register_repository=ProrrataRegisterRepository(bucket_id=BUCKET_ID, objects=self.objects),
            transaction_repository=self.rows,
            invoice_reader=self.invoices,
            investment_asset_register=self.register,
            investment_asset_profile_id=BUCKET_ID,
            one_stop_shop_unregistered_on=unregistered_on,
            operation=self.operation,
        ).model_dump(mode="json")

    def from_every_row(
        self, period: Period, *, unregistered_on: OneStopShopUnregisteredOn | None = None
    ) -> dict[str, Any]:
        return iva_ledger_aggregation_from_every_row(
            bucket_id=BUCKET_ID,
            period=period,
            repository=TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=self.objects),
            invoices=tuple(self.invoices.catalogue.values()),
            prorrata_apportionment=None,
            investment_asset_register=self.register,
            investment_asset_profile_id=BUCKET_ID,
            one_stop_shop_unregistered_on=unregistered_on,
            operation=self.operation,
        ).model_dump(mode="json")

    def assert_every_period_equal(self) -> None:
        for period in self.periods():
            assert self.from_months(period) == self.from_every_row(period), period.code

    def plant_rows(
        self,
        code: str,
        month: str,
        payload: bytes,
        *,
        inputs: str | None = None,
        derivation: str = IVA_ROW_MONTHS_DERIVATION,
    ) -> None:
        """Keep ``payload`` as the month's rows of the period, in the state the month is in now."""
        self.plant(
            self.kind(code),
            month,
            payload,
            inputs=iva_row_months_inputs(self.operation) if inputs is None else inputs,
            derivation=derivation,
        )

    def rows_bearing_nothing(self, month: str) -> bytes:
        """A month's kept rows as this code reads them, every one bearing nothing: readable, complete and wrong."""
        return zlib.compress(
            _ROWS.dump_json(
                tuple(
                    KeptIvaRow(
                        facts=kept_iva_row(row, period=self.period("1T"), operation=self.operation).facts,
                        included=False,
                        read_again=False,
                    )
                    for row in self.month_rows(month)
                )
            )
        )


@pytest.fixture
def world(secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation) -> _World:
    return _World(secure_objects, authority_operation)


def test_every_period_from_kept_months_is_the_period_from_every_row_and_derives_a_month_once(world: _World) -> None:
    expected = {period: world.from_every_row(period) for period in world.periods()}
    first_quarter, annual = world.period("1T"), world.period("0A")
    # The ledger exercises what the kept rows cannot answer for alone.
    assert expected[annual]["invoice_ids"]
    assert expected[annual]["double_counted_movements"]
    assert expected[annual]["exempt_category_purchases"]
    assert any(observation["investment_asset_id"] for observation in expected[annual]["observations"])
    assert any(
        observation["ledger_id"] == cash_accounting_purchase(world.year).transaction_id
        for observation in expected[first_quarter]["observations"]
    )
    assert expected[first_quarter] != expected[world.period("2T")]

    for period in world.periods():
        assert world.from_months(period) == expected[period], period.code
    derived = list(world.rows.store.derived)
    assert derived, "the months must have been derived and kept"

    world.rows.store.derived.clear()
    for period in world.periods():
        assert world.from_months(period) == expected[period], period.code
    assert world.rows.store.derived == []


def test_a_rewritten_row_derives_its_month_again_and_no_other(world: _World) -> None:
    world.assert_every_period_equal()
    before = world.from_every_row(world.period("1T"))
    world.rows.store.derived.clear()

    sale = world.stored(monthly_sale(world.year, 2).transaction_id)
    world.rows.replace_if_current_with_secure_object_writes(
        sale,
        row_with(sale, taxable_base=Decimal("900.00"), iva_amount=Decimal("189.00")),
        (),
        operation=world.operation,
    )

    after = world.from_every_row(world.period("1T"))
    assert after != before
    assert world.from_months(world.period("1T")) == after
    assert world.rows.store.derived == [date(world.year, 2, 1)]
    world.assert_every_period_equal()


def test_an_invoice_naming_another_movement_changes_the_period_without_deriving_a_month(world: _World) -> None:
    third_quarter = world.period("3T")
    before = world.from_months(third_quarter)
    world.assert_every_period_equal()
    world.rows.store.derived.clear()

    world.invoices.catalogue = synthetic_invoices(
        world.year, also_names=(monthly_purchase(world.year, 8).transaction_id,)
    )

    after = world.from_every_row(third_quarter)
    assert after != before
    assert world.from_months(third_quarter) == after
    world.assert_every_period_equal()
    assert world.rows.store.derived == []


def test_the_one_stop_shop_statement_is_read_at_every_read(world: _World) -> None:
    third_quarter = world.period("3T")
    unstated = world.from_months(third_quarter)
    world.rows.store.derived.clear()

    def stated(_on: date) -> bool:
        return True

    expected = world.from_every_row(third_quarter, unregistered_on=stated)
    assert expected != unstated
    assert world.from_months(third_quarter, unregistered_on=stated) == expected
    assert world.from_months(third_quarter) == unstated
    assert world.rows.store.derived == []


def test_months_kept_for_another_authority_derivation_or_language_are_never_served(world: _World) -> None:
    first_quarter = world.period("1T")
    expected = world.from_every_row(first_quarter)
    month = month_of(world.year, 2)
    wrong = world.rows_bearing_nothing(month)

    # Kept in the state the read finds, the planted month is served: the guard is all that refuses it below.
    world.from_months(first_quarter)
    world.plant_rows("1T", month, wrong)
    assert world.from_months(first_quarter) != expected

    for planted_as in ({"inputs": content_hash_hex("another authority generation")}, {"derivation": "an earlier one"}):
        world.plant_rows("1T", month, wrong, **planted_as)
        world.rows.store.derived.clear()
        assert world.from_months(first_quarter) == expected, planted_as
        assert world.rows.store.derived == [date(world.year, 2, 1)]

    world.rows.store.derived.clear()
    with override_settings(cadrumo_output_language="en"):
        in_english = world.from_every_row(first_quarter)
        assert world.from_months(first_quarter) == in_english
    assert len(world.rows.store.derived) == 3
    assert in_english != expected


def test_a_kept_month_that_cannot_be_used_is_named_and_derived_again(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    first_quarter = world.period("1T")
    expected = world.from_every_row(first_quarter)
    assert world.from_months(first_quarter) == expected
    month = month_of(world.year, 3)
    short = zlib.compress(
        _ROWS.dump_json(
            tuple(
                kept_iva_row(row, period=first_quarter, operation=world.operation) for row in world.month_rows(month)
            )[1:]
        )
    )

    for payload, reason in (
        (b"not what was kept", "unreadable"),
        (zlib.compress(b"[1]"), "unreadable"),
        (short, "row_count"),
    ):
        world.plant_rows("1T", month, payload)
        world.rows.store.derived.clear()
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger=_KEPT_LOGGER):
            assert world.from_months(first_quarter) == expected
        assert world.rows.store.derived == [date(world.year, 3, 1)]
        assert [record.getMessage() for record in caplog.records if record.name == _KEPT_LOGGER] == [
            "a kept ledger month result could not be used and is derived again "
            f"kind={world.kind('1T')} month={month} reason={reason}"
        ]
        # What was derived again replaced what could not be used.
        world.rows.store.derived.clear()
        assert world.from_months(first_quarter) == expected
        assert world.rows.store.derived == []


def test_a_kept_month_whose_stored_bytes_were_altered_is_named_and_every_month_derived_again(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    first_quarter = world.period("1T")
    expected = world.from_every_row(first_quarter)
    assert world.from_months(first_quarter) == expected
    month = month_of(world.year, 1)
    world.alter_stored_bytes(world.kind("1T"), month)

    world.rows.store.derived.clear()
    with caplog.at_level(logging.WARNING, logger=_KEPT_LOGGER):
        assert world.from_months(first_quarter) == expected
    assert sorted(world.rows.store.derived) == [date(world.year, number, 1) for number in (1, 2, 3)]
    assert any(
        record.getMessage().startswith(
            f"kept ledger month results could not be read and are derived again kind={world.kind('1T')}"
        )
        for record in caplog.records
    )

    world.rows.store.derived.clear()
    assert world.from_months(first_quarter) == expected
    assert world.rows.store.derived == []


def test_keeping_a_month_is_not_among_the_writes_an_operation_admits(world: _World) -> None:
    first_quarter = world.period("1T")
    admitted: list[str] = []

    def admit(write: Callable[[], None]) -> None:
        admitted.append("commit")
        write()

    rows = TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=world.objects.with_mutation_writer(admit))

    aggregated = aggregate_iva_ledger_observations_from_repositories(
        bucket_id=BUCKET_ID,
        period=first_quarter,
        prorrata_register_repository=ProrrataRegisterRepository(bucket_id=BUCKET_ID, objects=world.objects),
        transaction_repository=rows,
        invoice_reader=world.invoices,
        investment_asset_register=world.register,
        investment_asset_profile_id=BUCKET_ID,
        one_stop_shop_unregistered_on=None,
        operation=world.operation,
    ).model_dump(mode="json")

    assert aggregated == world.from_every_row(first_quarter)
    months = [month_of(world.year, month) for month in (1, 2, 3)]
    assert sorted(world.rows.store.kept_results(world.kind("1T"), months)) == months
    assert admitted == []


class _CountingRows(RecordingRows):
    """The real repository, recording the ids of every row it decodes by id."""

    def __init__(self, objects: SecureObjectRepository) -> None:
        super().__init__(objects)
        self.decoded: list[str] = []

    @override
    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        wanted = tuple(transaction_ids)
        self.decoded.extend(wanted)
        return super().load_by_ids(wanted, operation=operation)


def test_a_note_names_a_kept_row_without_decoding_it_and_as_a_decoded_row_is_named(world: _World) -> None:
    first_quarter = world.period("1T")
    world.from_months(first_quarter)
    rows = _CountingRows(world.objects)
    one_operation = MemoizedTransactionCatalogueRepository(rows)
    aggregation = aggregate_iva_ledger_observations_from_repositories(
        bucket_id=BUCKET_ID,
        period=first_quarter,
        prorrata_register_repository=ProrrataRegisterRepository(bucket_id=BUCKET_ID, objects=world.objects),
        transaction_repository=one_operation,
        invoice_reader=world.invoices,
        investment_asset_register=world.register,
        investment_asset_profile_id=BUCKET_ID,
        one_stop_shop_unregistered_on=None,
        operation=world.operation,
    )
    assert aggregation.model_dump(mode="json") == world.from_every_row(first_quarter)
    kept_row = refused_deduction(world.year).transaction_id
    filed_elsewhere = monthly_sale(world.year, 9).transaction_id
    assert any(issue.transaction_id == kept_row for issue in aggregation.issues)
    notes = tuple(
        CalculationSourceDiagnostic(
            reason="source_domain_not_ready",
            source_kind="ledger_iva_aggregation",
            message="held",
            source_ref=f"transaction:{transaction_id}",
        )
        for transaction_id in (kept_row, filed_elsewhere)
    )

    rows.decoded.clear()
    named = with_row_subjects(notes, transactions=one_operation, invoices=world.invoices, operation=world.operation)

    # The quarter's kept months told of the first row; the second is filed in none of them and is read.
    assert rows.decoded == [filed_elsewhere]
    assert named == with_row_subjects(
        notes,
        transactions=TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=world.objects),
        invoices=world.invoices,
        operation=world.operation,
    )
    assert all(note.row is not None for note in named)


def test_a_ledger_whose_months_are_not_held_is_aggregated_from_every_row(world: _World) -> None:
    world.stop_holding_month_totals()

    world.assert_every_period_equal()
    assert world.rows.store.derived == []


def test_a_period_prepared_month_by_month_serves_a_read_at_any_point_and_leaves_it_nothing_to_derive(
    world: _World,
) -> None:
    annual = world.period("0A")
    expected = world.from_every_row(annual)
    asked: list[int] = []

    def for_two_months() -> bool:
        asked.append(len(asked))
        return len(asked) <= 2

    stopped = prepare_iva_row_months(world.rows, annual, operation=world.operation, going_on=for_two_months)

    assert not stopped
    prepared = sorted(world.rows.store.derived)
    assert prepared == [date(world.year, 1, 1), date(world.year, 2, 1)]
    # A read issued while the preparation is under way: the two months it kept are served, the rest derived.
    world.rows.store.derived.clear()
    assert world.from_months(annual) == expected
    assert world.rows.store.derived
    assert not set(world.rows.store.derived).intersection(prepared)

    for month in (1, 2, 3):
        world.plant_rows("0A", month_of(world.year, month), b"kept before the authority changed", inputs="earlier")
    world.rows.store.derived.clear()
    assert prepare_iva_row_months(world.rows, annual, operation=world.operation, going_on=lambda: True)
    assert sorted(world.rows.store.derived) == [date(world.year, month, 1) for month in (1, 2, 3)]
    world.rows.store.derived.clear()
    assert world.from_months(annual) == expected
    assert world.rows.store.derived == []


def test_a_ledger_whose_months_are_not_held_has_nothing_to_prepare(world: _World) -> None:
    world.stop_holding_month_totals()

    assert prepare_iva_row_months(world.rows, world.period("0A"), operation=world.operation, going_on=lambda: True)
    assert world.rows.store.derived == []


# What each derivation name derives from the synthetic ledger's rows, as a digest of the kept form
# and its schema. A digest moves only together with the name: months kept under a name are served
# for as long as the name stands, so a change in what is derived under an unchanged name would
# serve months derived the earlier way.
_DERIVED_AS = {"2": "eeec8d283f1ae7f5f0b052f5e3f056cadad074d887977e3945456429d22df2b9"}


def test_what_is_derived_under_a_derivation_name_does_not_change(authority_operation: PinnedAuthorityOperation) -> None:
    year = newest_year()
    rows = sorted(
        (row for row in synthetic_ledger(year) if row.raw.booked_date.year == year),
        key=lambda row: row.raw.provider_transaction_id or "",
    )
    with override_settings(cadrumo_output_language="es"):
        derived = "\n".join(
            _ROWS.dump_json(
                tuple(
                    kept_iva_row(row, period=Period.from_year_and_code(year, code), operation=authority_operation)
                    for row in rows
                )
            ).decode()
            for code in ("1T", "0A")
        )
    # The rows are dated in the newest supported year, which moves; what is derived from them does not.
    for row in rows:
        derived = derived.replace(row.transaction_id, row.raw.provider_transaction_id or "")
    derived = derived.replace(str(year), "Y")
    digest = content_hash_hex(json.dumps(_ROWS.json_schema(), sort_keys=True) + derived)

    assert _DERIVED_AS.get(IVA_ROW_MONTHS_DERIVATION) == digest, (
        "what a kept month of IVA rows is derived as changed: give IVA_ROW_MONTHS_DERIVATION a new name "
        f"and record {digest} under it"
    )
