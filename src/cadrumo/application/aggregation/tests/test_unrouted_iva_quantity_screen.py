"""The IVA quantity screen catches a dropped quantity the row screen cannot see.

Every IVA row carries three INDEPENDENT quantities -- the taxable base, the
cuota charged on it, and the recargo de equivalencia surcharged alongside. The
row-level screen (``unsupported_ledger_iva_observations``) reports a row as
consumed the moment ANY binding selects it, so a row consumed for its cuota
stays "routed" while its base imponible reaches no binding at all. These tests
pin that gap closed on the axis the row screen is blind to, and prove the
blindness rather than asserting it.

Every row here starts from a real :class:`Transaction` driven through the
production projection. Hand-building an ``IvaLedgerObservation`` would let the
fixture assert its own classification: the observation carries category, rate
kind and flow direction as fields, so such a test passes with the projection
deleted.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from functools import cache
from pathlib import Path

import pytest

from cadrumo.core.iva_deduction_fact import IvaDeductionEvidenceAuthority, IvaDeductionFactKind
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.calculations.registry.tests.published_authority import published_snapshot
from cadrumo.domain.iva.schema import IvaCashAccountingTreatment, IvaCategory, IvaRateKind

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource, validating_governed_facts
from ....domain.calculations.registry.ledger_iva_bindings import (
    IvaLedgerObservation,
    unrouted_ledger_iva_quantities,
    unsupported_ledger_iva_observations,
)
from ....domain.calculations.registry.schema import ModeloRevision
from ....domain.iva.deduction_facts import IvaDeductionClassificationProvenance
from ....domain.iva.flow import derive_flow_for_classification
from ....domain.iva.schema import InvoiceKind, IvaLedgerObservationRole
from ....domain.transactions.enums import BusinessClassification, TransactionDirection, TransactionLifecycleState
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from .iva_authority_support import aggregate_iva_ledger_observations

_ON_DATE = date(filing_year_envelope().horizon, 6, 15)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_NOW = datetime(2025, 2, 10, 12, 0, tzinfo=UTC)
_Q1_2025 = Period.from_year_and_code(2025, "1T")
_BUCKET_ID = "28282828-2828-4828-8828-282828282828"


@cache
def _revision(modelo_id: str) -> ModeloRevision:
    """The committed revision governing each modelo's IVA ledger bindings.

    Resolved from ``(modelo, filing_year, period)`` through the authority for
    BOTH modelos rather than indexed by a literal id. Modelo 390 was reached by
    ``revisions["2010-y-siguientes"]``, a revision the span split retired into
    four exact-year ones, so this raised ``KeyError`` instead of screening
    anything. Modelo 303 is quarterly and 390 annual, which is the only
    difference between them here.
    """
    period = "1T" if modelo_id == "303" else "0A"
    return published_snapshot(
        modelo_id,
        filing_year=_Q1_2025.filing_year,
        period=period,
    ).revision


def _row(category: IvaCategory, *, authority: PinnedAuthorityOperation) -> IvaLedgerObservation:
    """One purchase row of ``category``, with the flow direction PRODUCTION derives.

    ``derive_flow_for_classification`` routes every reverse-charge category to
    ``INVERSION_SUJETO_PASIVO`` regardless of invoice direction. Hand-setting
    ``SOPORTADO`` screens a shape the projection never emits and manufactures
    findings from the fixture's own error — which is exactly what an earlier
    probe of this residue did.
    """
    with validating_governed_facts(authority):
        return IvaLedgerObservation(
            ledger_id=f"residue-{category.value}",
            transaction_date=date(2024, 6, 1),
            category=category,
            rate_kind=IvaRateKind("general"),
            flow_direction=derive_flow_for_classification(
                category=category, invoice_direction=InvoiceKind.RECEIVED, effective_date=_ON_DATE, authority=authority
            ),
            cash_accounting_treatment=IvaCashAccountingTreatment("none"),
            base_amount=Decimal("1000.00"),
            iva_amount=Decimal("210.00"),
            recargo_amount=Decimal("0"),
            deduction_fact_kind=(
                IvaDeductionFactKind.from_registry("import_current")
                if category == IvaCategory("import_third_country")
                else IvaDeductionFactKind.from_registry("intra_eu_current")
                if category
                in {
                    IvaCategory("intra_community_acquisition_reverse_charge"),
                    IvaCategory("intra_community_service_acquisition_reverse_charge"),
                }
                else IvaDeductionFactKind.from_registry("domestic_current")
            ),
            deduction_provenance=IvaDeductionClassificationProvenance(
                authority=(
                    IvaDeductionEvidenceAuthority.from_registry("customs_declaration")
                    if category == IvaCategory("import_third_country")
                    else IvaDeductionEvidenceAuthority.from_registry("intra_eu_self_assessment")
                    if category
                    in {
                        IvaCategory("intra_community_acquisition_reverse_charge"),
                        IvaCategory("intra_community_service_acquisition_reverse_charge"),
                    }
                    else IvaDeductionEvidenceAuthority.from_registry("invoice_evidence")
                ),
                source_locator=f"fixture:{category.value}",
                evidence_digest="d" * 64,
            ),
            observation_role=IvaLedgerObservationRole.SETTLEMENT,
        )


def _sale(
    provider_id: str,
    *,
    base: str,
    iva: str,
    recargo: str | None = None,
) -> Transaction:
    """A domestic standard-rate sale carrying base, cuota and optional recargo."""
    recargo_amount = None if recargo is None else Decimal(recargo)
    gross = Decimal(base) + Decimal(iva) + (recargo_amount or Decimal("0"))
    raw = RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=date(2025, 2, 10),
        value_date=date(2025, 2, 10),
        amount=gross,
        currency="EUR",
        counterparty="Minorista Recargo SL",
        description=f"venta {provider_id}",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="a" * 64,
            source_row_index=1,
            source_format=SourceFormat.MANUAL,
            ingested_at=_NOW,
            provider_name="manual",
        ),
        raw_fields={"row": provider_id},
    )
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.INCOMING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "taxable_base": Decimal(base),
            "iva_rate": Decimal("0.21"),
            "iva_amount": Decimal(iva),
            "recargo_amount": recargo_amount,
            "iva_category": IvaCategory("domestic_general"),
            "lifecycle_state": TransactionLifecycleState.ACTIVE,
            "classified_at": _NOW,
            "classified_by": "manual",
        },
    )


def _observations(*transactions: Transaction, authority: GovernedFactSource) -> tuple[IvaLedgerObservation, ...]:
    """Project real transactions through the production IVA aggregation."""
    result = aggregate_iva_ledger_observations(
        TransactionCatalogue.from_transactions(transactions, authority=authority),
        period=_Q1_2025,
    )
    assert result.observations, "the projection emitted no declarable observation to screen"
    return tuple(result.observations)


def _revision_without_fact(revision: ModeloRevision, fact: str) -> ModeloRevision:
    """Return ``revision`` with every ``ledger_iva_aggregation`` binding drawing ``fact`` removed.

    Models one of the two shapes the screen catches: a revision declaring no
    binding for this fact at all. Pinning on a stripped revision rather than on
    a modelo that happens to lack the fact today was the right call and has
    already paid — Modelo 390 was the standing instance for ``base_amount_sum``
    and the annual-form campaign closed it. A test keyed on that state would now
    be asserting something false about a correctly-modelled form.

    The other shape, a fact declared by bindings that reach only SOME rows, is
    covered by the partitioned tests below against the committed revision.
    """
    kept = [
        binding
        for binding in revision.bindings
        if not (binding.source.value == "ledger_iva_aggregation" and getattr(binding.provider, "fact", None) == fact)
    ]
    return revision.model_copy(update={"bindings": tuple(kept)})


def _revision_without_import_base(revision: ModeloRevision) -> ModeloRevision:
    """Return ``revision`` without the ``base_amount_sum`` bindings that reach an import row.

    Models the second shape the screen catches: the fact IS declared -- the
    domestic, intra-community and export base bindings stay -- but the bindings
    declaring it reach only SOME rows. Both committed modelos now bind the
    import base (Modelo 303 box [32], Modelo 390 box [52]), so the shape is
    planted in a copy rather than read off a live gap.
    """
    import_third_country = IvaCategory("import_third_country")
    kept = [
        binding
        for binding in revision.bindings
        if not (
            binding.source.value == "ledger_iva_aggregation"
            and getattr(binding.provider, "fact", None) == "base_amount_sum"
            and import_third_country in getattr(binding.provider, "categories", ())
        )
    ]
    assert len(kept) < len(revision.bindings), "the revision declares no import base binding to strip"
    return revision.model_copy(update={"bindings": tuple(kept)})


def test_the_committed_revision_draws_every_quantity_its_rows_carry(operation: PinnedAuthorityOperation) -> None:
    """The real Modelo 303 revision routes base, cuota and recargo -- no advisory."""
    rows = _observations(_sale("s-1", base="1000.00", iva="210.00", recargo="52.00"), authority=operation)

    assert unrouted_ledger_iva_quantities(_revision("303"), rows, authority=operation) == ()


def test_a_revision_drawing_no_base_surfaces_the_whole_base(operation: PinnedAuthorityOperation) -> None:
    """A revision declaring no base binding at all reports the whole base.

    The simpler of the two shapes: the fact reaches no binding on the revision,
    so every row carrying it is uncovered. Modelo 390 was the standing real
    instance until the annual-form campaign declared its base boxes.
    """
    revision = _revision_without_fact(_revision("303"), "base_amount_sum")
    rows = _observations(
        _sale("s-1", base="1000.00", iva="210.00"), _sale("s-2", base="2000.00", iva="420.00"), authority=operation
    )

    unrouted = unrouted_ledger_iva_quantities(revision, rows, authority=operation)

    assert len(unrouted) == 1
    assert unrouted[0].fact == "base_amount_sum"
    assert unrouted[0].total == Decimal("3000.00")
    assert len(unrouted[0].observations) == 2


def test_the_row_screen_stays_silent_on_the_same_defect(operation: PinnedAuthorityOperation) -> None:
    """The blindness this screen exists for, proved rather than asserted.

    Same revision and rows as the test above. The row screen reports nothing,
    because both rows are still consumed by the cuota bindings -- so without the
    quantity screen the undrawn base imponible has a clean screen on both sides.
    """
    revision = _revision_without_fact(_revision("303"), "base_amount_sum")
    rows = _observations(_sale("s-1", base="1000.00", iva="210.00"), authority=operation)

    assert unsupported_ledger_iva_observations(revision, rows, authority=operation) == ()
    assert unrouted_ledger_iva_quantities(revision, rows, authority=operation) != ()


def test_a_quantity_the_rows_do_not_carry_raises_nothing(operation: PinnedAuthorityOperation) -> None:
    """A legitimate zero is not a modelling gap.

    Anti-false-fire control: the recargo bindings are absent AND the rows carry
    no recargo. Without this the screen would fire on every taxpayer who simply
    sells to no recargo-regime retailer.
    """
    revision = _revision_without_fact(_revision("303"), "recargo_amount_sum")
    rows = _observations(_sale("s-1", base="1000.00", iva="210.00"), authority=operation)

    assert unrouted_ledger_iva_quantities(revision, rows, authority=operation) == ()


@pytest.mark.parametrize(
    ("fact", "expected_total"),
    [
        ("base_amount_sum", Decimal("1000.00")),
        ("iva_amount_sum", Decimal("210.00")),
        ("recargo_amount_sum", Decimal("52.00")),
    ],
)
def test_no_iva_fact_is_excluded_as_an_alternative_measure(
    fact: str, expected_total: Decimal, operation: PinnedAuthorityOperation
) -> None:
    """The IVA exclusion set is empty, and that is a measured property.

    On the renta side three income measures ARE alternatives, so omitting two of
    them is a modelling choice and screening them would fire on every revision.
    Base, cuota and recargo are not measures of one quantity: no one of them
    stands in for another, so dropping ANY of the three loses a real amount and
    every one of them must report.
    """
    revision = _revision_without_fact(_revision("303"), fact)
    rows = _observations(_sale("s-1", base="1000.00", iva="210.00", recargo="52.00"), authority=operation)

    unrouted = unrouted_ledger_iva_quantities(revision, rows, authority=operation)

    assert [entry.fact for entry in unrouted] == [fact]
    assert unrouted[0].total == expected_total


def test_the_screen_reads_the_revision_it_is_given(operation: PinnedAuthorityOperation) -> None:
    """Guards against a screen that hardcodes which facts M303 draws.

    An implementation asserting "the IVA family draws all three" would pass
    every test above. This one fails it: the same rows must report differently
    against a revision that draws the fact and one that does not.
    """
    committed = _revision("303")
    stripped = _revision_without_fact(committed, "base_amount_sum")
    rows = _observations(_sale("s-1", base="1000.00", iva="210.00"), authority=operation)

    assert unrouted_ledger_iva_quantities(committed, rows, authority=operation) == ()
    assert unrouted_ledger_iva_quantities(stripped, rows, authority=operation) != ()


def _reverse_charge_purchase() -> Transaction:
    """An intra-community acquisition: cuota self-assessed, base imponible carried.

    The flow direction is NOT set here. ``derive_flow_for_classification``
    routes every reverse-charge category to ``INVERSION_SUJETO_PASIVO``
    regardless of invoice direction, and the projection applies it — a fixture
    that hand-set ``SOPORTADO`` would screen a shape production never emits and
    manufacture findings from its own error.
    """
    raw = RawTransaction(
        provider_transaction_id="aic-1",
        booked_date=date(2025, 2, 10),
        value_date=date(2025, 2, 10),
        amount=Decimal("1000.00"),
        currency="EUR",
        counterparty="Proveedor UE",
        description="adquisicion intracomunitaria",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="c" * 64,
            source_row_index=2,
            source_format=SourceFormat.MANUAL,
            ingested_at=_NOW,
            provider_name="manual",
        ),
        raw_fields={"row": "aic-1"},
    )
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.OUTGOING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "taxable_base": Decimal("1000.00"),
            "iva_rate": Decimal("0.21"),
            "iva_amount": Decimal("210.00"),
            "iva_category": IvaCategory("intra_community_acquisition_reverse_charge"),
            "lifecycle_state": TransactionLifecycleState.ACTIVE,
            "classified_at": _NOW,
            "classified_by": "manual",
        },
    )


def _third_country_import() -> Transaction:
    """A third-country import: cuota self-assessed at customs, base imponible carried.

    Mirrors :func:`_reverse_charge_purchase`'s shape exactly, differing only in
    the classified category. The partitioned-gap tests below strip the import
    base bindings from a copy of the committed revision, so this row's base is
    the quantity the copy leaves undrawn while its cuota is still drawn.
    """
    raw = RawTransaction(
        provider_transaction_id="import-1",
        booked_date=date(2025, 2, 10),
        value_date=date(2025, 2, 10),
        amount=Decimal("1000.00"),
        currency="EUR",
        counterparty="Proveedor extracomunitario",
        description="importacion de bienes",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="d" * 64,
            source_row_index=2,
            source_format=SourceFormat.MANUAL,
            ingested_at=_NOW,
            provider_name="manual",
        ),
        raw_fields={"row": "import-1"},
    )
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.OUTGOING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "taxable_base": Decimal("1000.00"),
            "iva_rate": Decimal("0.21"),
            "iva_amount": Decimal("210.00"),
            "iva_category": IvaCategory("import_third_country"),
            "deduction_fact_kind": IvaDeductionFactKind.from_registry("import_current"),
            "deduction_provenance": IvaDeductionClassificationProvenance(
                authority=IvaDeductionEvidenceAuthority.from_registry("customs_declaration"),
                source_locator="customs:import-1",
                evidence_digest="e" * 64,
            ),
            "lifecycle_state": TransactionLifecycleState.ACTIVE,
            "classified_at": _NOW,
            "classified_by": "manual",
        },
    )


def test_a_partitioned_fact_is_screened_per_row_not_per_revision(operation: PinnedAuthorityOperation) -> None:
    """The gap a flat coverage set cannot see.

    The stripped Modelo 303 still declares ``base_amount_sum`` bindings, so "is
    this fact drawn" answers yes for every row. But those bindings select the
    domestic tiers, intra-community supplies/exports and the intra-community
    reverse-charge categories, while the cuota bindings ALSO reach the import
    category. A third-country import's base imponible is therefore reached by
    no base binding at all.

    A flat drawn-set is silent here, which is the same defect the quantity
    screen exists to catch, one level in: coverage must be asked per row and per
    fact, never per fact alone.
    """
    revision = _revision_without_import_base(_revision("303"))
    rows = _observations(_third_country_import(), authority=operation)

    unrouted = unrouted_ledger_iva_quantities(revision, rows, authority=operation)

    assert any(getattr(binding.provider, "fact", None) == "base_amount_sum" for binding in revision.bindings), (
        "the stripped revision must still declare the fact, or this is the no-binding shape"
    )
    assert [entry.fact for entry in unrouted] == ["base_amount_sum"]
    assert unrouted[0].total == Decimal("1000.00")
    # The cuota IS reached, by a binding selecting this row's category. Asserted
    # so the test cannot pass by reporting everything.
    assert "iva_amount_sum" not in {entry.fact for entry in unrouted}


def test_the_row_screen_is_silent_on_the_partitioned_gap(operation: PinnedAuthorityOperation) -> None:
    """Proved, not asserted: the row screen cannot report the case above.

    The import row IS consumed -- by the cuota bindings that select its
    category -- so the row-keyed screen sees nothing wrong while its base
    imponible reaches no binding.
    """
    revision = _revision_without_import_base(_revision("303"))
    rows = _observations(_third_country_import(), authority=operation)

    assert unsupported_ledger_iva_observations(revision, rows, authority=operation) == ()
    assert unrouted_ledger_iva_quantities(revision, rows, authority=operation) != ()


def test_an_ordinary_domestic_row_stays_silent_on_the_committed_revision(operation: PinnedAuthorityOperation) -> None:
    """Anti-false-fire control for the per-row coverage change.

    Per-row screening is strictly more sensitive than the flat set it replaced,
    so the risk it introduces is firing on the ordinary case and training
    operators to ignore the advisory. A domestic sale and a domestic purchase
    are both fully covered on the committed revision and must stay silent.
    """
    sale = _observations(_sale("dom-sale", base="1000.00", iva="210.00"), authority=operation)
    assert unrouted_ledger_iva_quantities(_revision("303"), sale, authority=operation) == ()


@pytest.mark.parametrize("modelo_id", ["303", "390"])
def test_the_import_base_is_routed_on_both_modelos_and_its_loss_is_reported(
    modelo_id: str, operation: PinnedAuthorityOperation
) -> None:
    """The import base reaches a box on both modelos; losing it is reported on both.

    Modelo 303 box [32] ("importaciones de bienes corrientes", base) and Modelo
    390 box [52] (its annual total) read the base of the import rows whose cuota
    [33] and [53] read, so a committed revision leaves no import base undrawn.
    Removing that binding is exactly the partitioned shape: the fact stays
    declared for other categories while the import rows reach none of them, and
    the screen reports it on either modelo.

    Both modelos are asserted together because the screen is the same on each,
    and pinning only the modelo that happened to be broken first is how this test
    would rot the next time a campaign lands.
    """
    revision = _revision(modelo_id)
    stripped = _revision_without_import_base(revision)
    import_row = _row(IvaCategory("import_third_country"), authority=operation)

    assert unrouted_ledger_iva_quantities(revision, [import_row], authority=operation) == ()
    reported = {
        category: [
            entry.fact
            for entry in unrouted_ledger_iva_quantities(
                stripped, [_row(category, authority=operation)], authority=operation
            )
        ]
        for category in (IvaCategory("import_third_country"),)
    }

    assert all(facts == ["base_amount_sum"] for facts in reported.values()), reported
    # The domestic tiers and the intra-community reverse-charge pair stay
    # covered on the stripped copy, so the screen must be silent there. Without
    # this the test would pass on a screen that reports every row of every
    # category.
    assert (
        unrouted_ledger_iva_quantities(
            stripped, [_row(IvaCategory("domestic_general"), authority=operation)], authority=operation
        )
        == ()
    )
    assert (
        unrouted_ledger_iva_quantities(
            stripped,
            [_row(IvaCategory("intra_community_acquisition_reverse_charge"), authority=operation)],
            authority=operation,
        )
        == ()
    )
    assert (
        unrouted_ledger_iva_quantities(
            stripped,
            [_row(IvaCategory("intra_community_service_acquisition_reverse_charge"), authority=operation)],
            authority=operation,
        )
        == ()
    )
