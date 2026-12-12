"""A supervised overview status read reports each finished capture step as progress."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import seed_test_profile_record
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.public_period import PublicPeriod
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.overview.read_operation import (
    build_overview_read_definition,
    build_overview_read_registration,
)
from cadrumo.application.overview.read_request import OverviewReadKind, OverviewReadRequest
from cadrumo.application.user_profile.tests.persona_profile_facts import persona_facts_beneath
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.operations import (
    OperationEffect,
    OperationEventKind,
    OperationLifecycle,
    profile_operation_subject,
)
from cadrumo.core.period import Period
from cadrumo.core.time.clock import today_madrid
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.user_profile.tests.profile_creation_authority import profile_creation_context_for_test
from cadrumo.domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record

from ..overview_read_composition import build_overview_read_ports
from .supervised_operation_rig import build_supervised_operation, run_to_terminal

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_BUCKET_ID = "0f0f0f0f-0000-4000-8000-00000000c0de"
_CLOCK = datetime.now(UTC).replace(microsecond=0)
_FACTS: tuple[UserProfileFact, ...] = persona_facts_beneath(
    (
        UserProfileFact(path="identity.tax_id", value="12345678Z"),
        UserProfileFact(path="identity.name", value="Test"),
        UserProfileFact(path="identity.surnames", value="Operator"),
        UserProfileFact(path="activities.description", value="design"),
    )
)


def _period_or_none(with_period: bool) -> PublicPeriod | None:
    return PublicPeriod.from_period(Period.from_year_and_code(today_madrid().year, "1T")) if with_period else None


@pytest.mark.parametrize(
    ("with_period", "total"),
    [pytest.param(False, 4, id="profile-status"), pytest.param(True, 3, id="period-status")],
)
def test_a_status_read_reports_each_finished_step_before_declaring_no_effect(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation, with_period: bool, total: int
) -> None:
    definition = build_overview_read_definition(OverviewReadKind.STATUS, build_overview_read_ports)
    registry = OperationRegistry(
        definitions=(definition,), public_registrations=(build_overview_read_registration(definition),)
    )
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID, label="status progress") as profile:
        seed_test_profile_record(
            create_user_profile_record(
                setup_state=ProfileSetupState.COMPLETE,
                profile_id=_BUCKET_ID,
                facts=_FACTS,
                created_at=_CLOCK,
                updated_at=_CLOCK,
                context=profile_creation_context_for_test(),
            ),
        )
        _, _, _, supervisor, _ = build_supervised_operation(
            tmp_path=tmp_path,
            objects=profile.repository,
            authority=authority_operation,
            registry=registry,
            now=_CLOCK,
        )
        request = OperationRequest(
            definition_id=definition.definition_id,
            subject_ref=profile_operation_subject(_BUCKET_ID),
            payload=OverviewReadRequest(
                profile_id=UUID(_BUCKET_ID),
                kind=OverviewReadKind.STATUS,
                output_language=OutputLanguage.EN,
                period=_period_or_none(with_period),
            ),
        )

        async def run():
            operation_id = await supervisor.submit(request, operation_id="3" * 64)
            snapshot = await run_to_terminal(supervisor, operation_id)
            return snapshot, (await supervisor.replay(operation_id, 0, limit=100)).events

        snapshot, events = asyncio.run(run())

    assert snapshot.lifecycle is OperationLifecycle.TERMINAL
    assert snapshot.effect is OperationEffect.NONE
    progress = [
        (event.sequence, event.completed, event.total) for event in events if event.kind is OperationEventKind.PROGRESS
    ]
    assert [(completed, reported_total) for _, completed, reported_total in progress] == [
        (completed, total) for completed in range(total + 1)
    ]
    effects = [event.sequence for event in events if event.kind is OperationEventKind.EFFECT]
    assert effects
    assert progress[-1][0] < effects[0]
