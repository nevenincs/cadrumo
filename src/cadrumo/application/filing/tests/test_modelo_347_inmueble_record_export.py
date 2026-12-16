"""A Modelo 347 fichero carries an inmueble record only for a lease.

Both record designs mark a type 2 record's kind at position 76: ``D`` for a
declarado, ``I`` for an inmueble. The inmueble record is the lessor's statement
of a business-premises lease (RD 1065/2007 art. 34.1.d), so a filer without
lease data files the type 1 record and one ``D`` record per declarado, and no
``I`` record at all. A lease recorded on an issued invoice files exactly one.
Both the 2011-2024 and 2025-and-later editions hold filing authority in the
current typed registry, and their real exported record occurrences are checked.

The fichero bytes come from the canonical layout renderer the export writes
with, fed the rows the real 347 resolver produced for synthetic counterparties.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.domain.filing.declared_party_name import DeclaredPartyFilingName, DeclaredPartyKind

from ....core.aggregation import BindingSourceKind
from ....core.modelo import Modelo
from ....core.period import Period
from ....core.prior_domiciliation_election import PriorDomiciliationElection
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.invoice_bindings import (
    InvoiceObservation,
    resolve_invoice_binding_row_values,
    resolve_invoice_binding_values,
)
from ....domain.calculations.registry.tests.authored_editions import authored_revisions
from ....domain.filing.protocols import ModeloInputScalar, ModeloInputValue
from ..draft_construction import build_draft
from ..export import render_filing_layout
from ..export_producer import filing_producer_values
from ..runtime import ModeloOperatorProfile, build_runtime_schema_provider
from .export_support import m151_producer_snapshot

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

#: One-based position of the type 2 record kind in both 347 designs.
_KIND_POSITION = 76
_EJERCICIO = "decl.ejercicio"


@dataclass(frozen=True, slots=True)
class _Edition:
    revision: str
    year: int


_HISTORICAL_REVISION, _CURRENT_REVISION = authored_revisions("347")
assert _HISTORICAL_REVISION.valid_to is not None
_FILING_EDITION = _Edition(str(_CURRENT_REVISION.id), _CURRENT_REVISION.valid_from.year)
_HISTORICAL_FILING_EDITION = _Edition(str(_HISTORICAL_REVISION.id), _HISTORICAL_REVISION.valid_to.year)


def _observation(
    invoice_id: str,
    party_tax_id: str,
    name: str,
    year: int,
    clave: str,
    *,
    referencia_catastral: str | None = None,
) -> InvoiceObservation:
    lease = referencia_catastral is not None
    return InvoiceObservation(
        invoice_id=invoice_id,
        source_kind=BindingSourceKind.COLLECTIBLE_INVOICE if clave == "B" else BindingSourceKind.PAYABLE_INVOICE,
        party_tax_id=party_tax_id,
        country_code="ES",
        transaction_date=date(year, 5, 12),
        base_amount=Decimal("8000.00"),
        invoice_total_amount=Decimal("8000.00"),
        operation_clave=clave,
        party_legal_name=name,
        party_filing_name=DeclaredPartyFilingName(kind=DeclaredPartyKind.ENTITY, razon_social=name),
        arrendamiento_local_negocio=lease,
        situacion_inmueble="1" if lease else None,
        referencia_catastral=referencia_catastral,
    )


def _resolved_inputs(
    operation: PinnedAuthorityOperation, edition: _Edition, *leases: InvoiceObservation
) -> dict[str, ModeloInputValue]:
    revision = operation.revision_with_export_layouts("347", edition.revision)
    observations = (
        _observation("inv-cliente", "B00015016", "CLIENTE NACIONAL SL", edition.year, "B"),
        _observation("inv-proveedor", "A00010074", "PROVEEDOR NACIONAL SA", edition.year, "A"),
        *leases,
    )
    effective_date = date(edition.year, 12, 31)
    inputs: dict[str, ModeloInputValue] = {
        _EJERCICIO: str(edition.year),
        **{
            str(binding_id): value
            for binding_id, value in resolve_invoice_binding_values(
                revision, observations, effective_date=effective_date, authority=operation
            ).items()
        },
    }
    rows: dict[str, dict[str, ModeloInputScalar]] = {}
    for (binding_id, row_index), value in resolve_invoice_binding_row_values(
        revision, observations, effective_date=effective_date, authority=operation
    ).items():
        rows.setdefault(str(binding_id), {})[str(row_index)] = value
    inputs.update(rows)
    return inputs


def _fichero_lines(
    operation: PinnedAuthorityOperation, edition: _Edition, inputs: dict[str, ModeloInputValue]
) -> list[str]:
    provider = build_runtime_schema_provider(
        filing_year=edition.year,
        period=Period.from_year_and_code(edition.year, "0A"),
        modelos=("347",),
        operation=operation,
    )
    draft = build_draft(
        operation=pinned_operation_for_tests(),
        modelo="347",
        period=Period.from_year_and_code(edition.year, "0A"),
        profile=ModeloOperatorProfile(tax_id="12345678Z", display_name="DECLARANTE PRUEBA"),
        inputs=inputs,
        schema_provider=provider,
    )
    producer_snapshot = m151_producer_snapshot().model_copy(update={"modelo": Modelo("347")})
    payload = render_filing_layout(
        provider.get_subview("347").export_layouts[0],
        registry_snapshot=provider.get_snapshot("347"),
        draft=draft,
        headers=filing_producer_values(producer_snapshot, authority=operation),
        producer_snapshot=producer_snapshot,
        prior_domiciliation_election=PriorDomiciliationElection.KEEP,
        product_software_identity=None,
        authority=operation,
    )
    return payload.decode("iso-8859-1").splitlines()


def _type_2_kinds(lines: list[str]) -> list[str]:
    return [line[_KIND_POSITION - 1] for line in lines if line.startswith("2347")]


def test_a_filer_without_leases_files_no_inmueble_record(operation: PinnedAuthorityOperation) -> None:
    lines = _fichero_lines(operation, _FILING_EDITION, _resolved_inputs(operation, _FILING_EDITION))

    assert len(lines) == 3
    assert lines[0].startswith("1347")
    assert _type_2_kinds(lines) == ["D", "D"]


def test_a_recorded_lease_files_one_inmueble_record(operation: PinnedAuthorityOperation) -> None:
    lease = _observation(
        "inv-arrendamiento",
        "B00015057",
        "ARRENDATARIO LOCAL SL",
        _FILING_EDITION.year,
        "B",
        referencia_catastral="9872023VH5797S0001WX",
    )

    lines = _fichero_lines(operation, _FILING_EDITION, _resolved_inputs(operation, _FILING_EDITION, lease))

    assert len(lines) == 5
    assert sorted(_type_2_kinds(lines)) == ["D", "D", "D", "I"]
    inmueble = next(line for line in lines if line[_KIND_POSITION - 1] == "I")
    assert inmueble[114:115] == "1"
    assert inmueble[115:140] == "9872023VH5797S0001WX".ljust(25)


def test_the_historical_filing_edition_exports_without_inmueble_records(operation: PinnedAuthorityOperation) -> None:
    edition = _HISTORICAL_FILING_EDITION

    lines = _fichero_lines(operation, edition, _resolved_inputs(operation, edition))

    assert len(lines) == 3
    assert lines[0].startswith("13472024")
    assert _type_2_kinds(lines) == ["D", "D"]


@pytest.mark.parametrize("edition", (_FILING_EDITION, _HISTORICAL_FILING_EDITION))
def test_nonresident_province_and_country_survive_the_complete_export(
    operation: PinnedAuthorityOperation, edition: _Edition
) -> None:
    foreign = _observation("inv-foreign", "B00015057", "NONRESIDENT PARTY", edition.year, "A").model_copy(
        update={"country_code": "US"}
    )
    lines = _fichero_lines(operation, edition, _resolved_inputs(operation, edition, foreign))
    declarados = {line[35:75].rstrip(): line for line in lines if line.startswith("2347") and line[75] == "D"}

    assert declarados["NONRESIDENT PARTY"][76:80] == "99US"
    assert declarados["CLIENTE NACIONAL SL"][76:80] == "    "
    assert declarados["PROVEEDOR NACIONAL SA"][76:80] == "    "


def test_cash_accounting_and_reverse_charge_marks_survive_the_complete_export(
    operation: PinnedAuthorityOperation,
) -> None:
    edition = _FILING_EDITION
    cash = _observation("inv-cash", "B00015057", "CASH ACCOUNTING PARTY", edition.year, "A").model_copy(
        update={"cash_accounting_operation": True, "annual_computation_basis": True}
    )
    reverse_charge = _observation("inv-reverse", "B11111112", "REVERSE CHARGE PARTY", edition.year, "A").model_copy(
        update={"reverse_charge_recipient": True}
    )
    lines = _fichero_lines(operation, edition, _resolved_inputs(operation, edition, cash, reverse_charge))
    declarados = {line[35:75].rstrip(): line for line in lines if line.startswith("2347") and line[75] == "D"}

    assert declarados["CASH ACCOUNTING PARTY"][280:282] == "X "
    assert declarados["REVERSE CHARGE PARTY"][280:282] == " X"
    assert declarados["CLIENTE NACIONAL SL"][280:282] == "  "
    assert declarados["PROVEEDOR NACIONAL SA"][280:282] == "  "
    assert declarados["CASH ACCOUNTING PARTY"][135:199] == (" " + "0" * 15) * 4
