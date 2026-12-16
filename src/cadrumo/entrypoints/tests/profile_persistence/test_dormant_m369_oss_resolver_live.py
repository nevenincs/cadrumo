"""Live M369 OSS/IOSS resolver tests."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, override

import pytest

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.catalogue_reads import InvoiceCatalogueReadAdapter
from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.tests.modelo_export_ports_support import modelo_export_ports_for_test
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.operator_scope import build_operator_scope_ports
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import (
    isolated_injected_secure_object_repository,
    isolated_runtime_profile,
)
from cadrumo.application.aggregation import oss_ioss as oss_ioss_module
from cadrumo.application.aggregation.errors import (
    AggregationValidationError,
)
from cadrumo.application.aggregation.oss_ioss import (
    OssIossLedgerCandidate,
    aggregate_oss_ioss_bindings,
)
from cadrumo.application.aggregation.oss_ioss_resolver import OssIossLedgerSourceResolver
from cadrumo.application.aggregation.source_mesh import (
    CalculationSourceContext,
)
from cadrumo.application.aggregation.tests.oss_rate_change_support import rate_change_inside_a_quarter
from cadrumo.application.invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts
from cadrumo.application.modelo.action_errors import CalculationRevisionStateError
from cadrumo.application.modelo.calculation_bucket_actions import (
    BucketAggregationCalculationResult,
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from cadrumo.application.modelo.export import export_modelo_revision
from cadrumo.application.modelo.export_contracts import ModeloExportCommand
from cadrumo.application.modelo.verification_actions import verify_modelo_revision_with_preconditions
from cadrumo.application.modelo.work_lifecycle import create_work_unit
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.core.aggregation import BindingSourceKind
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.export_parse import parse_export_payload
from cadrumo.domain.calculations.registry.export_parse_models import ParsedExportFieldValue, ParsedExportPayload
from cadrumo.domain.calculations.registry.ids import BindingId
from cadrumo.domain.calculations.registry.ledger_oss_bindings import OssIossLedgerObservation
from cadrumo.domain.calculations.registry.schema_exports import ExportLayoutDefinition
from cadrumo.domain.deadlines.models import IVARegime, TaxpayerProfile
from cadrumo.domain.invoices.catalogue import InvoiceCatalogue
from cadrumo.domain.invoices.enums import InvoiceClass, InvoiceOperationDateRole, IvaRate, PaymentStatus
from cadrumo.domain.invoices.models import Invoice, InvoiceLine, derive_invoice_id
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue
from cadrumo.domain.iva.oss import OssIossRegime
from cadrumo.domain.iva.schema import IvaRateKind
from cadrumo.domain.modelos.calculation_revision import CalculationRevisionState
from cadrumo.domain.modelos.work_unit import WorkUnit
from cadrumo.domain.transactions.date_partition import LedgerDatePartition
from cadrumo.domain.transactions.models import TransactionCatalogue
from cadrumo.domain.transactions.tests.in_memory_ledger_reads import InMemoryLedgerReads
from cadrumo.domain.user_profile.values import UserProfileFact
from cadrumo.entrypoints.tests.profile_persistence.dormant_resolver_live_support import (
    T0,
    T1,
    dormant_resolver_live_revision,
    seed_ready_profile,
)
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import calculation_ports_for_test
from cadrumo.entrypoints.tests.profile_persistence.secure_store_baseline import (
    SeededDurableProfile,
    provision_seeded_profile,
    reopened_seeded_profile,
)
from cadrumo.entrypoints.tests.profile_persistence.verification_repository_support import (
    build_test_certificate_secret_backend_factory,
    build_test_verification_repository_bundle,
)

from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....domain.iva.classification import TransactionKind
from ....domain.iva.schema import InvoiceKind

_OPERATOR_SCOPE_PORTS = build_operator_scope_ports()

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

# Chain 2 — M369 OSS/IOSS (ledger_oss_aggregation): live invoice projection
# ---------------------------------------------------------------------------

_M369_BUCKET = "36900000-0000-4000-8000-000000000013"
# Modelo 369 applies only to a filer enrolled in the OSS/IOSS special regime.
_OSS_ENROLMENT = (UserProfileFact(path="iva.oss_enrolled", value=True),)
_M369_REVISION = "esquema-union"
_M369_YEAR = 2026
_DEFAULT_OSS_REGIME = OssIossRegime("union_scheme")

# DR369 v1.1, T36901: positions 9/14 state VOES/D; positions 56/73
# require the declarant country and NEUOSS registration, which an invoice
# aggregation cannot establish. These are explicit synthetic operator inputs;
# position 220 declares activity for the fixture's one taxable service.
_EXTERIOR_DECLARANT_BINDINGS: dict[BindingId, str] = {
    "modelo-369-exterior-fichero.regimen": "VOES",
    "modelo-369-exterior-fichero.categoria": "D",
    "modelo-369-exterior-fichero.1-declarante-pais": "US",
    "modelo-369-exterior-fichero.1-declarante-numero-de-operador-en-el-regimen-neuoss": "EU724000000001",
    "modelo-369-exterior-fichero.2-ejercicio-y-periodo-declaracion-sin-actividad": "0",
}


class _EmptyInvoiceCatalogueReader:
    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        return InvoiceCatalogue()


class _EmptyTransactionCatalogueReader(InMemoryLedgerReads):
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


def _empty_catalogue_read_ports() -> InvoiceCatalogueReadPorts:
    return InvoiceCatalogueReadPorts(
        invoice_reader=_EmptyInvoiceCatalogueReader(),
        transaction_reader=_EmptyTransactionCatalogueReader(),
    )


# Three DISTINCT OSS candidates whose persisted IVA matches the destination MS
# published rate (DE general 19%, FR general 20%): the resolver validates each
# against lookup_rate before aggregating, so the iva_amount must equal
# base * rate. Distinct bases -> distinct cuotas (19.00 / 40.00 / 57.00).
def _m369_candidate(
    *,
    ledger_id: str,
    transaction_date: date,
    destination_member_state: str,
    transaction_kind: str,
    base_amount: Decimal,
    iva_amount: Decimal,
) -> OssIossLedgerCandidate:
    return OssIossLedgerCandidate.model_validate(
        {
            "ledger_id": ledger_id,
            "transaction_date": transaction_date,
            "regime": OssIossRegime("union_scheme"),
            "destination_member_state": destination_member_state,
            "rate_kind": IvaRateKind("general"),
            "invoice_direction": InvoiceKind.ISSUED,
            "transaction_kind": TransactionKind(transaction_kind),
            "base_amount": base_amount,
            "iva_amount": iva_amount,
        }
    )


def _m369_candidates() -> tuple[OssIossLedgerCandidate, ...]:
    return (
        _m369_candidate(
            ledger_id="oss-de-services",
            transaction_date=date(2026, 2, 15),
            destination_member_state="de",
            transaction_kind="oss_union_services",
            base_amount=Decimal("100.00"),
            iva_amount=Decimal("19.00"),  # 100 * 19% (DE general)
        ),
        _m369_candidate(
            ledger_id="oss-fr-services",
            transaction_date=date(2026, 2, 16),
            destination_member_state="fr",
            transaction_kind="oss_union_services",
            base_amount=Decimal("200.00"),
            iva_amount=Decimal("40.00"),  # 200 * 20% (FR general)
        ),
        _m369_candidate(
            ledger_id="oss-de-goods",
            transaction_date=date(2026, 2, 17),
            destination_member_state="de",
            transaction_kind="oss_union_goods_distance_sale",
            base_amount=Decimal("300.00"),
            iva_amount=Decimal("57.00"),  # 300 * 19% (DE general)
        ),
    )


_M369_DE_SERVICES_BINDING = "modelo-369-union-de-services-21pct"
_M369_FR_SERVICES_BINDING = "modelo-369-union-fr-services-21pct"
_M369_DE_GOODS_BINDING = "modelo-369-union-de-goods-distance-21pct"
_M369_CUOTA_TOTAL_CASILLA: CasillaId = validated_casilla_id("iva.union.cuota-total")
# Casilla bound to the DE-services OSS binding (used by the carve-out test).
_M369_DE_SERVICES_BINDING_CASILLA: CasillaId = validated_casilla_id("iva.union.de.services-cuota")
_M369_FR_SERVICES_BINDING_CASILLA: CasillaId = validated_casilla_id("iva.union.fr.services-cuota")


def workflow_profile() -> TaxpayerProfile:
    """Return the real profile projection used by the M369 verify/export gates."""
    return TaxpayerProfile(tax_id="12345678Z", iva_regime=IVARegime("GENERAL"))


@pytest.fixture(scope="module", name="_m369_seeded_profile")
def m369_seeded_profile(tmp_path_factory: pytest.TempPathFactory) -> SeededDurableProfile:
    """Provision and seed the M369 bucket once per module; no global context outlives this call."""
    return provision_seeded_profile(
        tmp_path_factory.mktemp("m369-runtime"),
        _M369_BUCKET,
        lambda profile: seed_ready_profile(profile.repository, bucket_id=_M369_BUCKET, extra_facts=_OSS_ENROLMENT),
    )


@pytest.fixture
def m369_objects(_m369_seeded_profile: SeededDurableProfile) -> Iterator[SecureObjectRepository]:
    """Re-enter the bucket for this test only, with the seeded rows restored."""
    with reopened_seeded_profile(_m369_seeded_profile) as profile:
        yield profile.repository


def test_m369_oss_resolver_folds_real_candidates_at_mesh_boundary() -> None:
    """The OSS resolver folds REAL candidates into the bound casilla cuotas.

    This proves the resolver + binding chain is sound: three DISTINCT validated
    OSS candidates fold into their three distinct binding cuotas (DE services 19,
    FR services 40, DE goods 57). The fold is NON-tautological — distinct seeds,
    asserted as the per-binding sum of the validated candidate cuotas, never a
    re-evaluation of a registry formula. The gap proven in the companion test
    below is solely the LIVE-PATH candidate source, not this fold.
    """
    revision = dormant_resolver_live_revision("369", _M369_REVISION)
    with bundled_indexed_authority().operation():
        candidates = _m369_candidates()

        # Resolver path (what the live mesh WOULD fold if it had candidates).
        with bundled_indexed_authority().operation() as operation:
            resolution = OssIossLedgerSourceResolver(
                ports=_empty_catalogue_read_ports(),
                candidates=candidates,
            ).resolve(
                CalculationSourceContext(
                    bucket_id=_M369_BUCKET,
                    modelo="369",
                    filing_year=_M369_YEAR,
                    period=Period.from_year_and_code(_M369_YEAR, "1T"),
                    revision=revision,
                    operation=operation,
                ),
            )
        # Cross-check the registry aggregation wrapper agrees with the resolver.
        with bundled_indexed_authority().operation() as operation:
            aggregated = aggregate_oss_ioss_bindings(revision, candidates, operation=operation)
    assert resolution.binding_values[_M369_DE_SERVICES_BINDING] == Decimal("19.00")
    assert resolution.binding_values[_M369_FR_SERVICES_BINDING] == Decimal("40.00")
    assert resolution.binding_values[_M369_DE_GOODS_BINDING] == Decimal("57.00")
    assert aggregated == {binding_id: resolution.binding_values[binding_id] for binding_id in aggregated}
    # Services take rows; goods have no table until their state of dispatch is known.
    assert [diagnostic.reason for diagnostic in resolution.diagnostics] == ["unrouted_observation"]
    assert BindingSourceKind.LEDGER_OSS_AGGREGATION in resolution.owned_sources


def _m369_invoice(
    *,
    invoice_number: str,
    issued_at: date,
    counterparty_name: str,
    counterparty_tax_id: str,
    counterparty_country: str,
    transaction_kind: TransactionKind,
    base_amount: Decimal,
    iva_amount: Decimal,
    operation_date: date | None = None,
    regime: OssIossRegime = _DEFAULT_OSS_REGIME,
) -> Invoice:
    line = InvoiceLine(
        description=f"OSS supply {invoice_number}",
        quantity=Decimal("1"),
        unit_price=base_amount,
        subtotal=base_amount,
        iva_rate=IvaRate.from_registry("RATE_21"),
        oss_rate_kind=IvaRateKind("general"),
        iva_amount=iva_amount,
    )
    invoice_id = derive_invoice_id(
        kind=InvoiceKind.ISSUED,
        invoice_number=invoice_number,
        issued_at=issued_at,
        counterparty_tax_id=counterparty_tax_id,
        currency="EUR",
        grand_total=base_amount + iva_amount,
    )
    return Invoice(
        invoice_class=InvoiceClass.from_registry("ORDINARIA"),
        invoice_id=invoice_id,
        kind=InvoiceKind.ISSUED,
        invoice_number=invoice_number,
        issued_at=issued_at,
        counterparty_name=counterparty_name,
        counterparty_tax_id=counterparty_tax_id,
        counterparty_country=counterparty_country,
        base_total=base_amount,
        iva_total=iva_amount,
        grand_total=base_amount + iva_amount,
        currency="EUR",
        lines=(line,),
        payment_status=PaymentStatus.PAID,
        oss_ioss_regime=regime,
        oss_transaction_kind=transaction_kind,
        operation_date=operation_date,
        operation_date_role=(
            None if operation_date is None else InvoiceOperationDateRole.from_registry("OPERATION_PERFORMED")
        ),
    )


def _assert_exterior_revision(
    result: BucketAggregationCalculationResult,
    work_unit: WorkUnit,
    cr_repo: CalculationRevisionCatalogueRepository,
    period_token: str,
    operation: PinnedAuthorityOperation,
) -> None:
    period_casilla = validated_casilla_id("decl.periodo")
    exterior_cuota = validated_casilla_id("iva.exterior.de.services-cuota")
    assert result.revision.input_values_by_casilla_id[period_casilla] == period_token
    assert Decimal(result.revision.casilla_values[exterior_cuota]) == Decimal("19.00")
    (membership,) = (
        row_set
        for row_set in result.revision.closed_record_row_sets
        if row_set.record_id != "modelo-369-exterior-t36902"
    )
    assert membership.work_unit_id == work_unit.work_unit_id
    assert membership.registry_snapshot_ref.period == period_token
    assert membership.authority_generation == operation.pin().logical_generation
    assert len(membership.rows) == 28
    assert sum(row.occupied for row in membership.rows) == 1
    reloaded = cr_repo.load(operation=operation).get(result.revision.calculation_revision_id)
    assert reloaded is not None
    assert reloaded.closed_record_row_sets == result.revision.closed_record_row_sets
    assert all(
        result.revision.binding_overrides[binding] == value for binding, value in _EXTERIOR_DECLARANT_BINDINGS.items()
    )


def _assert_exterior_detail(
    detail: tuple[ParsedExportFieldValue, ...], period_token: str, expected_detail_period: bytes
) -> None:
    def detail_value(binding_name: str) -> object:
        binding_id = f"modelo-369-exterior-fichero.{binding_name}"
        matches = [field.value for field in detail if str(field.binding_id) == binding_id]
        assert len(matches) == 1, [(field.field_id, field.binding_id, field.value) for field in detail]
        return matches[0]

    assert detail_value("regimen") == "VOES"
    assert detail_value("categoria") == "D"
    assert detail_value("1-declarante-pais") == "US"
    assert detail_value("1-declarante-numero-de-operador-en-el-regimen-neuoss") == "EU724000000001"
    assert detail_value("2-ejercicio-y-periodo-ejercicio") == 2026
    assert detail_value("2-ejercicio-y-periodo-tipo-de-periodo") == "T"
    assert detail_value("2-ejercicio-y-periodo-periodo") == int(period_token[-2])
    assert (
        next(
            field.raw
            for field in detail
            if field.binding_id == "modelo-369-exterior-fichero.2-ejercicio-y-periodo-periodo"
        ).encode("ascii")
        == expected_detail_period
    )
    assert detail_value("2-ejercicio-y-periodo-declaracion-sin-actividad") == "0"
    assert detail_value("3-prestaciones-de-servicios-codigo-de-pais-em-de-consumo-1") == "DE"
    assert detail_value("3-prestaciones-de-servicios-tipo-de-iva-1") == Decimal("19")
    assert detail_value("3-prestaciones-de-servicios-tipo-iva-1") == "S"
    assert detail_value("3-prestaciones-de-servicios-base-imponible-1") == Decimal("100")
    assert detail_value("3-prestaciones-de-servicios-cuota-iva-1") == Decimal("19")


def _assert_exterior_correction_pages(layout: ExportLayoutDefinition, parsed: ParsedExportPayload, wire: bytes) -> None:
    record_ids = {field.record_id for field in parsed.fields}
    # DR369 selects pages T36901..T36903 for Exterior. General notes 6-7
    # require empty correction groups to be entirely blank, including numeric
    # slots; the presence of that fixed page does not declare a correction.
    assert "modelo-369-exterior-t36902" in record_ids
    corrections = tuple(
        field
        for field in parsed.fields
        if field.record_id == "modelo-369-exterior-t36902" and field.binding_id is not None
    )
    assert corrections
    assert all(field.raw == " " * len(field.raw) and field.value is None for field in corrections), corrections
    assert "modelo-369-exterior-t36903" in record_ids
    closure_start = wire.index(b"<T36903>")
    malformed_correction_page = wire[:closure_start] + b"<T36902>" + wire[closure_start:]
    with pytest.raises(RegistryValidationError):
        parse_export_payload(layout, malformed_correction_page)


@pytest.mark.parametrize(
    ("period_token", "operation_date", "issued_at", "expected_envelope_period", "expected_detail_period"),
    (
        ("EXT-1T", date(2026, 2, 15), date(2026, 5, 15), b"1T", b"01"),
        ("EXT-2T", date(2026, 5, 15), date(2026, 8, 15), b"2T", b"02"),
        ("EXT-3T", date(2026, 8, 15), date(2026, 11, 15), b"3T", b"03"),
        ("EXT-4T", date(2026, 11, 15), date(2027, 2, 15), b"4T", b"04"),
    ),
)
def test_m369_exterior_period_calculate_review_export_e2e(
    m369_objects: SecureObjectRepository,
    tmp_path: Path,
    period_token: str,
    operation_date: date,
    issued_at: date,
    expected_envelope_period: bytes,
    expected_detail_period: bytes,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """Exterior quarters retain their token and render the envelope and detail grammars."""
    wu_repo = WorkUnitCatalogueRepository(objects=m369_objects)
    cr_repo = CalculationRevisionCatalogueRepository(objects=m369_objects)
    tx_repo = TransactionCatalogueRepository(bucket_id=_M369_BUCKET, objects=m369_objects)
    invoice_repo = InvoiceCatalogueRepository(bucket_id=_M369_BUCKET, objects=m369_objects)
    invoice_repo.save(
        build_invoice_catalogue(
            (
                _m369_invoice(
                    invoice_number=f"OSS-EXT-{period_token}",
                    issued_at=issued_at,
                    operation_date=operation_date,
                    counterparty_name="DE Exterior Consumer",
                    counterparty_tax_id=f"DE{period_token[-2]}23456789",
                    counterparty_country="DE",
                    transaction_kind=TransactionKind("external_scheme_services"),
                    base_amount=Decimal("100.00"),
                    iva_amount=Decimal("19.00"),
                    regime=OssIossRegime("external_scheme"),
                ),
            ),
        ),
        operation=operation,
    )
    period = Period.from_year_and_code(_M369_YEAR, period_token)
    work_unit = create_work_unit(
        bucket_id=_M369_BUCKET,
        modelo="369",
        filing_year=_M369_YEAR,
        period=period,
        revision_id="esquema-exterior",
        ports=WorkLifecyclePorts(
            work_unit_repository=wu_repo, bucket_event_repository=BucketEventHistoryRepository(objects=m369_objects)
        ),
        clock=T0,
        operation=operation,
    )
    with calculation_ports_for_test(
        bucket_id=_M369_BUCKET,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=BucketEventHistoryRepository(objects=m369_objects),
        transaction_repository=tx_repo,
        invoice_repository=invoice_repo,
    ) as _calculation_ports_311:
        result = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            ports=_calculation_ports_311,
            # Calculated as the operator's executor does: the caller's own entries, if any, are recorded as theirs.
            record_operator_layer=True,
            # The no-activity flag is consumed arithmetically by the current
            # formula; the declarant's text fields remain on the string channel.
            binding_values={
                "modelo-369-exterior-fichero.2-ejercicio-y-periodo-declaracion-sin-actividad": Decimal("0"),
            },
            enum_binding_values={
                key: value
                for key, value in _EXTERIOR_DECLARANT_BINDINGS.items()
                if key != "modelo-369-exterior-fichero.2-ejercicio-y-periodo-declaracion-sin-actividad"
            },
            clock=T1,
        )
    _assert_exterior_revision(result, work_unit, cr_repo, period_token, operation)

    with bundled_indexed_authority().operation() as operation:
        report = verify_modelo_revision_with_preconditions(
            result.revision.calculation_revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            verification_repositories=build_test_verification_repository_bundle(),
            actor="m369-exterior-reviewer",
            workflow_profile=workflow_profile(),
            clock=T1,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        ).report
    assert report.granted_verificado_completo is True, [
        (finding.message_locale_key, finding.message_facts) for finding in report.findings
    ]

    output_path = tmp_path / f"modelo-369-{period_token}.txt"
    with bundled_indexed_authority().operation() as operation:
        receipt = export_modelo_revision(
            ModeloExportCommand(
                calculation_revision_id=result.revision.calculation_revision_id,
                output_path=output_path,
                actor="m369-exterior-exporter",
            ),
            workflow_profile=workflow_profile(),
            export_ports=modelo_export_ports_for_test(
                bucket_id=_M369_BUCKET,
                secure_objects=m369_objects,
                work_unit=wu_repo,
                calculation=cr_repo,
            ),
            operation=operation,
        )
    assert receipt.period.registry_token == period_token
    # This envelope carries the declarant NIF, not a software/developer identity.
    assert receipt.software_identity_grade is None
    wire = output_path.read_bytes()
    # DR369 v1.1, T3690 general structure: positions 11-12 and the
    # corresponding closer carry 1T..4T. T36901 positions 218-219 instead
    # carry the numeric quarter 1..4, padded to two bytes.
    assert wire[10:12] == expected_envelope_period
    assert wire.endswith(b"</T36902026" + expected_envelope_period + b"0000>")
    assert period_token.encode("ascii") not in wire
    layout = (
        published_authority_operation()
        .snapshot("369", filing_year=_M369_YEAR, period=period_token, revision_id="esquema-exterior")
        .revision.export_layouts[0]
    )
    parsed = parse_export_payload(layout, wire)
    detail = tuple(field for field in parsed.fields if field.record_id == "modelo-369-exterior-t36901")

    _assert_exterior_detail(detail, period_token, expected_detail_period)
    _assert_exterior_correction_pages(layout, parsed, wire)


def test_m369_exterior_quarter_with_a_rate_change_files_one_row_per_rate(
    m369_objects: SecureObjectRepository,
    tmp_path: Path,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """Two rows of one country and code differ only by percentage, from calculation to bytes."""
    change = rate_change_inside_a_quarter(operation)
    amounts = (
        (change.last_day_before, change.pct_before, Decimal("100.00")),
        (change.first_day_after, change.pct_after, Decimal("200.00")),
    )
    wu_repo = WorkUnitCatalogueRepository(objects=m369_objects)
    cr_repo = CalculationRevisionCatalogueRepository(objects=m369_objects)
    tx_repo = TransactionCatalogueRepository(bucket_id=_M369_BUCKET, objects=m369_objects)
    invoice_repo = InvoiceCatalogueRepository(bucket_id=_M369_BUCKET, objects=m369_objects)
    invoice_repo.save(
        build_invoice_catalogue(
            tuple(
                _m369_invoice(
                    invoice_number=f"OSS-EXT-CHANGE-{index}",
                    issued_at=supply_date,
                    operation_date=supply_date,
                    counterparty_name="Synthetic Exterior Consumer",
                    counterparty_tax_id=f"{change.member_state.upper()}1234567{index}",
                    counterparty_country=change.member_state.upper(),
                    transaction_kind=TransactionKind("external_scheme_services"),
                    base_amount=base,
                    iva_amount=base * pct / Decimal("100"),
                    regime=OssIossRegime("external_scheme"),
                )
                for index, (supply_date, pct, base) in enumerate(amounts)
            ),
        ),
        operation=operation,
    )
    work_unit = create_work_unit(
        bucket_id=_M369_BUCKET,
        modelo="369",
        filing_year=change.period.filing_year,
        period=change.period,
        revision_id="esquema-exterior",
        ports=WorkLifecyclePorts(
            work_unit_repository=wu_repo, bucket_event_repository=BucketEventHistoryRepository(objects=m369_objects)
        ),
        clock=T0,
        operation=operation,
    )
    with calculation_ports_for_test(
        bucket_id=_M369_BUCKET,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=BucketEventHistoryRepository(objects=m369_objects),
        transaction_repository=tx_repo,
        invoice_repository=invoice_repo,
    ) as calculation_ports:
        result = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            ports=calculation_ports,
            # Calculated as the operator's executor does: the caller's own entries, if any, are recorded as theirs.
            record_operator_layer=True,
            binding_values={
                "modelo-369-exterior-fichero.2-ejercicio-y-periodo-declaracion-sin-actividad": Decimal("0"),
            },
            enum_binding_values={
                key: value
                for key, value in _EXTERIOR_DECLARANT_BINDINGS.items()
                if key != "modelo-369-exterior-fichero.2-ejercicio-y-periodo-declaracion-sin-actividad"
            },
            clock=T1,
        )

    prefix = "modelo-369-exterior-fichero.3-prestaciones-de-servicios-"
    values = result.revision.binding_overrides
    persisted = {
        Decimal(values[f"{prefix}tipo-de-iva-{row}"]): (
            Decimal(values[f"{prefix}base-imponible-{row}"]),
            Decimal(values[f"{prefix}cuota-iva-{row}"]),
        )
        for row in (1, 2)
    }
    assert persisted == {pct: (base, base * pct / Decimal("100")) for _, pct, base in amounts}
    assert result.revision.source_issues == ()

    with bundled_indexed_authority().operation() as verification_operation:
        report = verify_modelo_revision_with_preconditions(
            result.revision.calculation_revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            verification_repositories=build_test_verification_repository_bundle(),
            actor="m369-exterior-reviewer",
            workflow_profile=workflow_profile(),
            clock=T1,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=verification_operation,
        ).report
    assert report.granted_verificado_completo is True, [
        (finding.message_locale_key, finding.message_facts) for finding in report.findings
    ]

    output_path = tmp_path / "modelo-369-rate-change.txt"
    with bundled_indexed_authority().operation() as export_operation:
        export_modelo_revision(
            ModeloExportCommand(
                calculation_revision_id=result.revision.calculation_revision_id,
                output_path=output_path,
                actor="m369-exterior-exporter",
            ),
            workflow_profile=workflow_profile(),
            export_ports=modelo_export_ports_for_test(
                bucket_id=_M369_BUCKET,
                secure_objects=m369_objects,
                work_unit=wu_repo,
                calculation=cr_repo,
            ),
            operation=export_operation,
        )
    layout = (
        published_authority_operation()
        .snapshot(
            "369",
            filing_year=change.period.filing_year,
            period=change.period.registry_token,
            revision_id="esquema-exterior",
        )
        .revision.export_layouts[0]
    )
    parsed = {field.binding_id: field.value for field in parse_export_payload(layout, output_path.read_bytes()).fields}
    assert {
        (
            parsed[f"{prefix}codigo-de-pais-em-de-consumo-{row}"],
            parsed[f"{prefix}tipo-iva-{row}"],
            parsed[f"{prefix}tipo-de-iva-{row}"],
        )
        for row in (1, 2)
    } == {(change.member_state.upper(), "S", pct) for _, pct, _ in amounts}


def _exterior_row_for_rate_kind(rate_kind: IvaRateKind) -> OssIossLedgerObservation:
    return OssIossLedgerObservation.model_validate(
        {
            "ledger_id": f"unsupported-{rate_kind.value}",
            "transaction_date": date(2026, 2, 15),
            "regime": OssIossRegime("external_scheme"),
            "destination_member_state": "de",
            "rate_kind": rate_kind,
            "invoice_direction": InvoiceKind.ISSUED,
            "transaction_kind": TransactionKind("external_scheme_services"),
            "base_amount": Decimal("100"),
            "iva_amount": Decimal("0"),
        }
    )


def test_m369_exterior_refuses_rate_kind_outside_official_standard_reduced_vocabulary() -> None:
    """Exterior never guesses an R/S wire token for an unsupported classification."""
    with pytest.raises(AggregationValidationError) as exc_info, bundled_indexed_authority().operation() as operation:
        oss_ioss_module.detail_binding_values(
            dormant_resolver_live_revision("369", "esquema-exterior"),
            (_exterior_row_for_rate_kind(IvaRateKind("zero")),),
            operation=operation,
        )

    assert exc_info.value.translated_message == "aggregation.oss_ioss.errors.detail_rate_kind_unsupported"
    assert exc_info.value.context is not None
    assert exc_info.value.context["rate_kind"] == "zero"


def test_m369_exterior_refuses_a_rate_tier_the_destination_state_never_had() -> None:
    """Germany has no super-reduced tier at any date, so the row is refused, not an uncaught lookup failure."""
    with pytest.raises(AggregationValidationError) as exc_info, bundled_indexed_authority().operation() as operation:
        oss_ioss_module.detail_binding_values(
            dormant_resolver_live_revision("369", "esquema-exterior"),
            (_exterior_row_for_rate_kind(IvaRateKind("super_reduced")),),
            operation=operation,
        )

    assert exc_info.value.translated_message == "aggregation.oss_ioss.errors.rate_tier_absent"
    assert exc_info.value.context is not None
    assert exc_info.value.context["rate_kind"] == "super_reduced"
    assert exc_info.value.context["destination_member_state"] == "de"


def test_m369_live_path_folds_oss_invoices_not_no_live_source_advisory(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """Live M369 calculate and verification use the injected store."""
    with (
        isolated_runtime_profile(tmp_path=tmp_path / "ambient", bucket_id=_M369_BUCKET) as runtime,
        isolated_injected_secure_object_repository(
            tmp_path=tmp_path / "injected",
            bucket_id=_M369_BUCKET,
            database_name="m369-injected.db",
        ) as injected_objects,
    ):
        seed_ready_profile(runtime.repository, bucket_id=_M369_BUCKET, extra_facts=_OSS_ENROLMENT)
        wu_repo = WorkUnitCatalogueRepository(objects=runtime.repository)
        cr_repo = CalculationRevisionCatalogueRepository(objects=runtime.repository)
        tx_repo = TransactionCatalogueRepository(bucket_id=_M369_BUCKET, objects=runtime.repository)
        ambient_invoice_repo = InvoiceCatalogueRepository(objects=runtime.repository)
        invoice_repo = InvoiceCatalogueRepository(bucket_id=_M369_BUCKET, objects=injected_objects)
        invoice_repo.save(
            build_invoice_catalogue(
                (
                    _m369_invoice(
                        invoice_number="OSS-DE-SERV-001",
                        issued_at=date(2026, 2, 15),
                        counterparty_name="DE Consumer",
                        counterparty_tax_id="DE123456789",
                        counterparty_country="DE",
                        transaction_kind=TransactionKind("oss_union_services"),
                        base_amount=Decimal("100.00"),
                        iva_amount=Decimal("19.00"),
                    ),
                    _m369_invoice(
                        invoice_number="OSS-FR-SERV-001",
                        issued_at=date(2026, 2, 16),
                        counterparty_name="FR Consumer",
                        counterparty_tax_id="FR12345678901",
                        counterparty_country="FR",
                        transaction_kind=TransactionKind("oss_union_services"),
                        base_amount=Decimal("200.00"),
                        iva_amount=Decimal("40.00"),
                    ),
                ),
            ),
            operation=operation,
        )
        assert ambient_invoice_repo.exists() is False

        work_unit = create_work_unit(
            bucket_id=_M369_BUCKET,
            modelo="369",
            filing_year=_M369_YEAR,
            period=Period.from_year_and_code(_M369_YEAR, "1T"),
            revision_id=_M369_REVISION,
            ports=WorkLifecyclePorts(
                work_unit_repository=wu_repo,
                bucket_event_repository=BucketEventHistoryRepository(objects=runtime.repository),
            ),
            clock=T0,
            operation=operation,
        )
        with calculation_ports_for_test(
            bucket_id=_M369_BUCKET,
            work_unit_repository=wu_repo,
            calculation_repository=cr_repo,
            bucket_event_repository=BucketEventHistoryRepository(objects=runtime.repository),
            transaction_repository=tx_repo,
            invoice_repository=invoice_repo,
        ) as _calculation_ports_488:
            result = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
                work_unit.work_unit_id,
                ports=_calculation_ports_488,
                # Calculated as the operator's executor does: the caller's own entries, if any, are recorded as theirs.
                record_operator_layer=True,
                clock=T1,
            )

        assert isinstance(result, BucketAggregationCalculationResult)
        casilla_values = result.revision.casilla_values
        component_cuotas = (
            Decimal(casilla_values[_M369_DE_SERVICES_BINDING_CASILLA]),
            Decimal(casilla_values[_M369_FR_SERVICES_BINDING_CASILLA]),
        )
        assert component_cuotas == (Decimal("19.00"), Decimal("40.00"))
        assert Decimal(casilla_values[_M369_CUOTA_TOTAL_CASILLA]) == sum(component_cuotas, Decimal("0"))
        assert not any(
            diag.source_kind == "ledger_oss_aggregation" and diag.reason == "oss_no_live_source"
            for diag in result.source_diagnostics
        )
        assert not any(
            diag.source_kind == "ledger_oss_aggregation" and diag.reason == "unhandled_binding_source"
            for diag in result.source_diagnostics
        )

        # Verification compares the draft's pinned invoices, so it reads the store calculation read.
        verification_repositories = build_test_verification_repository_bundle()
        membership_ports = verification_repositories.ledger_membership_ports
        verification_repositories = replace(
            verification_repositories,
            ledger_membership_ports=replace(
                membership_ports,
                invoice_catalogue_read_ports=replace(
                    membership_ports.invoice_catalogue_read_ports,
                    invoice_reader=invoice_repo,
                ),
            ),
        )
        with bundled_indexed_authority().operation() as operation:
            report = verify_modelo_revision_with_preconditions(
                result.revision.calculation_revision_id,
                certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                verification_repositories=verification_repositories,
                actor="m369-live-operator",
                workflow_profile=workflow_profile(),
                clock=T1,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=operation,
            ).report
        assert ambient_invoice_repo.exists() is False
        assert any(
            ref.resolved_binding_source is BindingSourceKind.LEDGER_OSS_AGGREGATION
            for ref in result.revision.source_provenance
        ), result.revision.source_provenance
        assert result.revision.source_issues == ()
        assert report.granted_verificado_completo is True, report.findings
        assert wu_repo.load().work_units[work_unit.work_unit_id].current_calculation_revision_id == (
            result.revision.calculation_revision_id
        )


def test_m369_oss_projection_follows_the_devengo_date_and_discloses_the_proxy(
    m369_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """OSS period attribution is the art. 75 devengo date, and says which one it used.

    Two invoices, both issued in Q2 2026. One records a Q1 operation date, so
    it devengo'd in Q1 and belongs on Q1's Modelo 369; the other records none,
    so its Q2 placement is a substitution the operator is told about. Asserting
    both directions matters: a change that moved every invoice one quarter
    earlier, or an advisory that fired on every invoice, would each satisfy one
    half alone.
    """
    revision = dormant_resolver_live_revision("369", _M369_REVISION)
    invoice_repo = InvoiceCatalogueRepository(objects=m369_objects)
    invoice_repo.save(
        build_invoice_catalogue(
            (
                _m369_invoice(
                    invoice_number="OSS-DE-Q1-OPERATION",
                    issued_at=date(2026, 4, 10),
                    counterparty_name="DE Consumer",
                    counterparty_tax_id="DE123456789",
                    counterparty_country="DE",
                    transaction_kind=TransactionKind("oss_union_services"),
                    base_amount=Decimal("100.00"),
                    iva_amount=Decimal("19.00"),
                    operation_date=date(2026, 3, 28),
                ),
                _m369_invoice(
                    invoice_number="OSS-FR-NO-OPERATION-DATE",
                    issued_at=date(2026, 4, 12),
                    counterparty_name="FR Consumer",
                    counterparty_tax_id="FR12345678901",
                    counterparty_country="FR",
                    transaction_kind=TransactionKind("oss_union_services"),
                    base_amount=Decimal("200.00"),
                    iva_amount=Decimal("40.00"),
                ),
            ),
        ),
        operation=authority_operation,
    )

    def _resolve(code: str) -> Any:
        with bundled_indexed_authority().operation() as operation:
            return OssIossLedgerSourceResolver(
                ports=InvoiceCatalogueReadPorts(
                    invoice_reader=InvoiceCatalogueReadAdapter(repository=invoice_repo),
                    transaction_reader=_EmptyTransactionCatalogueReader(),
                ),
            ).resolve(
                CalculationSourceContext(
                    bucket_id=_M369_BUCKET,
                    modelo="369",
                    filing_year=_M369_YEAR,
                    period=Period.from_year_and_code(_M369_YEAR, code),
                    revision=revision,
                    operation=operation,
                ),
            )

    q1 = _resolve("1T")
    q2 = _resolve("2T")

    # The declared-date invoice devengo'd in Q1 and carries no proxy advisory.
    assert Decimal(q1.binding_values[_M369_DE_SERVICES_BINDING]) == Decimal("19.00")
    assert Decimal(q1.binding_values[_M369_FR_SERVICES_BINDING]) == Decimal("0")
    assert [diag.reason for diag in q1.diagnostics] == []

    # The undated one landed in Q2 on its issue date, disclosed as a substitution.
    assert Decimal(q2.binding_values[_M369_FR_SERVICES_BINDING]) == Decimal("40.00")
    assert Decimal(q2.binding_values[_M369_DE_SERVICES_BINDING]) == Decimal("0")
    proxy = [diag for diag in q2.diagnostics if diag.reason == "devengo_date_proxy_attribution"]
    assert len(proxy) == 1
    assert "OSS-FR-NO-OPERATION-DATE" in proxy[0].message
    assert "OSS-DE-Q1-OPERATION" not in proxy[0].message


def test_m369_unresolved_oss_source_refuses_verification_and_export(
    m369_objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """No live OSS source cannot turn a zero Modelo 369 draft into a filing artefact."""
    wu_repo = WorkUnitCatalogueRepository(objects=m369_objects)
    cr_repo = CalculationRevisionCatalogueRepository(objects=m369_objects)
    tx_repo = TransactionCatalogueRepository(bucket_id=_M369_BUCKET, objects=m369_objects)
    invoice_repo = InvoiceCatalogueRepository(objects=m369_objects)
    work_unit = create_work_unit(
        bucket_id=_M369_BUCKET,
        modelo="369",
        filing_year=_M369_YEAR,
        period=Period.from_year_and_code(_M369_YEAR, "1T"),
        revision_id=_M369_REVISION,
        ports=WorkLifecyclePorts(
            work_unit_repository=wu_repo, bucket_event_repository=BucketEventHistoryRepository(objects=m369_objects)
        ),
        clock=T0,
        operation=operation,
    )
    with calculation_ports_for_test(
        bucket_id=_M369_BUCKET,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=BucketEventHistoryRepository(objects=m369_objects),
        transaction_repository=tx_repo,
        invoice_repository=invoice_repo,
    ) as _calculation_ports_638:
        result = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            ports=_calculation_ports_638,
            # Calculated as the operator's executor does: the caller's own entries, if any, are recorded as theirs.
            record_operator_layer=True,
            clock=T1,
        )

    assert any(
        diagnostic.source_kind == "ledger_oss_aggregation" and diagnostic.reason == "oss_no_live_source"
        for diagnostic in result.source_diagnostics
    ), result.source_diagnostics
    assert result.revision.source_provenance == (), "unresolved OSS source must persist no resolved-source trace"

    with bundled_indexed_authority().operation() as operation:
        report = verify_modelo_revision_with_preconditions(
            result.revision.calculation_revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            verification_repositories=build_test_verification_repository_bundle(),
            actor="m369-unresolved-operator",
            workflow_profile=workflow_profile(),
            clock=T1,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        ).report

    assert report.granted_verificado_completo is False
    finding = next(
        (
            candidate
            for candidate in report.findings
            if candidate.kind.value == "blocking_rule"
            and candidate.message_locale_key == "application.modelo.findings.oss_evidence_missing"
        ),
        None,
    )
    assert finding is not None, report.findings
    assert finding.severity.value == "blocking"
    assert finding.legal_refs
    assert finding.source_refs
    persisted = cr_repo.load(operation=operation).get(result.revision.calculation_revision_id)
    assert persisted is not None
    assert persisted.state is CalculationRevisionState.BORRADOR
    output_path = tmp_path / "modelo-369.txt"
    with pytest.raises(CalculationRevisionStateError), bundled_indexed_authority().operation() as operation:
        export_modelo_revision(
            ModeloExportCommand(
                calculation_revision_id=result.revision.calculation_revision_id,
                output_path=output_path,
                actor="m369-unresolved-operator",
            ),
            workflow_profile=workflow_profile(),
            export_ports=modelo_export_ports_for_test(
                bucket_id=_M369_BUCKET,
                secure_objects=m369_objects,
                work_unit=wu_repo,
                calculation=cr_repo,
            ),
            operation=operation,
        )
    assert not output_path.exists()
    assert not (tmp_path / "modelo-369.txt.tmp").exists()


def test_m369_unrouted_observation_refuses_verification_and_export(
    m369_objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """A persisted positive OSS line outside the registry shape cannot be verified or exported."""
    wu_repo = WorkUnitCatalogueRepository(objects=m369_objects)
    cr_repo = CalculationRevisionCatalogueRepository(objects=m369_objects)
    tx_repo = TransactionCatalogueRepository(bucket_id=_M369_BUCKET, objects=m369_objects)
    invoice_repo = InvoiceCatalogueRepository(objects=m369_objects)
    invoice_repo.save(
        build_invoice_catalogue(
            (
                _m369_invoice(
                    invoice_number="OSS-FR-GOODS-UNROUTED-001",
                    issued_at=date(2026, 2, 17),
                    counterparty_name="FR Consumer Goods",
                    counterparty_tax_id="FR98765432109",
                    counterparty_country="FR",
                    transaction_kind=TransactionKind("oss_union_goods_distance_sale"),
                    base_amount=Decimal("200.00"),
                    iva_amount=Decimal("40.00"),
                ),
            ),
        ),
        operation=operation,
    )
    work_unit = create_work_unit(
        bucket_id=_M369_BUCKET,
        modelo="369",
        filing_year=_M369_YEAR,
        period=Period.from_year_and_code(_M369_YEAR, "1T"),
        revision_id=_M369_REVISION,
        ports=WorkLifecyclePorts(
            work_unit_repository=wu_repo, bucket_event_repository=BucketEventHistoryRepository(objects=m369_objects)
        ),
        clock=T0,
        operation=operation,
    )
    with calculation_ports_for_test(
        bucket_id=_M369_BUCKET,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=BucketEventHistoryRepository(objects=m369_objects),
        transaction_repository=tx_repo,
        invoice_repository=invoice_repo,
    ) as _calculation_ports_744:
        result = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            ports=_calculation_ports_744,
            # Calculated as the operator's executor does: the caller's own entries, if any, are recorded as theirs.
            record_operator_layer=True,
            clock=T1,
        )

    assert any(
        diagnostic.source_kind == "ledger_oss_aggregation" and diagnostic.reason == "unrouted_observation"
        for diagnostic in result.source_diagnostics
    ), result.source_diagnostics
    assert any(
        issue.binding_source is BindingSourceKind.LEDGER_OSS_AGGREGATION and issue.reason == "unrouted_observation"
        for issue in result.revision.source_issues
    ), result.revision.source_issues
    assert any(ref.contributor_source_kind == "ledger_oss_aggregation" for ref in result.revision.source_provenance), (
        result.revision.source_provenance
    )

    retired_keyword: dict[str, Any] = {"source_provenance": result.revision.source_provenance}
    with (
        pytest.raises(TypeError, match="source_provenance"),
        calculation_ports_for_test(
            bucket_id=_M369_BUCKET,
            work_unit_repository=wu_repo,
            calculation_repository=cr_repo,
            bucket_event_repository=BucketEventHistoryRepository(objects=m369_objects),
            transaction_repository=tx_repo,
            invoice_repository=invoice_repo,
        ) as _calculation_ports_772,
    ):
        calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            ports=_calculation_ports_772,
            **retired_keyword,
        )
    assert cr_repo.load(operation=operation).get(result.revision.calculation_revision_id) == result.revision
    assert (
        wu_repo.load().work_units[work_unit.work_unit_id].current_calculation_revision_id
        == result.revision.calculation_revision_id
    )

    with bundled_indexed_authority().operation() as operation:
        report = verify_modelo_revision_with_preconditions(
            result.revision.calculation_revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            verification_repositories=build_test_verification_repository_bundle(),
            actor="m369-unrouted-operator",
            workflow_profile=workflow_profile(),
            clock=T1,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        ).report

    assert report.granted_verificado_completo is False
    finding = next(
        (
            candidate
            for candidate in report.findings
            if candidate.kind.value == "blocking_rule"
            and candidate.message_locale_key == "application.modelo.findings.oss_source_unrouted"
        ),
        None,
    )
    assert finding is not None, report.findings
    assert finding.severity.value == "blocking"
    assert finding.legal_refs
    assert finding.source_refs
    source_ref = next(issue.source_ref for issue in result.revision.source_issues if issue.source_ref is not None)
    assert source_ref in str(finding.message_facts["source_ref_ids"]).split("|")
    persisted = cr_repo.load(operation=operation).get(result.revision.calculation_revision_id)
    assert persisted is not None
    assert persisted.state is CalculationRevisionState.BORRADOR
    output_path = tmp_path / "modelo-369-unrouted.txt"
    with pytest.raises(CalculationRevisionStateError), bundled_indexed_authority().operation() as operation:
        export_modelo_revision(
            ModeloExportCommand(
                calculation_revision_id=result.revision.calculation_revision_id,
                output_path=output_path,
                actor="m369-unrouted-operator",
            ),
            workflow_profile=workflow_profile(),
            export_ports=modelo_export_ports_for_test(
                bucket_id=_M369_BUCKET,
                secure_objects=m369_objects,
                work_unit=wu_repo,
                calculation=cr_repo,
            ),
            operation=operation,
        )
    assert not output_path.exists()
    assert not (tmp_path / "modelo-369-unrouted.txt.tmp").exists()


def test_m369_zero_valued_oss_invoice_remains_verifiable(
    m369_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    """A real all-zero OSS invoice is source evidence, not an unrouted under-declaration."""
    wu_repo = WorkUnitCatalogueRepository(objects=m369_objects)
    cr_repo = CalculationRevisionCatalogueRepository(objects=m369_objects)
    tx_repo = TransactionCatalogueRepository(bucket_id=_M369_BUCKET, objects=m369_objects)
    invoice_repo = InvoiceCatalogueRepository(objects=m369_objects)
    invoice_repo.save(
        build_invoice_catalogue(
            (
                _m369_invoice(
                    invoice_number="OSS-FR-GOODS-ZERO-001",
                    issued_at=date(2026, 2, 18),
                    counterparty_name="FR Zero Consumer Goods",
                    counterparty_tax_id="FR00000000000",
                    counterparty_country="FR",
                    transaction_kind=TransactionKind("oss_union_goods_distance_sale"),
                    base_amount=Decimal("0.00"),
                    iva_amount=Decimal("0.00"),
                ),
            ),
        ),
        operation=operation,
    )
    work_unit = create_work_unit(
        bucket_id=_M369_BUCKET,
        modelo="369",
        filing_year=_M369_YEAR,
        period=Period.from_year_and_code(_M369_YEAR, "1T"),
        revision_id=_M369_REVISION,
        ports=WorkLifecyclePorts(
            work_unit_repository=wu_repo, bucket_event_repository=BucketEventHistoryRepository(objects=m369_objects)
        ),
        clock=T0,
        operation=operation,
    )
    with calculation_ports_for_test(
        bucket_id=_M369_BUCKET,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=BucketEventHistoryRepository(objects=m369_objects),
        transaction_repository=tx_repo,
        invoice_repository=invoice_repo,
    ) as _calculation_ports_878:
        result = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            ports=_calculation_ports_878,
            # Calculated as the operator's executor does: the caller's own entries, if any, are recorded as theirs.
            record_operator_layer=True,
            clock=T1,
        )

    assert not any(
        diagnostic.source_kind == "ledger_oss_aggregation" and diagnostic.reason == "unrouted_observation"
        for diagnostic in result.source_diagnostics
    ), result.source_diagnostics
    assert result.revision.source_issues == ()
    assert any(ref.contributor_source_kind == "ledger_oss_aggregation" for ref in result.revision.source_provenance), (
        result.revision.source_provenance
    )
    with bundled_indexed_authority().operation() as operation:
        report = verify_modelo_revision_with_preconditions(
            result.revision.calculation_revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            verification_repositories=build_test_verification_repository_bundle(),
            actor="m369-zero-operator",
            workflow_profile=workflow_profile(),
            clock=T1,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        ).report
    assert report.granted_verificado_completo is True, report.findings
    assert wu_repo.load().work_units[work_unit.work_unit_id].current_calculation_revision_id == (
        result.revision.calculation_revision_id
    )


# ---------------------------------------------------------------------------
