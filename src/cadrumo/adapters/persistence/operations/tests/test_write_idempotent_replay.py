"""A keyed write replays its first operation and refuses a changed payload under the same key.

Each case builds the real registered definition and runs the production
supervisor over the real journal, lease and encrypted operand stores. The
declared replay policy must say what the supervisor does: a write whose
submission resolves a repeated key to its first operation declares
``IDEMPOTENT_SUBMIT``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest
from pydantic import BaseModel

from cadrumo.adapters.persistence.storage.errors import RepositoryError
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.invoices.catalogue_intake_contracts import InvoiceImportStreamRequest
from cadrumo.application.invoices.catalogue_intake_operation import (
    build_invoice_import_stream_definition,
    build_invoice_intake_registration,
)
from cadrumo.application.invoices.catalogue_intake_operation_ports import InvoiceIntakePortsFactory
from cadrumo.application.ledger.action_ports import LedgerActionPortsFactory
from cadrumo.application.ledger.evidence_add_operation import (
    LedgerEvidenceAddStreamRequest,
    build_ledger_evidence_add_definition,
    build_ledger_evidence_add_registration,
)
from cadrumo.application.ledger.evidence_ports import LedgerEvidencePortsFactory
from cadrumo.application.ledger.import_operation import LedgerImportOperationPortsFactory, LedgerImportStreamRequest
from cadrumo.application.ledger.import_stream_operation import (
    build_ledger_import_stream_definition,
    build_ledger_import_stream_registration,
)
from cadrumo.application.ledger.link_operation import (
    LEDGER_LINK_OPERATION_DEFINITION_ID,
    LedgerLinkRequest,
    build_ledger_link_definition,
    build_ledger_link_registration,
)
from cadrumo.application.modelo.calculation_action_ports import CalculationActionPortsFactory
from cadrumo.application.modelo.local_observation_contracts import (
    MODELO_LOCAL_OBSERVATION_OPERATION_DEFINITION_ID,
    ModeloLocalObservationCasillaValue,
    ModeloLocalObservationMutationRequest,
)
from cadrumo.application.modelo.local_observation_operation import (
    build_modelo_local_observation_definition,
    build_modelo_local_observation_registration,
)
from cadrumo.application.operations.capabilities import OperationReplayPolicy
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.operation_definition import OperationDefinition
from cadrumo.application.operations.public_period import PublicPeriod
from cadrumo.application.operations.registry import OperationPublicDefinitionRegistrationV1, OperationRegistry
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.core.operations import OperationLifecycle, profile_operation_subject
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.iva.schema import InvoiceKind
from cadrumo_client.contracts.access_refusals import AccessDenialCode

from .supervisor_test_support import operation_repositories, operation_supervisor

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")
_KEY = "retry-after-lost-response"


@dataclass(frozen=True, slots=True)
class _KeyedWrite:
    definition: Callable[[], OperationDefinition]
    registration: Callable[[OperationDefinition], OperationPublicDefinitionRegistrationV1]
    definition_id: str
    payload: Callable[[str], BaseModel]


def _unused[FactoryT](factory_type: type[FactoryT]) -> FactoryT:
    """A port factory submission never calls: only execution builds ports."""
    del factory_type
    return cast(FactoryT, cast(object, lambda **_kwargs: None))


def _observation(value: str) -> BaseModel:
    return ModeloLocalObservationMutationRequest(
        profile_id=_PROFILE,
        action="record",
        modelo="303",
        period=PublicPeriod(filing_year=filing_year_envelope().horizon, code="1T"),
        casilla_values=(ModeloLocalObservationCasillaValue(casilla_id="25", value=value),),
        reason="filed figure",
    )


def _link(invoice_id: str) -> BaseModel:
    return LedgerLinkRequest(profile_id=_PROFILE, transaction_id="tx0001", invoice_id=invoice_id)


_WRITES = {
    "modelo.observation.local": _KeyedWrite(
        definition=lambda: build_modelo_local_observation_definition(_unused(CalculationActionPortsFactory)),
        registration=build_modelo_local_observation_registration,
        definition_id=MODELO_LOCAL_OBSERVATION_OPERATION_DEFINITION_ID,
        payload=_observation,
    ),
    "ledger.link": _KeyedWrite(
        definition=lambda: build_ledger_link_definition(_unused(LedgerActionPortsFactory)),
        registration=build_ledger_link_registration,
        definition_id=LEDGER_LINK_OPERATION_DEFINITION_ID,
        payload=_link,
    ),
}
_FIRST = {"modelo.observation.local": "1.00", "ledger.link": "inv0001"}
_CHANGED = {"modelo.observation.local": "2.00", "ledger.link": "inv0002"}


def _request(write: _KeyedWrite, payload: BaseModel) -> OperationRequest[BaseModel]:
    return OperationRequest[BaseModel](
        definition_id=write.definition_id,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=payload,
        idempotency_key=_KEY,
    )


@pytest.mark.parametrize("name", sorted(_WRITES))
def test_the_write_declares_the_replay_its_submission_performs(name: str) -> None:
    assert _WRITES[name].definition().capabilities.replay is OperationReplayPolicy.IDEMPOTENT_SUBMIT


@pytest.mark.parametrize("refuse_first", [False, True], ids=["first-pending", "first-refused"])
@pytest.mark.parametrize("name", sorted(_WRITES))
def test_a_repeated_key_returns_the_first_operation_and_a_changed_payload_is_refused(
    tmp_path: Path, name: str, *, refuse_first: bool
) -> None:
    write = _WRITES[name]
    definition = write.definition()
    registry = OperationRegistry(definitions=(definition,), public_registrations=(write.registration(definition),))
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        journal, leases, operands = operation_repositories(
            storage_root=tmp_path / "durable-state", profile_objects=profile.repository
        )
        supervisor = operation_supervisor(
            registry=registry,
            journal=journal,
            leases=leases,
            operands=operands,
            owner_id="1" * 64,
            token="2" * 64,
        )
        first = asyncio.run(supervisor.submit(_request(write, write.payload(_FIRST[name])), operation_id="3" * 64))
        if refuse_first:
            asyncio.run(
                supervisor.settle_refused_start(first, ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED))
            )
            assert asyncio.run(journal.load(first)).lifecycle is OperationLifecycle.TERMINAL

        replayed = asyncio.run(supervisor.submit(_request(write, write.payload(_FIRST[name])), operation_id="4" * 64))
        assert replayed == first == "3" * 64

        with pytest.raises(RepositoryError, match="bound to a different request"):
            asyncio.run(supervisor.submit(_request(write, write.payload(_CHANGED[name])), operation_id="5" * 64))
        for refused_id in ("4" * 64, "5" * 64):
            with pytest.raises(RepositoryError):
                asyncio.run(journal.load(refused_id))


_STREAMED: dict[
    str,
    tuple[
        Callable[[], OperationDefinition],
        Callable[[OperationDefinition], OperationPublicDefinitionRegistrationV1],
        BaseModel,
    ],
] = {
    "ledger.evidence.add-stream": (
        lambda: build_ledger_evidence_add_definition(_unused(LedgerEvidencePortsFactory), streamed=True),
        build_ledger_evidence_add_registration,
        LedgerEvidenceAddStreamRequest(profile_id=_PROFILE, source_path="invoice.pdf"),
    ),
    "ledger.import-stream": (
        lambda: build_ledger_import_stream_definition(_unused(LedgerImportOperationPortsFactory)),
        build_ledger_import_stream_registration,
        LedgerImportStreamRequest(profile_id=_PROFILE),
    ),
    "ledger.invoice.import-stream": (
        lambda: build_invoice_import_stream_definition(_unused(InvoiceIntakePortsFactory)),
        build_invoice_intake_registration,
        InvoiceImportStreamRequest(profile_id=_PROFILE, kind=InvoiceKind.RECEIVED),
    ),
}


@pytest.mark.parametrize("name", sorted(_STREAMED))
def test_a_streamed_write_refuses_a_key_its_one_use_document_could_not_be_bound_to(tmp_path: Path, name: str) -> None:
    """The document arrives after admission, so a key would return the first operation for another document."""
    build_definition, build_registration, payload = _STREAMED[name]
    definition = build_definition()
    assert definition.definition_id == name
    assert definition.ephemeral_secret is not None
    assert definition.capabilities.replay is OperationReplayPolicy.NONE
    registry = OperationRegistry(definitions=(definition,), public_registrations=(build_registration(definition),))
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        journal, leases, operands = operation_repositories(
            storage_root=tmp_path / "durable-state", profile_objects=profile.repository
        )
        supervisor = operation_supervisor(
            registry=registry, journal=journal, leases=leases, operands=operands, owner_id="1" * 64, token="2" * 64
        )

        def submit(key: str | None, operation_id: str) -> str:
            request = OperationRequest[BaseModel](
                definition_id=name,
                subject_ref=profile_operation_subject(str(_PROFILE)),
                payload=payload,
                idempotency_key=key,
            )
            return asyncio.run(supervisor.submit(request, operation_id=operation_id))

        with pytest.raises(ValueError, match="refuses an idempotency key"):
            submit(_KEY, "3" * 64)
        with pytest.raises(RepositoryError):
            asyncio.run(journal.load("3" * 64))

        first = submit(None, "4" * 64)
        asyncio.run(
            supervisor.settle_refused_start(first, ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED))
        )
        # A retry under a key, whatever document it would carry, is refused and never names the first operation.
        with pytest.raises(ValueError, match="refuses an idempotency key"):
            submit(_KEY, "5" * 64)
        with pytest.raises(RepositoryError):
            asyncio.run(journal.load("5" * 64))
