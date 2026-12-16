"""Modelo 347 declarado record renders one occurrence per counterparty.

Before this export was repointed, ``m347-declarado`` carried scalar
``kind = 'casilla'`` fields with no ``repeat`` marker, so the record rendered
a single fixed occurrence regardless of how many counterparties the resolver
produced -- a multi-counterparty declaration would have truncated to one
counterparty, the exact defect this module guards against. This module
proves the repoint against BOTH real bundled revisions
(every authored one, since the underlying defect names no
revision qualifier) and the real production entry points:
:func:`resolve_invoice_binding_row_values` and :func:`record_render_rows`.

It also proves the quarterly-desagregación property the repoint's own
condition required before ``repeat`` could be declared: each row's four
quarterly amounts sum to its annual total, with a real invoice in every
quarter and one on a quarter boundary date.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.tests.published_authority import published_revision

from ....core.aggregation import BindingSourceKind
from ....core.casilla_id import CasillaId
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.export import derive_export_layouts_from_bindings
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource, governed_facts_in_scope
from ....domain.calculations.registry.ids import BindingId
from ....domain.calculations.registry.invoice_bindings import (
    InvoiceObservation,
    resolve_invoice_binding_row_values,
    resolve_invoice_binding_values,
)
from ....domain.calculations.registry.m347_threshold import m347_threshold_decimal, resolve_m347_threshold_buckets
from ....domain.calculations.registry.schema_exports import ExportRecordDefinition
from ....domain.calculations.registry.tests.authored_editions import authored_revisions, filing_year_envelope
from ....domain.calculations.registry.tests.m347_fixture import resolve_m347_counterparty_annual_threshold
from ....domain.filing.declared_party_name import DeclaredPartyFilingName, DeclaredPartyKind
from ....domain.filing.errors import FilingExportValidationError


def _pinned_operation() -> PinnedAuthorityOperation:
    """The leased authority operation this test runs under."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_REPOINTED_REVISIONS = tuple(str(revision.id) for revision in authored_revisions("347"))
_M347_EFFECTIVE_DATE = date(_YEAR, 12, 31)


@pytest.fixture(autouse=True)
def _generation_pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    """Run every test inside one generation-pinned authority operation."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


def _m347_threshold() -> Decimal:
    return m347_threshold_decimal(resolve_m347_counterparty_annual_threshold(effective_date=_M347_EFFECTIVE_DATE))


def _m347_clave_c_threshold(*, authority: GovernedFactSource) -> Decimal:
    bucket = resolve_m347_threshold_buckets(effective_date=_M347_EFFECTIVE_DATE, authority=authority).bucket_of("C")
    assert bucket.floor_fact is not None
    return m347_threshold_decimal(bucket.floor_fact)


def _revision(revision_id: str):
    return published_revision("347", revision_id)


def _declarado_record(revision) -> ExportRecordDefinition:
    return next(
        candidate
        for layout in derive_export_layouts_from_bindings(revision)
        for candidate in layout.records
        if candidate.id == "m347-declarado"
    )


def _observation(
    *,
    invoice_id: str,
    party_tax_id: str,
    party_legal_name: str,
    transaction_date: date,
    total: str,
    operation_clave: str,
    source_kind: BindingSourceKind = BindingSourceKind.PAYABLE_INVOICE,
    country_code: str = "ES",
) -> InvoiceObservation:
    return InvoiceObservation(
        invoice_id=invoice_id,
        source_kind=source_kind,
        party_tax_id=party_tax_id,
        country_code=country_code,
        transaction_date=transaction_date,
        base_amount=Decimal(total),
        invoice_total_amount=Decimal(total),
        operation_clave=operation_clave,
        party_legal_name=party_legal_name,
        party_filing_name=DeclaredPartyFilingName(kind=DeclaredPartyKind.ENTITY, razon_social=party_legal_name),
    )


@pytest.mark.parametrize("revision_id", _REPOINTED_REVISIONS)
def test_declarado_record_is_wired_for_row_indexed_binding_rendering(revision_id: str) -> None:
    """Guard the premise: the record this module measures is the repointed shape.

    Without this, every assertion below would pass vacuously against a record
    that reverted to a single fixed occurrence. Parametrized across both
    revisions -- the underlying defect names no revision qualifier, and both
    were already known calc-grade beforehand, so closing on one alone
    would narrow the fix's own completion criterion.
    """
    record = _declarado_record(_revision(revision_id))

    assert record.repeat == "binding_rows"
    assert record.row_field_casilla_ids["declarado_tax_id"] == "contraparte.nif"
    assert record.row_field_casilla_ids["importe_q1"] == "contraparte.importe-Q1"


@pytest.mark.parametrize("revision_id", _REPOINTED_REVISIONS)
def test_two_counterparties_resolve_two_distinct_rows_not_a_truncation(revision_id: str) -> None:
    """The multi-counterparty truncation defect, reproduced and proven fixed against the real bindings."""
    revision = _revision(revision_id)
    observations = (
        _observation(
            invoice_id="inv-1",
            party_tax_id="B11111112",
            party_legal_name="Contraparte Uno SL",
            transaction_date=date(_YEAR, 2, 10),
            total="5000.00",
            operation_clave="A",
        ),
        _observation(
            invoice_id="inv-2",
            party_tax_id="C22222229",
            party_legal_name="Contraparte Dos SA",
            transaction_date=date(_YEAR, 6, 15),
            total="3200.00",
            operation_clave="B",
            source_kind=BindingSourceKind.COLLECTIBLE_INVOICE,
        ),
    )

    resolved = resolve_invoice_binding_row_values(
        revision, observations, effective_date=_M347_EFFECTIVE_DATE, authority=_pinned_operation()
    )
    row_indexes = {row_index for (_binding_id, row_index) in resolved}

    assert row_indexes == {1, 2}


@pytest.mark.parametrize("revision_id", _REPOINTED_REVISIONS)
def test_declaration_floor_gates_the_per_row_family_through_the_real_resolver(revision_id: str) -> None:
    """RD 1065/2007 art. 33.1's floor, proven for all three cases through the real resolver.

    Before this fix, the ``contraparte_clave`` per-row family applied NO
    threshold at all -- a real over-declaration bug, distinct from the
    under-declaration findings elsewhere in this area. This proves the
    fix routes through the one canonical comparison
    (``m347_declarable_party_buckets``) rather than a new one written here: a
    counterparty BELOW the floor produces no row, one landing EXACTLY on it
    (the `>`, never `>=`, semantics the canonical comparison's own docstring
    names) produces no row either, and one ABOVE it still produces its row.
    """
    revision = _revision(revision_id)
    threshold = _m347_threshold()
    observations = (
        _observation(
            invoice_id="inv-below",
            party_tax_id="B11111112",
            party_legal_name="Contraparte Bajo Umbral SL",
            transaction_date=date(_YEAR, 2, 10),
            total=str(threshold - Decimal("0.01")),
            operation_clave="A",
        ),
        _observation(
            invoice_id="inv-exactly",
            party_tax_id="C22222229",
            party_legal_name="Contraparte Umbral Exacto SA",
            transaction_date=date(_YEAR, 6, 15),
            total=str(threshold),
            operation_clave="B",
            source_kind=BindingSourceKind.COLLECTIBLE_INVOICE,
        ),
        _observation(
            invoice_id="inv-above",
            party_tax_id="D33333335",
            party_legal_name="Contraparte Sobre Umbral SL",
            transaction_date=date(_YEAR, 9, 1),
            total=str(threshold + Decimal("0.01")),
            operation_clave="A",
        ),
    )

    resolved = resolve_invoice_binding_row_values(
        revision, observations, effective_date=_M347_EFFECTIVE_DATE, authority=_pinned_operation()
    )
    row_indexes = {row_index for (_binding_id, row_index) in resolved}

    # Only the above-threshold counterparty produces a row: one row, not three.
    assert len(row_indexes) == 1
    resolved_values = set(resolved.values())
    assert "D33333335" in resolved_values
    assert "B11111112" not in resolved_values
    assert "C22222229" not in resolved_values


@pytest.mark.parametrize("revision_id", _REPOINTED_REVISIONS)
def test_clave_c_uses_its_own_lower_floor_alongside_the_general_one(
    revision_id: str, _generation_pinned_authority: PinnedAuthorityOperation
) -> None:
    """RD 1065/2007 arts. 32.c/33.4's 300,51 EUR clave-C floor, through the real resolver.

    A beneficiary below the clave-C floor produces no row even though the
    amount would clear nothing at all; a beneficiary above it does. A THIRD
    party -- the SAME tax id as the below-floor clave-C beneficiary -- also
    carries an ORDINARY (clave B) operation above the clave-C floor but below
    the GENERAL floor: it must still produce no row, proving the two floors
    are judged independently rather than the lower one leaking into the
    general comparison.
    """
    revision = _revision(revision_id)
    observations = (
        _observation(
            invoice_id="inv-c-below",
            party_tax_id="B11111112",
            party_legal_name="Colegiado Bajo Umbral SL",
            transaction_date=date(_YEAR, 2, 10),
            total=str(_m347_clave_c_threshold(authority=_generation_pinned_authority) - Decimal("0.01")),
            operation_clave="C",
        ),
        _observation(
            invoice_id="inv-c-above",
            party_tax_id="C22222229",
            party_legal_name="Colegiado Sobre Umbral SA",
            transaction_date=date(_YEAR, 6, 15),
            total=str(_m347_clave_c_threshold(authority=_generation_pinned_authority) + Decimal("0.01")),
            operation_clave="C",
        ),
        _observation(
            invoice_id="inv-b-below-general",
            party_tax_id="B11111112",
            party_legal_name="Colegiado Bajo Umbral SL",
            transaction_date=date(_YEAR, 3, 1),
            total=str(_m347_clave_c_threshold(authority=_generation_pinned_authority) + Decimal("100.00")),
            operation_clave="B",
        ),
    )

    resolved = resolve_invoice_binding_row_values(
        revision, observations, effective_date=_M347_EFFECTIVE_DATE, authority=_pinned_operation()
    )
    resolved_values = set(resolved.values())

    # Only the above-clave-C-floor beneficiary produces a row.
    assert "C22222229" in resolved_values
    # The below-clave-C-floor beneficiary produces no clave-C row, AND its
    # unrelated clave-B operation (above the clave-C floor, below the
    # general one) produces no row either -- the two floors do not leak.
    assert "B11111112" not in resolved_values


@pytest.mark.parametrize("revision_id", _REPOINTED_REVISIONS)
def test_binding_rows_rendering_emits_one_occurrence_per_counterparty(revision_id: str) -> None:
    """The renderer itself, not just the resolver, emits every distinct counterparty row."""
    from ..record_renderer import record_render_rows

    revision = _revision(revision_id)
    record = _declarado_record(revision)
    observations = (
        _observation(
            invoice_id="inv-1",
            party_tax_id="B11111112",
            party_legal_name="Contraparte Uno SL",
            transaction_date=date(_YEAR, 2, 10),
            total="5000.00",
            operation_clave="A",
        ),
        _observation(
            invoice_id="inv-2",
            party_tax_id="C22222229",
            party_legal_name="Contraparte Dos SA",
            transaction_date=date(_YEAR, 6, 15),
            total="3200.00",
            operation_clave="B",
            source_kind=BindingSourceKind.COLLECTIBLE_INVOICE,
        ),
        _observation(
            invoice_id="inv-3",
            party_tax_id="D33333335",
            party_legal_name="Contraparte Tres SL",
            transaction_date=date(_YEAR, 9, 1),
            total="7000.00",
            operation_clave="A",
        ),
    )

    resolved = resolve_invoice_binding_row_values(
        revision, observations, effective_date=_M347_EFFECTIVE_DATE, authority=_pinned_operation()
    )
    binding_values: dict[tuple[BindingId, int | None], object] = dict(resolved.items())
    rendered = record_render_rows(record, binding_values, {})

    assert len({row.row_index for row in rendered}) == 3


@pytest.mark.parametrize("revision_id", _REPOINTED_REVISIONS)
def test_quarterly_amounts_sum_to_the_annual_total_for_a_real_multi_quarter_counterparty(revision_id: str) -> None:
    """The internal-consistency proof the repoint's own condition required.

    One real invoice in each of the four calendar quarters for the SAME
    counterparty; asserts the four resolved quarterly row values sum to the
    resolved annual total exactly. A row whose quarters do not sum to its
    annual total is a defect AEAT will reject, and this is the assertion that
    would catch a bucketing off-by-one at a year or quarter boundary.
    """
    revision = _revision(revision_id)
    observations = (
        _observation(
            invoice_id="q1",
            party_tax_id="B11111112",
            party_legal_name="Contraparte Uno SL",
            transaction_date=date(_YEAR, 1, 15),
            total="1000.00",
            operation_clave="A",
        ),
        _observation(
            invoice_id="q2",
            party_tax_id="B11111112",
            party_legal_name="Contraparte Uno SL",
            transaction_date=date(_YEAR, 4, 20),
            total="2000.00",
            operation_clave="A",
        ),
        _observation(
            invoice_id="q3",
            party_tax_id="B11111112",
            party_legal_name="Contraparte Uno SL",
            transaction_date=date(_YEAR, 8, 5),
            total="3000.00",
            operation_clave="A",
        ),
        _observation(
            invoice_id="q4",
            party_tax_id="B11111112",
            party_legal_name="Contraparte Uno SL",
            transaction_date=date(_YEAR, 12, 25),
            total="4000.00",
            operation_clave="A",
        ),
    )

    resolved = resolve_invoice_binding_row_values(
        revision, observations, effective_date=_M347_EFFECTIVE_DATE, authority=_pinned_operation()
    )

    def _value(binding_suffix: str) -> Decimal:
        binding_id = next(bid for (bid, _row) in resolved if bid.endswith(binding_suffix))
        row_index = next(row for (bid, row) in resolved if bid == binding_id)
        value = resolved[(binding_id, row_index)]
        assert isinstance(value, Decimal)
        return value

    annual = _value("-importe")
    q1 = _value("-importe-q1")
    q2 = _value("-importe-q2")
    q3 = _value("-importe-q3")
    q4 = _value("-importe-q4")

    assert (q1, q2, q3, q4) == (Decimal("1000.00"), Decimal("2000.00"), Decimal("3000.00"), Decimal("4000.00"))
    assert annual == q1 + q2 + q3 + q4 == Decimal("10000.00")


@pytest.mark.parametrize("revision_id", _REPOINTED_REVISIONS)
def test_a_quarter_boundary_date_classifies_into_the_correct_quarter(revision_id: str) -> None:
    """The off-by-one this assertion class exists to catch, at the Q1/Q2 boundary.

    One invoice dated the last day of Q1 and one dated the first day of Q2,
    for the same counterparty. A bucketing off-by-one would either merge both
    into one quarter or, worse, misfile the boundary date into the wrong one.
    """
    revision = _revision(revision_id)
    observations = (
        _observation(
            invoice_id="boundary-q1",
            party_tax_id="B11111112",
            party_legal_name="Contraparte Uno SL",
            transaction_date=date(_YEAR, 3, 31),
            total="2000.00",
            operation_clave="A",
        ),
        _observation(
            invoice_id="boundary-q2",
            party_tax_id="B11111112",
            party_legal_name="Contraparte Uno SL",
            transaction_date=date(_YEAR, 4, 1),
            total="1200.00",
            operation_clave="A",
        ),
    )

    resolved = resolve_invoice_binding_row_values(
        revision, observations, effective_date=_M347_EFFECTIVE_DATE, authority=_pinned_operation()
    )

    def _value(binding_suffix: str) -> Decimal:
        binding_id = next(bid for (bid, _row) in resolved if bid.endswith(binding_suffix))
        row_index = next(row for (bid, row) in resolved if bid == binding_id)
        value = resolved[(binding_id, row_index)]
        assert isinstance(value, Decimal)
        return value

    assert _value("-importe-q1") == Decimal("2000.00")
    assert _value("-importe-q2") == Decimal("1200.00")
    assert _value("-importe-q3") == Decimal("0")
    assert _value("-importe-q4") == Decimal("0")
    assert _value("-importe") == Decimal("3200.00")


@pytest.mark.parametrize("revision_id", _REPOINTED_REVISIONS)
def test_conditional_money_fields_stay_scalar_and_are_not_fabricated(revision_id: str) -> None:
    """The conditional money fields (importe-metalico, transmisiones, ...) stay off the binding path.

    Confirms the repointed scope is exactly the money fields this repoint built
    a real per-row source for, and that the conditional fields the diseño
    itself gates with an explicit "Sólo..."/exception clause were
    deliberately left unbound rather than silently dropped from the record.
    """
    record = _declarado_record(_revision(revision_id))

    bound_casilla_ids = {
        record.row_field_casilla_ids["declarado_tax_id"],
        record.row_field_casilla_ids["party_filing_name"],
        record.row_field_casilla_ids["clave"],
        record.row_field_casilla_ids["importe_total"],
        record.row_field_casilla_ids["importe_q1"],
        record.row_field_casilla_ids["importe_q2"],
        record.row_field_casilla_ids["importe_q3"],
        record.row_field_casilla_ids["importe_q4"],
        record.row_field_casilla_ids["residence_country_code"],
        record.row_field_casilla_ids["business_premises_lease_mark"],
        record.row_field_casilla_ids["provincia_code"],
    }
    conditional_casillas: set[CasillaId] = {
        field.casilla_id
        for field in record.fields
        if field.casilla_id is not None and field.casilla_id not in bound_casilla_ids
    }

    assert "contraparte.importe-metalico" in conditional_casillas
    assert "contraparte.importe-transmisiones-inmuebles" in conditional_casillas
    assert "contraparte.operacion-seguro" in conditional_casillas
    # ARRENDAMIENTO LOCAL NEGOCIO (pos. 100) marks the business-premises lease each
    # row relates apart (RD 1065/2007 art. 34.1.d), so it is bound per row as well.
    assert record.row_field_casilla_ids["business_premises_lease_mark"] == "contraparte.arrendamiento-local-negocio"
    assert "contraparte.arrendamiento-local-negocio" not in conditional_casillas
    # CÓDIGO PROVINCIA (pos. 77-78) is no conditional money field: each row carries
    # its own, "99" for a non-resident, so it is bound per row and never scalar.
    assert record.row_field_casilla_ids["provincia_code"] == "contraparte.provincia-codigo"
    assert "contraparte.provincia-codigo" not in conditional_casillas


@pytest.mark.parametrize("revision_id", _REPOINTED_REVISIONS)
def test_each_counterparty_renders_its_own_country_not_the_first_ones(revision_id: str) -> None:
    """`país-código` per row, not one value stamped across every occurrence.

    `país-código` is a real per-row binding sourced from each observation's
    own `country_code`. Both designs fill it only "en el caso de no residentes
    sin establecimiento permanente", with "el Código del país de residencia del
    declarado", so a resident's row leaves it blank and each non-resident's row
    carries its own country. Asserts the VALUES per counterparty, not merely the
    row count -- a record stamping one counterparty's country onto every row
    would still pass a count-only assertion, and two non-residents of different
    countries make that stamping visible.
    """
    revision = _revision(revision_id)
    observations = (
        _observation(
            invoice_id="inv-es",
            party_tax_id="B11111112",
            party_legal_name="Contraparte Uno SL",
            transaction_date=date(_YEAR, 2, 10),
            total="5000.00",
            operation_clave="A",
            country_code="ES",
        ),
        _observation(
            invoice_id="inv-us",
            party_tax_id="C22222229",
            party_legal_name="Acme Imports Inc",
            transaction_date=date(_YEAR, 6, 15),
            total="3200.00",
            operation_clave="B",
            source_kind=BindingSourceKind.COLLECTIBLE_INVOICE,
            country_code="US",
        ),
        _observation(
            invoice_id="inv-mx",
            party_tax_id="D33333336",
            party_legal_name="Importadora Mexicana SA",
            transaction_date=date(_YEAR, 9, 15),
            total="4100.00",
            operation_clave="B",
            source_kind=BindingSourceKind.COLLECTIBLE_INVOICE,
            country_code="MX",
        ),
    )

    resolved = resolve_invoice_binding_row_values(
        revision, observations, effective_date=_M347_EFFECTIVE_DATE, authority=_pinned_operation()
    )
    pais_binding_id = next(bid for (bid, _row) in resolved if bid.endswith("-pais-codigo"))
    name_binding_id = next(bid for (bid, _row) in resolved if bid.endswith("-nombre"))
    countries_by_name = {
        resolved[(name_binding_id, row)]: resolved[(pais_binding_id, row)]
        for (bid, row) in resolved
        if bid == pais_binding_id
    }

    assert countries_by_name == {
        "Contraparte Uno SL": "",
        "Acme Imports Inc": "US",
        "Importadora Mexicana SA": "MX",
    }, "each counterparty must resolve its OWN pais-codigo row"


@pytest.mark.parametrize("revision_id", _REPOINTED_REVISIONS)
def test_declarante_totals_count_and_sum_the_emitted_declarado_records(
    revision_id: str, _generation_pinned_authority: PinnedAuthorityOperation
) -> None:
    """Type 1 positions 136-144 and 145-160 summarise the type 2 records actually emitted.

    Both designs: the count is the number of declarado records, a declarado
    counted once per record it appears in, and the amount is the signed sum of
    those records' annual amounts. One counterparty whose sales and purchases
    each exceed the floor is two records (RD 1065/2007 art. 33.1 computes the
    entregas and the adquisiciones separately); a clave C beneficiary above its
    own lower floor is one; a counterparty under the general floor emits
    nothing and adds nothing.
    """
    revision = _revision(revision_id)
    above_general = (_m347_threshold() + Decimal("1000.00")).quantize(Decimal("0.01"))
    above_clave_c = (_m347_clave_c_threshold(authority=_generation_pinned_authority) + Decimal("50.00")).quantize(
        Decimal("0.01")
    )
    observations = (
        _observation(
            invoice_id="sale",
            party_tax_id="B11111112",
            party_legal_name="Contraparte Uno SL",
            transaction_date=date(_YEAR, 3, 1),
            total=str(above_general),
            operation_clave="B",
            source_kind=BindingSourceKind.COLLECTIBLE_INVOICE,
        ),
        _observation(
            invoice_id="purchase",
            party_tax_id="B11111112",
            party_legal_name="Contraparte Uno SL",
            transaction_date=date(_YEAR, 6, 1),
            total=str(above_general),
            operation_clave="A",
        ),
        _observation(
            invoice_id="collection",
            party_tax_id="A22222224",
            party_legal_name="Beneficiario Dos SA",
            transaction_date=date(_YEAR, 9, 1),
            total=str(above_clave_c),
            operation_clave="C",
            source_kind=BindingSourceKind.COLLECTIBLE_INVOICE,
        ),
        _observation(
            invoice_id="below",
            party_tax_id="B33333336",
            party_legal_name="Contraparte Tres SL",
            transaction_date=date(_YEAR, 10, 1),
            total="1000.00",
            operation_clave="B",
            source_kind=BindingSourceKind.COLLECTIBLE_INVOICE,
        ),
    )

    totals = resolve_invoice_binding_values(
        revision, observations, effective_date=_M347_EFFECTIVE_DATE, authority=_pinned_operation()
    )
    rows = resolve_invoice_binding_row_values(
        revision, observations, effective_date=_M347_EFFECTIVE_DATE, authority=_pinned_operation()
    )
    importe_binding = next(bid for (bid, _row) in rows if bid.endswith("-row-importe"))
    emitted = [value for (bid, _row), value in rows.items() if bid == importe_binding]
    assert all(isinstance(value, Decimal) for value in emitted)

    assert len(emitted) == 3
    assert totals["modelo-347-declarante-numero-personas-entidades"] == Decimal(len(emitted))
    assert totals["modelo-347-declarante-importe-total-anual-operaciones"] == sum(emitted, Decimal("0"))
    assert totals["modelo-347-declarante-importe-total-anual-operaciones"] == (
        above_general + above_general + above_clave_c
    )


@pytest.mark.parametrize("revision_id", _REPOINTED_REVISIONS)
def test_a_counterparty_name_wider_than_the_declared_slot_is_refused_never_cut(revision_id: str) -> None:
    """The invoice takes a longer name than the record's slot; the export must not shorten it."""
    from ....domain.invoices.party_limits import INVOICE_COUNTERPARTY_NAME_MAX_LENGTH
    from ..record_field_renderer import format_field

    record = _declarado_record(_revision(revision_id))
    field = next(candidate for candidate in record.fields if str(candidate.binding).endswith("-nombre"))
    assert field.length is not None
    assert field.length < INVOICE_COUNTERPARTY_NAME_MAX_LENGTH

    assert format_field(field, "N" * field.length) == "N" * field.length
    with pytest.raises(FilingExportValidationError):
        format_field(field, "N" * (field.length + 1))
