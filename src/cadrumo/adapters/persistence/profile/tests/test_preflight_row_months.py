"""A period's ledger preflight from kept months is the report a reading of every row gives.

The kept months are read and written over real encrypted storage, and each
test compares the two reports of the same stored ledger as their whole
serialized form. Beside the synthetic ledger's rows, a utility bill takes a
home-office usage ratio, whose findings come from the profile. The months
derived again are recorded, so a preflight that should derive none, or one, is
seen to.
"""

from __future__ import annotations

import json
import logging
import zlib
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import TypeAdapter

from .....application.aggregation.tests.ledger_transaction_support import iva_transaction
from .....application.ledger.preflight import (
    HomeOfficeRatioScreen,
    LedgerPreflightIssueReason,
    load_period_preflight_catalogue,
    preflight_ledger_tax_readiness,
)
from .....application.ledger.preflight_row_months import (
    PREFLIGHT_ROW_MONTHS_DERIVATION,
    KeptPreflightRow,
    kept_preflight_row,
    preflight_row_months_inputs,
    prepare_preflight_row_months,
)
from .....core.config import override_settings
from .....core.hashing import content_hash_hex
from .....core.period import Period
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.categories.spending_category import SpendingCategory
from .....domain.transactions.enums import BusinessClassification, TransactionDirection
from .....domain.transactions.models import Transaction
from .....domain.usage_ratios.model import UsageRatioProfile
from .....domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.tests.profile_capsule_runtime import seed_test_profile_record
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..transactions import TransactionCatalogueRepository
from ..usage_ratios import load_usage_ratios, save_usage_ratios_with_secure_object_writes
from .kept_row_months_support import (
    StoredLedger,
    month_of,
    monthly_purchase,
    newest_year,
    row_with,
    synthetic_invoices,
    synthetic_ledger,
)
from .ledger_action_persistence_support import BUCKET_ID

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_ROWS: TypeAdapter[tuple[KeptPreflightRow, ...]] = TypeAdapter(tuple[KeptPreflightRow, ...])
_KEPT_LOGGER = "cadrumo.application.ledger.kept_row_months"
_HOME_OFFICE = "suministros_home_office_internet"


def _home_office_bill(year: int) -> Transaction:
    return row_with(
        iva_transaction(
            f"internet-{year}",
            direction=TransactionDirection.OUTGOING,
            amount=Decimal("48.40"),
            taxable_base=Decimal("40.00"),
            iva_amount=Decimal("8.40"),
            booked_date=date(year, 3, 4),
        ),
        business_classification=BusinessClassification.MIXED,
        business_pct=Decimal("0.30"),
        category_id=_HOME_OFFICE,
        usage_ratio_id=_HOME_OFFICE,
    )


class _World(StoredLedger):
    """The stored ledger, checked from kept months and from every row."""

    def __init__(self, objects: SecureObjectRepository, operation: PinnedAuthorityOperation) -> None:
        super().__init__(objects, operation, more_rows=(_home_office_bill(newest_year()),))
        save_usage_ratios_with_secure_object_writes(
            UsageRatioProfile(ratios={SpendingCategory.from_registry(_HOME_OFFICE): Decimal("0.30")}),
            (),
            bucket_id=BUCKET_ID,
        )

    def kind(self, code: str) -> str:
        return f"preflight-rows-{self.period(code).code}"

    def from_months(self, period: Period) -> dict[str, Any]:
        return preflight_ledger_tax_readiness(
            bucket_id=BUCKET_ID,
            period=period,
            usage_ratio_profile_loader=load_usage_ratios,
            invoice_reader=self.invoices,
            operation=self.operation,
            transaction_repository=self.rows,
        ).model_dump(mode="json")

    def from_every_row(self, period: Period) -> dict[str, Any]:
        every_row = TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=self.objects)
        return preflight_ledger_tax_readiness(
            bucket_id=BUCKET_ID,
            period=period,
            usage_ratio_profile_loader=load_usage_ratios,
            invoice_reader=self.invoices,
            operation=self.operation,
            transaction_repository=every_row,
            catalogue=load_period_preflight_catalogue(every_row, period, operation=self.operation),
        ).model_dump(mode="json")

    def assert_every_period_equal(self) -> None:
        for period in self.periods():
            assert self.from_months(period) == self.from_every_row(period), period.code

    def kept_rows(self, month: str, code: str) -> tuple[KeptPreflightRow, ...]:
        screen = HomeOfficeRatioScreen(self.operation)
        return tuple(
            kept_preflight_row(row, period=self.period(code), home_office=screen, operation=self.operation)
            for row in self.month_rows(month)
        )

    def plant_rows(
        self,
        code: str,
        month: str,
        payload: bytes,
        *,
        inputs: str | None = None,
        derivation: str = PREFLIGHT_ROW_MONTHS_DERIVATION,
    ) -> None:
        """Keep ``payload`` as the month's rows of the period, in the state the month is in now."""
        self.plant(
            self.kind(code),
            month,
            payload,
            inputs=preflight_row_months_inputs(self.operation) if inputs is None else inputs,
            derivation=derivation,
        )

    def rows_with_nothing_found(self, month: str, code: str) -> bytes:
        """A month's kept rows as this code reads them, nothing found on any: readable, complete and wrong."""
        return zlib.compress(
            _ROWS.dump_json(
                tuple(row.model_copy(update={"issues": (), "read_again": False}) for row in self.kept_rows(month, code))
            )
        )


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    # The preflight reads the bucket's profile record, so the bucket is a whole profile of its own.
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile:
        yield profile.repository


@pytest.fixture
def world(secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation) -> _World:
    return _World(secure_objects, authority_operation)


def _reasons(report: dict[str, Any]) -> set[str]:
    return {issue["reason"] for issue in report["issues"]}


def test_a_period_prepared_month_by_month_serves_a_check_at_any_point_and_leaves_it_nothing_to_derive(
    world: _World,
) -> None:
    annual = world.period("0A")
    expected = world.from_every_row(annual)
    screen = HomeOfficeRatioScreen(world.operation)
    asked: list[int] = []

    def for_two_months() -> bool:
        asked.append(len(asked))
        return len(asked) <= 2

    stopped = prepare_preflight_row_months(
        world.rows, annual, home_office=screen, operation=world.operation, going_on=for_two_months
    )

    assert not stopped
    prepared = sorted(world.rows.store.derived)
    assert prepared == [date(world.year, 1, 1), date(world.year, 2, 1)]
    world.rows.store.derived.clear()
    assert world.from_months(annual) == expected
    assert world.rows.store.derived
    assert not set(world.rows.store.derived).intersection(prepared)

    world.rows.store.derived.clear()
    assert prepare_preflight_row_months(
        world.rows, annual, home_office=screen, operation=world.operation, going_on=lambda: True
    )
    assert world.rows.store.derived == []
    assert world.from_months(annual) == expected
    assert world.rows.store.derived == []


def test_every_period_from_kept_months_is_the_period_from_every_row_and_derives_a_month_once(world: _World) -> None:
    expected = {period: world.from_every_row(period) for period in world.periods()}
    annual = expected[world.period("0A")]
    # The ledger exercises what the kept rows cannot answer for alone.
    assert {
        LedgerPreflightIssueReason.CENSO_RATIO_MISMATCH.value,
        LedgerPreflightIssueReason.MOVEMENT_INVOICE_DOUBLE_COUNT.value,
        "one_stop_shop_registration_unstated",
    } <= _reasons(annual)
    assert annual["checked_transaction_count"] == len(
        [
            row
            for row in (*synthetic_ledger(world.year), _home_office_bill(world.year))
            if row.raw.booked_date.year == world.year
        ]
    )
    assert expected[world.period("1T")] != expected[world.period("2T")]

    for period in world.periods():
        assert world.from_months(period) == expected[period], period.code
    assert world.rows.store.derived, "the months must have been derived and kept"

    world.rows.store.derived.clear()
    for period in world.periods():
        assert world.from_months(period) == expected[period], period.code
    assert world.rows.store.derived == []


def test_a_rewritten_row_derives_its_month_again_and_no_other(world: _World) -> None:
    world.assert_every_period_equal()
    first_quarter = world.period("1T")
    before = world.from_every_row(first_quarter)
    world.rows.store.derived.clear()

    purchase = world.stored(monthly_purchase(world.year, 2).transaction_id)
    world.rows.replace_if_current_with_secure_object_writes(
        purchase, row_with(purchase, category_id=None), (), operation=world.operation
    )

    after = world.from_every_row(first_quarter)
    assert after != before
    assert world.from_months(first_quarter) == after
    assert world.rows.store.derived == [date(world.year, 2, 1)]
    world.assert_every_period_equal()


def test_an_invoice_naming_another_movement_changes_the_report_without_deriving_a_month(world: _World) -> None:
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


def test_what_the_profile_states_is_read_at_every_preflight(world: _World) -> None:
    annual = world.period("0A")
    # The language is settled apart from the profile, whose record names one of its own.
    with override_settings(cadrumo_output_language="es"):
        before = world.from_months(annual)
        world.rows.store.derived.clear()

        seed_test_profile_record(
            create_user_profile_record(
                context=world.operation.profile_create_context(),
                setup_state=ProfileSetupState.INCOMPLETE,
                profile_id=BUCKET_ID,
                facts=(
                    UserProfileFact(path="iva.oss_enrolled", value=False),
                    UserProfileFact(path="vivienda_office.total_m2", value=Decimal("100")),
                    UserProfileFact(path="vivienda_office.office_m2", value=Decimal("20")),
                ),
            ),
        )

        after = world.from_every_row(annual)
        assert _reasons(before) - _reasons(after) >= {"one_stop_shop_registration_unstated"}
        assert world.from_months(annual) == after
        assert world.rows.store.derived == []
        world.assert_every_period_equal()


def test_months_kept_for_another_authority_derivation_or_language_are_never_served(world: _World) -> None:
    first_quarter = world.period("1T")
    expected = world.from_every_row(first_quarter)
    month = month_of(world.year, 2)
    world.from_months(first_quarter)
    wrong = world.rows_with_nothing_found(month, "1T")

    # Kept in the state the read finds, the planted month is served: the guard is all that refuses it below.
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
    short = zlib.compress(_ROWS.dump_json(world.kept_rows(month, "1T")[1:]))

    for payload, reason in ((b"not what was kept", "unreadable"), (short, "row_count")):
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
        world.rows.store.derived.clear()
        assert world.from_months(first_quarter) == expected
        assert world.rows.store.derived == []


def test_a_kept_month_whose_stored_bytes_were_altered_is_named_and_every_month_derived_again(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    first_quarter = world.period("1T")
    expected = world.from_every_row(first_quarter)
    assert world.from_months(first_quarter) == expected
    world.alter_stored_bytes(world.kind("1T"), month_of(world.year, 1))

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


def test_a_ledger_whose_months_are_not_held_is_checked_from_every_row(world: _World) -> None:
    world.stop_holding_month_totals()

    world.assert_every_period_equal()
    assert world.rows.store.derived == []


# What each derivation name derives from the synthetic ledger's rows, as a digest of the kept form
# and its schema. A digest moves only together with the name: months kept under a name are served
# for as long as the name stands, so a change in what is derived under an unchanged name would
# serve months derived the earlier way.
_DERIVED_AS = {"1": "bb0a0410d364cf3b9e2d282748542e13d4f0cc0c8384592cef4ee419a5dee38e"}


def test_what_is_derived_under_a_derivation_name_does_not_change(authority_operation: PinnedAuthorityOperation) -> None:
    year = newest_year()
    rows = sorted(
        (row for row in (*synthetic_ledger(year), _home_office_bill(year)) if row.raw.booked_date.year == year),
        key=lambda row: row.raw.provider_transaction_id or "",
    )
    screen = HomeOfficeRatioScreen(authority_operation)
    with override_settings(cadrumo_output_language="es"):
        derived = "\n".join(
            _ROWS.dump_json(
                tuple(
                    kept_preflight_row(
                        row,
                        period=Period.from_year_and_code(year, code),
                        home_office=screen,
                        operation=authority_operation,
                    )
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

    assert _DERIVED_AS.get(PREFLIGHT_ROW_MONTHS_DERIVATION) == digest, (
        "what a kept month of preflight rows is derived as changed: give PREFLIGHT_ROW_MONTHS_DERIVATION a "
        f"new name and record {digest} under it"
    )
