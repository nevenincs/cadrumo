"""Creating a declaration on a fresh profile names every profile fact it still owes, in one refusal.

A profile that has just been created states nothing. ``modelo.work.create``
for the annual IVA summary used to refuse one readiness layer at a time: the
filing baseline, then the IVA questions the regime opens, then the
large-company answer, then the activity facts, then the declared-complete
setup, so the filer learned the next gap only after filling in the last. The
creation refusal now names every fact the readiness gates owe at once, with a
door to each and the declare-complete door last, and names apart the facts
that may follow from how the asked ones are answered. Filling in exactly what
it asks either creates the work or is refused for no more than those declared
follow-ups, and filling those in creates it.

Real encrypted store, real published authority, the production create
definition under a real supervisor, every filing year of the support envelope.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import BaseModel
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.operations.tests.supervision_support import run_to_settlement
from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import seed_test_profile_record
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.modelo.action_errors import ModeloProfileReadinessError
from cadrumo.application.modelo.work_create_operation import (
    MODELO_WORK_CREATE_OPERATION_DEFINITION_ID,
    ModeloWorkCreateRequest,
    build_modelo_work_create_definition,
    build_modelo_work_create_registration,
)
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.application.operations.error_detail import OperationErrorDetailV1, operation_error_detail_schema
from cadrumo.application.operations.frontend_requests import (
    OperationResultProjectionRequestV1,
    OperationResultProjectionSuccessV1,
)
from cadrumo.application.operations.models import OperationRequest, OperationTerminalReceipt
from cadrumo.application.operations.next_step import (
    OperationCompleteProfileSetupStepV1,
    OperationOpenProfileFieldStepV1,
)
from cadrumo.application.operations.public_period import PublicPeriod
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.user_profile.tests.persona_profile_facts import persona_profile_facts
from cadrumo.application.user_profile.validation import reject_invalid_profile_facts
from cadrumo.core.errors.error_codes import get_registered_error_code
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.form_codes import form_for_role
from cadrumo.domain.user_profile.errors import ProfileSchemaValidationError
from cadrumo.domain.user_profile.values import (
    ProfileSetupState,
    UserProfileFact,
    create_user_profile_record,
    section_field_key,
)
from cadrumo.entrypoints.tests.dependency_operation_gating_support import supervisor_with_projections

from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_supported_filing_years

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_BUCKET = "44444444-4444-4444-8444-444444440268"
_T0 = datetime(filing_year_envelope().horizon, 4, 2, 9, 0, tzinfo=UTC)
#: A natural person carrying on a business under the general IVA regime: a filer the 390 is for.
_PERSONA = "autonomo-fontanero"


def _envelope_years() -> tuple[int, ...]:
    support = published_supported_filing_years()
    assert support is not None
    return tuple(sorted(support.years))


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        yield profile.repository


class _Filer:
    """The fresh profile, filled in only with what each refusal asks, from the persona's own answers."""

    def __init__(self, operation: PinnedAuthorityOperation) -> None:
        self._operation = operation
        self._answers = persona_profile_facts(_PERSONA)
        self.stated: dict[str, UserProfileFact] = {}
        self.complete = False
        self._store()

    def answer(self, paths: list[str]) -> None:
        for path in paths:
            # A row-held fact is asked by its field address and stored on its row.
            found = [fact for fact in self._answers if path in {fact.path, section_field_key(fact.path)}]
            assert found, f"the persona has no answer to {path}"
            self.stated.update((fact.path, fact) for fact in found)
        self._store()

    def declare_setup_complete(self) -> None:
        """Take the declare-complete door, which refuses while the setup still owes a fact."""
        try:
            reject_invalid_profile_facts(
                _BUCKET,
                tuple(self.stated.values()),
                require_complete=True,
                schema=self._operation.profile_decode_context().schema,
                authority=pinned_operation_for_tests(),
            )
        except ProfileSchemaValidationError:
            return
        self.complete = True
        self._store()

    def _store(self) -> None:
        seed_test_profile_record(
            create_user_profile_record(
                setup_state=ProfileSetupState.COMPLETE if self.complete else ProfileSetupState.INCOMPLETE,
                profile_id=_BUCKET,
                facts=tuple(self.stated.values()),
                created_at=_T0,
                updated_at=_T0,
                context=self._operation.profile_create_context(),
            )
        )


class _Creator:
    """The production create definition, settled under a fresh supervisor for each attempt."""

    def __init__(
        self, secure_objects: SecureObjectRepository, tmp_path: Path, operation: PinnedAuthorityOperation
    ) -> None:
        self._objects = secure_objects
        self._tmp_path = tmp_path
        self._operation = operation
        self.work_units = WorkUnitCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects)
        ports = WorkLifecyclePorts(
            work_unit_repository=self.work_units,
            bucket_event_repository=BucketEventHistoryRepository(objects=secure_objects),
        )
        definition = build_modelo_work_create_definition(lambda: ports)
        registration = build_modelo_work_create_registration(definition)
        self._registry = OperationRegistry(definitions=(definition,), public_registrations=(registration,))
        self._digest = registration.contract.definition_contract_digest
        self._attempt = 0

    def _root(self) -> Path:
        self._attempt += 1
        root = self._tmp_path / f"attempt-{self._attempt}"
        root.mkdir()
        return root

    def settle(self, request: OperationRequest[BaseModel]) -> OperationErrorDetailV1 | None:
        """The refusal's served detail, read the way another process reads it, or ``None`` when the work was created."""
        assert not self.work_units.load().work_units
        supervisor, projections = supervisor_with_projections(
            tmp_path=self._root(),
            profile_objects=self._objects,
            authority_operation=self._operation,
            registry=self._registry,
        )

        async def submit() -> tuple[OperationTerminalReceipt, OperationErrorDetailV1 | None]:
            operation_id = await supervisor.submit(request, operation_id="5" * 64)
            terminal = await run_to_settlement(supervisor, operation_id)
            receipt = terminal.terminal_receipt
            assert receipt is not None
            if receipt.condition is not OperationTerminalCondition.REFUSED:
                return receipt, None
            resolved = await projections.resolve(
                OperationResultProjectionRequestV1(
                    operation_id=operation_id,
                    terminal_revision=terminal.revision,
                    definition_contract_digest=self._digest,
                    result_schema=operation_error_detail_schema(),
                ),
                OperationErrorDetailV1,
            )
            assert isinstance(resolved, OperationResultProjectionSuccessV1), resolved
            assert isinstance(resolved.projection, OperationErrorDetailV1)
            return receipt, resolved.projection

        receipt, detail = asyncio.run(submit())
        if detail is None:
            assert receipt.condition is OperationTerminalCondition.SUCCEEDED, receipt
            assert len(self.work_units.load().work_units) == 1
            return None
        assert receipt.effect is OperationEffect.NONE
        assert detail.error_code == get_registered_error_code(ModeloProfileReadinessError).code
        assert not self.work_units.load().work_units
        return detail


def _request(modelo: str, year: int) -> OperationRequest[BaseModel]:
    return OperationRequest[BaseModel](
        definition_id=MODELO_WORK_CREATE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET),
        payload=ModeloWorkCreateRequest(
            profile_id=UUID(_BUCKET),
            modelo=modelo,
            period=PublicPeriod(filing_year=year, code="0A"),
            actor="operator-A",
        ),
    )


def _asked(detail: OperationErrorDetailV1) -> tuple[list[str], bool]:
    """The profile facts a refusal opens a door to, and whether it serves the declare-complete door last."""
    assert detail.next_step is not None
    steps = [detail.next_step, *detail.further_steps]
    paths = [step.path for step in steps if isinstance(step, OperationOpenProfileFieldStepV1)]
    setup = [index for index, step in enumerate(steps) if isinstance(step, OperationCompleteProfileSetupStepV1)]
    assert setup in ([], [len(steps) - 1]), steps
    assert len(paths) + len(setup) == len(steps), steps
    assert len(paths) == len(set(paths)), paths
    return paths, bool(setup)


def _labels(detail: OperationErrorDetailV1, name: str) -> set[str]:
    return {label for label in detail.context_mapping().get(name, "").split(", ") if label}


@pytest.mark.parametrize("year", _envelope_years())
def test_a_fresh_profile_is_asked_every_fact_at_once_and_then_only_the_declared_follow_ups(
    secure_objects: SecureObjectRepository, tmp_path: Path, year: int, *, operation: PinnedAuthorityOperation
) -> None:
    modelo = form_for_role("iva.annual_summary", authority=operation)
    filer = _Filer(operation)
    creator = _Creator(secure_objects, tmp_path, operation)

    first = creator.settle(_request(modelo, year))
    assert first is not None
    asked, setup_door = _asked(first)
    followups = _labels(first, "profile_followups")
    # Layers that used to come one refusal at a time: the filing baseline, the
    # taxpayer model and the IVA regime the projection needs, together.
    assert {"identity.tax_id", "iva.regime", "taxpayer_type.entity_type"} <= set(asked), asked
    assert setup_door
    assert len(_labels(first, "profile_requirements")) == len(asked)
    # What the regime and the activity may open is named beside them, not hidden.
    assert followups
    assert first.refusal_words is not None
    assert first.context_mapping()["profile_followups"] in first.refusal_words

    filer.answer(asked)
    filer.declare_setup_complete()
    second = creator.settle(_request(modelo, year))
    if second is None:
        return
    asked_again, _ = _asked(second)
    assert asked_again, second
    assert not set(asked_again) & set(asked)
    assert _labels(second, "profile_requirements") <= followups, (followups, second.context_mapping())

    filer.answer(asked_again)
    filer.declare_setup_complete()
    assert filer.complete
    assert creator.settle(_request(modelo, year)) is None
