"""Native profile mutation runner preserves exact CAS and settled-result truth."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.storage.custody.tests.automation_support import MemoryNativePort
from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import profile_authority_contexts
from cadrumo.application.user_profile.login_session import authenticate_profile_for_invocation
from cadrumo.application.user_profile.profile_operation_contracts import (
    ProfileFieldMutationOperationRequest,
    ProfileMutationOperationProjection,
)
from cadrumo.application.user_profile.profile_record_repository import ProfileRecordRepository
from cadrumo.application.user_profile.view_operation import ProfileViewFactItem, ProfileViewPageKind
from cadrumo.core.operations import OperationEffect, OperationFrontendProjection, OperationTerminalCondition
from cadrumo.domain.user_profile.setup_answers import PROFILE_OUTPUT_LANGUAGE_PATH
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.installation import installation
from cadrumo_client.transport.profile_mutations import ProfileMutationRunError, run_profile_mutation
from cadrumo_client.transport.windows import WindowsEndpoint

from ...adapters.tests.profile_worker_support import PROFILE_INPUT, owner_id, worker_profiles
from .served_runtime import SyntheticLogin, serving_runtime

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers"),
    pytest.mark.usefixtures("authority_operation"),
]


def _baseline(profile_id: object) -> tuple[int, str]:
    _, decode = profile_authority_contexts()
    authenticate_profile_for_invocation(
        name=str(profile_id),
        passphrase_callback=lambda: PROFILE_INPUT,
        profile_decode_context=decode,
    )
    try:
        record = ProfileRecordRepository.for_current_session(str(profile_id), profile_decode_context=decode).load(
            str(profile_id)
        )
        return record.record_revision, record.content_digest
    finally:
        close_active_bucket_session()


def test_tui_mutation_runner_projects_success_and_preserves_stale_conflict(tmp_path: Path) -> None:
    """A second intent pinned to the old encrypted revision cannot overwrite the first."""
    with worker_profiles(tmp_path) as (root, targets):
        profile_id = targets[0][0].binding.profile_id
        revision, digest = _baseline(profile_id)
        endpoint = WindowsEndpoint(storage_root=root)
        installation(storage_root=root, os_owner_id=owner_id(), storage_identity=endpoint.storage_identity)
        native = MemoryNativePort()
        with serving_runtime(
            endpoint,
            root,
            capture_login=lambda _channel: SyntheticLogin("profile-mutation-native-login"),
            secret_store=lambda: native,
            drain_seconds=15,
        ) as served:
            client = asyncio.run(
                FrontendClient.open(served.launch, profile_id=profile_id, frontend=OperationFrontendProjection.TUI)
            )
            with client:
                client.login_password(bytearray(PROFILE_INPUT.encode()))
                first = run_profile_mutation(
                    client,
                    ProfileFieldMutationOperationRequest(
                        profile_id=profile_id,
                        expected_revision=revision,
                        expected_content_digest=digest,
                        path=PROFILE_OUTPUT_LANGUAGE_PATH,
                        value="ca",
                    ),
                    timeout=60,
                )
                assert first.operation_id
                assert first.effect is OperationEffect.UPDATED
                assert type(first.projection) is ProfileMutationOperationProjection
                assert first.projection.profile_id == profile_id and first.projection.record_revision > revision
                with pytest.raises(ProfileMutationRunError) as failure:
                    run_profile_mutation(
                        client,
                        ProfileFieldMutationOperationRequest(
                            profile_id=profile_id,
                            expected_revision=revision,
                            expected_content_digest=digest,
                            path=PROFILE_OUTPUT_LANGUAGE_PATH,
                            value="hu",
                        ),
                        timeout=60,
                    )
                assert failure.value.operation_id
                assert failure.value.reason == "REFUSED_PROFILE_STALE_REVISION"
                assert failure.value.terminal_condition is OperationTerminalCondition.REFUSED
                assert failure.value.effect is OperationEffect.NONE
                # The refusal names the revision a re-read finds, so the caller retries against it.
                assert failure.value.detail is not None
                stale_context = {entry.key: entry.value for entry in failure.value.detail.context}
                assert stale_context["current_revision"] == str(first.projection.record_revision)
                assert stale_context["expected_revision"] == str(revision)
                viewed = client.read_profile_view((ProfileViewPageKind.FACTS,), timeout=60)
                facts = viewed.items(ProfileViewPageKind.FACTS)
                assert viewed.record_revision == first.projection.record_revision
                unchanged = run_profile_mutation(
                    client,
                    ProfileFieldMutationOperationRequest(
                        profile_id=profile_id,
                        expected_revision=viewed.record_revision,
                        expected_content_digest=viewed.content_digest,
                        path=PROFILE_OUTPUT_LANGUAGE_PATH,
                        value="ca",
                    ),
                    timeout=60,
                )
                assert unchanged.effect is OperationEffect.NONE
                assert unchanged.projection.record_revision == viewed.record_revision
                assert any(
                    isinstance(item, ProfileViewFactItem)
                    and item.path == PROFILE_OUTPUT_LANGUAGE_PATH
                    and item.value == "ca"
                    for item in facts
                )
