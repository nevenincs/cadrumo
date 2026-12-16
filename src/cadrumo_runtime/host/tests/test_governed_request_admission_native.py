"""A request its governed facts refuse is refused at admission, and the worker serves on.

The runtime, its profile worker, the production registry and the pinned
authority are real. The modelo aggregate request decodes structurally whatever
its Modelo 190 recipient detail holds; how many digits a province code has on
the form is a governed fact of the pinned generation, so only the governed
validation of the decoded request can refuse it.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from cadrumo.adapters.persistence.storage.custody.tests.enrollment_support import PROFILE_INPUT
from cadrumo.application.aggregation.ledger_payment_withholding import LedgerPaymentWithholdingEvidenceRequest
from cadrumo.application.aggregation.service import PerModeloAggregationCommand
from cadrumo.application.aggregation.withholding_recognition import (
    WithholdingIncomeKind,
    WithholdingRecipientTaxRegime,
    WithholdingRecipientTaxStatus,
)
from cadrumo.application.modelo.aggregate_contracts import MODELO_AGGREGATE_OPERATION_DEFINITION_ID
from cadrumo.application.modelo.aggregate_request import ModeloAggregateOperationRequest
from cadrumo.application.modelo.invoice_withholding_capture_public import PublicAnnualRecipientDetail
from cadrumo.core.aggregation import RetencionClave, RetencionScheme
from cadrumo.core.operations import profile_operation_subject
from cadrumo.core.period import Period
from cadrumo.core.request_faults import RequestFault
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.withholding_bindings import WithholdingObservation
from cadrumo.tests.withholding_zero_blocks import zeroed_withholding_blocks
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode
from cadrumo_client.contracts.operation_access import OperationSubmit, OperationSubmitted
from cadrumo_client.contracts.profile_access import AccessRefusal
from cadrumo_client.transport.framing import VerifiedConnection

from .served_profile_runtime import serving_enrolled_profile
from .served_runtime import admit_session, connect_verified

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires real native Windows profile workers"),
]


def _aggregate(profile_id: UUID, *, year: int, province_code: str | None = None) -> str:
    capture = LedgerPaymentWithholdingEvidenceRequest(
        transaction_id="1" * 64,
        income_kind=WithholdingIncomeKind.ORDINARY_MOVABLE_CAPITAL,
        scheme=RetencionScheme("intereses"),
        recipient_tax_status=WithholdingRecipientTaxStatus.RESIDENT,
        recipient_tax_regime=WithholdingRecipientTaxRegime.IRPF,
        payment_event_id="payment-1",
        allocation_id="allocation-1",
        gross_base=Decimal("100.00"),
        withholding_amount=Decimal("19.00"),
        net_settlement=Decimal("81.00"),
        idempotency_key="capture-1",
        perceptor_nif="00001500M",
        perceptor_name="Synthetic perceptor",
        exigibility_event_id="exigible-1",
        exigibility_occurred_on=date(year, 1, 10),
    )
    command = PerModeloAggregationCommand(modelo="123", period=Period.from_year_and_code(year, "1T"))
    request = ModeloAggregateOperationRequest.from_inputs(
        profile_id=profile_id, command=command, ledger_payment=capture
    ).model_dump(mode="json")
    if province_code is not None:
        detail = PublicAnnualRecipientDetail.from_domain(
            WithholdingObservation(
                source_id="1" * 64,
                perceptor_tax_id="00001500M",
                transaction_date=date(year, 1, 10),
                clave=RetencionClave.from_registry("A"),
                percibido_dinerario=Decimal("100.00"),
                retencion_practicada=Decimal("19.00"),
                **zeroed_withholding_blocks(),
                base_retenciones=Decimal("100.00"),
            )
        ).model_dump(mode="json")
        # Built as wire JSON, so no client-side validator runs before the worker's governed one.
        request["ledger_payment"]["modelo_190_detail"] = {**detail, "province_code": province_code}
    return json.dumps(request)


def _submit(
    connection: VerifiedConnection, profile_id: UUID, session_id: UUID, payload_json: str
) -> OperationSubmitted | AccessRefusal:
    reply = connection.operation(
        OperationSubmit(
            request_id=uuid4(),
            profile_id=profile_id,
            session_id=session_id,
            definition_id=MODELO_AGGREGATE_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(profile_id)),
            payload_json=payload_json,
        ),
        deadline=time.monotonic() + 75,
    )
    assert isinstance(reply, OperationSubmitted | AccessRefusal), reply
    return reply


def test_a_request_its_governed_facts_refuse_is_refused_with_their_reason_and_the_next_is_admitted(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    year = authority_operation.supported_filing_years().horizon
    with serving_enrolled_profile(tmp_path) as profile:
        profile_id = profile.profile_id
        refused_payload = _aggregate(profile_id, year=year, province_code="123")
        admitted_payload = _aggregate(profile_id, year=year)
        client = connect_verified(profile.endpoint)
        try:
            session_id = admit_session(client, profile_id, method="password", proof=PROFILE_INPUT.encode())
            refused = _submit(client, profile_id, session_id, refused_payload)
            admitted = _submit(client, profile_id, session_id, admitted_payload)
        finally:
            client.close()

    assert isinstance(refused, AccessRefusal), refused
    assert refused.code is AutomationCustodyCode.INVALID
    assert refused.request_faults == (
        RequestFault(
            location=(),
            type="INTEGRITY_CADRUMO_CORE_VALIDATION",
            message="a value does not have the width the form declares for withholding.province_digits",
        ),
    )
    assert isinstance(admitted, OperationSubmitted), admitted
