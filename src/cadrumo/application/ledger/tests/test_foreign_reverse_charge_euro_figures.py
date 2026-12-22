"""A foreign-currency reverse-charge purchase reaches Modelo 303 in euros only once its euro figures are stated.

A synthetic software subscription is bought from a supplier outside Spain and
paid in US dollars: 1234.56 USD, classified as an inversión del sujeto pasivo
(LIVA art. 84.Uno.2.º) at the general 21 % tipo, so the bank paid the base and
the recipient self-assesses 259.26 USD of cuota and deducts it again. The row
stores the European Central Bank reference rate the ledger took at entry.

LIVA art. 79.Once converts the contraprestación at the rate in force at the
devengo, and the Modelo declares euros. Before the person states or derives the
row's euro base and cuota the 303 preflight refuses the period, because the
native figures are not euros. The derivation the update operation offers then
works them out by hand:

- base: 1234.56 × 0.8765 = 1082.09184, half up to the cent 1082.09;
- cuota: 1082.09 × 0.21 = 227.2389, half up to the cent 227.24 (art. 90.Uno
  applies the tipo to the base; the native cuota is not converted on its own).

After it the period calculates: the self-assessed base and cuota (casillas 12
and 13) and the deducted base and cuota of the same operation carry exactly
those figures. A pair the person states afterwards replaces the derived one,
and the row's history keeps both. A row with no stored rate, or a rate from a
source the article does not name, is refused with the reason.

The conversion fixes the euros of the whole devengo, so a sale that carries a
recargo de equivalencia declares its recargo in euros too. A synthetic USD sale
to a retailer in the régimen especial: 1000.00 USD base, 210.00 USD cuota and
52.00 USD recargo at the published 5.2 % (LIVA arts. 160 and 161). A stated
base and cuota alone leave the period refused, because the recargo still has no
euro figure. The derivation applies the published rate to the euro base:

- base: 1000.00 × 0.8765 = 876.50;
- cuota: 876.50 × 0.21 = 184.065, half up 184.07;
- recargo: 876.50 × 0.052 = 45.578, half up 45.58,

and the general recargo casilla declares 45.58. A recargo the person states
replaces it.

Every case drives the registered ledger update executor, the 303 ledger
preflight and the ledger IVA source resolver over the published authority, for
every year of the registry's filing envelope.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ....core.iva_deduction_fact import IvaDeductionFactKind
from ....core.operations import profile_operation_subject
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope, revision_serving_period
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.categories.spending_category import SpendingCategory
from ....domain.currency.models import EurRateLookup, EurRateLookupStatus
from ....domain.currency.service import ECB_RATE_SOURCE_ID, CurrencyNormalizationService
from ....domain.iva.schema import IvaCategory
from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.work_unit import WorkUnit, WorkUnitState, derive_work_unit_id
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.eur_tax_substrate import EurTaxSubstrateDerivationRefusal, EurTaxSubstrateOrigin
from ....domain.transactions.ledger_walk import every_transaction
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ...aggregation.source_mesh import CalculationSourceContext, CalculationSourceResolution
from ...aggregation.tests.ledger_source_mesh_support import (
    BUCKET_ID,
    InMemoryTransactionCatalogueRepository,
    empty_invoice_repository,
    empty_prorrata_repository,
    ledger_iva_resolver,
)
from ...modelo.calculation_preparation import raise_if_ledger_preflight_blocks_calculation
from ...operations.models import OperationRequest
from ...operations.owner import OperationExecutorContext
from ...user_profile.tests.persona_profile_facts import persona_fact_strings
from .. import update_contracts as contracts
from .. import update_operation
from ..action_ports import LedgerActionPorts, LedgerActionPortsFactory
from ..actions_manual import transaction_from_command
from ..eur_figures import EurFiguresEffect
from ..evidence import MediaKind, PurchaseInvoiceEvidence
from ..models import ManualLedgerTransactionCommand
from ..own_account_ports import OwnAccountRepositoryProtocol
from .action_port_fakes import empty_usage_ratio_profile
from .ledger_input_rule_support import Cancellation, RecordingEvents, RecordingOperands
from .test_classification_rule_plan import BUCKET, ClassificationScenario

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEARS = tuple(filing_year_envelope().years)
_PROFILE = UUID(BUCKET)
_USD_BASE = Decimal("1234.56")
_USD_CUOTA = Decimal("259.26")
_RATE = Decimal("0.8765")
_EUR_BASE = Decimal("1082.09")
_EUR_CUOTA = Decimal("227.24")
_STATED_BASE = Decimal("1082.51")
_STATED_CUOTA = Decimal("227.33")

_SALE_USD_BASE = Decimal("1000.00")
_SALE_USD_CUOTA = Decimal("210.00")
_SALE_USD_RECARGO = Decimal("52.00")
_SALE_EUR_BASE = Decimal("876.50")
_SALE_EUR_CUOTA = Decimal("184.07")
_SALE_EUR_RECARGO = Decimal("45.58")
_SALE_STATED_RECARGO = Decimal("45.59")
_GENERAL_RECARGO_CUOTA = "modelo-303-recargo-equivalencia-general-cuota"

_SELF_ASSESSED_BASE = "modelo-303-iva-autorepercutido-interior-devengado-base"
_SELF_ASSESSED_CUOTA = "modelo-303-iva-autorepercutido-interior-devengado-cuota"
_DEDUCTED_BASE = "modelo-303-iva-autorepercutido-interior-deducible-base"
_DEDUCTED_CUOTA = "modelo-303-iva-autorepercutido-interior-deducible-cuota"


class _FixedRate:
    """A rate series that answers one rate for every date, under the source it names."""

    def __init__(self, source: str) -> None:
        self.rate_source_id = source

    def lookup_eur_rate(self, currency: str, rate_date: date) -> EurRateLookup:
        del currency
        return EurRateLookup(
            status=EurRateLookupStatus.FOUND,
            rate_date=rate_date,
            source=self.rate_source_id,
            rate=_RATE,
            observation_date=rate_date,
        )


def _paid_on(year: int) -> date:
    return date(year, 5, 12)


def _invoice(year: int) -> PurchaseInvoiceEvidence:
    """The supplier's invoice the deduction rests on (LIVA art. 97), registered as evidence."""
    digest = "e" * 64
    at = datetime(year, 5, 13, 9, 0, tzinfo=UTC)
    return PurchaseInvoiceEvidence(
        evidence_id="f" * 64,
        bucket_id=BUCKET,
        source_path="synthetic-us-software-invoice.pdf",
        source_sha256=digest,
        attachment_id=digest,
        media_kind=MediaKind.PDF,
        supplier="Example Software Inc.",
        invoice_number="INV-US-0042",
        invoice_date=_paid_on(year).isoformat(),
        taxable_base=_USD_BASE,
        iva_rate=Decimal("21"),
        iva_amount=_USD_CUOTA,
        created_at=at,
        updated_at=at,
    )


def _subscription(year: int, *, rate_source: str | None, operation: PinnedAuthorityOperation) -> Transaction:
    """The stored USD reverse-charge purchase, converted at entry when a rate series is bound."""
    command = ManualLedgerTransactionCommand(
        bucket_id=BUCKET,
        booked_date=_paid_on(year),
        value_date=_paid_on(year),
        amount=_USD_BASE,
        currency="USD",
        direction=TransactionDirection.OUTGOING,
        counterparty="Example Software Inc.",
        description="Annual software subscription",
        business_classification=BusinessClassification.BUSINESS,
        category_id=SpendingCategory.from_registry("software_suscripcion").value,
        taxable_base=_USD_BASE,
        iva_rate=Decimal("0.21"),
        iva_amount=_USD_CUOTA,
        iva_category=IvaCategory("domestic_reverse_charge"),
        deduction_fact_kind=IvaDeductionFactKind.from_registry("domestic_current"),
        purchase_invoice_evidence_id=_invoice(year).evidence_id,
        source_jurisdiction="ES",
        actor="operator",
        source_command="aeat app ledger add",
    )
    normalizer = None if rate_source is None else CurrencyNormalizationService(rate_provider=_FixedRate(rate_source))
    return transaction_from_command(
        command,
        occurred_at=datetime(year, 5, 13, 9, 0, tzinfo=UTC),
        currency_normalizer=normalizer,
        evidence_records=(_invoice(year),),
        operation=operation,
    )


def _recargo_sale(year: int, *, operation: PinnedAuthorityOperation) -> Transaction:
    """The stored USD sale to a retailer in recargo de equivalencia, converted at entry at the ECB rate."""
    command = ManualLedgerTransactionCommand(
        bucket_id=BUCKET,
        booked_date=_paid_on(year),
        value_date=_paid_on(year),
        amount=_SALE_USD_BASE + _SALE_USD_CUOTA + _SALE_USD_RECARGO,
        currency="USD",
        direction=TransactionDirection.INCOMING,
        counterparty="Example Retail S.L.",
        description="Wholesale goods invoiced in dollars",
        business_classification=BusinessClassification.BUSINESS,
        taxable_base=_SALE_USD_BASE,
        iva_rate=Decimal("0.21"),
        iva_amount=_SALE_USD_CUOTA,
        recargo_amount=_SALE_USD_RECARGO,
        source_jurisdiction="ES",
        actor="operator",
        source_command="aeat app ledger add",
    )
    return transaction_from_command(
        command,
        occurred_at=datetime(year, 5, 13, 9, 0, tzinfo=UTC),
        currency_normalizer=CurrencyNormalizationService(rate_provider=_FixedRate(ECB_RATE_SOURCE_ID)),
        operation=operation,
    )


def _scenario(stored: Transaction, operation: PinnedAuthorityOperation, year: int) -> ClassificationScenario:
    scenario = ClassificationScenario(
        TransactionCatalogue.from_transactions((stored,), authority=operation), operation=operation
    )
    scenario.ports = replace(scenario.ports, purchase_invoice_evidence_records=(_invoice(year),))
    return scenario


def _unused_own_accounts(*, bucket_id: str) -> OwnAccountRepositoryProtocol:
    raise AssertionError(f"unexpected own-account lookup for {bucket_id}")


async def _update(
    scenario: ClassificationScenario,
    operation: PinnedAuthorityOperation,
    transaction_id: str,
    *,
    derive: bool = False,
    language: OutputLanguage = OutputLanguage.EN,
    **patch: str,
) -> contracts.LedgerUpdateExecutionResult:
    operands = RecordingOperands()
    context = SimpleNamespace(
        identity=SimpleNamespace(
            definition_id=contracts.LEDGER_UPDATE_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(BUCKET),
        ),
        authority_operation=operation,
        cancellation=Cancellation(),
        events=RecordingEvents(),
        operands=operands,
    )
    ports: LedgerActionPorts = scenario.ports
    executor = update_operation.LedgerUpdateExecutor(
        cast(LedgerActionPortsFactory, lambda **_kwargs: ports),
        own_account_repository_factory=_unused_own_accounts,
    )
    request = OperationRequest[contracts.LedgerUpdateRequest](
        definition_id=contracts.LEDGER_UPDATE_OPERATION_DEFINITION_ID,
        subject_ref=context.identity.subject_ref,
        payload=contracts.LedgerUpdateRequest(
            profile_id=_PROFILE,
            transaction_id=transaction_id,
            patch=contracts.LedgerUpdatePatch.model_validate(patch),
            patch_fields=cast(tuple[contracts.LedgerUpdatePatchField, ...], tuple(sorted(patch))),
            derive_eur_figures=derive,
            output_language=language,
        ),
    )
    await executor.execute(request, cast(OperationExecutorContext, context))
    detail = operands.value
    assert isinstance(detail, contracts.LedgerUpdateExecutionResult)
    return detail


def _work_unit(year: int) -> WorkUnit:
    period = Period.from_year_and_code(year, "2T")
    revision_id = str(revision_serving_period("303", year, "2T").id)
    created = datetime(year, 7, 1, 9, 0, tzinfo=UTC)
    return WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=BUCKET,
            modelo=ModeloCode("303"),
            filing_year=year,
            period=period,
            revision_id=revision_id,
        ),
        bucket_id=BUCKET,
        modelo=ModeloCode("303"),
        filing_year=year,
        period=period,
        revision_id=revision_id,
        name=f"m303-{year}-2T",
        created_at=created,
        updated_at=created,
        state=WorkUnitState.BORRADOR,
    )


def _preflight(scenario: ClassificationScenario, operation: PinnedAuthorityOperation, year: int) -> None:
    raise_if_ledger_preflight_blocks_calculation(
        work_unit=_work_unit(year),
        revision=published_snapshot("303", filing_year=year, period="2T").revision,
        transaction_repository=scenario.ports.transaction_repository,
        invoice_reader=empty_invoice_repository(),
        usage_ratio_profile_loader=empty_usage_ratio_profile,
        operation=operation,
        profile_values=persona_fact_strings(),
    )


def _resolution(
    catalogue: TransactionCatalogue, year: int, *, operation: PinnedAuthorityOperation
) -> CalculationSourceResolution:
    repository = InMemoryTransactionCatalogueRepository(bucket_id=BUCKET_ID)
    repository.save(catalogue, operation=operation)
    with bundled_indexed_authority().operation() as operation:
        return ledger_iva_resolver(
            transaction_repository=repository,
            invoice_repository=empty_invoice_repository(),
            prorrata_register_repository=empty_prorrata_repository(),
        ).resolve(
            CalculationSourceContext(
                bucket_id=BUCKET_ID,
                modelo="303",
                filing_year=year,
                period=Period.from_year_and_code(year, "2T"),
                revision=published_snapshot("303", filing_year=year, period="2T").revision,
                operation=operation,
            ),
        )


def _declared(catalogue: TransactionCatalogue, year: int, *, operation: PinnedAuthorityOperation) -> dict[str, Decimal]:
    resolution = _resolution(catalogue, year, operation=operation)
    assert resolution.binding_values, [(d.reason, d.message) for d in resolution.diagnostics]
    return {str(key): value for key, value in resolution.binding_values.items() if value}


def _left_out_for(scenario: ClassificationScenario, operation: PinnedAuthorityOperation, year: int) -> set[str]:
    """What the 303 says the movements it leaves out lack."""
    return {
        value
        for diagnostic in _resolution(
            every_transaction(scenario.ports.transaction_repository, operation=operation), year, operation=operation
        ).diagnostics
        if diagnostic.reason == "ledger_movement_incomplete" and diagnostic.fact is not None
        for name, value in diagnostic.fact.values
        if name == "movement_gap"
    }


def _stored(scenario: ClassificationScenario, *, operation: PinnedAuthorityOperation) -> Transaction:
    (row,) = every_transaction(scenario.ports.transaction_repository, operation=operation).values()
    return row


@pytest.fixture(autouse=True)
def _active_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: BUCKET)


@pytest.mark.asyncio
@pytest.mark.parametrize("year", _YEARS)
async def test_the_row_is_left_out_until_the_derived_euro_figures_reach_the_reverse_charge_boxes(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    stored = _subscription(year, rate_source=ECB_RATE_SOURCE_ID, operation=operation)
    assert stored.value_in_eur == _EUR_BASE
    scenario = _scenario(stored, operation, year)

    _preflight(scenario, operation, year)
    assert _left_out_for(scenario, operation, year) == {"missing_eur_tax_substrate"}

    detail = await _update(scenario, operation, stored.transaction_id, derive=True)

    assert detail.outcome == "updated", detail
    derived = _stored(scenario, operation=operation).eur_tax_substrate
    assert derived is not None
    assert (derived.taxable_base_eur, derived.iva_amount_eur) == (_EUR_BASE, _EUR_CUOTA)
    assert derived.origin is EurTaxSubstrateOrigin.DERIVED_FROM_STORED_RATE
    assert (derived.rate, derived.rate_date, derived.rate_source) == (_RATE, _paid_on(year), ECB_RATE_SOURCE_ID)
    _preflight(scenario, operation, year)
    declared = _declared(
        every_transaction(scenario.ports.transaction_repository, operation=operation), year, operation=operation
    )
    assert declared.get(_SELF_ASSESSED_BASE) == _EUR_BASE, declared
    assert declared.get(_SELF_ASSESSED_CUOTA) == _EUR_CUOTA, declared
    assert declared.get(_DEDUCTED_BASE) == _EUR_BASE, declared
    assert declared.get(_DEDUCTED_CUOTA) == _EUR_CUOTA, declared


@pytest.mark.asyncio
@pytest.mark.parametrize("year", _YEARS)
async def test_a_stated_pair_replaces_the_derived_one_and_the_history_keeps_both(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    stored = _subscription(year, rate_source=ECB_RATE_SOURCE_ID, operation=operation)
    scenario = _scenario(stored, operation, year)
    await _update(scenario, operation, stored.transaction_id, derive=True)

    detail = await _update(
        scenario,
        operation,
        stored.transaction_id,
        taxable_base_eur=str(_STATED_BASE),
        iva_amount_eur=str(_STATED_CUOTA),
    )

    assert detail.outcome == "updated", detail
    row = _stored(scenario, operation=operation)
    assert row.eur_tax_substrate is not None
    assert row.eur_tax_substrate.origin is EurTaxSubstrateOrigin.STATED
    assert [(pair.origin, pair.taxable_base_eur, pair.iva_amount_eur) for pair in row.eur_tax_substrate_history] == [
        (EurTaxSubstrateOrigin.DERIVED_FROM_STORED_RATE, _EUR_BASE, _EUR_CUOTA),
        (EurTaxSubstrateOrigin.STATED, _STATED_BASE, _STATED_CUOTA),
    ]
    declared = _declared(
        every_transaction(scenario.ports.transaction_repository, operation=operation), year, operation=operation
    )
    assert declared.get(_SELF_ASSESSED_BASE) == _STATED_BASE, declared
    assert declared.get(_DEDUCTED_CUOTA) == _STATED_CUOTA, declared


@pytest.mark.asyncio
@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize(
    ("rate_source", "reason"),
    [
        (None, EurTaxSubstrateDerivationRefusal.RATE_MISSING),
        ("synthetic-reference", EurTaxSubstrateDerivationRefusal.RATE_SOURCE_NOT_OFFICIAL),
    ],
)
async def test_a_row_without_an_article_79_rate_is_refused_with_the_reason(
    year: int,
    rate_source: str | None,
    reason: EurTaxSubstrateDerivationRefusal,
    operation: PinnedAuthorityOperation,
) -> None:
    stored = _subscription(year, rate_source=rate_source, operation=operation)
    scenario = _scenario(stored, operation, year)

    detail = await _update(scenario, operation, stored.transaction_id, derive=True)

    assert detail.outcome == "validation_error", detail
    assert _stored(scenario, operation=operation) == stored
    (sentence,) = detail.validation_messages
    assert sentence == tr(
        f"errors.transaction.eur_figures_derivation.{reason.value}",
        locale=OutputLanguage.EN.value,
        currency="USD",
        rate_source=str(rate_source),
    )
    assert reason.value not in sentence


@pytest.mark.asyncio
@pytest.mark.parametrize("year", _YEARS)
async def test_a_recargo_sale_is_left_out_until_its_euro_recargo_is_held_then_declares_it(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    stored = _recargo_sale(year, operation=operation)
    scenario = _scenario(stored, operation, year)
    _preflight(scenario, operation, year)
    assert _left_out_for(scenario, operation, year) == {"missing_eur_tax_substrate"}

    pair_only = await _update(
        scenario,
        operation,
        stored.transaction_id,
        taxable_base_eur="876.5",
        iva_amount_eur=str(_SALE_EUR_CUOTA),
    )
    assert pair_only.outcome == "updated", pair_only
    _preflight(scenario, operation, year)
    assert _left_out_for(scenario, operation, year) == {"missing_eur_tax_substrate"}

    derived = await _update(scenario, operation, stored.transaction_id, derive=True)

    assert derived.outcome == "updated", derived
    figures = _stored(scenario, operation=operation).eur_tax_substrate
    assert figures is not None
    assert (figures.taxable_base_eur, figures.iva_amount_eur, figures.recargo_amount_eur) == (
        _SALE_EUR_BASE,
        _SALE_EUR_CUOTA,
        _SALE_EUR_RECARGO,
    )
    assert figures.origin is EurTaxSubstrateOrigin.DERIVED_FROM_STORED_RATE
    _preflight(scenario, operation, year)
    assert _declared(
        every_transaction(scenario.ports.transaction_repository, operation=operation), year, operation=operation
    ).get(_GENERAL_RECARGO_CUOTA) == (_SALE_EUR_RECARGO)


@pytest.mark.asyncio
@pytest.mark.parametrize("year", _YEARS)
async def test_a_stated_euro_recargo_replaces_the_derived_one_and_keeps_the_held_pair(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    stored = _recargo_sale(year, operation=operation)
    scenario = _scenario(stored, operation, year)
    await _update(scenario, operation, stored.transaction_id, derive=True)

    detail = await _update(scenario, operation, stored.transaction_id, recargo_amount_eur=str(_SALE_STATED_RECARGO))

    assert detail.outcome == "updated", detail
    figures = _stored(scenario, operation=operation).eur_tax_substrate
    assert figures is not None
    assert (figures.origin, figures.taxable_base_eur, figures.iva_amount_eur, figures.recargo_amount_eur) == (
        EurTaxSubstrateOrigin.STATED,
        _SALE_EUR_BASE,
        _SALE_EUR_CUOTA,
        _SALE_STATED_RECARGO,
    )
    _preflight(scenario, operation, year)
    assert _declared(
        every_transaction(scenario.ports.transaction_repository, operation=operation), year, operation=operation
    ).get(_GENERAL_RECARGO_CUOTA) == (_SALE_STATED_RECARGO)


# A payment for an operation outside the Spanish IVA taxable event (LIVA arts. 4 and 7; a service whose place
# of supply art. 69 puts abroad is not subject either) bears no IVA soportado, and the 303's non-subject box
# (casilla 120, "operaciones no sujetas por reglas de localización") declares only the operations the
# taxpayer performs. Its base reaches no box, so it owes the 303 no base, tipo or cuota, and a
# foreign-currency one no euro base or cuota either.
_NON_SUBJECT_USD = Decimal("15.00")
_NON_SUBJECT_EUR = Decimal("13.15")


def _non_subject(
    year: int,
    category: str,
    *,
    direction: TransactionDirection = TransactionDirection.OUTGOING,
    taxable_base: Decimal | None = None,
    iva_rate: Decimal | None = None,
    iva_amount: Decimal | None = None,
    operation: PinnedAuthorityOperation,
) -> Transaction:
    """A stored USD movement whose IVA category places it outside the Spanish IVA, converted at the ECB rate."""
    command = ManualLedgerTransactionCommand(
        bucket_id=BUCKET,
        booked_date=_paid_on(year),
        value_date=_paid_on(year),
        amount=_NON_SUBJECT_USD,
        currency="USD",
        direction=direction,
        counterparty="Example Hosting Inc.",
        description="Monthly hosting billed from abroad",
        business_classification=BusinessClassification.BUSINESS,
        category_id=SpendingCategory.from_registry("software_suscripcion").value
        if direction is TransactionDirection.OUTGOING
        else None,
        taxable_base=taxable_base,
        iva_rate=iva_rate,
        iva_amount=iva_amount,
        iva_category=IvaCategory(category),
        source_jurisdiction="ES",
        actor="operator",
        source_command="aeat app ledger add",
    )
    return transaction_from_command(
        command,
        occurred_at=datetime(year, 5, 13, 9, 0, tzinfo=UTC),
        currency_normalizer=CurrencyNormalizationService(rate_provider=_FixedRate(ECB_RATE_SOURCE_ID)),
        operation=operation,
    )


def _iva_diagnostic_reasons(
    catalogue: TransactionCatalogue, year: int, *, operation: PinnedAuthorityOperation
) -> set[str]:
    repository = InMemoryTransactionCatalogueRepository(bucket_id=BUCKET_ID)
    repository.save(catalogue, operation=operation)
    with bundled_indexed_authority().operation() as operation:
        resolution = ledger_iva_resolver(
            transaction_repository=repository,
            invoice_repository=empty_invoice_repository(),
            prorrata_register_repository=empty_prorrata_repository(),
        ).resolve(
            CalculationSourceContext(
                bucket_id=BUCKET_ID,
                modelo="303",
                filing_year=year,
                period=Period.from_year_and_code(year, "2T"),
                revision=published_snapshot("303", filing_year=year, period="2T").revision,
                operation=operation,
            ),
        )
    return {str(diagnostic.reason) for diagnostic in resolution.diagnostics} | {
        diagnostic.message for diagnostic in resolution.diagnostics
    }


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize("category", ["domestic_not_subject", "operacion_no_sujeta"])
@pytest.mark.parametrize(
    "native",
    [
        (None, None, None),
        (_NON_SUBJECT_USD, None, None),
        (None, Decimal(0), None),
        (_NON_SUBJECT_USD, Decimal(0), Decimal(0)),
    ],
    ids=["no-figures", "base-only", "tipo-only", "zero-tipo"],
)
def test_a_foreign_payment_outside_spanish_iva_needs_no_euro_figures(
    year: int,
    category: str,
    native: tuple[Decimal | None, Decimal | None, Decimal | None],
    operation: PinnedAuthorityOperation,
) -> None:
    base, rate, cuota = native
    stored = _non_subject(year, category, taxable_base=base, iva_rate=rate, iva_amount=cuota, operation=operation)
    assert stored.value_in_eur == _NON_SUBJECT_EUR
    assert stored.eur_tax_substrate is None
    scenario = _scenario(stored, operation, year)

    _preflight(scenario, operation, year)
    reasons = _iva_diagnostic_reasons(
        every_transaction(scenario.ports.transaction_repository, operation=operation), year, operation=operation
    )
    assert not any("missing_" in reason for reason in reasons), reasons


@pytest.mark.parametrize("year", _YEARS)
def test_a_foreign_non_subject_supply_the_taxpayer_makes_still_needs_its_euro_base(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    stored = _non_subject(
        year,
        "domestic_not_subject",
        direction=TransactionDirection.INCOMING,
        taxable_base=_NON_SUBJECT_USD,
        iva_rate=Decimal(0),
        iva_amount=Decimal(0),
        operation=operation,
    )
    scenario = _scenario(stored, operation, year)

    _preflight(scenario, operation, year)
    assert _left_out_for(scenario, operation, year) == {"missing_eur_tax_substrate"}
    reasons = _iva_diagnostic_reasons(
        every_transaction(scenario.ports.transaction_repository, operation=operation), year, operation=operation
    )
    assert any("missing_eur_tax_substrate" in reason for reason in reasons), reasons


@pytest.mark.asyncio
@pytest.mark.parametrize("language", list(OutputLanguage))
async def test_a_euro_base_without_its_cuota_is_refused_in_the_requested_language(
    language: OutputLanguage, operation: PinnedAuthorityOperation
) -> None:
    year = _YEARS[-1]
    stored = _subscription(year, rate_source=ECB_RATE_SOURCE_ID, operation=operation)
    scenario = _scenario(stored, operation, year)

    detail = await _update(scenario, operation, stored.transaction_id, language=language, taxable_base_eur="13.15")

    assert detail.outcome == "validation_error", detail
    assert _stored(scenario, operation=operation) == stored
    (sentence,) = detail.validation_messages
    assert sentence == tr("errors.transaction.eur_figures.pair_incomplete", locale=language.value)
    if language is OutputLanguage.ES:
        assert sentence == "La base y la cuota en euros van juntas: indica las dos, o ninguna."


# What an edit that says nothing about the euro figures does to the pair the row holds. A stated pair is
# the person's own fact: it stays, unless the edit contradicts it, which is refused. A derived pair follows
# the native figures it was derived from: it is derived again, or withdrawn when the stored rate can no
# longer give it. The result names either.


@pytest.mark.asyncio
@pytest.mark.parametrize("year", _YEARS)
async def test_a_stated_pair_survives_an_iva_edit_it_agrees_with(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    stored = _non_subject(year, "domestic_not_subject", taxable_base=_NON_SUBJECT_USD, operation=operation)
    scenario = _scenario(stored, operation, year)
    await _update(scenario, operation, stored.transaction_id, taxable_base_eur="13.15", iva_amount_eur="0")

    detail = await _update(scenario, operation, stored.transaction_id, iva_rate="0", iva_amount="0")

    assert detail.outcome == "updated", detail
    assert detail.result is not None
    assert detail.result.eur_figures_effect is None
    figures = _stored(scenario, operation=operation).eur_tax_substrate
    assert figures is not None
    assert (figures.origin, figures.taxable_base_eur, figures.iva_amount_eur) == (
        EurTaxSubstrateOrigin.STATED,
        Decimal("13.15"),
        Decimal("0"),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("year", _YEARS)
async def test_an_edit_contradicting_a_stated_pair_is_taken_and_marks_the_conflict(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    stored = _subscription(year, rate_source=ECB_RATE_SOURCE_ID, operation=operation)
    scenario = _scenario(stored, operation, year)
    await _update(
        scenario,
        operation,
        stored.transaction_id,
        taxable_base_eur=str(_STATED_BASE),
        iva_amount_eur=str(_STATED_CUOTA),
    )

    detail = await _update(
        scenario, operation, stored.transaction_id, language=OutputLanguage.ES, iva_rate="0", iva_amount="0"
    )

    assert detail.outcome == "updated", detail
    row = _stored(scenario, operation=operation)
    assert row.iva_amount == Decimal("0")
    assert row.eur_tax_substrate is not None
    assert row.eur_tax_substrate.iva_amount_eur == _STATED_CUOTA
    assert detail.result is not None
    assert detail.result.transaction is not None
    mark = detail.result.transaction.amount_inconsistency
    assert mark is not None
    assert mark.field == "iva_amount_eur"
    assert mark.words.startswith("La cuota en euros que indicaste no casa")


@pytest.mark.asyncio
@pytest.mark.parametrize("year", _YEARS)
async def test_a_derived_pair_is_derived_again_when_its_base_moves_and_the_result_says_so(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    stored = _subscription(year, rate_source=ECB_RATE_SOURCE_ID, operation=operation)
    scenario = _scenario(stored, operation, year)
    await _update(scenario, operation, stored.transaction_id, derive=True)

    # 1000.00 x 0.8765 = 876.50; 876.50 x 0.21 = 184.065, half up 184.07 (LIVA arts. 79.Once and 90.Uno).
    detail = await _update(
        scenario, operation, stored.transaction_id, amount="1000", taxable_base="1000", iva_amount="210"
    )

    assert detail.outcome == "updated", detail
    assert detail.result is not None
    assert detail.result.eur_figures_effect is EurFiguresEffect.REDERIVED
    figures = _stored(scenario, operation=operation).eur_tax_substrate
    assert figures is not None
    assert (figures.origin, figures.taxable_base_eur, figures.iva_amount_eur) == (
        EurTaxSubstrateOrigin.DERIVED_FROM_STORED_RATE,
        Decimal("876.50"),
        Decimal("184.07"),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("year", _YEARS)
async def test_a_derived_pair_the_stored_rate_can_no_longer_give_is_withdrawn_and_the_result_says_so(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    stored = _subscription(year, rate_source=ECB_RATE_SOURCE_ID, operation=operation)
    scenario = _scenario(stored, operation, year)
    await _update(scenario, operation, stored.transaction_id, derive=True)

    # The stored rate is the one of the old devengo; art. 79.Once takes the rate in force at the new one.
    detail = await _update(scenario, operation, stored.transaction_id, operation_date=date(year, 5, 2).isoformat())

    assert detail.outcome == "updated", detail
    assert detail.result is not None
    assert detail.result.eur_figures_effect is EurFiguresEffect.WITHDRAWN
    row = _stored(scenario, operation=operation)
    assert row.eur_tax_substrate is None
    assert [pair.origin for pair in row.eur_tax_substrate_history] == [EurTaxSubstrateOrigin.DERIVED_FROM_STORED_RATE]
