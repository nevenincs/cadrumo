"""A stopped operation's reply names the registered operations that carry out its recovery."""

from __future__ import annotations

from typing import cast
from uuid import uuid4

import pytest

from cadrumo.application.modelo.action_errors import M303FilingEvidenceError
from cadrumo.application.modelo.iva_wallet_refusal import (
    ModeloIvaWalletReconciliationBlockedError,
    raise_iva_wallet_precondition,
)
from cadrumo.application.modelo.m303_attestation_operation import MODELO_WORK_M303_ATTESTATION_OPERATION_DEFINITION_ID
from cadrumo.application.modelo.m303_filing_evidence import m303_filing_evidence_failure
from cadrumo.application.operations.error_detail import build_operation_error_detail
from cadrumo.core.config import override_settings
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import tr
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.calculations.registry.tests.cross_period_seeding import resolved_revision
from cadrumo_client.transport.frontend_client import FrontendClient

from ..runtime_adapter import RuntimeMcpAdapter
from ..served_words import McpNotice, notice
from .test_result_page_tool import _StoppedClient, auth_registry, observed_operation_id

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]


@pytest.mark.anyio
async def test_a_303_last_period_without_its_attestation_names_the_operation_that_records_it() -> None:
    coordinates = {"filing_year": _HORIZON - 1, "period": "4T"}
    detail = build_operation_error_detail(
        M303FilingEvidenceError(
            translated_message="application.modelo.errors.m303_filing_evidence_exonerado_390_missing",
            context=coordinates,
            precondition_failure=m303_filing_evidence_failure(
                "exonerado_390_attestation_missing",
                coordinates,
                action_argument_values={"year": _HORIZON - 1, "period": "4T"},
                missing_action_arguments=("observed_at",),
            ),
        )
    )
    assert detail is not None
    profile_id = uuid4()
    client = _StoppedClient(profile_id, auth_registry(), detail="recorded", recorded=detail)
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        stopped = await adapter.call("result", {"result": {"operation_id": observed_operation_id()}})
    finally:
        await adapter.close()

    assert stopped["recovery_action_id"] == "operator.modelo.work.attest_m303_exonerado_390"
    assert stopped["recovery_operation_ids"] == [MODELO_WORK_M303_ATTESTATION_OPERATION_DEFINITION_ID]
    words = stopped["error_detail"]["refusal_words"]
    assert "4T" in words and "390" in words and "aeat " not in words
    recovered_by = notice(
        McpNotice.REFUSAL_RECOVERED_BY,
        stopped["error_detail"]["refusal_words_language"],
        operations=MODELO_WORK_M303_ATTESTATION_OPERATION_DEFINITION_ID,
    )
    assert stopped["document"]["refusal_words"] == f"{words} {recovered_by}"
    assert MODELO_WORK_M303_ATTESTATION_OPERATION_DEFINITION_ID in recovered_by


@pytest.mark.anyio
@pytest.mark.parametrize("language", list(OutputLanguage))
async def test_a_first_303_without_an_opening_balance_names_the_operation_that_records_it(
    language: OutputLanguage, *, operation: PinnedAuthorityOperation
) -> None:
    with (
        override_settings(cadrumo_output_language=language),
        pytest.raises(ModeloIvaWalletReconciliationBlockedError) as blocked,
    ):
        raise_iva_wallet_precondition(
            subject_leaf_key="modelo.work.calculate",
            reason_code="no_usable_authority",
            translated_message="application.iva_wallet.decision_reason.no_usable_authority",
            evidence_values={"wallet_blocked": True},
            carry_period=Period.from_year_and_code(_HORIZON - 1, "1T"),
            carry_revision=resolved_revision(modelo="303", filing_year=_HORIZON - 1, period="1T"),
            authority=operation,
        )
    with override_settings(cadrumo_output_language=language):
        detail = build_operation_error_detail(blocked.value)
    assert detail is not None
    profile_id = uuid4()
    client = _StoppedClient(profile_id, auth_registry(), detail="recorded", recorded=detail)
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        stopped = await adapter.call("result", {"result": {"operation_id": observed_operation_id()}})
    finally:
        await adapter.close()

    assert stopped["recovery_operation_ids"] == ["modelo.iva-wallet.seed"]
    assert stopped["error_detail"]["refusal_words_language"] == language.value
    assert stopped["document"]["refusal_words"] == " ".join(
        (
            tr("application.iva_wallet.decision_reason.no_usable_authority", locale=language.value),
            notice(McpNotice.REFUSAL_RECOVERED_BY, language.value, operations="modelo.iva-wallet.seed"),
        )
    )
    assert "modelo.iva-wallet.seed" in stopped["document"]["refusal_words"]
