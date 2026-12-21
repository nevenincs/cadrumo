"""A received invoice's stated retención reaches Modelo 111 and Modelo 115 the way a taxpayer records it.

APP-QA's first quarter of 2025 in miniature. The taxpayer keeps the Libro de
facturas and pays from the bank account; nothing is captured by hand.

- A gestoría run by a natural person bills 300.00 plus 21 per cent IVA and
  withholds 15 per cent, 45.00, paid net at 318.00. Hand-derived Modelo 111
  oracle (AEAT instructions, casillas 07 to 09 and 30; RIRPF arts. 95 and 101):
  one perceptor, base 300.00, retención 45.00, total 45.00.
- A landlord company bills the premises' rent of 1500.00 plus IVA and withholds
  19 per cent, 285.00. Hand-derived Modelo 115 oracle (AEAT instructions,
  casillas 01 to 03; RIRPF arts. 100 and 101, RIS arts. 60.1.e and 65): one
  perceptor, base 1500.00, retención 285.00.
- The same gestoría organised as an SLP bills a professional fee with the same
  15 per cent stated. RIS art. 60.1 lists no professional fee among an IS
  taxpayer's income subject to retención, so the invoice is a blocking finding
  and Modelo 111 is not completed without it.

None of the invoices declares an IVA treatment: the invoice book import sets none.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.published_authority import (
    published_snapshot,
    published_supported_filing_years,
)
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue

from ....core.config import override_settings
from ....core.external_constants import OutputLanguage
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.bindings import resolve_available_bound_inputs_by_casilla_id
from ....domain.calculations.registry.formula_runtime import calculate_registry_snapshot
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.calculations.registry.schema import RegistrySnapshot
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.models import Invoice
from ....domain.modelos.calculation_revision_sources import CalculationNoteSentence
from ....domain.transactions.models import TransactionCatalogue
from ...operations.error_detail import operation_refusal_words
from ...operations.next_step import OperationOpenMovementStepV1
from ..errors import RetencionesWindowUnplacedError
from ..modelo_bindings_retenciones import RetencionesAggregationSourceResolver
from ..received_invoice_withholding import ReceivedInvoiceWithholdingFindingKind
from ..retencion_observations_repository import RetencionObservationPorts
from ..source_mesh import CalculationSourceContext, CalculationSourceResolution
from .received_invoice_withholding_support import (
    NATURAL_PERSON_PROFESSIONAL_NIF,
    PROFESSIONAL_COMPANY_NIF,
    EmptyRetencionStore,
    invoice_catalogue_ports,
    paying_movement,
    professional_fee_quarter,
    received_invoice,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

BUCKET = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_YEAR = 2025
_Q1 = Period.from_year_and_code(_YEAR, "1T")
_NATURAL_PERSON_NIF = "12345678Z"
_COMPANY_NIF = "B00010025"


def _quarter(*, gestoria_nif: str, authority: GovernedFactSource) -> tuple[InvoiceCatalogue, TransactionCatalogue]:
    fee = paying_movement(
        "GESTORIA-0125", date(_YEAR, 2, 10), cash=Decimal("318.00"), irpf_category="actividad_economica"
    )
    rent = paying_movement(
        "ALQUILER-0125", date(_YEAR, 1, 5), cash=Decimal("1530.00"), irpf_category="arrendamiento_local"
    )
    gestoria = received_invoice(
        "G-2025-014",
        date(_YEAR, 2, 3),
        supplier="Gestoría Ejemplo",
        tax_id=gestoria_nif,
        base=Decimal("300.00"),
        retencion=Decimal("45.00"),
        rate=Decimal("0.15"),
        linked=(fee.transaction_id,),
        bucket_id=BUCKET,
    )
    landlord = received_invoice(
        "A-2025-001",
        date(_YEAR, 1, 2),
        supplier="Inmuebles Ejemplo SL",
        tax_id=_COMPANY_NIF,
        base=Decimal("1500.00"),
        retencion=Decimal("285.00"),
        rate=Decimal("0.19"),
        # Held on the movement alone, as the invoice book import leaves it.
        linked=(),
        bucket_id=BUCKET,
    )
    movements = (fee, rent.model_copy(update={"invoice_id": landlord.invoice_id}))
    return build_invoice_catalogue((gestoria, landlord)), TransactionCatalogue.from_transactions(
        movements, authority=authority
    )


def _resolve(
    modelo: str, *, gestoria_nif: str = _NATURAL_PERSON_NIF, authority: GovernedFactSource
) -> tuple[RegistrySnapshot, CalculationSourceResolution]:
    invoices, movements = _quarter(gestoria_nif=gestoria_nif, authority=authority)
    snapshot = published_snapshot(modelo, filing_year=_YEAR, period="1T")
    resolver = RetencionesAggregationSourceResolver(
        ports=RetencionObservationPorts(repository=EmptyRetencionStore()),
        invoice_catalogue=invoice_catalogue_ports(invoices, movements),
    )
    with bundled_indexed_authority().operation() as operation:
        resolution = resolver.resolve(
            CalculationSourceContext(
                bucket_id=BUCKET,
                modelo=modelo,
                filing_year=_YEAR,
                period=_Q1,
                revision=snapshot.revision,
                operation=operation,
            )
        )
    return snapshot, resolution


def _casillas(snapshot: RegistrySnapshot, resolution: CalculationSourceResolution) -> dict[str, Decimal]:
    result = calculate_registry_snapshot(
        snapshot,
        operation=pinned_operation_for_tests(),
        inputs=resolve_available_bound_inputs_by_casilla_id(snapshot.revision, resolution.binding_values),
        binding_values=resolution.binding_values,
        date_context={"filing_period": date(_YEAR, 3, 31)},
    )
    return {str(casilla): value for casilla, value in result.values.items()}


def test_a_natural_person_gestorias_retencion_fills_modelo_111_activity_boxes(
    operation: PinnedAuthorityOperation,
) -> None:
    snapshot, resolution = _resolve("111", authority=operation)

    casillas = _casillas(snapshot, resolution)

    assert resolution.diagnostics == ()
    assert casillas["07"] == Decimal("1")
    assert casillas["08"] == Decimal("300.00")
    assert casillas["09"] == Decimal("45.00")
    assert casillas["30"] == Decimal("45.00")


def test_a_landlord_companys_retencion_fills_modelo_115(operation: PinnedAuthorityOperation) -> None:
    snapshot, resolution = _resolve("115", authority=operation)

    casillas = _casillas(snapshot, resolution)

    assert resolution.diagnostics == ()
    assert casillas["01"] == Decimal("1")
    assert casillas["02"] == Decimal("1500.00")
    assert casillas["03"] == Decimal("285.00")


def test_an_slps_professional_fee_with_a_stated_retencion_holds_modelo_111_back(
    operation: PinnedAuthorityOperation,
) -> None:
    _, resolution = _resolve("111", gestoria_nif=_COMPANY_NIF, authority=operation)

    assert resolution.binding_values == {}
    assert resolution.unresolved_binding_ids
    assert [(item.reason, item.fact.sentence if item.fact else None) for item in resolution.diagnostics] == [
        ("source_domain_not_ready", CalculationNoteSentence.WITHHOLDING_INVOICE_ENTITY_PROFESSIONAL_FEE)
    ]
    fact = resolution.diagnostics[0].fact
    assert fact is not None
    assert dict(fact.values) == {"invoice": "G-2025-014", "counterparty": "Gestoría Ejemplo", "amount": "45.00"}


def test_the_slps_fee_does_not_disturb_modelo_115(operation: PinnedAuthorityOperation) -> None:
    _, resolution = _resolve("115", gestoria_nif=_COMPANY_NIF, authority=operation)

    assert resolution.diagnostics == ()


def test_an_unpaid_invoice_is_not_yet_a_retencion_for_a_natural_person(operation: PinnedAuthorityOperation) -> None:
    invoices, _ = _quarter(gestoria_nif=_NATURAL_PERSON_NIF, authority=operation)
    snapshot = published_snapshot("111", filing_year=_YEAR, period="1T")
    resolver = RetencionesAggregationSourceResolver(
        ports=RetencionObservationPorts(repository=EmptyRetencionStore()),
        invoice_catalogue=invoice_catalogue_ports(
            invoices, TransactionCatalogue.from_transactions((), authority=operation)
        ),
    )

    with bundled_indexed_authority().operation() as operation:
        resolution = resolver.resolve(
            CalculationSourceContext(
                bucket_id=BUCKET,
                modelo="111",
                filing_year=_YEAR,
                period=_Q1,
                revision=snapshot.revision,
                operation=operation,
            )
        )

    # Nothing is declared yet, so the window is empty and its zero waits on the profile.
    assert set(resolution.binding_values.values()) == {Decimal("0")}
    assert [note.reason for note in resolution.diagnostics] == ["withholding_period_unstated_empty"]


# APP-QA D42: an SLP's fee confirmed with its stated 15 per cent, before any payment.
_SLP_NIF = PROFESSIONAL_COMPANY_NIF


def _slp_fee() -> Invoice:
    return received_invoice(
        "AE-2026-007",
        date(2026, 2, 10),
        supplier="Asesores Ejemplo SLP",
        tax_id=_SLP_NIF,
        base=Decimal("300.00"),
        retencion=Decimal("45.00"),
        rate=Decimal("0.15"),
        linked=(),
        bucket_id=BUCKET,
    )


def test_the_quarters_modelo_111_is_held_back_by_an_unpaid_slp_fee(operation: PinnedAuthorityOperation) -> None:
    snapshot = published_snapshot("111", filing_year=2026, period="1T")
    resolver = RetencionesAggregationSourceResolver(
        ports=RetencionObservationPorts(repository=EmptyRetencionStore()),
        invoice_catalogue=invoice_catalogue_ports(
            build_invoice_catalogue((_slp_fee(),)), TransactionCatalogue.from_transactions((), authority=operation)
        ),
    )

    with bundled_indexed_authority().operation() as operation:
        resolution = resolver.resolve(
            CalculationSourceContext(
                bucket_id=BUCKET,
                modelo="111",
                filing_year=2026,
                period=Period.from_year_and_code(2026, "1T"),
                revision=snapshot.revision,
                operation=operation,
            )
        )

    assert resolution.binding_values == {}
    assert [item.fact.sentence if item.fact else None for item in resolution.diagnostics] == [
        CalculationNoteSentence.WITHHOLDING_INVOICE_ENTITY_PROFESSIONAL_FEE
    ]


def test_another_quarters_modelo_111_is_not_held_back_by_it(operation: PinnedAuthorityOperation) -> None:
    snapshot = published_snapshot("111", filing_year=2026, period="2T")
    resolver = RetencionesAggregationSourceResolver(
        ports=RetencionObservationPorts(repository=EmptyRetencionStore()),
        invoice_catalogue=invoice_catalogue_ports(
            build_invoice_catalogue((_slp_fee(),)), TransactionCatalogue.from_transactions((), authority=operation)
        ),
    )

    with bundled_indexed_authority().operation() as operation:
        resolution = resolver.resolve(
            CalculationSourceContext(
                bucket_id=BUCKET,
                modelo="111",
                filing_year=2026,
                period=Period.from_year_and_code(2026, "2T"),
                revision=snapshot.revision,
                operation=operation,
            )
        )

    assert [note.reason for note in resolution.diagnostics] == ["withholding_period_unstated_empty"]


# APP-QA row 17 (see the support module). Hand-derived Modelo 111 oracle (AEAT
# instructions, casillas 07 to 09, 28 and 30; RIRPF arts. 95 and 101): one
# perceptor, base 300.00, retención 45.00, total retenciones 45.00, resultado a
# ingresar 45.00.


def _resolve_professional(
    year: int, *, irpf_category: str | None, authority: GovernedFactSource
) -> tuple[RegistrySnapshot, CalculationSourceResolution]:
    invoices, movements = professional_fee_quarter(
        year, tax_id=NATURAL_PERSON_PROFESSIONAL_NIF, irpf_category=irpf_category, bucket_id=BUCKET, authority=authority
    )
    snapshot = published_snapshot("111", filing_year=year, period="1T")
    resolver = RetencionesAggregationSourceResolver(
        ports=RetencionObservationPorts(repository=EmptyRetencionStore()),
        invoice_catalogue=invoice_catalogue_ports(invoices, movements),
    )
    with bundled_indexed_authority().operation() as operation:
        resolution = resolver.resolve(
            CalculationSourceContext(
                bucket_id=BUCKET,
                modelo="111",
                filing_year=year,
                period=Period.from_year_and_code(year, "1T"),
                revision=snapshot.revision,
                operation=operation,
            )
        )
    return snapshot, resolution


def _supported_years() -> tuple[int, ...]:
    support = published_supported_filing_years()
    assert support is not None
    return tuple(support.years)


def test_a_professionals_retencion_fills_modelo_111_in_every_supported_year(
    operation: PinnedAuthorityOperation,
) -> None:
    years = _supported_years()
    assert _YEAR in years

    for year in years:
        snapshot, resolution = _resolve_professional(year, irpf_category="actividad_economica", authority=operation)
        result = calculate_registry_snapshot(
            snapshot,
            operation=pinned_operation_for_tests(),
            inputs=resolve_available_bound_inputs_by_casilla_id(snapshot.revision, resolution.binding_values),
            binding_values=resolution.binding_values,
            date_context={"filing_period": date(year, 3, 31)},
        )
        casillas = {str(casilla): value for casilla, value in result.values.items()}

        assert resolution.diagnostics == (), year
        assert resolution.unresolved_binding_ids == (), year
        assert {box: casillas.get(box) for box in ("07", "08", "09", "28", "30")} == {
            "07": Decimal("1"),
            "08": Decimal("300.00"),
            "09": Decimal("45.00"),
            "28": Decimal("45.00"),
            "30": Decimal("45.00"),
        }, year


def test_an_unclassified_payment_holds_modelo_111_back_with_a_finding(operation: PinnedAuthorityOperation) -> None:
    _, resolution = _resolve_professional(_YEAR, irpf_category=None, authority=operation)

    assert resolution.binding_values == {}
    assert {"modelo-111-actividades-dinerario-retenciones", "modelo-111-actividades-dinerario-base"} <= {
        str(binding_id) for binding_id in resolution.unresolved_binding_ids
    }
    assert [
        (item.reason, item.fact.sentence if item.fact is not None else None) for item in resolution.diagnostics
    ] == [("source_domain_not_ready", CalculationNoteSentence.WITHHOLDING_INVOICE_KIND_UNDECLARED)]
    assert resolution.diagnostics[0].source_ref is not None
    assert resolution.diagnostics[0].message.endswith(
        ReceivedInvoiceWithholdingFindingKind.INCOME_KIND_UNDECLARED.value
    )


def _professional_context(
    year: int, *, irpf_category: str | None, authority: PinnedAuthorityOperation
) -> tuple[RetencionesAggregationSourceResolver, CalculationSourceContext, TransactionCatalogue]:
    invoices, movements = professional_fee_quarter(
        year, tax_id=NATURAL_PERSON_PROFESSIONAL_NIF, irpf_category=irpf_category, bucket_id=BUCKET, authority=authority
    )
    resolver = RetencionesAggregationSourceResolver(
        ports=RetencionObservationPorts(repository=EmptyRetencionStore()),
        invoice_catalogue=invoice_catalogue_ports(invoices, movements),
    )
    context = CalculationSourceContext(
        bucket_id=BUCKET,
        modelo="111",
        filing_year=year,
        period=Period.from_year_and_code(year, "1T"),
        revision=published_snapshot("111", filing_year=year, period="1T").revision,
        operation=authority,
    )
    return resolver, context, movements


def test_a_window_whose_only_retencion_cannot_be_placed_is_refused_before_anything_is_written(
    operation: PinnedAuthorityOperation,
) -> None:
    """Every retenciones box would stay unworked and none can be supplied, so nothing is calculated."""
    for year in _supported_years():
        resolver, context, movements = _professional_context(year, irpf_category=None, authority=operation)

        refusal = resolver.unworkable_window_refusal(context)

        assert isinstance(refusal, RetencionesWindowUnplacedError), year
        assert refusal.translated_message == "application.aggregation.retenciones.window_unplaced"
        (movement,) = movements.values()
        step = refusal.operation_next_step(OutputLanguage.ES)
        assert isinstance(step, OperationOpenMovementStepV1)
        assert step.transaction_id == movement.transaction_id


def test_the_unplaced_refusal_names_the_modelo_period_and_invoice_in_the_served_language(
    operation: PinnedAuthorityOperation,
) -> None:
    for language in OutputLanguage:
        with override_settings(cadrumo_output_language=language.value):
            resolver, context, _movements = _professional_context(_YEAR, irpf_category=None, authority=operation)
            refusal = resolver.unworkable_window_refusal(context)
            assert refusal is not None
            served = operation_refusal_words(refusal)

        assert served is not None, language
        words, served_language = served
        assert served_language is language
        assert "111" in words
        assert f"GES-{_YEAR}-001" in words, words
        assert "Pedro Gestor Ejemplo" in words, words
        assert "%{" not in words
        assert "{" not in words


def test_a_window_with_two_unplaced_invoices_names_both_and_opens_no_single_movement(
    operation: PinnedAuthorityOperation,
) -> None:
    fee = paying_movement("GES-PAGO-A", date(_YEAR, 2, 10), cash=Decimal("318.00"), irpf_category=None)
    other = paying_movement("GES-PAGO-B", date(_YEAR, 3, 10), cash=Decimal("318.00"), irpf_category=None)
    invoices = tuple(
        received_invoice(
            number,
            date(_YEAR, 2, 1),
            supplier="Pedro Gestor Ejemplo",
            tax_id=NATURAL_PERSON_PROFESSIONAL_NIF,
            base=Decimal("300.00"),
            retencion=Decimal("45.00"),
            rate=Decimal("0.15"),
            linked=(movement.transaction_id,),
            bucket_id=BUCKET,
        )
        for number, movement in (("GES-A", fee), ("GES-B", other))
    )
    resolver = RetencionesAggregationSourceResolver(
        ports=RetencionObservationPorts(repository=EmptyRetencionStore()),
        invoice_catalogue=invoice_catalogue_ports(
            build_invoice_catalogue(invoices),
            TransactionCatalogue.from_transactions((fee, other), authority=operation),
        ),
    )
    context = CalculationSourceContext(
        bucket_id=BUCKET,
        modelo="111",
        filing_year=_YEAR,
        period=_Q1,
        revision=published_snapshot("111", filing_year=_YEAR, period="1T").revision,
        operation=operation,
    )

    refusal = resolver.unworkable_window_refusal(context)

    assert isinstance(refusal, RetencionesWindowUnplacedError)
    assert refusal.operation_next_step(OutputLanguage.ES) is None
    findings = str((refusal.context or {})["findings"])
    assert "GES-A" in findings
    assert "GES-B" in findings


def test_a_window_whose_retencion_is_placed_is_not_refused(operation: PinnedAuthorityOperation) -> None:
    resolver, context, _movements = _professional_context(
        _YEAR, irpf_category="actividad_economica", authority=operation
    )

    assert resolver.unworkable_window_refusal(context) is None
