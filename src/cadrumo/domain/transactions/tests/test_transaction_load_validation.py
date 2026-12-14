"""The stored-row validation path keeps every value and every refusal.

A loaded ledger row is a JSON payload validated by :class:`Transaction`. These
tests run that real validation over rows that reach each branch the load path
takes, and over payloads mutated into each refusal it raises, so a change that
makes the path cheaper cannot change what a row becomes or how it is refused.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError
from pydantic_core import ErrorDetails

from ....core.errors.hierarchy import CoreValidationError
from ....core.time.clock import frozen_clock, today_madrid
from ....core.type_adapters import STRICT_STR_KEYED_MAPPING_ADAPTER
from ...calculations.registry.authority import bundled_indexed_authority
from ...calculations.registry.errors import RegistryValidationError
from ...calculations.registry.governed_fact_scope import GovernedFactSource
from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ..enums import TransactionDirection
from ..errors import TransactionValidationError
from ..models import Transaction, load_transaction_json
from ..raw_transaction import RawProvenance
from .varied_ledger_seed import MADRID_MIDNIGHT_INSTANTS, varied_transactions

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture
def operation() -> Iterator[GovernedFactSource]:
    """Validate every row inside one generation-pinned authority operation."""
    with bundled_indexed_authority().operation() as active:
        yield active


def _payload(transaction: Transaction) -> dict[str, object]:
    return STRICT_STR_KEYED_MAPPING_ADAPTER.validate_python(json.loads(transaction.model_dump_json()))


def _first_payload(*, treatment: str, authority: GovernedFactSource) -> dict[str, object]:
    for transaction in varied_transactions(authority=authority):
        if transaction.cash_accounting_treatment == treatment:
            return _payload(transaction)
    raise AssertionError(f"the varied seed carries no {treatment!r} row")


def _single_refusal(payload: dict[str, object], *, authority: GovernedFactSource) -> ErrorDetails:
    with pytest.raises(ValidationError) as caught:
        load_transaction_json(json.dumps(payload), authority=authority)
    errors = caught.value.errors()
    assert len(errors) == 1
    return errors[0]


def _registered_cause(error: ErrorDetails) -> BaseException | None:
    context = error.get("ctx", {})
    raised = context.get("error")
    assert isinstance(raised, ValueError)
    return raised.__cause__


def test_reloading_a_stored_row_reproduces_it_exactly(operation: GovernedFactSource) -> None:
    """Every varied row reloads to an equal record with an equal JSON form."""
    rows = varied_transactions(authority=operation)

    for row in rows:
        stored = row.model_dump_json()
        reloaded = load_transaction_json(stored, authority=operation)

        assert reloaded == row
        assert reloaded.model_dump(mode="json") == row.model_dump(mode="json")
        assert reloaded.model_dump_json() == stored
        assert reloaded.model_fields_set == set(Transaction.model_fields)
        assert load_transaction_json(reloaded.model_dump_json(), authority=operation).model_fields_set == (
            reloaded.model_fields_set
        )


def test_the_seed_reaches_every_load_branch(operation: GovernedFactSource) -> None:
    """The identity proof above is only as wide as the shapes the seed carries."""
    rows = varied_transactions(authority=operation)

    assert {str(row.cash_accounting_treatment) for row in rows} == {"none", "taxpayer_regime", "supplier_regime"}
    assert any(row.attachment_ids for row in rows)
    assert any(not row.attachment_ids for row in rows)
    assert any(row.cash_accounting_payment_evidence for row in rows)
    assert any(row.classification_history for row in rows)
    assert any(row.concepto_ingreso is not None for row in rows)
    assert any(row.concepto_ingreso is None for row in rows)
    assert any(row.input_classification is not None for row in rows)
    assert any(row.deduction_fact_kind is not None for row in rows)
    assert any(row.counterparty_identification_state is not None for row in rows)
    assert any(row.art_104_tres_exclusion is not None for row in rows)
    assert any(row.exemption_article is not None for row in rows)
    assert any(row.tipo_actividad is not None for row in rows)
    assert any(row.classification_origin is not None for row in rows)
    assert any(row.fx_rate is not None for row in rows)
    assert any(row.raw.currency != "EUR" and row.fx_rate is None for row in rows)
    assert {row.raw.provenance.ingested_at for row in rows} >= set(MADRID_MIDNIGHT_INSTANTS)


@pytest.mark.parametrize("instant", MADRID_MIDNIGHT_INSTANTS)
def test_rows_reload_unchanged_on_either_side_of_madrid_midnight(
    instant: datetime,
    operation: GovernedFactSource,
) -> None:
    """The dated vocabularies a row is checked against follow the Madrid date of each validation."""
    payloads = [row.model_dump_json() for row in varied_transactions(authority=operation)]
    expected = [json.loads(payload) for payload in payloads]

    with frozen_clock(instant):
        reloaded = [load_transaction_json(payload, authority=operation) for payload in payloads]

    assert [row.model_dump(mode="json") for row in reloaded] == expected


_INSTANT = datetime(filing_year_envelope().horizon, 1, 1, 12, tzinfo=UTC)
_NAIVE_INSTANT = _INSTANT.replace(tzinfo=None).isoformat()
_OFFSET_INSTANT = _INSTANT.replace(tzinfo=timezone(timedelta(hours=1))).isoformat()


def test_the_midnight_instants_straddle_a_madrid_civil_date() -> None:
    """Each pair of instants is one microsecond apart and falls on two Madrid dates."""
    before_winter, after_winter, before_summer, after_summer = MADRID_MIDNIGHT_INSTANTS
    observed: list[date] = []
    for instant in MADRID_MIDNIGHT_INSTANTS:
        with frozen_clock(instant):
            observed.append(today_madrid())

    year = filing_year_envelope().horizon
    new_year = date(year, 12, 31) + timedelta(days=1)
    assert observed == [date(year, 12, 31), new_year, date(year, 6, 30), date(year, 7, 1)]
    assert (after_winter - before_winter).total_seconds() == pytest.approx(1e-6)
    assert (after_summer - before_summer).total_seconds() == pytest.approx(1e-6)


def test_an_undeclared_cash_accounting_treatment_is_refused_by_the_registry(
    operation: GovernedFactSource,
) -> None:
    payload = _first_payload(treatment="none", authority=operation)
    payload["cash_accounting_treatment"] = "deferred"

    with pytest.raises(RegistryValidationError) as caught:
        load_transaction_json(json.dumps(payload), authority=operation)

    assert str(caught.value) == "cash-accounting treatment 'deferred' is not declared by the facts registry"


def test_settlement_evidence_on_the_ordinary_treatment_is_refused(operation: GovernedFactSource) -> None:
    payload = _first_payload(treatment="taxpayer_regime", authority=operation)
    payload["cash_accounting_treatment"] = "none"

    with pytest.raises(TransactionValidationError) as caught:
        load_transaction_json(json.dumps(payload), authority=operation)

    assert str(caught.value) == "cash_accounting_payment_evidence requires a non-NONE cash_accounting_treatment"


def test_the_supplier_regime_is_refused_on_an_incoming_row(operation: GovernedFactSource) -> None:
    payload = _first_payload(treatment="supplier_regime", authority=operation)
    assert payload["direction"] == TransactionDirection.OUTGOING.value
    payload["direction"] = TransactionDirection.INCOMING.value

    with pytest.raises(TransactionValidationError) as caught:
        load_transaction_json(json.dumps(payload), authority=operation)

    assert str(caught.value) == "supplier-regime cash-accounting treatment is only valid on received/purchase rows"


def test_a_cash_accounting_row_without_its_operation_date_is_refused(operation: GovernedFactSource) -> None:
    payload = _first_payload(treatment="taxpayer_regime", authority=operation)
    payload["operation_date"] = None

    with pytest.raises(TransactionValidationError) as caught:
        load_transaction_json(json.dumps(payload), authority=operation)

    assert str(caught.value) == "operation_date is required when cash_accounting_treatment is not NONE"


def test_the_supplier_regime_stays_valid_on_an_outgoing_row(operation: GovernedFactSource) -> None:
    payload = _first_payload(treatment="supplier_regime", authority=operation)

    restored = load_transaction_json(json.dumps(payload), authority=operation)

    assert restored.cash_accounting_treatment == "supplier_regime"
    assert restored.direction is TransactionDirection.OUTGOING


def test_an_unknown_plain_enum_token_is_refused_on_its_field(operation: GovernedFactSource) -> None:
    payload = _first_payload(treatment="none", authority=operation)
    payload["direction"] = "sideways"

    error = _single_refusal(payload, authority=operation)

    assert error["loc"] == ("direction",)
    assert error["type"] == "enum"
    assert error["input"] == "sideways"


def test_an_absent_required_enum_is_refused_rather_than_defaulted(operation: GovernedFactSource) -> None:
    payload = _first_payload(treatment="none", authority=operation)
    payload["direction"] = None

    error = _single_refusal(payload, authority=operation)

    assert error["loc"] == ("direction",)
    assert error["type"] == "enum"


def test_an_undeclared_registry_token_is_refused_on_its_field(operation: GovernedFactSource) -> None:
    payload = _first_payload(treatment="none", authority=operation)
    payload["concepto_ingreso"] = "bogus_concepto"

    error = _single_refusal(payload, authority=operation)

    assert error["loc"] == ("concepto_ingreso",)
    assert "bogus_concepto" in error["msg"]
    assert isinstance(_registered_cause(error), TransactionValidationError)


def test_absent_optional_tokens_stay_absent(operation: GovernedFactSource) -> None:
    payload = _first_payload(treatment="none", authority=operation)
    for field in (
        "concepto_ingreso",
        "deduction_fact_kind",
        "input_classification",
        "counterparty_identification_state",
        "iva_category",
        "exemption_article",
        "art_104_tres_exclusion",
        "tipo_actividad",
        "classification_origin",
    ):
        payload[field] = None
    payload["deduction_provenance"] = None
    payload["counterparty_country"] = None
    payload["taxable_base"] = None
    payload["iva_rate"] = None
    payload["iva_amount"] = None

    restored = load_transaction_json(json.dumps(payload), authority=operation)

    assert restored.concepto_ingreso is None
    assert restored.deduction_fact_kind is None
    assert restored.input_classification is None
    assert restored.counterparty_identification_state is None
    assert restored.iva_category is None
    assert restored.exemption_article is None
    assert restored.art_104_tres_exclusion is None
    assert restored.tipo_actividad is None
    assert restored.classification_origin is None


def test_collections_freeze_to_tuples_whether_empty_absent_or_populated(operation: GovernedFactSource) -> None:
    payload = _first_payload(treatment="none", authority=operation)
    payload["attachment_ids"] = []
    del payload["edit_lineage"]
    payload["classification_history"] = []

    empty = load_transaction_json(json.dumps(payload), authority=operation)
    payload["attachment_ids"] = [" attachment-a ", "attachment-b"]
    populated = load_transaction_json(json.dumps(payload), authority=operation)

    assert empty.attachment_ids == ()
    assert empty.edit_lineage == ()
    assert empty.classification_history == ()
    assert populated.attachment_ids == ("attachment-a", "attachment-b")


def test_a_null_collection_is_refused_rather_than_emptied(operation: GovernedFactSource) -> None:
    """A stored row always writes its collections as arrays, so ``null`` is not one of them."""
    payload = _first_payload(treatment="none", authority=operation)
    payload["edit_lineage"] = None

    error = _single_refusal(payload, authority=operation)

    assert error["loc"] == ("edit_lineage",)
    assert error["type"] == "tuple_type"


def test_a_collection_that_is_not_an_array_is_refused(operation: GovernedFactSource) -> None:
    payload = _first_payload(treatment="none", authority=operation)
    payload["attachment_ids"] = "attachment-a"

    error = _single_refusal(payload, authority=operation)

    assert error["loc"] == ("attachment_ids",)
    assert error["type"] == "tuple_type"


def test_duplicate_collection_members_are_refused(operation: GovernedFactSource) -> None:
    payload = _first_payload(treatment="none", authority=operation)
    payload["attachment_ids"] = ["attachment-a", " attachment-a"]

    error = _single_refusal(payload, authority=operation)

    assert error["loc"] == ("attachment_ids",)
    assert error["msg"] == "Value error, identifier fields must not contain duplicates"
    assert isinstance(_registered_cause(error), TransactionValidationError)


@pytest.mark.parametrize(
    ("ingested_at", "message"),
    [
        (_NAIVE_INSTANT, "datetime must be timezone-aware UTC"),
        (_OFFSET_INSTANT, "datetime must be in UTC"),
    ],
)
def test_a_raw_ingest_instant_outside_utc_is_refused(
    ingested_at: str,
    message: str,
    operation: GovernedFactSource,
) -> None:
    payload = _first_payload(treatment="none", authority=operation)
    raw = payload["raw"]
    assert isinstance(raw, dict)
    provenance = raw["provenance"]
    assert isinstance(provenance, dict)
    provenance["ingested_at"] = ingested_at

    error = _single_refusal(payload, authority=operation)

    assert error["loc"] == ("raw", "provenance", "ingested_at")
    assert error["msg"] == f"Value error, {message}"


@pytest.mark.parametrize(
    ("ingested_at", "message"),
    [
        (_NAIVE_INSTANT, "datetime must be timezone-aware UTC"),
        (_OFFSET_INSTANT, "datetime must be in UTC"),
    ],
)
def test_a_raw_provenance_instant_outside_utc_names_the_core_utc_rule(
    ingested_at: str,
    message: str,
    operation: GovernedFactSource,
) -> None:
    payload = _first_payload(treatment="none", authority=operation)
    raw = payload["raw"]
    assert isinstance(raw, dict)
    provenance = raw["provenance"]
    assert isinstance(provenance, dict)
    provenance["ingested_at"] = ingested_at

    with pytest.raises(ValidationError) as caught:
        RawProvenance.model_validate_json(json.dumps(provenance))
    errors = caught.value.errors()

    assert len(errors) == 1
    assert errors[0]["loc"] == ("ingested_at",)
    assert errors[0]["msg"] == f"Value error, {message}"
    assert isinstance(_registered_cause(errors[0]), CoreValidationError)
