"""Inward tests for the invoice source-mesh resolver.

The profile-persistence adapter suite owns encrypted catalogue integration.
These tests exercise application projections through the required reader port
with in-memory catalogues, so storage cannot become part of the application
test seam.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue

from ....core.aggregation import BindingSourceKind, IntracomOperationType
from ....core.period import Period
from ....domain.calculations.registry.binding_terminal_origin import TerminalOriginClass
from ....domain.calculations.registry.governed_fact_boundary import authority_context
from ....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from ....domain.calculations.registry.schema import BindingDefinition
from ....domain.calculations.registry.temporal import select_revision
from ....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from ....domain.calculations.registry.tests.registry_tree import bundled_registry_tree
from ....domain.filing.declared_party_name import DeclaredPartyFilingName, DeclaredPartyKind
from ....domain.filing.declared_party_name_filing import DECLARED_PARTY_NAME_DOOR_ACTION_ID
from ....domain.invoices.business_premises import BusinessPremisesLease
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from ....domain.invoices.models import Invoice, InvoiceLine, derive_invoice_id
from ....domain.iva.schema import InvoiceKind, IvaCategory
from ....domain.modelos.calculation_revision_sources import CalculationNoteSentence
from ....domain.modelos.row_models import Modelo349OperadorRow
from ...aggregation.source_mesh import (
    CalculationSourceContext,
    CalculationSourceDiagnostic,
    CalculationSourceResolution,
)
from ...aggregation.terminal_origin_audit import collect_terminal_origin_diagnostics
from ...modelo.bucket_unrouted_source_issues import unrouted_source_issues
from ...modelo.calculation_note_gate import gate_refuses
from ...modelo.calculation_notes import note_attention, note_record_verdict
from ...modelo.printed_boxes import PrintedBoxes
from ...modelo.work_form_findings import ModeloFormAttention
from ...operator_actions.catalogue import lookup_action
from ..source_observations import intracommunity_clave, invoice_sources_for_revision
from ..source_resolver import (
    InvoiceCatalogueSourceResolver,
)
from ..source_resolver_ports import InvoiceSourcePersistenceError, InvoiceSourceResolverPorts


def _pinned_operation() -> PinnedAuthorityOperation:
    """The leased authority operation this test runs under."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_BUCKET_ID = "24242424-2424-4242-8242-242424242424"


class _InMemoryCatalogueReader:
    """Minimal inward fake for the application-owned catalogue reader port."""

    def __init__(self, catalogue: InvoiceCatalogue) -> None:
        self._catalogue = catalogue

    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        return self._catalogue


class _StatedFilingNames:
    """Each counterparty declared under its printed name, as an entity."""

    def __init__(self, catalogue: InvoiceCatalogue) -> None:
        self._names = {
            invoice.counterparty_tax_id: DeclaredPartyFilingName(
                kind=DeclaredPartyKind.ENTITY, razon_social=invoice.counterparty_name
            )
            for invoice in catalogue.values()
            if invoice.counterparty_tax_id is not None
        }

    def filing_name_of(
        self,
        tax_identifier: str,
        *,
        country_code: str | None,
        operation: PinnedAuthorityOperation,
    ) -> DeclaredPartyFilingName | None:
        del country_code, operation
        return self._names.get(tax_identifier)


def _resolver(catalogue: InvoiceCatalogue) -> InvoiceCatalogueSourceResolver:
    return InvoiceCatalogueSourceResolver(
        ports=InvoiceSourceResolverPorts(
            catalogue_reader=_InMemoryCatalogueReader(catalogue),
            counterparty_filing_names=_StatedFilingNames(catalogue),
        ),
    )


def _invoice(
    *,
    kind: InvoiceKind,
    number: str,
    category: IvaCategory,
    country: str = "DE",
    operation_type: IntracomOperationType | None = None,
) -> Invoice:
    total = Decimal("1000.00")
    issued_at = date(2026, 1, 15)
    invoice_id = derive_invoice_id(
        kind=kind,
        invoice_number=number,
        issued_at=issued_at,
        counterparty_tax_id="DE123456789",
        currency="EUR",
        grand_total=total,
    )
    return Invoice(
        invoice_id=invoice_id,
        bucket_id=_BUCKET_ID,
        kind=kind,
        invoice_number=number,
        issued_at=issued_at,
        counterparty_name="EU Counterparty GmbH",
        counterparty_tax_id="DE123456789",
        counterparty_country=country,
        base_total=total,
        iva_total=Decimal("0"),
        grand_total=total,
        currency="EUR",
        lines=(
            InvoiceLine(
                description="Intra-community service",
                quantity=Decimal("1"),
                unit_price=total,
                subtotal=total,
                iva_rate=IvaRate.from_registry("EXEMPT"),
                iva_amount=Decimal("0"),
            ),
        ),
        invoice_class=InvoiceClass.from_registry("ORDINARIA"),
        payment_status=PaymentStatus.PENDING,
        iva_category=category,
        operation_type=operation_type,
    )


class TestInvoiceDirectionToSourceKind:
    """The application direction-to-settlement mapping is total."""

    def test_issued_maps_to_collectible(self) -> None:
        from ..source_observations import invoice_direction_to_source_kind

        assert invoice_direction_to_source_kind(InvoiceKind.ISSUED) is BindingSourceKind.COLLECTIBLE_INVOICE

    def test_received_maps_to_payable(self) -> None:
        from ..source_observations import invoice_direction_to_source_kind

        assert invoice_direction_to_source_kind(InvoiceKind.RECEIVED) is BindingSourceKind.PAYABLE_INVOICE


def test_source_resolver_translates_reader_failure_to_diagnostic() -> None:
    class DegradedReader:
        def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
            raise InvoiceSourcePersistenceError("invoice_catalogue_load")

    resolver = InvoiceCatalogueSourceResolver(
        ports=InvoiceSourceResolverPorts(catalogue_reader=DegradedReader()),
    )
    _modelos, _catalogues = bundled_registry_tree()
    modelo = next(candidate for candidate in _modelos if candidate.id == "349")
    revision = select_revision(modelo, filing_year=2026, period="1T")

    with bundled_indexed_authority().operation() as operation:
        context = CalculationSourceContext(
            bucket_id=_BUCKET_ID,
            modelo="349",
            filing_year=2026,
            period=Period.from_year_and_code(2026, "1T"),
            revision=revision,
            operation=operation,
        )
    resolution = resolver.resolve(context)

    # One diagnostic per invoice source the selected revision activates.
    active_sources = invoice_sources_for_revision(context)
    assert active_sources
    assert tuple(d.reason for d in resolution.diagnostics) == ("storage_degraded",) * len(set(active_sources))


def test_source_resolver_projects_an_invoice_through_the_reader_port() -> None:
    invoice = _invoice(
        kind=InvoiceKind.ISSUED,
        number="F-2026-001",
        category=IvaCategory("intra_community_supply"),
    )
    _modelos, _catalogues = bundled_registry_tree()
    modelo = next(candidate for candidate in _modelos if candidate.id == "349")
    revision = select_revision(modelo, filing_year=2026, period="1T")

    with bundled_indexed_authority().operation() as operation:
        resolution = _resolver(build_invoice_catalogue([invoice])).resolve(
            CalculationSourceContext(
                bucket_id=_BUCKET_ID,
                modelo="349",
                filing_year=2026,
                period=Period.from_year_and_code(2026, "1T"),
                revision=revision,
                operation=operation,
            ),
        )

    assert resolution.binding_values["iva-349-declarante-numero-operadores"] == Decimal("1")
    assert resolution.binding_values["iva-349-declarante-importe-operaciones"] == Decimal("1000.00")
    assert resolution.source_transaction_ids == ()


def _invoice_family_context(source: BindingSourceKind) -> CalculationSourceContext:
    modelos, _catalogues = bundled_registry_tree()
    modelo = next(candidate for candidate in modelos if candidate.id == "349")
    revision = select_revision(modelo, filing_year=2026, period="1T")
    bindings = tuple(
        BindingDefinition.model_validate(
            {**binding.model_dump(), "provider": {**binding.provider.model_dump(), "kind": source.value}},
        )
        for binding in revision.bindings
    )
    with bundled_indexed_authority().operation() as operation:
        return CalculationSourceContext(
            bucket_id=_BUCKET_ID,
            modelo="349",
            filing_year=2026,
            period=Period.from_year_and_code(2026, "1T"),
            revision=revision.model_copy(update={"bindings": bindings}),
            operation=operation,
        )


def _two_directional_invoices() -> tuple[Invoice, Invoice]:
    return (
        _invoice(kind=InvoiceKind.ISSUED, number="PROVENANCE-ISSUED", category=IvaCategory("intra_community_supply")),
        _invoice(
            kind=InvoiceKind.RECEIVED,
            number="PROVENANCE-RECEIVED",
            category=IvaCategory("intra_community_acquisition_reverse_charge"),
        ),
    )


@pytest.mark.parametrize(
    ("source", "directions"),
    [
        (
            BindingSourceKind.M349_INTRACOMMUNITY_OPERATION,
            {BindingSourceKind.COLLECTIBLE_INVOICE, BindingSourceKind.PAYABLE_INVOICE},
        ),
        (BindingSourceKind.COLLECTIBLE_INVOICE, {BindingSourceKind.COLLECTIBLE_INVOICE}),
        (BindingSourceKind.PAYABLE_INVOICE, {BindingSourceKind.PAYABLE_INVOICE}),
    ],
)
def test_invoice_provenance_names_selected_family_and_preserves_direction(
    source: BindingSourceKind, directions: set[BindingSourceKind]
) -> None:
    context = _invoice_family_context(source)
    resolution = _resolver(build_invoice_catalogue(_two_directional_invoices())).resolve(context)

    assert resolution.binding_values["iva-349-declarante-importe-operaciones"] == Decimal("1000") * len(directions)
    assert len(resolution.provenance) == len(directions)
    assert {row.resolved_binding_source for row in resolution.provenance} == {source}
    assert {row.contributor_binding_source for row in resolution.provenance} == directions
    for row in resolution.provenance:
        assert row.contributor_binding_source is not None
        assert row.contributor_source_kind == row.contributor_binding_source.value
        assert row.source_ref.startswith(row.contributor_source_kind + ":")
        assert row.terminal_origin is TerminalOriginClass.INVOICE_CATALOGUE
        assert row.fingerprint is not None
    assert collect_terminal_origin_diagnostics(context.revision, resolution) == ()


def test_mixed_invoice_families_have_unique_primary_refs_and_no_directional_cross_talk() -> None:
    context = _invoice_family_context(BindingSourceKind.M349_INTRACOMMUNITY_OPERATION)
    directional = _invoice_family_context(BindingSourceKind.COLLECTIBLE_INVOICE).revision.bindings[0]
    extra = directional.model_copy(update={"id": "test-issued-operator-count"})
    context = context.model_copy(
        update={
            "revision": context.revision.model_copy(
                update={
                    "bindings": (*context.revision.bindings, extra),
                }
            )
        }
    )
    invoices = _two_directional_invoices()
    resolution = _resolver(build_invoice_catalogue(invoices)).resolve(context)

    assert resolution.binding_values["test-issued-operator-count"] == Decimal("1")
    assert resolution.binding_values["iva-349-declarante-importe-operaciones"] == Decimal("2000")
    assert len(resolution.provenance) == len({row.source_ref for row in resolution.provenance}) == 3
    directional_rows = tuple(
        row for row in resolution.provenance if row.resolved_binding_source is BindingSourceKind.COLLECTIBLE_INVOICE
    )
    assert len(directional_rows) == 1
    assert directional_rows[0].contributor_binding_source is BindingSourceKind.COLLECTIBLE_INVOICE
    issued_rows = tuple(row for row in resolution.provenance if row.source_ref.endswith(invoices[0].invoice_id))
    assert len(issued_rows) == 2
    assert len({row.fingerprint for row in issued_rows}) == 1
    received_row = next(row for row in resolution.provenance if row.source_ref.endswith(invoices[1].invoice_id))
    assert received_row.source_ref == f"payable_invoice:{invoices[1].invoice_id}"
    assert collect_terminal_origin_diagnostics(context.revision, resolution) == ()


def test_wrong_invoice_terminal_origin_still_warns_after_family_attribution() -> None:
    context = _invoice_family_context(BindingSourceKind.M349_INTRACOMMUNITY_OPERATION)
    resolution = _resolver(build_invoice_catalogue(_two_directional_invoices())).resolve(context)
    wrong_origin = resolution.model_copy(
        update={
            "provenance": tuple(
                row.model_copy(update={"terminal_origin": TerminalOriginClass.DERIVED_CALCULATION})
                for row in resolution.provenance
            )
        }
    )

    diagnostics = collect_terminal_origin_diagnostics(context.revision, wrong_origin)
    assert diagnostics
    assert {diagnostic.reason for diagnostic in diagnostics} == {"terminal_origin_mismatch"}
    assert "iva-349-declarante-importe-operaciones" in {diagnostic.binding_id for diagnostic in diagnostics}


def test_service_categories_resolve_directional_m349_claves_without_storage() -> None:
    issued = _invoice(
        kind=InvoiceKind.ISSUED,
        number="S-ISSUED",
        category=IvaCategory("intra_community_service_supply"),
    )
    received = _invoice(
        kind=InvoiceKind.RECEIVED,
        number="S-RECEIVED",
        category=IvaCategory("intra_community_service_acquisition_reverse_charge"),
    )

    assert intracommunity_clave(issued, authority=_pinned_operation()) == "S"
    assert intracommunity_clave(received, authority=_pinned_operation()) == "I"


def _domestic_invoice(
    *,
    kind: InvoiceKind,
    number: str,
    issued_at: date,
    counterparty_tax_id: str,
    counterparty_name: str,
    base_total: Decimal,
    iva_total: Decimal,
) -> Invoice:
    """A domestic invoice carrying real IVA, so the gross total differs from the base."""
    grand_total = base_total + iva_total
    return Invoice(
        invoice_id=derive_invoice_id(
            kind=kind,
            invoice_number=number,
            issued_at=issued_at,
            counterparty_tax_id=counterparty_tax_id,
            currency="EUR",
            grand_total=grand_total,
        ),
        bucket_id=_BUCKET_ID,
        kind=kind,
        invoice_number=number,
        issued_at=issued_at,
        counterparty_name=counterparty_name,
        counterparty_tax_id=counterparty_tax_id,
        counterparty_country="ES",
        base_total=base_total,
        iva_total=iva_total,
        grand_total=grand_total,
        currency="EUR",
        lines=(
            InvoiceLine(
                description="Operacion interior",
                quantity=Decimal("1"),
                unit_price=base_total,
                subtotal=base_total,
                iva_rate=IvaRate.from_registry("RATE_21"),
                iva_amount=iva_total,
            ),
        ),
        invoice_class=InvoiceClass.from_registry("ORDINARIA"),
        payment_status=PaymentStatus.PAID,
    )


def _m347_context(filing_year: int) -> CalculationSourceContext:
    _modelos, _catalogues = bundled_registry_tree()
    modelo = next(candidate for candidate in _modelos if candidate.id == "347")
    with bundled_indexed_authority().operation() as operation:
        return CalculationSourceContext(
            bucket_id=_BUCKET_ID,
            modelo="347",
            filing_year=filing_year,
            period=Period.from_year_and_code(filing_year, "0A"),
            revision=select_revision(modelo, filing_year=filing_year, period="0A"),
            operation=operation,
        )


def test_m347_combined_provenance_preserves_both_invoice_directions() -> None:
    invoices = tuple(
        _domestic_invoice(
            kind=kind,
            number=number,
            issued_at=date(2025, 2, 10),
            counterparty_tax_id=tax_id,
            counterparty_name="Counterparty SL",
            base_total=Decimal("4000"),
            iva_total=Decimal("840"),
        )
        for kind, number, tax_id in (
            (InvoiceKind.ISSUED, "347-ISSUED", "B00015057"),
            (InvoiceKind.RECEIVED, "347-RECEIVED", "B00015016"),
        )
    )
    context = _m347_context(2025)
    resolution = _resolver(build_invoice_catalogue(invoices)).resolve(context)

    assert resolution.binding_values["modelo-347-declarante-importe-total-anual-operaciones"] == Decimal("9680")
    assert len(resolution.provenance) == 2
    assert {row.resolved_binding_source for row in resolution.provenance} == {
        BindingSourceKind.M347_THIRD_PARTY_OPERATION,
    }
    assert {row.contributor_binding_source for row in resolution.provenance} == {
        BindingSourceKind.COLLECTIBLE_INVOICE,
        BindingSourceKind.PAYABLE_INVOICE,
    }
    assert collect_terminal_origin_diagnostics(context.revision, resolution) == ()


def _rows_by_index(row_binding_values: Mapping[tuple[str, int], object]) -> list[dict[str, object]]:
    """Group ``(binding, row)`` values into one mapping per row, keyed by the binding's field suffix."""
    rows: dict[int, dict[str, object]] = {}
    for (binding_id, row_index), value in row_binding_values.items():
        rows.setdefault(row_index, {})[binding_id.removeprefix("modelo-347-contraparte-row-")] = value
    return [rows[index] for index in sorted(rows)]


def test_m347_resolution_returns_one_declarado_row_per_declarable_counterparty_and_clave() -> None:
    """The live 347 path carries the type 2 declarado records on the row-binding channel.

    Each record is (counterparty, clave) with the gross annual amount and its
    quarterly split (RD 1065/2007 art. 33.1 "se suministrará desglosada
    trimestralmente"); the supplier below the 3.005,06 floor yields no record.
    Both counterparties are resident, so each record carries its NIF and leaves
    the país de residencia and the 2025 NIF operador comunitario blank: the
    design fills país only "en el caso de no residentes sin establecimiento
    permanente", and the community NIF is "incompatible (excluyente)" with the
    Spanish NIF. A resident's CÓDIGO PROVINCIA is that of its domicilio fiscal,
    which no invoice field carries, so it is left without content; and with no
    criterio de caja mention and no reverse-charged acquisition, neither the
    pos. 281 nor the pos. 282 mark is set ("Se pondrá una "X"" only for those
    operations).
    """
    supplier_q1 = _domestic_invoice(
        kind=InvoiceKind.RECEIVED,
        number="P-001",
        issued_at=date(2025, 2, 10),
        counterparty_tax_id="B00015016",
        counterparty_name="PROVEEDOR GRANDE SL",
        base_total=Decimal("2500.00"),
        iva_total=Decimal("525.00"),
    )
    supplier_q3 = _domestic_invoice(
        kind=InvoiceKind.RECEIVED,
        number="P-002",
        issued_at=date(2025, 8, 10),
        counterparty_tax_id="B00015016",
        counterparty_name="PROVEEDOR GRANDE SL",
        base_total=Decimal("2500.00"),
        iva_total=Decimal("525.00"),
    )
    customer_q4 = _domestic_invoice(
        kind=InvoiceKind.ISSUED,
        number="V-001",
        issued_at=date(2025, 11, 20),
        counterparty_tax_id="B00015057",
        counterparty_name="CLIENTE GRANDE SL",
        base_total=Decimal("6611.57"),
        iva_total=Decimal("1388.43"),
    )
    small_supplier = _domestic_invoice(
        kind=InvoiceKind.RECEIVED,
        number="P-003",
        issued_at=date(2025, 5, 5),
        counterparty_tax_id="B00010157",
        counterparty_name="PROVEEDOR PEQUENO SA",
        base_total=Decimal("826.45"),
        iva_total=Decimal("173.55"),
    )

    resolution = _resolver(
        build_invoice_catalogue([supplier_q1, supplier_q3, customer_q4, small_supplier]),
    ).resolve(_m347_context(2025))

    rows = sorted(_rows_by_index(resolution.row_binding_values), key=lambda row: str(row["nif"]))
    assert rows == [
        {
            "nif": "B00015016",
            "nombre": "PROVEEDOR GRANDE SL",
            "clave": "A",
            "pais-codigo": "",
            "nif-operador-comunitario": "",
            "importe": supplier_q1.grand_total + supplier_q3.grand_total,
            "importe-q1": supplier_q1.grand_total,
            "importe-q2": Decimal("0"),
            "importe-q3": supplier_q3.grand_total,
            "importe-q4": Decimal("0"),
            "provincia-codigo": "",
            "criterio-caja": "",
            "inversion-sujeto-pasivo": "",
            "arrendamiento-local-negocio": "",
        },
        {
            "nif": "B00015057",
            "nombre": "CLIENTE GRANDE SL",
            "clave": "B",
            "pais-codigo": "",
            "nif-operador-comunitario": "",
            "importe": customer_q4.grand_total,
            "importe-q1": Decimal("0"),
            "importe-q2": Decimal("0"),
            "importe-q3": Decimal("0"),
            "importe-q4": customer_q4.grand_total,
            "provincia-codigo": "",
            "criterio-caja": "",
            "inversion-sujeto-pasivo": "",
            "arrendamiento-local-negocio": "",
        },
    ]
    assert resolution.detail_rows == ()
    # The type 1 count is the number of declarado records the same resolution emits.
    assert resolution.binding_values["modelo-347-declarante-numero-personas-entidades"] == Decimal(len(rows))


def test_m347_resolution_with_no_declarable_counterparty_returns_no_rows() -> None:
    """A counterparty below the floor produces no record rather than a zero-amount one."""
    small_supplier = _domestic_invoice(
        kind=InvoiceKind.RECEIVED,
        number="P-004",
        issued_at=date(2025, 5, 5),
        counterparty_tax_id="B00010157",
        counterparty_name="PROVEEDOR PEQUENO SA",
        base_total=Decimal("826.45"),
        iva_total=Decimal("173.55"),
    )

    resolution = _resolver(build_invoice_catalogue([small_supplier])).resolve(_m347_context(2025))

    assert dict(resolution.row_binding_values) == {}
    assert resolution.binding_values["modelo-347-declarante-numero-personas-entidades"] == Decimal("0")


def test_m349_operador_rows_travel_once_as_typed_detail_rows() -> None:
    """349 keeps its operador rows on the typed detail-row channel and does not repeat them as row bindings."""
    invoice = _invoice(
        kind=InvoiceKind.ISSUED,
        number="F-2026-002",
        category=IvaCategory("intra_community_supply"),
    )
    _modelos, _catalogues = bundled_registry_tree()
    modelo = next(candidate for candidate in _modelos if candidate.id == "349")

    with bundled_indexed_authority().operation() as operation:
        resolution = _resolver(build_invoice_catalogue([invoice])).resolve(
            CalculationSourceContext(
                bucket_id=_BUCKET_ID,
                modelo="349",
                filing_year=2026,
                period=Period.from_year_and_code(2026, "1T"),
                revision=select_revision(modelo, filing_year=2026, period="1T"),
                operation=operation,
            ),
        )

    assert [type(row) for row in resolution.detail_rows] == [Modelo349OperadorRow]
    operador = resolution.detail_rows[0]
    assert isinstance(operador, Modelo349OperadorRow)
    assert (operador.nif_comunitario, operador.clave_operacion, operador.importe) == (
        "DE123456789",
        "E",
        Decimal("1000.00"),
    )
    assert dict(resolution.row_binding_values) == {}


def _received(number: str, issued_at: date, *, kind: InvoiceKind = InvoiceKind.RECEIVED) -> Invoice:
    return _domestic_invoice(
        kind=kind,
        number=number,
        issued_at=issued_at,
        counterparty_tax_id="B00015016",
        counterparty_name="PROVEEDOR GRANDE SL",
        base_total=Decimal("2500.00"),
        iva_total=Decimal("525.00"),
    )


def _dating_advisories(resolution: CalculationSourceResolution) -> list[CalculationSourceDiagnostic]:
    return [item for item in resolution.diagnostics if item.source_ref == "m347-dating:received-invoice-registry-entry"]


def test_m347_names_received_invoices_whose_registry_entry_may_fall_in_another_year() -> None:
    """RD 1065/2007 art. 35.1 dates an operation by its invoice's registry entry, not its issue date.

    RIVA art. 69.3 enters a received invoice "por el orden en que se reciban", and
    the invoice records no reception date, so a received invoice issued in the
    last month of a year may belong to the next year's declaration. The one
    advisory names this year's December received invoices it declares and the
    previous December's it leaves out; an issued invoice, or a received one
    issued earlier in the year, is not named.
    """
    declared_december = _received("P-DIC", date(2025, 12, 18))
    previous_december = _received("P-DIC-2024", date(2024, 12, 20))
    november = _received("P-NOV", date(2025, 11, 5))
    issued_december = _received("V-DIC", date(2025, 12, 18), kind=InvoiceKind.ISSUED)

    resolution = _resolver(
        build_invoice_catalogue([declared_december, previous_december, november, issued_december]),
    ).resolve(_m347_context(2025))

    advisories = _dating_advisories(resolution)
    assert len(advisories) == 1
    advisory = advisories[0]
    assert advisory.reason == "unsettled_legal_reading"
    assert advisory.asserted_legal_refs == ("rd-1065-2007:art-35", "rd-1624-1992:art-69")
    assert "declares the received invoices P-DIC issued in December" in advisory.message
    assert "leaves out the received invoices P-DIC-2024 issued in December 2024" in advisory.message
    assert "P-NOV" not in advisory.message
    assert "V-DIC" not in advisory.message


def test_m347_is_silent_on_dating_without_a_received_invoice_at_a_year_boundary() -> None:
    resolution = _resolver(build_invoice_catalogue([_received("P-NOV", date(2025, 11, 5))])).resolve(
        _m347_context(2025),
    )

    assert _dating_advisories(resolution) == []


def _lease(number: str, tenant_tax_id: str, base: str, **premises: object) -> Invoice:
    invoice = _domestic_invoice(
        kind=InvoiceKind.ISSUED,
        number=number,
        issued_at=date(2025, 6, 1),
        counterparty_tax_id=tenant_tax_id,
        counterparty_name=f"INQUILINO {tenant_tax_id}",
        base_total=Decimal(base),
        iva_total=(Decimal(base) * Decimal("0.21")).quantize(Decimal("0.01")),
    )
    return Invoice.model_validate(
        {
            **invoice.model_dump(),
            "business_premises_lease": BusinessPremisesLease.model_validate(
                premises, context=authority_context(_pinned_operation())
            ),
        },
    )


def _advisory_refs(resolution: CalculationSourceResolution) -> set[str | None]:
    return {item.source_ref for item in resolution.diagnostics}


def test_m347_relates_each_leased_premises_in_its_own_inmueble_row_whatever_its_amount() -> None:
    """RD 1065/2007 art. 34.1.d: one inmueble record per (tenant, premises), with no declaration floor.

    The design relates the lease amount "cualquiera que sea la cuantía", so a
    1.000 EUR lease below the 3.005,06 floor still files its inmueble record
    while its tenant gets no declarado record; the type 1 totals count and sum
    the inmueble rows.
    """
    big = _lease("ALQ-1", "B00015016", "10000.00", situacion_inmueble="1", referencia_catastral="9872023VH5797S0001WX")
    small = _lease("ALQ-2", "B00015057", "1000.00", situacion_inmueble="3")

    resolution = _resolver(build_invoice_catalogue([big, small])).resolve(_m347_context(2025))

    rows: dict[int, dict[str, object]] = {}
    for (binding_id, row_index), value in resolution.row_binding_values.items():
        if binding_id.startswith("modelo-347-inmueble-row-"):
            rows.setdefault(row_index, {})[binding_id.removeprefix("modelo-347-inmueble-row-")] = value
    assert [rows[index] for index in sorted(rows)] == [
        {
            "arrendatario-nif": "B00015016",
            "arrendatario-nombre": "INQUILINO B00015016",
            "importe": big.grand_total,
            "situacion": "1",
            "referencia-catastral": "9872023VH5797S0001WX",
            "direccion": "",
        },
        {
            "arrendatario-nif": "B00015057",
            "arrendatario-nombre": "INQUILINO B00015057",
            "importe": small.grand_total,
            "situacion": "3",
            "referencia-catastral": "",
            "direccion": "",
        },
    ]
    assert resolution.binding_values["modelo-347-declarante-numero-inmuebles"] == Decimal("2")
    assert resolution.binding_values["modelo-347-declarante-importe-total-arrendamiento-locales"] == (
        big.grand_total + small.grand_total
    )
    declarado_marks = {
        (row["nif"], row["arrendamiento-local-negocio"])
        for row in _rows_by_index(resolution.row_binding_values)
        if "nif" in row
    }
    assert declarado_marks == {("B00015016", "X")}


def test_m347_names_the_inmueble_fields_a_recorded_lease_leaves_open() -> None:
    """A lease without situación, or with situación 1 or 2 but no referencia, is named; the dirección always is."""
    without_situacion = _lease("ALQ-1", "B00015016", "4000.00")
    without_referencia = _lease("ALQ-2", "B00015057", "4000.00", situacion_inmueble="2")

    resolution = _resolver(build_invoice_catalogue([without_situacion, without_referencia])).resolve(
        _m347_context(2025),
    )

    by_ref = {item.source_ref: item for item in resolution.diagnostics}
    assert "ALQ-1" in by_ref["m347-inmueble:situacion-not-recorded"].message
    assert "ALQ-2" not in by_ref["m347-inmueble:situacion-not-recorded"].message
    assert "ALQ-2" in by_ref["m347-inmueble:referencia-catastral-not-recorded"].message
    assert "ALQ-1" not in by_ref["m347-inmueble:referencia-catastral-not-recorded"].message
    assert by_ref["m347-inmueble:direccion-not-recorded"].asserted_legal_refs == ("rd-1065-2007:art-34.1.d",)


def test_m347_raises_no_inmueble_advisory_for_a_complete_lease_or_without_leases() -> None:
    complete = _lease(
        "ALQ-1", "B00015016", "4000.00", situacion_inmueble="1", referencia_catastral="9872023VH5797S0001WX"
    )
    ordinary = _received("P-NOV", date(2025, 11, 5))

    with_lease = _resolver(build_invoice_catalogue([complete])).resolve(_m347_context(2025))
    without_lease = _resolver(build_invoice_catalogue([ordinary])).resolve(_m347_context(2025))

    assert (
        _advisory_refs(with_lease)
        & {
            "m347-inmueble:situacion-not-recorded",
            "m347-inmueble:referencia-catastral-not-recorded",
        }
        == set()
    )
    assert not any(str(ref).startswith("m347-inmueble:") for ref in _advisory_refs(without_lease))
    assert without_lease.binding_values["modelo-347-declarante-numero-inmuebles"] == Decimal("0")


def test_m347_a_withheld_lease_stays_declared_because_art_34_1_d_has_the_landlord_relate_it() -> None:
    """Art. 34.1.d has the landlord relate a lease, withheld or not, so the withholding does not exclude it."""
    lease = _lease("ALQ-1", "B00015016", "4000.00", situacion_inmueble="1", referencia_catastral="9872023VH5797S0001WX")
    withheld_lease = Invoice.model_validate(
        {**lease.model_dump(), "retention_rate": Decimal("0.19"), "retention_amount": Decimal("760.00")},
        context=authority_context(_pinned_operation()),
    )

    resolution = _resolver(build_invoice_catalogue([withheld_lease])).resolve(_m347_context(2025))

    assert "m347-exclusion:withheld-issued-invoice" not in _advisory_refs(resolution)
    assert resolution.binding_values["modelo-347-declarante-numero-inmuebles"] == Decimal("1")


def _m349_first_quarter_context() -> CalculationSourceContext:
    envelope = published_supported_filing_years()
    assert envelope is not None
    year = envelope.horizon
    modelos, _catalogues = bundled_registry_tree()
    modelo = next(candidate for candidate in modelos if candidate.id == "349")
    with bundled_indexed_authority().operation() as operation:
        return CalculationSourceContext(
            bucket_id=_BUCKET_ID,
            modelo="349",
            filing_year=year,
            period=Period.from_year_and_code(year, "1T"),
            revision=select_revision(modelo, filing_year=year, period="1T"),
            operation=operation,
        )


def _zero_iva_eu_invoice(
    context: CalculationSourceContext,
    operation_type: IntracomOperationType | None,
    *,
    country: str = "DE",
    tax_id: str = "DE123456789",
    iva_total: Decimal = Decimal("0"),
) -> Invoice:
    """An imported issued invoice stating neither a category nor an operation type; by default zero IVA to Germany."""
    base = Decimal("1000.00")
    issued_at = date(context.filing_year, 1, 15)
    return Invoice(
        invoice_id=derive_invoice_id(
            kind=InvoiceKind.ISSUED,
            invoice_number="DE-1",
            issued_at=issued_at,
            counterparty_tax_id=tax_id,
            currency="EUR",
            grand_total=base + iva_total,
        ),
        bucket_id=_BUCKET_ID,
        kind=InvoiceKind.ISSUED,
        invoice_number="DE-1",
        issued_at=issued_at,
        counterparty_name="EU Counterparty GmbH",
        counterparty_tax_id=tax_id,
        counterparty_country=country,
        base_total=base,
        iva_total=iva_total,
        grand_total=base + iva_total,
        currency="EUR",
        lines=(
            InvoiceLine(
                description="Consulting",
                quantity=Decimal("1"),
                unit_price=base,
                subtotal=base,
                iva_rate=IvaRate.from_registry("EXEMPT" if iva_total == 0 else "RATE_21"),
                iva_amount=iva_total,
            ),
        ),
        invoice_class=InvoiceClass.from_registry("ORDINARIA"),
        payment_status=PaymentStatus.PENDING,
        operation_type=operation_type,
    )


def test_m349_names_an_eu_invoice_without_an_operation_type_and_withholds_filing_on_it() -> None:
    """Zero IVA to an EU party reads as E or S alike, so the gap is named and the declaration is not clean."""
    context = _m349_first_quarter_context()
    invoice = _zero_iva_eu_invoice(context, operation_type=None)

    resolution = _resolver(build_invoice_catalogue([invoice])).resolve(context)

    (finding,) = (item for item in resolution.diagnostics if item.reason == "m349_operation_unclassified")
    assert finding.fact is not None
    assert finding.fact.sentence is CalculationNoteSentence.M349_OPERATION_UNCLASSIFIED
    assert finding.fact.row_refs == (invoice.invoice_id,)
    assert dict(finding.fact.values)["invoice"] == "DE-1"
    assert resolution.detail_rows == ()
    # The note withholds checking, exporting and recording, and persists with the calculation.
    assert note_attention(finding.reason, box=None) is ModeloFormAttention.BLOCKS
    assert gate_refuses(finding.reason, finding.binding_source)
    (issue,) = unrouted_source_issues((finding,), PrintedBoxes(numbers={}))
    assert issue.reason == "m349_operation_unclassified"
    assert issue.fact == finding.fact


def test_m349_note_opens_the_invoice_update_with_the_operation_type_left_to_the_filer() -> None:
    context = _m349_first_quarter_context()
    invoice = _zero_iva_eu_invoice(context, operation_type=None)
    resolution = _resolver(build_invoice_catalogue([invoice])).resolve(context)
    (finding,) = (item for item in resolution.diagnostics if item.reason == "m349_operation_unclassified")

    verdict = note_record_verdict(finding.reason, finding.fact)

    assert verdict is not None
    assert verdict.action is not None
    assert verdict.action.action_id == "operator.ledger.invoice.update.operation_type"
    bound = {item.argument_name: item for item in verdict.argument_bindings}
    assert bound["invoice_id"].value == invoice.invoice_id
    assert verdict.missing_argument_names == ("operation_type",)


def test_m349_declares_the_same_invoice_as_one_operator_once_its_operation_type_is_stated() -> None:
    context = _m349_first_quarter_context()
    invoice = _zero_iva_eu_invoice(context, operation_type=IntracomOperationType.S)

    resolution = _resolver(build_invoice_catalogue([invoice])).resolve(context)

    assert not [item for item in resolution.diagnostics if item.reason == "m349_operation_unclassified"]
    assert resolution.binding_values["iva-349-declarante-numero-operadores"] == Decimal("1")
    (row,) = resolution.detail_rows
    assert isinstance(row, Modelo349OperadorRow)
    assert row.clave_operacion == "S"


@pytest.mark.parametrize(
    ("country", "tax_id", "iva_total"),
    [("ES", "B00015016", Decimal("0")), ("DE", "DE123456789", Decimal("210.00"))],
    ids=("domestic-party", "iva-charged"),
)
def test_m349_raises_no_unclassified_note_for_an_invoice_that_is_no_intra_community_operation(
    country: str, tax_id: str, iva_total: Decimal
) -> None:
    context = _m349_first_quarter_context()
    other = _zero_iva_eu_invoice(context, None, country=country, tax_id=tax_id, iva_total=iva_total)

    resolution = _resolver(build_invoice_catalogue([other])).resolve(context)

    assert not [item for item in resolution.diagnostics if item.reason == "m349_operation_unclassified"]


class _NoStatedFilingNames:
    """A profile in which the person has stated no counterparty's filing name."""

    def filing_name_of(
        self,
        tax_identifier: str,
        *,
        country_code: str | None,
        operation: PinnedAuthorityOperation,
    ) -> DeclaredPartyFilingName | None:
        del tax_identifier, country_code, operation


def test_m347_party_without_a_declared_filing_name_files_no_name_and_is_named_with_its_door() -> None:
    """The record design fills the arrendatario name from the person's declared name only.

    With none stated, the printed invoice name never stands in: the name cell is
    left without content and one note per party names it, with the invoice it
    is recognised by, until the name is declared.
    """
    lease = _lease(
        "ALQ-1", "B00015016", "10000.00", situacion_inmueble="1", referencia_catastral="9872023VH5797S0001WX"
    )
    catalogue = build_invoice_catalogue([lease])
    resolver = InvoiceCatalogueSourceResolver(
        ports=InvoiceSourceResolverPorts(
            catalogue_reader=_InMemoryCatalogueReader(catalogue),
            counterparty_filing_names=_NoStatedFilingNames(),
        ),
    )

    resolution = resolver.resolve(_m347_context(2025))

    names = {key: value for key, value in resolution.row_binding_values.items() if str(key[0]).endswith("-nombre")}
    assert names == {}
    unresolved = [item for item in resolution.diagnostics if item.reason == "declared_party_name_unresolved"]
    assert {item.fact.sentence for item in unresolved if item.fact is not None} == {
        CalculationNoteSentence.DECLARED_PARTY_NAME_MISSING
    }
    assert {item.fact.row_refs for item in unresolved if item.fact is not None} == {(lease.invoice_id,)}
    assert all(item.remedy is not None for item in unresolved)
    assert all(lease.counterparty_name not in str(item.casilla_id) for item in unresolved)


def test_an_unstated_party_name_note_opens_the_counterparty_filing_name_door() -> None:
    """The note carries the catalogued door that states the name, binding nothing that identifies the party."""
    lease = _lease(
        "ALQ-1", "B00015016", "10000.00", situacion_inmueble="1", referencia_catastral="9872023VH5797S0001WX"
    )
    resolver = InvoiceCatalogueSourceResolver(
        ports=InvoiceSourceResolverPorts(
            catalogue_reader=_InMemoryCatalogueReader(build_invoice_catalogue([lease])),
            counterparty_filing_names=_NoStatedFilingNames(),
        ),
    )
    (finding, *_others) = [
        item
        for item in resolver.resolve(_m347_context(2025)).diagnostics
        if item.reason == "declared_party_name_unresolved"
    ]

    verdict = note_record_verdict(finding.reason, finding.fact)

    assert verdict is not None
    assert verdict.action is not None
    assert verdict.action.action_id == DECLARED_PARTY_NAME_DOOR_ACTION_ID
    assert lookup_action(verdict.action.action_id).action_id == DECLARED_PARTY_NAME_DOOR_ACTION_ID
    assert set(verdict.missing_argument_names) == {"tax_identifier", "country_code", "kind"}
    assert "B00015016" not in verdict.model_dump_json()
    assert finding.remedy is not None
    assert "cadrumo" not in finding.remedy
