"""CLI presentation of the exact-profile invoice worker's euro-rate result."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import cast
from uuid import UUID

import pytest
import typer
from pydantic import ValidationError

from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion

from ....adapters.outbound.fx.ecb_provider import EcbReferenceRateProvider
from ....adapters.outbound.fx.tests.recorded_ecb_rates import recorded_ecb_rate_provider
from ....application.invoices.catalogue_add_contracts import (
    InvoiceAddResult,
)
from ....application.invoices.catalogue_creation import build_catalogue_invoice
from ....application.invoices.catalogue_lifecycle import CatalogueInvoicePatch
from ....application.invoices.catalogue_read_projection import CatalogueInvoiceSnapshot, InvoiceDocumentIndex
from ....application.invoices.euro_rate_remedy import euro_value_pending_verdict
from ....application.operator_actions.catalogue import lookup_action
from ....application.operator_actions.models import PreconditionVerdict
from ....application.operator_actions.served_actions import served_action_fields
from ....core.config import override_settings
from ....core.external_constants import SUPPORTED_OUTPUT_LANGUAGES, OutputLanguage
from ....core.json_contract import (
    Notice,
    ResolvedActionArgument,
    ResolvedActionReference,
    ResolvedNoticeAction,
    ResolvedPreconditionAction,
)
from ....core.operations import OperationEffect
from ....core.operator_action_enums import ActionArgumentStatus, ActionConditionality
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import InvoiceKind
from ....tests.ecb_stub import ecb_csv_fetch
from .. import ledger_business_invoice_commands as handler
from ..common import action_text_lines
from ..verb_input_schema import build_verb_input_schema

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("operation")]

_PROFILE = UUID("50505050-5050-4505-8505-505050505050")
# Both provider paths are deterministic and network-free. The USD test transport
# publishes no USD rate at all; the EUR case does not need a conversion.
_OPERATION_ID = "e" * 64
_RATELESS_PROVIDER = EcbReferenceRateProvider(fetch=ecb_csv_fetch({"GBP": {date.min: Decimal("0.84")}}))
_RATE_ACTION_ID = "operator.ledger.invoice.update.fx_rate"
#: The placeholder each language shows for the rate, written out here as the
#: independent expectation for the catalogue text.
_RATE_PLACEHOLDER = {"en": "<rate>", "es": "<tipo>", "ca": "<tipus>", "hu": "<árfolyam>"}


def _invoice(currency: str, invoice_number: str) -> Invoice:
    provider = _RATELESS_PROVIDER if currency == "USD" else recorded_ecb_rate_provider()
    with bundled_indexed_authority().operation() as operation, bundled_indexed_authority().operation():
        return build_catalogue_invoice(
            bucket_id=str(_PROFILE),
            kind=InvoiceKind.RECEIVED,
            counterparty_name="Proveedor Exterior SL",
            counterparty_tax_id="B00010157",
            counterparty_country="ES",
            invoice_number=invoice_number,
            issued_at=date(2026, 3, 16),
            taxable_base=Decimal("100.00"),
            iva_rate=Decimal("21"),
            currency=currency,
            rate_provider=provider,
            operation=operation,
        )


def _snapshot(invoice: Invoice) -> CatalogueInvoiceSnapshot:
    with bundled_indexed_authority().operation() as operation:
        return CatalogueInvoiceSnapshot.from_invoice(
            invoice, documents=InvoiceDocumentIndex.from_manifests(()), authority=operation
        )


def _present_add_result(monkeypatch: pytest.MonkeyPatch, *, currency: str, invoice_number: str):
    invoice = _invoice(currency, invoice_number)
    added = InvoiceAddResult.created(
        _PROFILE,
        invoice=_snapshot(invoice),
        bucket_event_ids=("bucket-event",),
        euro_value_pending=invoice.euro_value_pending,
        simplificada_tax_id_advisory_required=False,
    )
    completion = RegisteredOperationCompletion(
        operation_id=_OPERATION_ID,
        projection=added,
        effect=OperationEffect.UPDATED,
    )
    captured: dict[str, object] = {}
    monkeypatch.setattr(handler, "active_bucket_id_or_refuse", lambda: str(_PROFILE))
    monkeypatch.setattr(handler, "add_invoice_catalogue", lambda *_args, **_kwargs: (completion, added))
    monkeypatch.setattr(handler, "emit_envelope", lambda *_args, **kwargs: captured.update(kwargs))

    with bundled_indexed_authority().operation() as operation:
        monkeypatch.setattr(handler, "authority_operation", lambda _ctx: operation)
        handler.invoice_add(
            cast(typer.Context, cast(object, None)),
            kind=InvoiceKind.RECEIVED,
            counterparty_name="Proveedor Exterior SL",
            invoice_number=invoice_number,
            invoice_date="2026-03-16",
            taxable_base="100.00",
            country_code="ES",
            iva_rate="21",
            currency=currency,
            counterparty_nif="B00010157",
        )
    return captured


def test_a_foreign_invoice_recorded_without_a_rate_warns_at_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI surfaces the worker's pending-euro-value result as a notice."""
    captured = _present_add_result(monkeypatch, currency="USD", invoice_number="FX-NO-RATE-001")

    assert captured["command"] == "ledger.invoice.add"
    notices = cast(list[Notice], captured["notices"])
    assert "ledger.invoice.euro_rate_unavailable" in {notice.code for notice in notices}


def test_the_missing_rate_notice_opens_the_invoice_update_that_states_a_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    """The notice names no command in its words; its typed action is the way to state the rate."""
    captured = _present_add_result(monkeypatch, currency="USD", invoice_number="FX-NO-RATE-002")

    (notice,) = (
        notice
        for notice in cast(list[Notice], captured["notices"])
        if notice.code == "ledger.invoice.euro_rate_unavailable"
    )
    action = notice.action
    assert isinstance(action, ResolvedPreconditionAction)
    assert action.action is not None
    assert notice.context is not None
    assert action.action.action_id == "operator.ledger.invoice.update.fx_rate"
    assert action.action.target_command_key == "ledger.invoice.update"
    assert action.conditionality is ActionConditionality.REQUIRES_ARGUMENTS
    assert action.missing_argument_names == ("fx_rate",)
    assert {binding.argument_name: (binding.status, binding.value) for binding in action.argument_bindings} == {
        "invoice_id": (ActionArgumentStatus.RESOLVED, notice.context["invoice_id"]),
        "fx_rate": (ActionArgumentStatus.MISSING, None),
    }


def _rate_notice(captured: dict[str, object]) -> Notice:
    (notice,) = (
        notice
        for notice in cast(list[Notice], captured["notices"])
        if notice.code == "ledger.invoice.euro_rate_unavailable"
    )
    return notice


@pytest.mark.parametrize("language", SUPPORTED_OUTPUT_LANGUAGES)
def test_the_missing_rate_notice_names_its_action_in_the_words_it_is_served_under(
    monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    """The sentence says the remedy as the control the operator acts on says it, in every language."""
    with override_settings(cadrumo_output_language=language):
        notice = _rate_notice(_present_add_result(monkeypatch, currency="USD", invoice_number="FX-NO-RATE-003"))
    words = served_action_fields(_RATE_ACTION_ID, OutputLanguage(language))["action_words"]

    assert isinstance(words, str)
    assert words in notice.message
    assert "{" not in notice.message
    assert isinstance(notice.action, ResolvedPreconditionAction)
    assert notice.action.action is not None
    assert notice.action.action.action_id == _RATE_ACTION_ID


@pytest.mark.parametrize("language", SUPPORTED_OUTPUT_LANGUAGES)
def test_the_text_next_action_names_the_rate_option_and_its_placeholder(
    monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    """The plain-text line shows where the rate goes and what it is, never a rate of its own."""
    with override_settings(cadrumo_output_language=language):
        notice = _rate_notice(_present_add_result(monkeypatch, currency="USD", invoice_number="FX-NO-RATE-005"))
        lines = action_text_lines([notice])
    assert notice.context is not None

    assert lines == (
        f"next_action\taeat app ledger invoice update {notice.context['invoice_id']} "
        f"--fx-rate {_RATE_PLACEHOLDER[language]}",
    )


def test_a_rate_action_that_claims_to_be_immediate_while_missing_the_rate_is_refused() -> None:
    """A missing argument travels only with the conditionality that says the action waits on it."""
    invoice = _invoice("USD", "FX-NO-RATE-006")
    verdict = euro_value_pending_verdict(
        invoice_id=invoice.invoice_id, currency=invoice.currency, issued_at=invoice.issued_at
    )
    assert verdict.conditionality is ActionConditionality.REQUIRES_ARGUMENTS

    with pytest.raises(ValidationError):
        PreconditionVerdict.model_validate({**verdict.model_dump(), "conditionality": ActionConditionality.IMMEDIATE})
    with pytest.raises(ValidationError):
        ResolvedNoticeAction(
            action=ResolvedActionReference(action_id=_RATE_ACTION_ID, target_command_key="ledger.invoice.update"),
            argument_bindings=(ResolvedActionArgument(argument_name="fx_rate", status=ActionArgumentStatus.MISSING),),
        )


def test_the_rate_the_notice_leaves_to_the_operator_reaches_the_update_as_its_declared_rate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The action's unbound argument is a live input of its target, and that input states the rate."""
    notice = _rate_notice(_present_add_result(monkeypatch, currency="USD", invoice_number="FX-NO-RATE-004"))
    assert isinstance(notice.action, ResolvedPreconditionAction)
    assert notice.action.action is not None
    assert notice.context is not None
    bound = {
        binding.argument_name
        for binding in notice.action.argument_bindings
        if binding.status is ActionArgumentStatus.RESOLVED
    }
    declared = {spec.argument_name for spec in lookup_action(_RATE_ACTION_ID).argument_specifications}
    operator_supplied = declared - bound
    live = {parameter.name for parameter in build_verb_input_schema(notice.action.action.target_command_key).parameters}

    assert set(notice.action.missing_argument_names) == operator_supplied

    assert operator_supplied == {"fx_rate"}
    assert operator_supplied <= live

    submitted: list[CatalogueInvoicePatch] = []

    class _SubmittedError(Exception):
        pass

    def _capture(_ctx: object, _invoice_id: str, patch: CatalogueInvoicePatch, *, figures_stdin: bool) -> None:
        submitted.append(patch)
        raise _SubmittedError

    monkeypatch.setattr(handler, "_submit_invoice_update", _capture)
    with pytest.raises(_SubmittedError):
        handler.invoice_update(
            cast(typer.Context, cast(object, None)),
            invoice_id=notice.context["invoice_id"],
            fx_rate="0.9250",
        )

    (patch,) = submitted
    assert patch.model_fields_set == {"declared_fx_rate"}
    assert patch.declared_fx_rate == Decimal("0.9250")


def test_a_euro_invoice_carries_no_rate_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI emits no missing-rate notice when the worker reports an EUR record."""
    captured = _present_add_result(monkeypatch, currency="EUR", invoice_number="FX-EURO-001")

    notices = cast(list[Notice], captured["notices"])
    assert "ledger.invoice.euro_rate_unavailable" not in {notice.code for notice in notices}
