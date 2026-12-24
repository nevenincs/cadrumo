"""Registered invoice creation keeps its private input and canonical write contract."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Never, cast
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ValidationError

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import AccessAction, Availability

from ....core.i18n.render import tr
from ....core.operations import (
    OperationEffect,
    OperationFrontendProjection,
    OperationTerminalCondition,
    profile_operation_subject,
)
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.authority_lease_support import private_authority_lease
from ....domain.currency.service import OPERATOR_DECLARED_RATE_SOURCE
from ....domain.invoices.business_premises import BusinessPremisesLease, SituacionInmueble
from ....domain.invoices.figures import FigureFindingCode, figure_finding_words_key
from ....domain.iva.schema import InvoiceKind, IvaCategory
from ...operations import profile_guard
from ...operations.access_resolution import OperationAccessContext, resolve_operation_access
from ...operations.models import OperationIdentity, OperationRequest, OperationTerminalReceipt
from ...operations.owner import OperationExecutorContext
from ...operations.public_scalar import PublicDecimal
from ...operations.refusal_evidence import OperationRefusalEvidence
from ...operations.registry import OperationRegistry
from ...user_profile.access_errors import ProfileAccessRefusedError
from .. import catalogue_add_operation as add_operation
from ..catalogue_add_contracts import (
    INVOICE_ADD_OPERATION_DEFINITION_ID,
    INVOICE_ADD_VALIDATION_REFUSAL_CODE,
    InvoiceAddBusinessPremisesLease,
    InvoiceAddExecutionResult,
    InvoiceAddLine,
    InvoiceAddRequest,
    project_invoice_add_result,
)
from ..catalogue_add_operation import (
    InvoiceAddExecutor,
    build_invoice_add_definition,
    build_invoice_add_registration,
)
from ..catalogue_creation_ports import CatalogueCreationPorts
from ..tests.catalogue_creation_fakes import in_memory_catalogue_creation_ports
from .figures_preview_support import preview_line

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")


def _request(**overrides: object) -> InvoiceAddRequest:
    values: dict[str, object] = {
        "profile_id": _PROFILE,
        "kind": InvoiceKind.RECEIVED,
        "counterparty_name": "Synthetic supplier",
        "counterparty_tax_id": "B00010157",
        "counterparty_country": "ES",
        "invoice_number": "ADD-2026-001",
        "issued_at": date(2026, 4, 15),
        "taxable_base": PublicDecimal(decimal="100.00"),
        "iva_rate": PublicDecimal(decimal="21"),
        "currency": "EUR",
        "iva_category": "domestic_general",
    }
    values.update(overrides)
    return InvoiceAddRequest.model_validate(values)


@pytest.mark.parametrize("currency", ["eur", "EURO", "€", "EU", ""])
def test_the_request_refuses_a_currency_that_is_not_an_iso_4217_code(currency: str) -> None:
    with pytest.raises(ValidationError):
        _request(currency=currency)


def test_the_request_admits_an_iso_4217_code() -> None:
    assert _request(currency="USD").currency == "USD"


def test_request_json_roundtrip_keeps_decimal_meaning_and_refuses_incomplete_line_modes() -> None:
    request = _request(retention_amount=PublicDecimal(decimal="0.00"))

    assert InvoiceAddRequest.model_validate_json(request.model_dump_json()) == request
    assert request.retention_amount == PublicDecimal(decimal="0.00")

    with pytest.raises(ValidationError):
        _request(taxable_base=None, iva_rate=None)

    line = InvoiceAddLine(
        description="Service",
        quantity=PublicDecimal(decimal="1"),
        unit_price=PublicDecimal(decimal="100.00"),
        subtotal=PublicDecimal(decimal="100.00"),
        iva_rate="RATE_21",
        iva_amount=PublicDecimal(decimal="21.00"),
    )
    with pytest.raises(ValidationError):
        _request(lines=(line,))


@pytest.mark.parametrize(
    "overrides",
    (
        pytest.param(
            {
                "taxable_base": None,
                "iva_rate": None,
                "lines": (
                    InvoiceAddLine(
                        description="Service",
                        quantity=PublicDecimal(decimal="1"),
                        unit_price=PublicDecimal(decimal="100.00"),
                        subtotal=PublicDecimal(decimal="100.00"),
                        iva_rate="UNDECLARED_RATE",
                        iva_amount=PublicDecimal(decimal="21.00"),
                    ),
                ),
            },
            id="line-rate",
        ),
        pytest.param(
            {
                "taxable_base": None,
                "iva_rate": None,
                "lines": (
                    InvoiceAddLine(
                        description="Service",
                        quantity=PublicDecimal(decimal="1"),
                        unit_price=PublicDecimal(decimal="100.00"),
                        subtotal=PublicDecimal(decimal="100.00"),
                        iva_rate="RATE_21",
                        iva_amount=PublicDecimal(decimal="21.00"),
                        oss_rate_kind="UNDECLARED_KIND",
                    ),
                ),
            },
            id="line-oss-rate-kind",
        ),
        pytest.param({"iva_category": "UNDECLARED_CATEGORY"}, id="iva-category"),
        pytest.param({"invoice_class": "UNDECLARED_CLASS"}, id="invoice-class"),
        pytest.param({"invoice_class": "ordinaria"}, id="invoice-class-not-spelled-as-its-token"),
    ),
)
def test_undeclared_registry_tokens_are_validation_refusals(overrides: dict[str, object], monkeypatch) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(add_operation, "require_active_bucket_id", lambda: str(_PROFILE))
    ports = in_memory_catalogue_creation_ports()

    def factory(*, bucket_id: str, operation: PinnedAuthorityOperation) -> CatalogueCreationPorts:
        assert bucket_id == str(_PROFILE)
        return ports

    with private_authority_lease() as authority_operation:
        context = _Context(authority_operation)
        request = OperationRequest[InvoiceAddRequest](
            definition_id=INVOICE_ADD_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(_PROFILE)),
            payload=_request(**overrides),
        )
        result = asyncio.run(InvoiceAddExecutor(factory).execute(request, context))

    assert isinstance(result, OperationRefusalEvidence)
    assert result.refusal_code == INVOICE_ADD_VALIDATION_REFUSAL_CODE
    assert context.events.effects == []
    assert context.operands.value is not None
    assert context.operands.value.result.outcome == "validation_error"
    assert context.operands.value.result.validation_code == "invalid_invoice"
    assert len(ports.invoice_repository.load()) == 0


_CORRECTION: dict[str, object] = {
    "invoice_class": "RECTIFICATIVA",
    "series": "R",
    "rectifies_invoice_number": "F-1",
    "rectification_method": "diferencia",
    "rectification_cause": "otra_modificacion",
    "rectification_direction": "minoracion",
}


@pytest.mark.parametrize(
    ("overrides", "field", "stated"),
    (
        ({"invoice_class": "FACTURA"}, "invoice_class", "ORDINARIA, SIMPLIFICADA, RECTIFICATIVA"),
        (_CORRECTION | {"rectification_method": "wrong"}, "rectification_method", "diferencia, sustitucion"),
        (_CORRECTION | {"rectification_cause": "wrong"}, "rectification_cause", "error_fundado_de_derecho"),
        (_CORRECTION | {"rectification_direction": "wrong"}, "rectification_direction", "minoracion, aumento"),
    ),
)
def test_a_refused_classification_value_names_its_field_and_the_accepted_values(
    overrides: dict[str, object], field: str, stated: str, monkeypatch
) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(add_operation, "require_active_bucket_id", lambda: str(_PROFILE))
    ports = in_memory_catalogue_creation_ports()

    with private_authority_lease() as authority_operation:
        context = _Context(authority_operation)
        request = OperationRequest[InvoiceAddRequest](
            definition_id=INVOICE_ADD_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(_PROFILE)),
            payload=_request(**overrides),
        )
        refused = asyncio.run(InvoiceAddExecutor(lambda **_binding: ports).execute(request, context))

    assert isinstance(refused, OperationRefusalEvidence)
    assert context.operands.value is not None
    result = context.operands.value.result
    assert result.refusal_fields == (field,)
    assert result.refusal_words is not None and stated in result.refusal_words
    assert len(ports.invoice_repository.load()) == 0


def test_an_invoice_older_than_the_filing_years_is_kept_as_a_dated_record(monkeypatch) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(add_operation, "require_active_bucket_id", lambda: str(_PROFILE))
    ports = in_memory_catalogue_creation_ports()
    line = InvoiceAddLine(
        description="Service",
        quantity=PublicDecimal(decimal="1"),
        unit_price=PublicDecimal(decimal="100.00"),
        subtotal=PublicDecimal(decimal="100.00"),
        iva_rate="RATE_21",
        iva_amount=PublicDecimal(decimal="21.00"),
    )

    with private_authority_lease() as authority_operation:
        floor = authority_operation.supported_filing_years().date_envelope().floor
        context = _Context(authority_operation)
        request = OperationRequest[InvoiceAddRequest](
            definition_id=INVOICE_ADD_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(_PROFILE)),
            payload=_request(taxable_base=None, iva_rate=None, lines=(line,), issued_at=floor - timedelta(days=1)),
        )
        result = asyncio.run(InvoiceAddExecutor(lambda *, bucket_id, operation: ports).execute(request, context))

    assert not isinstance(result, OperationRefusalEvidence)
    assert [invoice.issued_at for invoice in ports.invoice_repository.load().values()] == [floor - timedelta(days=1)]


def test_an_invoice_older_than_the_filing_years_reads_its_published_rate_and_is_kept(monkeypatch) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(add_operation, "require_active_bucket_id", lambda: str(_PROFILE))
    ports = in_memory_catalogue_creation_ports()
    line = InvoiceAddLine(
        description="Service",
        quantity=PublicDecimal(decimal="1"),
        unit_price=PublicDecimal(decimal="100.00"),
        subtotal=PublicDecimal(decimal="100.00"),
        iva_rate="RATE_21",
        iva_amount=PublicDecimal(decimal="21.00"),
    )

    with private_authority_lease() as authority_operation:
        context = _Context(authority_operation)
        request = OperationRequest[InvoiceAddRequest](
            definition_id=INVOICE_ADD_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(_PROFILE)),
            payload=_request(taxable_base=None, iva_rate=None, lines=(line,), issued_at=date(2020, 12, 31)),
        )
        result = asyncio.run(InvoiceAddExecutor(lambda *, bucket_id, operation: ports).execute(request, context))

    assert not isinstance(result, OperationRefusalEvidence)
    assert len(ports.invoice_repository.load()) == 1


def test_executor_refuses_foreign_active_profile_before_phase_or_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    request = OperationRequest[InvoiceAddRequest](
        definition_id=INVOICE_ADD_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=_request(),
    )
    events = _Events()
    context = cast(
        OperationExecutorContext,
        SimpleNamespace(
            identity=OperationIdentity(
                operation_id="a" * 64,
                definition_id=request.definition_id,
                subject_ref=request.subject_ref,
            ),
            events=events,
        ),
    )
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(uuid4()))
    factory_calls: list[str] = []

    def unused_factory(*, bucket_id: str, operation: PinnedAuthorityOperation) -> CatalogueCreationPorts:
        factory_calls.append(bucket_id)
        pytest.fail("foreign active profile reached invoice creation ports")

    with pytest.raises(ProfileAccessRefusedError) as refused:
        asyncio.run(InvoiceAddExecutor(unused_factory).execute(request, context))

    assert refused.value.reason is AccessDenialCode.PROFILE_MISMATCH
    assert events.phases == events.effects == []
    assert factory_calls == []


@pytest.mark.usefixtures("operation")
def test_registration_requires_profile_scoped_commit_and_secure_request_storage(
    operation: PinnedAuthorityOperation,
) -> None:
    def unused_factory(*, bucket_id: str, operation: PinnedAuthorityOperation) -> CatalogueCreationPorts:
        raise AssertionError(f"registration composed profile ports for {bucket_id}")

    definition = build_invoice_add_definition(unused_factory)
    registration = build_invoice_add_registration(definition)
    registry = OperationRegistry(definitions=(definition,), public_registrations=(registration,))
    expected_lease = BusinessPremisesLease(
        situacion_inmueble=SituacionInmueble.SPAIN_OTHER_THAN_BASQUE_NAVARRE,
        referencia_catastral="9872023VH5797S0001WX",
    )
    wire_request = _request(
        kind=InvoiceKind.ISSUED,
        business_premises_lease=InvoiceAddBusinessPremisesLease.from_domain(expected_lease),
    )
    decoded = registry.decode_request_payload(
        INVOICE_ADD_OPERATION_DEFINITION_ID,
        wire_request.model_dump_json(),
    )
    assert isinstance(decoded, InvoiceAddRequest)
    assert decoded.business_premises_lease is not None
    assert decoded.business_premises_lease.to_domain(authority=operation) == expected_lease
    invalid_wire = wire_request.model_dump(mode="json")
    invalid_wire["business_premises_lease"] = {
        "situacion_inmueble": SituacionInmueble.ABROAD.value,
        "referencia_catastral": "9872023VH5797S0001WX",
    }
    invalid_decoded = registry.decode_request_payload(
        INVOICE_ADD_OPERATION_DEFINITION_ID,
        json.dumps(invalid_wire),
    )
    assert isinstance(invalid_decoded, InvoiceAddRequest)
    assert invalid_decoded.business_premises_lease is not None
    with pytest.raises(ValidationError):
        invalid_decoded.business_premises_lease.to_domain(authority=operation)
    request = OperationRequest[InvoiceAddRequest](
        definition_id=INVOICE_ADD_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=decoded,
    )
    context = OperationAccessContext(
        profile_id=_PROFILE,
        destination_id=uuid4(),
        action=AccessAction.SUBMIT,
        frontend=OperationFrontendProjection.CLI,
        contract=registration.contract,
        published_authority=Availability.AVAILABLE,
    )

    access_request = OperationRequest[BaseModel](
        definition_id=request.definition_id, subject_ref=request.subject_ref, payload=request.payload
    )
    access = resolve_operation_access(registry=registry, request=access_request, context=context)

    assert access.policy.actions >= {AccessAction.SUBMIT, AccessAction.COMMIT}
    assert definition.capabilities.request_storage.value == "secure_reference"
    assert definition.capabilities.sensitive_input.value == "secure_reference"


class _Events:
    def __init__(self) -> None:
        self.effects: list[OperationEffect] = []
        self.phases: list[str] = []

    async def phase(self, phase_code: str) -> None:
        self.phases.append(phase_code)

    async def effect(self, effect: OperationEffect) -> None:
        self.effects.append(effect)

    async def progress(self, **_kwargs: object) -> None:
        raise AssertionError("invoice creation does not publish progress")

    async def log(self, **_kwargs: object) -> None:
        raise AssertionError("invoice creation does not publish logs")

    async def notice(
        self, notice_code: str, *, display_code: str | None = None, expires_at: datetime | None = None
    ) -> None:
        raise AssertionError("invoice creation does not publish notices")

    async def diagnostic(self, diagnostic_ref: str) -> None:
        raise AssertionError("invoice creation does not publish diagnostics")


class _Cancellation:
    def __init__(self) -> None:
        self.inside_irreversible_section = False

    @property
    def cancellation_requested(self) -> bool:
        return False

    async def acknowledge_cancellation(self) -> None:
        raise AssertionError("these executions are never cancelled")

    @asynccontextmanager
    async def irreversible_section(self):
        self.inside_irreversible_section = True
        try:
            yield
        finally:
            self.inside_irreversible_section = False


class _Operands:
    def __init__(self, cancellation: _Cancellation, events: _Events) -> None:
        self._cancellation = cancellation
        self._events = events
        self.value: InvoiceAddExecutionResult | None = None

    async def put(self, operand: BaseModel, *, written_at: datetime) -> str:
        assert isinstance(operand, InvoiceAddExecutionResult)
        assert self._cancellation.inside_irreversible_section
        assert not self._events.effects or self._events.effects[-1] in {
            OperationEffect.UPDATED,
            OperationEffect.NONE,
        }
        self.value = operand
        return "d" * 64

    async def resolve[OperandT: BaseModel](self, reference: str, operand_type: type[OperandT]) -> OperandT:
        raise AssertionError("invoice creation does not resolve prior operands")


class _Context:
    def __init__(self, authority_operation: PinnedAuthorityOperation) -> None:
        self.identity = OperationIdentity(
            operation_id="c" * 64,
            definition_id=INVOICE_ADD_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(_PROFILE)),
        )
        self.authority_operation = authority_operation
        self.events = _Events()
        self.cancellation = _Cancellation()
        self.operands = _Operands(self.cancellation, self.events)

    @property
    def effect(self) -> OperationEffect:
        return self.events.effects[-1] if self.events.effects else OperationEffect.NONE

    @property
    def revision(self) -> int:
        return 1

    @property
    def deadlines(self) -> Never:
        raise AssertionError("invoice creation does not consume deadlines")

    @property
    def ephemeral_secret(self) -> Never:
        raise AssertionError("invoice creation does not consume secrets")

    @property
    def typed_financial_operand(self) -> Never:
        raise AssertionError("invoice creation does not consume financial submissions")

    @property
    def cleanup(self) -> Never:
        raise AssertionError("invoice creation does not acquire resources")

    @property
    def interactions(self) -> Never:
        raise AssertionError("invoice creation does not publish interactions")


def test_executor_uses_canonical_builder_and_writer_with_commit_fenced_publication(monkeypatch) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(add_operation, "require_active_bucket_id", lambda: str(_PROFILE))
    ports = in_memory_catalogue_creation_ports()
    events = _Events()
    cancellation = _Cancellation()
    original_commit = ports.audit_commit

    class _ObservedCommit:
        def add_with_event(self, invoice, event):
            assert cancellation.inside_irreversible_section
            assert events.effects == [OperationEffect.UNKNOWN]
            return original_commit.add_with_event(invoice, event)

    ports = replace(ports, audit_commit=_ObservedCommit())
    factory_calls: list[str] = []

    def factory(*, bucket_id: str, operation: PinnedAuthorityOperation) -> CatalogueCreationPorts:
        factory_calls.append(bucket_id)
        return ports

    with private_authority_lease() as authority_operation:
        context = _Context(authority_operation)
        context.events = events
        context.cancellation = cancellation
        context.operands = _Operands(cancellation, events)
        request = OperationRequest[InvoiceAddRequest](
            definition_id=INVOICE_ADD_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(_PROFILE)),
            payload=_request(),
        )
        result_ref = asyncio.run(InvoiceAddExecutor(factory).execute(request, context))

    execution_result = context.operands.value
    assert result_ref == "d" * 64
    assert factory_calls == [str(_PROFILE)]
    assert context.events.phases == [INVOICE_ADD_OPERATION_DEFINITION_ID]
    assert context.events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
    assert execution_result is not None
    result = execution_result.result
    assert result.outcome == "created"
    assert result.profile_id == _PROFILE
    assert result.invoice is not None
    assert result.invoice.bucket_id == str(_PROFILE)
    assert result.invoice.invoice_number == "ADD-2026-001"
    assert len(result.bucket_event_ids) == 1
    assert result.euro_value_pending is False
    assert result.simplificada_tax_id_advisory_required is False
    assert len(ports.invoice_repository.load()) == 1


def test_duplicate_is_a_typed_refusal_with_secure_detail_and_no_second_write(monkeypatch) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(add_operation, "require_active_bucket_id", lambda: str(_PROFILE))
    ports = in_memory_catalogue_creation_ports()

    def factory(*, bucket_id: str, operation: PinnedAuthorityOperation) -> CatalogueCreationPorts:
        assert bucket_id == str(_PROFILE)
        return ports

    with private_authority_lease() as authority_operation:
        executor = InvoiceAddExecutor(factory)
        successful_context = _Context(authority_operation)
        success_ref = asyncio.run(
            executor.execute(
                OperationRequest[InvoiceAddRequest](
                    definition_id=INVOICE_ADD_OPERATION_DEFINITION_ID,
                    subject_ref=profile_operation_subject(str(_PROFILE)),
                    payload=_request(),
                ),
                successful_context,
            )
        )

        duplicate_context = _Context(authority_operation)
        duplicate_refusal = asyncio.run(
            executor.execute(
                OperationRequest[InvoiceAddRequest](
                    definition_id=INVOICE_ADD_OPERATION_DEFINITION_ID,
                    subject_ref=profile_operation_subject(str(_PROFILE)),
                    payload=_request(),
                ),
                duplicate_context,
            )
        )

    assert success_ref == "d" * 64
    assert isinstance(duplicate_refusal, OperationRefusalEvidence)
    assert duplicate_refusal.refusal_code == INVOICE_ADD_VALIDATION_REFUSAL_CODE
    assert duplicate_refusal.detail_ref == "d" * 64
    assert duplicate_context.events.effects == [OperationEffect.UNKNOWN, OperationEffect.NONE]
    assert duplicate_context.operands.value is not None
    result = duplicate_context.operands.value.result
    assert result.outcome == "validation_error"
    assert result.profile_id == _PROFILE
    assert result.invoice is None
    assert result.invoice_id is not None
    assert result.validation_code == "duplicate_invoice"
    assert len(ports.invoice_repository.load()) == 1

    receipt = OperationTerminalReceipt(
        identity=duplicate_context.identity,
        revision=1,
        condition=OperationTerminalCondition.REFUSED,
        effect=OperationEffect.NONE,
        settled_at=datetime.now(UTC),
        refusal_ref=INVOICE_ADD_VALIDATION_REFUSAL_CODE,
        refusal_detail_ref="d" * 64,
    )
    assert project_invoice_add_result(duplicate_context.operands.value, receipt) == result


def test_invalid_invoice_is_a_typed_refusal_with_no_effect_or_write(monkeypatch) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(add_operation, "require_active_bucket_id", lambda: str(_PROFILE))
    ports = in_memory_catalogue_creation_ports()

    def factory(*, bucket_id: str, operation: PinnedAuthorityOperation) -> CatalogueCreationPorts:
        assert bucket_id == str(_PROFILE)
        return ports

    with private_authority_lease() as authority_operation:
        context = _Context(authority_operation)
        refusal = asyncio.run(
            InvoiceAddExecutor(factory).execute(
                OperationRequest[InvoiceAddRequest](
                    definition_id=INVOICE_ADD_OPERATION_DEFINITION_ID,
                    subject_ref=profile_operation_subject(str(_PROFILE)),
                    payload=_request(retention_rate=PublicDecimal(decimal="0.15")),
                ),
                context,
            )
        )

    assert isinstance(refusal, OperationRefusalEvidence)
    assert refusal.refusal_code == INVOICE_ADD_VALIDATION_REFUSAL_CODE
    assert context.events.effects == []
    assert context.operands.value is not None
    result = context.operands.value.result
    assert result.outcome == "validation_error"
    assert result.profile_id == _PROFILE
    assert result.invoice is None
    assert result.invoice_id is None
    assert result.validation_code == "invalid_invoice"
    assert len(ports.invoice_repository.load()) == 0

    receipt = OperationTerminalReceipt(
        identity=context.identity,
        revision=1,
        condition=OperationTerminalCondition.REFUSED,
        effect=OperationEffect.NONE,
        settled_at=datetime.now(UTC),
        refusal_ref=INVOICE_ADD_VALIDATION_REFUSAL_CODE,
        refusal_detail_ref=refusal.detail_ref,
    )
    assert project_invoice_add_result(context.operands.value, receipt) == result


@pytest.mark.parametrize(
    "overrides",
    (
        pytest.param(
            {
                "taxable_base": None,
                "iva_rate": None,
                "lines": (
                    InvoiceAddLine(
                        description="Service",
                        quantity=PublicDecimal(decimal="1" + "0" * 30),
                        unit_price=PublicDecimal(decimal="100.00"),
                        subtotal=PublicDecimal(decimal="100.00"),
                        iva_rate="RATE_21",
                        iva_amount=PublicDecimal(decimal="21.00"),
                    ),
                ),
            },
            id="magnitude-beyond-decimal-arithmetic",
        ),
    ),
)
def test_a_value_the_domain_cannot_carry_is_the_same_typed_refusal_as_any_invalid_invoice(
    overrides: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    context, ports = _execute_add(_request(**overrides), monkeypatch)

    assert context.events.effects == []
    assert context.operands.value is not None
    result = context.operands.value.result
    assert result.outcome == "validation_error"
    assert result.validation_code == "invalid_invoice"
    assert len(ports.invoice_repository.load()) == 0


@pytest.mark.parametrize(
    ("overrides", "field"),
    (
        pytest.param({"iva_category": "zzz"}, "iva_category", id="iva-category"),
        pytest.param({"recipient_increase_period": "nonsense"}, "recipient_increase_period", id="period"),
    ),
)
def test_a_refused_value_names_the_record_field_to_correct(
    overrides: dict[str, object], field: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, ports = _execute_add(_request(**overrides), monkeypatch)

    assert context.operands.value is not None
    result = context.operands.value.result
    assert (result.outcome, result.validation_code) == ("validation_error", "invalid_invoice")
    assert result.refusal_fields == (field,)
    assert len(ports.invoice_repository.load()) == 0


def _execute_add(
    payload: InvoiceAddRequest, monkeypatch: pytest.MonkeyPatch
) -> tuple[_Context, CatalogueCreationPorts]:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(add_operation, "require_active_bucket_id", lambda: str(_PROFILE))
    ports = in_memory_catalogue_creation_ports()

    def factory(*, bucket_id: str, operation: PinnedAuthorityOperation) -> CatalogueCreationPorts:
        assert bucket_id == str(_PROFILE)
        return ports

    with private_authority_lease() as authority_operation:
        context = _Context(authority_operation)
        asyncio.run(
            InvoiceAddExecutor(factory).execute(
                OperationRequest[InvoiceAddRequest](
                    definition_id=INVOICE_ADD_OPERATION_DEFINITION_ID,
                    subject_ref=profile_operation_subject(str(_PROFILE)),
                    payload=payload,
                ),
                context,
            )
        )
    return context, ports


def test_an_issued_business_premises_lease_reaches_the_stored_invoice(monkeypatch: pytest.MonkeyPatch) -> None:
    """The one add operation every frontend submits carries the lessor's lease facts into the aggregate."""
    context, ports = _execute_add(
        _request(
            kind=InvoiceKind.ISSUED,
            business_premises_lease=InvoiceAddBusinessPremisesLease.from_domain(
                BusinessPremisesLease(
                    situacion_inmueble=SituacionInmueble.SPAIN_OTHER_THAN_BASQUE_NAVARRE,
                    referencia_catastral="9872023VH5797S0001WX",
                )
            ),
        ),
        monkeypatch,
    )

    assert context.operands.value is not None
    assert context.operands.value.result.outcome == "created"
    (stored,) = ports.invoice_repository.load().values()
    assert stored.business_premises_lease == BusinessPremisesLease(
        situacion_inmueble=SituacionInmueble.SPAIN_OTHER_THAN_BASQUE_NAVARRE,
        referencia_catastral="9872023VH5797S0001WX",
    )


def test_a_lease_on_a_received_invoice_is_an_invalid_invoice_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    context, ports = _execute_add(
        _request(
            kind=InvoiceKind.RECEIVED,
            business_premises_lease=InvoiceAddBusinessPremisesLease.from_domain(
                BusinessPremisesLease(
                    situacion_inmueble=SituacionInmueble.SPAIN_WITHOUT_CATASTRAL_REFERENCE,
                )
            ),
        ),
        monkeypatch,
    )

    assert context.operands.value is not None
    assert context.operands.value.result.validation_code == "invalid_invoice"
    assert len(ports.invoice_repository.load()) == 0


@pytest.mark.parametrize(
    ("situation", "reference"),
    (
        pytest.param(
            SituacionInmueble.ABROAD,
            "9872023VH5797S0001WX",
            id="domain-invalid-situation-reference-pair",
        ),
        pytest.param("not-a-declared-situation", "", id="unknown-raw-situation"),
    ),
)
def test_executor_rechecks_poisoned_lease_before_creating_ports(
    monkeypatch: pytest.MonkeyPatch,
    situation: object,
    reference: str,
) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(add_operation, "require_active_bucket_id", lambda: str(_PROFILE))
    valid_payload = _request(kind=InvoiceKind.ISSUED)
    payload_values = valid_payload.model_dump(mode="python")
    lease_values = InvoiceAddBusinessPremisesLease(
        situacion_inmueble=SituacionInmueble.SPAIN_OTHER_THAN_BASQUE_NAVARRE,
    ).model_dump(mode="python")
    lease_values["situacion_inmueble"] = situation
    lease_values["referencia_catastral"] = reference
    payload_values["business_premises_lease"] = InvoiceAddBusinessPremisesLease.model_construct(**lease_values)
    poisoned_payload = InvoiceAddRequest.model_construct(**payload_values)
    poisoned_request = OperationRequest[InvoiceAddRequest].model_construct(
        definition_id=INVOICE_ADD_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=poisoned_payload,
    )
    factory_calls: list[str] = []

    def unused_factory(*, bucket_id: str, operation: PinnedAuthorityOperation) -> CatalogueCreationPorts:
        factory_calls.append(bucket_id)
        pytest.fail("invalid lease reached creation-port composition")

    with private_authority_lease() as authority_operation:
        context = _Context(authority_operation)
        result = asyncio.run(InvoiceAddExecutor(unused_factory).execute(poisoned_request, context))

    assert isinstance(result, OperationRefusalEvidence)
    assert result.refusal_code == INVOICE_ADD_VALIDATION_REFUSAL_CODE
    assert factory_calls == []
    assert context.events.phases == [INVOICE_ADD_OPERATION_DEFINITION_ID]
    assert context.events.effects == []
    assert context.operands.value is not None
    assert context.operands.value.result.validation_code == "invalid_invoice"


@pytest.mark.usefixtures("operation")
def test_the_worker_refuses_a_situacion_outside_the_record_design(operation: PinnedAuthorityOperation) -> None:
    request = _request(
        kind=InvoiceKind.ISSUED,
        business_premises_lease={"situacion_inmueble": "5"},
    )
    assert request.business_premises_lease is not None
    with pytest.raises(ValidationError):
        request.business_premises_lease.to_domain(authority=operation)


def _foreign_request(*, currency: str, declared_fx_rate: str | None) -> InvoiceAddRequest:
    with private_authority_lease() as authority_operation:
        issued_at = date(authority_operation.supported_filing_years().horizon, 4, 15)
    return _request(
        counterparty_name="Synthetic overseas supplier",
        counterparty_tax_id="DE811907980",
        counterparty_country="DE",
        issued_at=issued_at,
        taxable_base=PublicDecimal(decimal="1000.00"),
        currency=currency,
        declared_fx_rate=None if declared_fx_rate is None else PublicDecimal(decimal=declared_fx_rate),
    )


def test_a_declared_rate_reaches_the_stored_invoice_as_the_operators(monkeypatch: pytest.MonkeyPatch) -> None:
    """The one add operation every frontend submits stamps the stated rate, not a provider's."""
    context, ports = _execute_add(_foreign_request(currency="USD", declared_fx_rate="0.9250"), monkeypatch)

    assert context.operands.value is not None
    result = context.operands.value.result
    assert result.outcome == "created"
    assert result.euro_value_pending is False
    (stored,) = tuple(ports.invoice_repository.load().values())
    assert stored.fx_rate == Decimal("0.9250")
    assert stored.fx_rate_source == OPERATOR_DECLARED_RATE_SOURCE
    assert stored.base_total_eur == Decimal("925.00")


def test_without_a_declared_rate_an_unpublished_rate_leaves_the_euro_value_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context, ports = _execute_add(_foreign_request(currency="USD", declared_fx_rate=None), monkeypatch)

    assert context.operands.value is not None
    assert context.operands.value.result.euro_value_pending is True
    (stored,) = tuple(ports.invoice_repository.load().values())
    assert (stored.fx_rate, stored.fx_rate_source) == (None, None)


@pytest.mark.parametrize(("currency", "declared"), [("EUR", "0.9250"), ("USD", "0"), ("USD", "-0.9250")])
def test_a_rate_that_cannot_be_declared_is_an_invalid_invoice_refusal_with_no_write(
    currency: str, declared: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, ports = _execute_add(_foreign_request(currency=currency, declared_fx_rate=declared), monkeypatch)

    assert context.events.effects == []
    assert context.operands.value is not None
    result = context.operands.value.result
    assert (result.outcome, result.validation_code) == ("validation_error", "invalid_invoice")
    assert result.refusal_words is not None
    assert len(ports.invoice_repository.load()) == 0


def test_an_issued_used_goods_margin_invoice_is_stored_under_its_stated_category(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The add operation admits the régimen especial de los bienes usados as the invoice's IVA category."""
    context, ports = _execute_add(
        _request(
            kind=InvoiceKind.ISSUED,
            issued_at=date(filing_year_envelope().horizon, 4, 15),
            taxable_base=PublicDecimal(decimal="1500.00"),
            iva_rate=None,
            iva_category="special_regime_used_goods",
        ),
        monkeypatch,
    )

    assert context.operands.value is not None
    assert context.operands.value.result.outcome == "created"
    (stored,) = ports.invoice_repository.load().values()
    assert stored.iva_category == IvaCategory("special_regime_used_goods")
    assert (stored.base_total, stored.iva_total) == (Decimal("1500.00"), Decimal("0.00"))


def test_a_created_receipt_names_the_stored_invoice_at_its_top_level(monkeypatch: pytest.MonkeyPatch) -> None:
    context, ports = _execute_add(_request(), monkeypatch)

    assert context.operands.value is not None
    result = context.operands.value.result
    assert result.outcome == "created"
    (stored,) = ports.invoice_repository.load().values()
    assert result.invoice is not None
    assert result.invoice_id == result.invoice.invoice_id == stored.invoice_id


def test_the_lines_a_preview_was_asked_about_are_accepted_by_add_with_their_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview_lines = (
        preview_line("first", subtotal="100.00", iva_amount="21.00"),
        preview_line("second", subtotal="100.00", iva_amount="21.00"),
    )
    lines = tuple(InvoiceAddLine.model_validate_json(line.model_dump_json(exclude_none=True)) for line in preview_lines)
    assert tuple(line.key for line in lines) == ("first", "second")

    context, ports = _execute_add(_request(taxable_base=None, iva_rate=None, lines=lines), monkeypatch)

    assert context.operands.value is not None
    assert context.operands.value.result.outcome == "created"
    (stored,) = ports.invoice_repository.load().values()
    assert len(stored.lines) == 2


def test_an_add_line_without_a_key_is_still_accepted() -> None:
    line = InvoiceAddLine(
        description="Service",
        quantity=PublicDecimal(decimal="1"),
        unit_price=PublicDecimal(decimal="100.00"),
        subtotal=PublicDecimal(decimal="100.00"),
        iva_rate="RATE_21",
        iva_amount=PublicDecimal(decimal="21.00"),
    )
    assert line.key is None


@pytest.mark.parametrize("key", ["", "k" * 129])
def test_a_line_key_keeps_the_previews_length_bounds(key: str) -> None:
    with pytest.raises(ValidationError):
        InvoiceAddLine.model_validate_json(preview_line(key, subtotal="100.00", iva_amount="21.00").model_dump_json())


def test_two_lines_may_not_share_a_key() -> None:
    lines = tuple(
        InvoiceAddLine.model_validate_json(
            preview_line("same", subtotal="100.00", iva_amount="21.00").model_dump_json(exclude_none=True)
        )
        for _ in range(2)
    )
    with pytest.raises(ValidationError, match="line keys must be unique"):
        _request(taxable_base=None, iva_rate=None, lines=lines)


def _add_in_turn(
    payloads: tuple[InvoiceAddRequest, ...], monkeypatch: pytest.MonkeyPatch
) -> tuple[list[_Context], CatalogueCreationPorts]:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(add_operation, "require_active_bucket_id", lambda: str(_PROFILE))
    ports = in_memory_catalogue_creation_ports()

    def factory(*, bucket_id: str, operation: PinnedAuthorityOperation) -> CatalogueCreationPorts:
        assert bucket_id == str(_PROFILE)
        return ports

    contexts: list[_Context] = []
    with private_authority_lease() as authority_operation:
        for payload in payloads:
            context = _Context(authority_operation)
            asyncio.run(
                InvoiceAddExecutor(factory).execute(
                    OperationRequest[InvoiceAddRequest](
                        definition_id=INVOICE_ADD_OPERATION_DEFINITION_ID,
                        subject_ref=profile_operation_subject(str(_PROFILE)),
                        payload=payload,
                    ),
                    context,
                )
            )
            contexts.append(context)
    return contexts, ports


def test_the_same_supplier_and_number_in_another_currency_is_refused_naming_the_first_invoice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RD 1619/2012 art. 6.1.a: a number is unique within its series for its issuer, whatever the currency."""
    euros = _request(invoice_number="N-1")
    dollars = _request(invoice_number="n 1", currency="USD", declared_fx_rate=PublicDecimal(decimal="0.9250"))

    (first, second), ports = _add_in_turn((euros, dollars), monkeypatch)

    assert first.operands.value is not None
    created = first.operands.value.result.invoice
    assert created is not None
    assert second.operands.value is not None
    refused = second.operands.value.result
    assert (refused.outcome, refused.validation_code) == ("validation_error", "invoice_number_already_recorded")
    assert refused.invoice_id == created.invoice_id
    assert refused.refusal_fields == ("invoice_number",)
    assert refused.refusal_words is not None
    assert second.events.effects == [OperationEffect.UNKNOWN, OperationEffect.NONE]
    assert len(ports.invoice_repository.load()) == 1


def test_another_supplier_with_the_same_number_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    first = _request(invoice_number="N-1")
    other = _request(
        invoice_number="N-1", counterparty_name="Other synthetic supplier", counterparty_tax_id="B00015016"
    )

    (_, second), ports = _add_in_turn((first, other), monkeypatch)

    assert second.operands.value is not None
    assert second.operands.value.result.outcome == "created"
    assert len(ports.invoice_repository.load()) == 2


def test_the_identical_invoice_added_twice_keeps_its_own_duplicate_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    (_, second), ports = _add_in_turn((_request(), _request()), monkeypatch)

    assert second.operands.value is not None
    assert second.operands.value.result.validation_code == "duplicate_invoice"
    assert len(ports.invoice_repository.load()) == 1


def test_a_negative_credit_note_line_is_refused_with_the_words_that_say_how_one_is_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A credit note is a RECTIFICATIVA of positive magnitudes and direction minoracion, and add says so."""
    lines = (
        InvoiceAddLine.model_validate_json(
            preview_line(unit_price="-43.23", subtotal="-43.23", iva_amount="0", iva_rate="RATE_0").model_dump_json(
                exclude_none=True
            )
        ),
    )

    context, ports = _execute_add(_request(taxable_base=None, iva_rate=None, lines=lines), monkeypatch)

    assert context.operands.value is not None
    result = context.operands.value.result
    assert (result.outcome, result.validation_code) == ("validation_error", "invalid_invoice")
    assert result.refusal_words_language is not None
    words_key = figure_finding_words_key(FigureFindingCode.LINE_AMOUNT_NEGATIVE)
    assert result.refusal_words == tr(words_key, locale=result.refusal_words_language.value)
    assert "RECTIFICATIVA" in result.refusal_words
    assert len(ports.invoice_repository.load()) == 0
