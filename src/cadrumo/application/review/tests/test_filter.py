"""Unit tests for the typed ``--filter KEY=VALUE`` parser."""

from __future__ import annotations

import pytest

from ....core.period import Period
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.iva.schema import InvoiceKind
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ...transactions.diagnostics import LedgerImportDiagnosticKind
from ..errors import FilterParseError
from ..filter import (
    DeclaracionReviewFilterSpec,
    DeclaracionReviewStatus,
    FilterClause,
    InvoiceReviewFilterSpec,
    InvoiceReviewStatus,
    LedgerReviewFilterKey,
    LedgerReviewFilterSpec,
    LedgerReviewStatus,
    ledger_filter_grammar,
    ledger_filter_refusal,
    parse_filter_clause,
    parse_filter_clauses,
)

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_REDACTED = "<redacted>"
_STATUS_REDACTED = f"status={_REDACTED}"


# ---------------------------------------------------------------------
# Parser substrate
# ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected_key", "expected_value"),
    (
        ("status=pending", "status", "pending"),
        ("  STATUS  =pending", "status", "pending"),
        ("status=  pending ", "status", "pending"),
    ),
)
def test_parse_filter_clause_normalizes_key_value_pairs(
    raw: str,
    expected_key: str,
    expected_value: str,
) -> None:
    clause = parse_filter_clause(raw)
    assert clause.key == expected_key
    assert clause.value == expected_value


@pytest.mark.parametrize(
    ("raw", "expected_reason"),
    (
        ("status pending", "missing-equals"),
        ("=pending", "empty-key"),
        ("status=", "empty-value"),
        ("status=   ", "empty-value"),
    ),
)
def test_parse_filter_clause_rejects_malformed_tokens(raw: str, expected_reason: str) -> None:
    with pytest.raises(FilterParseError) as exc:
        parse_filter_clause(raw)
    assert exc.value.reason == expected_reason
    if expected_reason == "missing-equals":
        assert exc.value.raw_token == raw
        assert exc.value.safe_token == _REDACTED
        assert exc.value.translated_message == "review.filter.errors.parse_failed"
        assert exc.value.context == {"reason": "missing-equals"}


def test_parse_filter_clauses_preserves_order() -> None:
    clauses = parse_filter_clauses(["status=pending", "period=1T"])
    assert [c.key for c in clauses] == ["status", "period"]


def test_filter_clause_is_frozen() -> None:
    from pydantic import ValidationError

    clause = FilterClause(key="status", value="pending")
    with pytest.raises(ValidationError, match=r"frozen|Instance is frozen"):
        clause.value = "changed"


# ---------------------------------------------------------------------
# LedgerReviewFilterSpec
# ---------------------------------------------------------------------


def test_ledger_spec_parses_supported_fields_together() -> None:
    spec = LedgerReviewFilterSpec.from_strings(
        [
            "status=pending",
            "period=1T",
            f"year={_HORIZON}",
            "issue=gap",
            "import=import_003",
            "direction=outgoing",
            "classification=business",
        ],
    )
    assert spec.status is LedgerReviewStatus.PENDING
    assert spec.period == Period.from_year_and_code(_HORIZON, "1T")
    assert spec.issue is LedgerImportDiagnosticKind.GAP
    assert spec.import_id == "import_003"
    assert spec.direction is TransactionDirection.OUTGOING
    assert spec.classification is BusinessClassification.BUSINESS
    assert [c.key for c in spec.clauses] == [
        "status",
        "period",
        "year",
        "issue",
        "import",
        "direction",
        "classification",
    ]


@pytest.mark.parametrize("clauses", (["period=1T"], [f"year={_HORIZON}"]))
def test_ledger_spec_requires_period_and_year_pairing(clauses: list[str]) -> None:
    """A bare ``period=`` token with no ``year=`` clause refuses (the pair travels together)."""
    with pytest.raises(FilterParseError):
        LedgerReviewFilterSpec.from_strings(clauses)


@pytest.mark.parametrize("period_code", ("Q1", "quarter-1", "1P", "not-a-period"))
def test_ledger_spec_rejects_non_filterable_period_values(period_code: str) -> None:
    with pytest.raises(FilterParseError) as exc:
        LedgerReviewFilterSpec.from_strings([f"period={period_code}", f"year={_HORIZON}"])

    assert exc.value.reason == "invalid-value-ledger-period"
    assert exc.value.safe_token == f"period={_REDACTED}"


@pytest.mark.parametrize(
    ("raw_issue", "expected_issue"),
    (
        ("gap", LedgerImportDiagnosticKind.GAP),
        ("duplicate", LedgerImportDiagnosticKind.DUPLICATE),
    ),
)
def test_ledger_spec_coerces_issue_values(raw_issue: str, expected_issue: LedgerImportDiagnosticKind) -> None:
    spec = LedgerReviewFilterSpec.from_strings([f"issue={raw_issue}"])
    assert spec.issue is expected_issue


@pytest.mark.parametrize(
    ("raw_direction", "expected_direction"),
    (
        ("outgoing", TransactionDirection.OUTGOING),
        ("internal_transfer", TransactionDirection.INTERNAL_TRANSFER),
        ("INCOMING", TransactionDirection.INCOMING),
        ("incoming", TransactionDirection.INCOMING),
    ),
)
def test_ledger_spec_coerces_direction_values(
    raw_direction: str,
    expected_direction: TransactionDirection,
) -> None:
    spec = LedgerReviewFilterSpec.from_strings([f"direction={raw_direction}"])
    assert spec.direction is expected_direction


@pytest.mark.parametrize("raw_classification", ("BUSINESS", "business"))
def test_ledger_spec_coerces_classification_values(raw_classification: str) -> None:
    spec = LedgerReviewFilterSpec.from_strings([f"classification={raw_classification}"])
    assert spec.classification is BusinessClassification.BUSINESS


def test_ledger_spec_empty_returns_empty_spec() -> None:
    spec = LedgerReviewFilterSpec.from_strings([])
    assert spec.status is None
    assert spec.period is None
    assert spec.issue is None
    assert spec.import_id is None
    assert spec.clauses == ()


@pytest.mark.parametrize(
    ("clauses", "expected_reason", "expected_safe_token", "expected_context"),
    (
        (["kind=received"], "unknown-key-ledger", None, None),
        (
            ["status=fictional"],
            "invalid-value-ledger-status",
            _STATUS_REDACTED,
            {"reason": "invalid-value-ledger-status", "key": "status"},
        ),
        (["issue=fictional"], "invalid-value-ledger-issue", None, None),
        (["direction=sideways"], "invalid-value-ledger-direction", None, None),
        (["status=pending", "status=skipped"], "duplicate-key-ledger", None, None),
    ),
)
def test_ledger_spec_rejects_invalid_keys_and_values(
    clauses: list[str],
    expected_reason: str,
    expected_safe_token: str | None,
    expected_context: dict[str, str] | None,
) -> None:
    with pytest.raises(FilterParseError) as exc:
        LedgerReviewFilterSpec.from_strings(clauses)
    assert exc.value.reason == expected_reason
    if expected_safe_token is not None:
        assert exc.value.safe_token == expected_safe_token
    if expected_context is not None:
        assert exc.value.context == expected_context


def test_ledger_spec_accepts_an_own_account_register_id() -> None:
    spec = LedgerReviewFilterSpec.from_strings(["account=acc-03"])
    assert spec.account == "acc-03"


@pytest.mark.parametrize("value", ("ES9121000418450200051332", "acc-1", "ACC-01", "acc-x9"))
def test_ledger_spec_refuses_an_account_value_that_is_not_a_register_id(value: str) -> None:
    """Only a register id filters; account material is refused without being echoed."""
    with pytest.raises(FilterParseError) as exc:
        LedgerReviewFilterSpec.from_strings([f"account={value}"])
    assert exc.value.reason == "invalid-value-ledger-account"
    assert value not in exc.value.raw_token
    assert value not in str(exc.value)


def test_ledger_filter_parse_error_message_omits_sensitive_filter_value() -> None:
    sensitive_value = "client-tax-id-12345678Z invoice notes"
    with pytest.raises(FilterParseError) as exc:
        LedgerReviewFilterSpec.from_strings([f"status={sensitive_value}"])

    assert exc.value.raw_token == f"--filter status={sensitive_value}"
    assert exc.value.safe_token == _STATUS_REDACTED
    assert sensitive_value not in str(exc.value)
    assert sensitive_value not in repr(exc.value.context)


# ---------------------------------------------------------------------
# InvoiceReviewFilterSpec
# ---------------------------------------------------------------------


def test_invoice_spec_parses_status_and_case_folded_kind() -> None:
    spec = InvoiceReviewFilterSpec.from_strings(["status=pending", "kind=received"])
    assert spec.status is InvoiceReviewStatus.PENDING
    assert spec.kind is InvoiceKind.RECEIVED

    # The CLI lowercases ``--filter kind=received``; InvoiceKind is uppercase.
    spec = InvoiceReviewFilterSpec.from_strings(["kind=ISSUED"])
    assert spec.kind is InvoiceKind.ISSUED
    spec = InvoiceReviewFilterSpec.from_strings(["kind=issued"])
    assert spec.kind is InvoiceKind.ISSUED


@pytest.mark.parametrize(
    ("clauses", "expected_reason"),
    (
        (["period=1T"], "unknown-key-invoice"),
        (["kind=draft"], "invalid-value-invoice-kind"),
        (["kind=issued", "kind=received"], "duplicate-key-invoice"),
    ),
)
def test_invoice_spec_rejects_invalid_keys_and_values(clauses: list[str], expected_reason: str) -> None:
    with pytest.raises(FilterParseError) as exc:
        InvoiceReviewFilterSpec.from_strings(clauses)
    assert exc.value.reason == expected_reason


# ---------------------------------------------------------------------
# DeclaracionReviewFilterSpec
# ---------------------------------------------------------------------


@pytest.mark.parametrize("status", tuple(DeclaracionReviewStatus))
def test_declaration_spec_parses_status_values(status: DeclaracionReviewStatus) -> None:
    spec = DeclaracionReviewFilterSpec.from_strings([f"status={status.value}"])
    assert spec.status is status


@pytest.mark.parametrize(
    ("clauses", "expected_reason"),
    (
        (["period=1T"], "unknown-key-declaration"),
        (["status=fictional"], "invalid-value-declaration-status"),
    ),
)
def test_declaration_spec_rejects_invalid_keys_and_values(clauses: list[str], expected_reason: str) -> None:
    with pytest.raises(FilterParseError) as exc:
        DeclaracionReviewFilterSpec.from_strings(clauses)
    assert exc.value.reason == expected_reason


# ---------------------------------------------------------------------
# Frozen / consistency invariants
# ---------------------------------------------------------------------


def test_ledger_spec_is_frozen() -> None:
    from pydantic import ValidationError

    spec = LedgerReviewFilterSpec.from_strings([])
    with pytest.raises(ValidationError, match=r"frozen|Instance is frozen"):
        spec.period = Period.from_year_and_code(_HORIZON, "1T")


def test_specs_reject_inconsistent_construction() -> None:
    """Direct construction with mismatched clauses / typed fields fails."""
    # Test LedgerReviewFilterSpec with inconsistent status
    with pytest.raises(ValueError, match=r"clauses|status|inconsistent"):
        LedgerReviewFilterSpec(clauses=(), status=LedgerReviewStatus.PENDING)

    # Test InvoiceReviewFilterSpec with inconsistent kind
    with pytest.raises(ValueError, match=r"clauses|kind|inconsistent"):
        InvoiceReviewFilterSpec(clauses=(), kind=InvoiceKind.ISSUED)

    # Test DeclaracionReviewFilterSpec with inconsistent status
    with pytest.raises(ValueError, match=r"clauses|status|inconsistent"):
        DeclaracionReviewFilterSpec(clauses=(), status=DeclaracionReviewStatus.PENDING)

    clauses = parse_filter_clauses(["period=2T", f"year={_HORIZON}"])

    with pytest.raises(ValueError, match=r"clauses\[period/year\] / period field disagree"):
        LedgerReviewFilterSpec(
            clauses=clauses,
            period=Period.from_year_and_code(_HORIZON, "1T"),
        )


# ---------------------------------------------------------------------
# Ledger grammar and refusal wording
# ---------------------------------------------------------------------


def test_ledger_filter_grammar_lists_every_key_and_its_enum_values() -> None:
    grammar = ledger_filter_grammar()

    assert grammar.startswith("Selection clauses, each KEY=VALUE, each key at most once. status: ")
    for key in LedgerReviewFilterKey:
        assert f"{key.value}: " in grammar
    for status in LedgerReviewStatus:
        assert status.value in grammar
    for issue in LedgerImportDiagnosticKind:
        assert issue.value in grammar
    for classification in BusinessClassification:
        assert classification.value.lower() in grammar
    for direction in TransactionDirection:
        assert direction.value.lower() in grammar


def _ledger_refusal(filters: tuple[str, ...]) -> str:
    with pytest.raises(FilterParseError) as raised:
        LedgerReviewFilterSpec.from_strings(filters)
    return ledger_filter_refusal(filters, raised.value)


@pytest.mark.parametrize(
    ("filters", "named", "unnamed"),
    (
        (("status=pending", "no-equals-sentinel"), ("clause 2", "is not KEY=VALUE"), ("no-equals-sentinel",)),
        (("text=a", "=value-sentinel"), ("clause 2", "has no key"), ("value-sentinel",)),
        (("status=",), ("clause 1", "has no value"), ()),
        (
            ("text=a", "foo=secret-value"),
            ("clause 2", "has a key that is not one of: status, period"),
            ("foo", "secret-value"),
        ),
        (("status=pending", "status=reviewed"), ("clause 2", "repeats key status"), ()),
        ((f"year={_HORIZON - 2}",), ("together",), (str(_HORIZON - 2),)),
        ((f"year={_HORIZON - 2}", "period=9T"), ("clause 2", "key period takes 1T-4T, 0A or 01-12"), ("9T",)),
        (("year=20x4", "period=1T"), ("clause 1", "key year takes a four-digit filing year"), ("20x4",)),
        (
            ("account=ES0000000000",),
            ("clause 1", "key account takes an own-account id such as acc-01"),
            ("ES0000000000",),
        ),
        (
            ("direction=sideways",),
            ("clause 1", "key direction takes incoming, outgoing, internal_transfer"),
            ("sideways",),
        ),
    ),
)
def test_ledger_filter_refusal_names_the_clause_and_never_the_typed_value(
    filters: tuple[str, ...],
    named: tuple[str, ...],
    unnamed: tuple[str, ...],
) -> None:
    message = _ledger_refusal(filters)

    assert message.startswith("invalid ledger selection filter: ")
    assert message.endswith(ledger_filter_grammar())
    for expected in named:
        assert expected in message
    for typed in unnamed:
        assert typed not in message
