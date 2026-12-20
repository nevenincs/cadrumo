"""Real-behaviour tests for the OSS / IOSS application aggregator.

Tests are grounded in three external authorities:

* The BOE-published authored IVA rate schedule, itself anchored to Ley 37/1992
  and Council Directive 2006/112/EC. The rates the tests assert
  against (DE general 19 %, FR general 20 %) come from the registry,
  not from the test author.
* The Real Decreto-ley 7/2021 + Orden HAC/610/2021 transposing the
  EU 2021 OSS / IOSS package into Spanish law. The transposition is
  what fixes "destination Member State rate" as the legal anchor for
  every supply filed under the Esquema Unión.
* LIVA art. 163 unvicies (Esquema Unión), 163 octiesdecies (Esquema
  Exterior), and 163 quinvicies (Esquema Importación). The three
  articles share the destination-MS-rate operative rule the wrapper
  enforces.

No test computes the expected outcome by re-applying the wrapper's
own formula to a hand-picked base / rate; every accept / reject
expectation is derived from the published DE / FR / IT rate in the
substrate registry. Boundary tests guard against parallel
implementations and unauthorised CLI surfaces.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import override

import pytest

from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource
from cadrumo.domain.calculations.registry.tests.published_authority import published_revision

from ....core.directory_scan import scan_directory
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.errors import RegistryValidationError
from ....domain.calculations.registry.ledger_oss_bindings import OssIossLedgerObservation
from ....domain.calculations.registry.manual_input_selector import ManualInputProvider
from ....domain.calculations.registry.schema import ModeloRevision
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.invoices import enums as invoice_enums
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import (
    IvaRate,
    PaymentStatus,
    invoice_class_ordinaria,
    operation_performed_role,
    resolve_iva_rate_slot,
)
from ....domain.invoices.models import Invoice, InvoiceLine
from ....domain.iva.classification import TransactionKind
from ....domain.iva.errors import IvaRateNotFoundError
from ....domain.iva.oss import OssIossRegime
from ....domain.iva.schema import EUMemberState, InvoiceKind, IvaRateKind
from ....domain.transactions.date_partition import LedgerDatePartition
from ....domain.transactions.models import TransactionCatalogue
from ....domain.transactions.tests.in_memory_ledger_reads import InMemoryLedgerReads
from ....tests.inventory import REPO_ROOT
from ...invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts
from .. import oss_ioss_resolver as oss_ioss_module
from ..errors import AggregationValidationError
from ..oss_ioss import (
    OssIossLedgerCandidate,
    aggregate_oss_ioss_bindings,
    validate_oss_ioss_observation,
    validate_oss_ioss_observations,
)
from ..oss_ioss_resolver import project_oss_ioss_invoices_from_repositories
from ..oss_ioss_wire_geometry import record_row_slots

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]


def test_a_revision_missing_one_field_of_a_row_is_not_a_table_of_rows():
    revision = published_revision("369", "esquema-exterior")
    # DR369 T36901: the cuota of the fifth line, 25 positions into a 42-position line from 221.
    missing_position = 221 + 4 * 42 + 25
    revision = revision.model_copy(
        update={
            "bindings": tuple(
                binding
                for binding in revision.bindings
                if not (
                    isinstance(binding.provider, ManualInputProvider)
                    and binding.provider.record == "modelo-369-exterior-t36901"
                    and binding.provider.offset == missing_position
                )
            )
        }
    )
    with pytest.raises(AggregationValidationError):
        record_row_slots(revision, "modelo-369-exterior-t36901")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


_SUPPLY_DATE = date(_HORIZON - 1, 7, 15)
_DEFAULT_OSS_REGIME = OssIossRegime("union_scheme")
_DEFAULT_DESTINATION = EUMemberState.from_registry("de")
_DEFAULT_RATE_KIND = IvaRateKind("general")
_DEFAULT_TRANSACTION_KIND = TransactionKind("oss_union_services")


@cache
def _modelo_369_union_revision() -> ModeloRevision:
    return published_revision("369", "esquema-union")


def _candidate(
    *,
    ledger_id: str = "ledger-1",
    transaction_date: date = _SUPPLY_DATE,
    regime: OssIossRegime = _DEFAULT_OSS_REGIME,
    destination: EUMemberState = _DEFAULT_DESTINATION,
    rate_kind: IvaRateKind = _DEFAULT_RATE_KIND,
    direction: InvoiceKind = InvoiceKind.ISSUED,
    transaction_kind: TransactionKind = _DEFAULT_TRANSACTION_KIND,
    base: Decimal = Decimal("100"),
    iva: Decimal = Decimal("19"),
) -> OssIossLedgerCandidate:
    return OssIossLedgerCandidate(
        ledger_id=ledger_id,
        transaction_date=transaction_date,
        regime=regime,
        destination_member_state=destination,
        rate_kind=rate_kind,
        invoice_direction=direction,
        transaction_kind=transaction_kind,
        base_amount=base,
        iva_amount=iva,
    )


class _OneInvoiceReader:
    def __init__(self, invoice: Invoice) -> None:
        self._catalogue = InvoiceCatalogue(invoices={invoice.invoice_id: invoice})

    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        return self._catalogue


class _EmptyTransactionReader(InMemoryLedgerReads):
    @override
    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        return TransactionCatalogue()

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        named = set(transaction_ids)
        return TransactionCatalogue.from_transactions(
            (
                transaction
                for transaction in self.load(operation=operation).values()
                if transaction.transaction_id in named
            ),
            authority=operation,
        )

    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        return LedgerDatePartition(in_window=TransactionCatalogue(), index_complete=True)


def _historical_two_percent_oss_invoice(
    *, devengo_date: date, authority: GovernedFactSource
) -> tuple[Invoice, IvaRate]:
    rate = resolve_iva_rate_slot(Decimal("2"), devengo_date, authority=authority)
    line = InvoiceLine(
        description="Bien OSS de tasa temporal",
        quantity=Decimal("1"),
        unit_price=Decimal("100"),
        subtotal=Decimal("100"),
        iva_rate=rate,
        iva_amount=Decimal("2"),
    )
    invoice = Invoice.model_validate(
        {
            "kind": InvoiceKind.ISSUED,
            "invoice_number": "OSS-HISTORIC-2-PCT",
            "issued_at": date(_HORIZON - 1, 6, 15),
            "operation_date": devengo_date,
            "operation_date_role": operation_performed_role(effective_date=devengo_date, authority=authority),
            "counterparty_name": "Cliente alemán",
            "counterparty_tax_id": "DE345678901",
            "counterparty_country": "DE",
            "base_total": Decimal("100"),
            "iva_total": Decimal("2"),
            "grand_total": Decimal("102"),
            "currency": "EUR",
            "lines": (line,),
            "payment_status": PaymentStatus.PAID,
            "invoice_class": invoice_class_ordinaria(authority=authority),
            "oss_ioss_regime": OssIossRegime("union_scheme"),
            "oss_transaction_kind": TransactionKind("oss_union_goods_distance_sale"),
        },
    )
    return invoice, rate


@pytest.mark.parametrize("observation_date", [date(_HORIZON - 2, 9, 30), date(_HORIZON - 1, 1, 1)])
def test_repository_projection_passes_invoice_devengo_to_rate_tier_classifier(
    monkeypatch: pytest.MonkeyPatch, observation_date: date, operation: PinnedAuthorityOperation
) -> None:
    """Pass the invoice devengo to the real tier classifier as the observation clock changes."""
    devengo_date = date(_HORIZON - 2, 10, 1)
    invoice, rate = _historical_two_percent_oss_invoice(devengo_date=devengo_date, authority=operation)

    # The invoice is valid at devengo, while the same published slot is not
    # numerically in force on either observation date. The real repository
    # projection must keep its date axis on the invoice, not today's clock.
    assert invoice_enums.iva_rate_percentage(rate, devengo_date, authority=operation) == Decimal("0.02")
    with pytest.raises(IvaRateNotFoundError):
        invoice_enums.iva_rate_percentage(rate, observation_date, authority=operation)
    monkeypatch.setattr(invoice_enums, "today_madrid", lambda: observation_date)
    classified_dates: list[date] = []
    real_iva_rate_kind = invoice_enums.iva_rate_kind

    def classify_at_date(rate: IvaRate, on_date: date, *, authority: GovernedFactSource) -> IvaRateKind | None:
        classified_dates.append(on_date)
        return real_iva_rate_kind(rate, on_date, authority=authority)

    # Observe the boundary while preserving the actual published resolver.
    # Dropping the devengo argument makes this assertion fail, even though the
    # current substrate kind happens to be stable across these three dates.
    monkeypatch.setattr(oss_ioss_module, "iva_rate_kind", classify_at_date)

    projection = project_oss_ioss_invoices_from_repositories(
        period=Period.from_year_and_code(_HORIZON - 2, "4T"),
        ports=InvoiceCatalogueReadPorts(
            invoice_reader=_OneInvoiceReader(invoice),
            transaction_reader=_EmptyTransactionReader(),
        ),
        operation=operation,
    )

    (candidate,) = projection.candidates
    assert projection.contributing_invoices == (invoice,)
    assert candidate.transaction_date == devengo_date
    assert candidate.rate_kind == IvaRateKind("super_reduced")
    assert classified_dates == [devengo_date]


def test_a_line_stating_a_rate_tier_the_authority_does_not_know_is_refused_at_the_candidate(
    operation: PinnedAuthorityOperation,
) -> None:
    """Build the candidate through the governed boundary, so an unknown stated tier is refused.

    The line states its own OSS rate tier, which is taken as given; only the
    operation's pinned authority can say whether that tier exists.
    """
    devengo_date = date(_HORIZON - 2, 10, 1)
    invoice, _ = _historical_two_percent_oss_invoice(devengo_date=devengo_date, authority=operation)
    (line,) = invoice.lines
    known = line.model_copy(update={"oss_rate_kind": IvaRateKind("general")})
    unknown = line.model_copy(update={"oss_rate_kind": IvaRateKind("not_a_registry_tier")})

    candidate = oss_ioss_module.candidate_for_invoice_line(
        invoice,
        known,
        line_index=1,
        devengo_date=devengo_date,
        period_last_day=date(_HORIZON - 2, 12, 31),
        operation=operation,
    )
    assert candidate is not None
    assert candidate.rate_kind == IvaRateKind("general")

    with pytest.raises(RegistryValidationError, match="not_a_registry_tier"):
        oss_ioss_module.candidate_for_invoice_line(
            invoice,
            unknown,
            line_index=1,
            devengo_date=devengo_date,
            period_last_day=date(_HORIZON - 2, 12, 31),
            operation=operation,
        )


# ---------------------------------------------------------------------------
# Candidate schema
# ---------------------------------------------------------------------------


def test_candidate_is_strict_and_frozen_and_rejects_extras() -> None:
    """The candidate's ``model_config`` declares
    ``strict=True``, ``frozen=True``, and ``extra="forbid"``. Extras
    must fail validation; mutation after construction must raise."""

    from pydantic import ValidationError

    candidate = _candidate()
    with pytest.raises(ValidationError, match=r"Extra inputs are not permitted"):
        OssIossLedgerCandidate.model_validate(
            {
                "ledger_id": "ledger-1",
                "transaction_date": _SUPPLY_DATE,
                "regime": OssIossRegime("union_scheme"),
                "destination_member_state": EUMemberState.from_registry("de"),
                "rate_kind": IvaRateKind("general"),
                "invoice_direction": InvoiceKind.ISSUED,
                "transaction_kind": TransactionKind("oss_union_services"),
                "base_amount": Decimal("100"),
                "iva_amount": Decimal("19"),
                "unknown_axis": "extra-value",
            },
        )
    with pytest.raises(ValidationError, match=r"frozen|Instance is frozen"):
        candidate.base_amount = Decimal("200")


def test_candidate_rejects_negative_amounts() -> None:
    """The wrapper does not represent refunds via negative base / IVA;
    upstream classifiers must flip the line into a separate Esquema
    flow."""

    from pydantic import ValidationError

    with pytest.raises(ValidationError, match=r"base_amount|greater than"):
        _candidate(base=Decimal("-1"))
    with pytest.raises(ValidationError, match=r"iva_amount|greater than"):
        _candidate(iva=Decimal("-1"))


# ---------------------------------------------------------------------------
# validate_oss_ioss_observation — IVA rate validation
# ---------------------------------------------------------------------------


def test_validation_accepts_candidate_matching_destination_de_general_rate() -> None:
    """DE general rate is 19 % per the authored IVA rate schedule
    (anchored to the German UStG and Council Directive 2006/112/EC).
    Base 100 EUR with IVA 19 EUR satisfies the destination-MS rate."""

    candidate = _candidate(
        destination=EUMemberState.from_registry("de"),
        rate_kind=IvaRateKind("general"),
        base=Decimal("100"),
        iva=Decimal("19"),
    )
    with bundled_indexed_authority().operation() as operation:
        observation = validate_oss_ioss_observation(candidate, operation=operation)
    assert isinstance(observation, OssIossLedgerObservation)
    assert observation.ledger_id == candidate.ledger_id
    assert observation.base_amount == Decimal("100")
    assert observation.iva_amount == Decimal("19")


def test_validation_accepts_candidate_matching_destination_fr_general_rate() -> None:
    """FR general rate is 20 % per the substrate registry. Base 100 EUR
    with IVA 20 EUR satisfies the destination-MS rate. The wrapper
    must accept any of the 27 registered Member States, not just
    Germany."""

    candidate = _candidate(
        destination=EUMemberState.from_registry("fr"),
        rate_kind=IvaRateKind("general"),
        base=Decimal("100"),
        iva=Decimal("20"),
    )
    with bundled_indexed_authority().operation() as operation:
        observation = validate_oss_ioss_observation(candidate, operation=operation)
    assert observation.destination_member_state == EUMemberState.from_registry("fr")
    assert observation.iva_amount == Decimal("20")


def _projected_de_candidate(iva: Decimal) -> OssIossLedgerCandidate:
    """The DE table starts in mid-2025, so an earlier supply's rate is only projected."""
    return _candidate(
        destination=EUMemberState.from_registry("de"),
        rate_kind=IvaRateKind("general"),
        base=Decimal("100"),
        iva=iva,
        transaction_date=date(_HORIZON - 1, 6, 30),
    )


def test_validation_accepts_a_figure_matching_the_projected_destination_rate() -> None:
    with bundled_indexed_authority().operation() as operation:
        assert validate_oss_ioss_observation(
            _projected_de_candidate(Decimal("19")), operation=operation
        ).iva_amount == Decimal("19")


def test_a_figure_differing_from_the_projected_destination_rate_is_a_coverage_gap() -> None:
    """16 EUR is not refuted by a rate that is only projected, so it stays a refusal on the registry's reach."""
    with bundled_indexed_authority().operation() as operation, pytest.raises(IvaRateNotFoundError) as refused:
        validate_oss_ioss_observation(_projected_de_candidate(Decimal("16")), operation=operation)
    assert refused.value.context is not None
    assert refused.value.context["rate_registry_covers_date"] is False


def test_validation_rejects_candidate_with_iva_off_by_six_euros_on_destination_de() -> None:
    """A line declaring 25 EUR IVA on base 100 EUR for destination DE
    is inconsistent with DE's 19 % general rate. The wrapper rejects
    the line so the registry resolver never aggregates the bad
    data."""

    candidate = _candidate(
        destination=EUMemberState.from_registry("de"),
        rate_kind=IvaRateKind("general"),
        base=Decimal("100"),
        iva=Decimal("25"),
    )
    with (
        bundled_indexed_authority().operation() as operation,
        pytest.raises(AggregationValidationError, match=r"iva|rate|tolerance|drift"),
    ):
        validate_oss_ioss_observation(candidate, operation=operation)


def test_validation_rejects_zero_iva_when_destination_rate_is_non_zero() -> None:
    """An OSS Unión services line marked at general rate must carry
    non-zero IVA in any Member State whose general rate is non-zero.
    Zero IVA on a 100 EUR base at DE general 19 % is a hard
    blocker."""

    candidate = _candidate(
        destination=EUMemberState.from_registry("de"),
        rate_kind=IvaRateKind("general"),
        base=Decimal("100"),
        iva=Decimal("0"),
    )
    with (
        bundled_indexed_authority().operation() as operation,
        pytest.raises(AggregationValidationError, match=r"iva|zero|rate|drift|tolerance"),
    ):
        validate_oss_ioss_observation(candidate, operation=operation)


def test_validation_accepts_one_cent_rounding_drift() -> None:
    """Ledger amounts are persisted at 2 dp; a one-cent drift between
    the derived and persisted IVA is rounding noise, not a data
    quality blocker. Base 100 EUR at DE 19 % = 19 EUR exactly, so a
    persisted 19.01 EUR is within the one-cent tolerance."""

    candidate = _candidate(
        destination=EUMemberState.from_registry("de"),
        rate_kind=IvaRateKind("general"),
        base=Decimal("100"),
        iva=Decimal("19.01"),
    )
    with bundled_indexed_authority().operation() as operation:
        observation = validate_oss_ioss_observation(candidate, operation=operation)
    assert observation.iva_amount == Decimal("19.01")


def test_validation_rejects_beyond_tolerance_drift() -> None:
    """A two-cent drift (19.02 instead of 19.00 expected) exceeds the
    one-cent tolerance and the wrapper must reject."""

    candidate = _candidate(
        destination=EUMemberState.from_registry("de"),
        rate_kind=IvaRateKind("general"),
        base=Decimal("100"),
        iva=Decimal("19.02"),
    )
    with (
        bundled_indexed_authority().operation() as operation,
        pytest.raises(AggregationValidationError, match=r"iva|tolerance|drift|exceed"),
    ):
        validate_oss_ioss_observation(candidate, operation=operation)


def test_validation_attaches_diagnostic_context_to_the_error() -> None:
    """The raised :class:`AggregationValidationError` must carry a
    structured context payload pointing at the offending ledger row
    so the modelo orchestrator can surface a humane error to the
    operator."""

    candidate = _candidate(
        ledger_id="line-bad-iva",
        destination=EUMemberState.from_registry("de"),
        rate_kind=IvaRateKind("general"),
        base=Decimal("100"),
        iva=Decimal("25"),
    )
    with (
        bundled_indexed_authority().operation() as operation,
        pytest.raises(AggregationValidationError, match=r"oss_ioss|mismatches|destination_rate") as exc_info,
    ):
        validate_oss_ioss_observation(candidate, operation=operation)
    context = exc_info.value.context
    assert context is not None
    assert context["ledger_id"] == "line-bad-iva"
    assert context["destination_member_state"] == "de"
    assert context["rate_kind"] == "general"
    assert context["base_amount"] == "100"
    assert context["persisted_iva_amount"] == "25.00"
    assert context["expected_iva_amount"] == "19.00"


def test_validation_accepts_a_supply_date_below_the_supported_filing_years() -> None:
    """A supply date below the registry's supported filing years is classified
    and rated from the nearest edition."""

    with bundled_indexed_authority().operation() as operation:
        below_floor = date(operation.supported_filing_years().floor - 1, 12, 31)
        candidate = _candidate(
            transaction_date=below_floor,
            destination=EUMemberState.from_registry("de"),
            rate_kind=IvaRateKind("general"),
            base=Decimal("100"),
            iva=Decimal("19"),
        )
        observation = validate_oss_ioss_observation(candidate, operation=operation)

    assert observation.ledger_id == candidate.ledger_id


# ---------------------------------------------------------------------------
# validate_oss_ioss_observations — batch fast-fail
# ---------------------------------------------------------------------------


def test_batch_validation_returns_observations_in_input_order() -> None:
    """The batch helper preserves input order so downstream
    aggregators can reason about line-stable processing."""

    candidates = [
        _candidate(ledger_id="a", iva=Decimal("19")),
        _candidate(ledger_id="b", iva=Decimal("19")),
        _candidate(ledger_id="c", iva=Decimal("19")),
    ]
    with bundled_indexed_authority().operation() as operation:
        observations = validate_oss_ioss_observations(candidates, operation=operation)
    assert tuple(o.ledger_id for o in observations) == ("a", "b", "c")


def test_batch_validation_raises_on_first_offending_candidate() -> None:
    """A bad line in the middle of the batch fails the whole batch.
    The wrapper does not partially-aggregate around bad data."""

    candidates = [
        _candidate(ledger_id="a", iva=Decimal("19")),
        _candidate(ledger_id="b", iva=Decimal("99")),  # bad
        _candidate(ledger_id="c", iva=Decimal("19")),
    ]
    with (
        bundled_indexed_authority().operation() as operation,
        pytest.raises(AggregationValidationError, match=r"iva|tolerance|drift|exceed"),
    ):
        validate_oss_ioss_observations(candidates, operation=operation)


# ---------------------------------------------------------------------------
# aggregate_oss_ioss_bindings — full pipeline against the Modelo 369 registry
# ---------------------------------------------------------------------------


def test_aggregator_routes_validated_observations_to_the_registry() -> None:
    """End-to-end: validated candidates land in the Modelo 369
    Esquema Unión binding for DE services issued by an autónomo and
    the resolver returns the published-rate-weighted sum."""

    revision = _modelo_369_union_revision()
    candidates = [
        _candidate(ledger_id="a", base=Decimal("100"), iva=Decimal("19")),
        _candidate(ledger_id="b", base=Decimal("200"), iva=Decimal("38")),
    ]
    with bundled_indexed_authority().operation() as operation:
        result = aggregate_oss_ioss_bindings(revision, candidates, operation=operation)
    # Both candidates must contribute to the DE-services binding's
    # aggregate. Inclusion is pinned by requiring the aggregate to
    # exceed the larger single-candidate value.
    aggregated = result["modelo-369-union-de-services-21pct"]
    assert aggregated > Decimal("38"), (
        f"DE-services aggregate = {aggregated} not greater than max single candidate 38; only one candidate contributed"
    )


def test_aggregator_rejects_when_any_candidate_fails_rate_validation() -> None:
    """The aggregator never reaches the registry resolver when even
    one candidate disagrees with the destination rate. The Modelo
    369 calculation revision never persists an aggregate over bad
    data."""

    revision = _modelo_369_union_revision()
    candidates = [
        _candidate(ledger_id="a", base=Decimal("100"), iva=Decimal("19")),
        _candidate(ledger_id="b", base=Decimal("200"), iva=Decimal("99")),  # bad
    ]
    with (
        bundled_indexed_authority().operation() as operation,
        pytest.raises(AggregationValidationError, match=r"iva|tolerance|drift|exceed"),
    ):
        aggregate_oss_ioss_bindings(revision, candidates, operation=operation)


def test_aggregator_returns_zero_when_no_candidates_match_a_binding() -> None:
    """The Modelo 369 Esquema Unión revision still emits a value for
    every binding even when no candidates match (zero is the natural
    aggregation of an empty set under sum). The resolver's own
    coverage of this case is exercised here through the application
    wrapper to confirm the pipeline does not short-circuit on an
    empty match."""

    revision = _modelo_369_union_revision()
    candidates = [
        _candidate(
            ledger_id="a",
            destination=EUMemberState.from_registry("it"),  # not the DE binding's selector
            base=Decimal("100"),
            iva=Decimal("22"),  # IT general = 22 %
        ),
    ]
    with bundled_indexed_authority().operation() as operation:
        result = aggregate_oss_ioss_bindings(revision, candidates, operation=operation)
    assert result["modelo-369-union-de-services-21pct"] == Decimal("0")


# ---------------------------------------------------------------------------
# Boundary regression guards
# ---------------------------------------------------------------------------


def test_no_parallel_oss_ioss_aggregator_exists() -> None:
    """The application aggregator at
    ``src/cadrumo/application/aggregation/oss_ioss.py`` is the sole
    surface that consumes
    :func:`resolve_ledger_oss_aggregation_binding_values` outside the
    registry's own tests. Any other module that hand-rolls an OSS /
    IOSS aggregation pipeline competes with the canonical wrapper and
    must be removed."""

    source_root = REPO_ROOT / "src" / "cadrumo"
    canonical = source_root / "application" / "aggregation" / "oss_ioss.py"
    forbidden_pattern = "resolve_ledger_oss_aggregation_binding_values"
    offenders: list[Path] = []
    for py_file in scan_directory(source_root, pattern="*.py", recursive=True):
        if py_file.name.startswith("test_"):
            continue
        if py_file == canonical:
            continue
        # Tests under domain/calculations/registry/ legitimately
        # exercise the resolver directly; that path is skipped above.
        # Same for the bindings modules that define / re-export the resolver.
        if py_file.name in {"bindings.py", "ledger_oss_bindings.py"} and "calculations" in py_file.parts:
            continue
        if py_file.name == "__init__.py" and py_file.parent.name == "registry":
            continue
        text = py_file.read_text(encoding="utf-8")
        if forbidden_pattern in text:
            offenders.append(py_file)
    assert offenders == [], (
        "Parallel OSS/IOSS aggregation surfaces detected outside the canonical "
        "`cadrumo.application.aggregation.oss_ioss` module: "
        + ", ".join(str(p.relative_to(source_root)) for p in offenders)
    )


def test_no_cli_root_oss_or_ioss_verb_is_registered() -> None:
    """OSS / IOSS has no operator-facing CLI verb. Consumption is
    via ``aeat app modelo calculate``. The CLI tree must not
    register an ``oss``, ``ioss``, ``cadrumo oss``, ``cadrumo ioss``,
    ``app iva oss``, or ``app iva ioss`` command."""

    cli_root = REPO_ROOT / "src" / "cadrumo" / "entrypoints" / "cli"
    forbidden_command_names = (
        '"oss"',
        '"ioss"',
        "'oss'",
        "'ioss'",
        'name="oss"',
        'name="ioss"',
    )
    offenders: dict[Path, list[str]] = {}
    for py_file in scan_directory(cli_root, pattern="*.py", recursive=True):
        if py_file.name.startswith("test_"):
            continue
        text = py_file.read_text(encoding="utf-8")
        hits = [needle for needle in forbidden_command_names if needle in text]
        if hits:
            offenders[py_file] = hits
    assert offenders == {}, "CLI tree registers a forbidden OSS/IOSS verb: " + ", ".join(
        f"{p.relative_to(cli_root)} ({hits})" for p, hits in offenders.items()
    )


def test_a_consignment_is_the_sum_of_its_invoice_lines_against_the_ceiling() -> None:
    """Two 100.00 lines are one 200.00 consignment on one invoice, and two of 100.00 on two invoices."""

    def line(ledger_id: str) -> OssIossLedgerCandidate:
        return _candidate(
            ledger_id=ledger_id,
            regime=OssIossRegime("import_scheme"),
            transaction_kind=TransactionKind("ioss_distance_sale_low_value"),
        )

    with bundled_indexed_authority().operation() as operation:
        assert len(validate_oss_ioss_observations([line("invoice-a:1"), line("invoice-b:1")], operation=operation)) == 2
    with bundled_indexed_authority().operation() as operation, pytest.raises(AggregationValidationError) as refused:
        validate_oss_ioss_observations([line("invoice-a:1"), line("invoice-a:2")], operation=operation)
    assert refused.value.context is not None
    assert refused.value.context["consignment_value_eur"] == "200"
