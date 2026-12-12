"""A Modelo 100 refund reports no carry-or-refund election, because its design offers none.

The Modelo 100 "Tipo de declaración" codes are I, U, N, D, R and X: a negative
result is a solicitud de devolución, and there is no compensación to choose
instead. The refund election (compensar or devolver) chooses between carrying a
credit forward and asking for it back, so it exists only for a modelo whose
design declares both codes. An export that echoes the command's default
``compensar`` beside a ``D`` would tell the operator their refund was carried
forward.

Real encrypted store, real registered operations, real calculate, verify and export.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.tests.modelo_export_ports_support import modelo_export_ports_for_test
from cadrumo.adapters.persistence.profile.tests.secure_objects_fixture import secure_objects
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.modelo.export_contracts import ModeloExportCommand
from cadrumo.application.modelo.export_projection import ModeloFicheroBoePublicReceipt
from cadrumo.core.result_disposition import ResultDisposition
from cadrumo.core.retencion_soportada import RetencionSoportadaClase
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.tests.env_scope import ready_clave_settings

from .m130_m100_annual_support import (
    BUCKET_ID,
    OPERATOR_SCOPE_PORTS,
    TAX_ID,
    export_revision_for_test,
    seed_prior_year_m100,
    verify_revision_for_test,
)
from .renta_persona_support import (
    PAYER_A,
    Persona,
    calculate_annual,
    record_certificate,
    register_refund_account,
    seed_profile,
    workflow_profile,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("operation")]

__all__ = ["secure_objects"]

_SALARIED = Persona(categories="trabajo")


@pytest.fixture
def bucket_id() -> str:
    return BUCKET_ID


def test_a_modelo_100_refund_receipt_and_event_carry_no_refund_election(
    secure_objects: SecureObjectRepository,
    tmp_path: Path,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    seed_profile(_SALARIED)
    seed_prior_year_m100(secure_objects)
    # Withholding well above any cuota on this income leaves a cuota diferencial to refund.
    record_certificate(
        operation,
        directory=tmp_path,
        payer=PAYER_A,
        income_class=RetencionSoportadaClase.TRABAJO,
        retencion="9000.00",
        importe_integro="24000.00",
    )
    register_refund_account(secure_objects)
    annual = calculate_annual(secure_objects)
    report = verify_revision_for_test(
        annual.calculation_revision_id,
        actor="renta-persona",
        workflow_profile=workflow_profile(_SALARIED),
        settings=ready_clave_settings(TAX_ID),
        operator_scope_ports=OPERATOR_SCOPE_PORTS,
    )
    assert report.granted_verificado_completo is True, report.findings
    events = BucketEventHistoryRepository(objects=secure_objects)

    receipt = export_revision_for_test(
        ModeloExportCommand(
            calculation_revision_id=annual.calculation_revision_id,
            output_path=tmp_path / "modelo-100.xml",
            actor="renta-persona",
        ),
        workflow_profile=workflow_profile(_SALARIED),
        export_ports=modelo_export_ports_for_test(
            bucket_id=BUCKET_ID, taxpayer_tax_id=TAX_ID, secure_objects=secure_objects, bucket_event=events
        ),
    )

    assert receipt.resolved_result_disposition is ResultDisposition.DEVOLUCION
    assert receipt.refund_election is None
    assert ModeloFicheroBoePublicReceipt.from_result(receipt).refund_election is None
    event = events.load().events[receipt.bucket_event_id]
    assert event.payload["resolved_result_disposition"] == ResultDisposition.DEVOLUCION.value
    assert "refund_election" not in event.payload
