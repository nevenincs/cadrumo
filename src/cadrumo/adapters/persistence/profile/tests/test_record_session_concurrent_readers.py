"""Concurrent first readers of a signed-in profile share one record session.

Right after a sign-in a background reader and the first operation both find no
record session. Installing one closes the session it replaces, so if each
derived its own, the second install would close the first reader's session
before it decrypts. The profile, its custody session and the decryption are
real; only the moment between deriving and installing is held open.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from contextvars import copy_context
from threading import Barrier, BrokenBarrierError
from uuid import UUID

import pytest

from cadrumo.adapters.persistence.profile.tests.profile_registration import register_minimal_profile
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    open_test_profile_session,
    profile_authority_contexts,
)
from cadrumo.adapters.persistence.storage.tests.profile_storage_root_fixture import isolated_profile_storage_fixture
from cadrumo.application.user_profile import profile_record_repository
from cadrumo.application.user_profile.capsule_record import ProfileRecordSession
from cadrumo.application.user_profile.profile_record_repository import (
    ProfileRecordRepository,
    close_active_profile_record_session,
    require_profile_record_session,
)
from cadrumo.domain.calculations.registry.authority_artifact import ProfileDecodeContext

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]

_PROFILE_ID = "3f3f3f3f-3f3f-4f3f-8f3f-3f3f3f3f3f3f"
_READERS = 2
_OTHER_DERIVATION_SECONDS = 1.0

_isolated_storage = isolated_profile_storage_fixture()


def test_readers_that_both_find_no_session_share_one_live_session(monkeypatch: pytest.MonkeyPatch) -> None:
    _, decode_context = profile_authority_contexts()
    derive = profile_record_repository._record_session_from_live_custody_session
    started, both_derived, both_resolved = Barrier(_READERS), Barrier(_READERS), Barrier(_READERS)
    derived: list[ProfileRecordSession | None] = []

    def derive_then_wait_for_the_other_reader(
        profile_id: UUID, *, profile_decode_context: ProfileDecodeContext
    ) -> ProfileRecordSession | None:
        session = derive(profile_id, profile_decode_context=profile_decode_context)
        derived.append(session)
        # Neither derivation installs until both exist. The wait lapses when the other reader may not derive.
        with suppress(BrokenBarrierError):
            both_derived.wait(_OTHER_DERIVATION_SECONDS)
        return session

    def read() -> tuple[ProfileRecordSession, str]:
        started.wait(30)
        session = require_profile_record_session(_PROFILE_ID, profile_decode_context=decode_context)
        both_resolved.wait(30)
        return session, str(ProfileRecordRepository(session=session).load(_PROFILE_ID).profile_id)

    with open_test_profile_session(_PROFILE_ID):
        register_minimal_profile(profile_id=_PROFILE_ID, display_name="concurrent-readers")
        close_active_profile_record_session()
        monkeypatch.setattr(
            profile_record_repository,
            "_record_session_from_live_custody_session",
            derive_then_wait_for_the_other_reader,
        )
        with ThreadPoolExecutor(max_workers=_READERS) as pool:
            readers = [pool.submit(copy_context().run, read) for _ in range(_READERS)]
            (first, first_read), (second, second_read) = (reader.result(60) for reader in readers)

        assert first is second
        assert not first.closed
        assert derived == [first]
        assert first_read == second_read == _PROFILE_ID
