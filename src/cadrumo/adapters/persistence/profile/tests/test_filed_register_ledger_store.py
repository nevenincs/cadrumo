"""The register ledger through the real encrypted profile store."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.filed_register_ledger import FiledRegisterLedgerRepository
from cadrumo.adapters.persistence.profile.tests.profile_registration import register_minimal_profile
from cadrumo.adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from cadrumo.adapters.persistence.storage.secure_object_namespaces import LIVE_FILED_REGISTER_LEDGER_NAMESPACE
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import open_test_profile_session
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root
from cadrumo.application.live.expedientes_ports import ExpedientesDeclaration
from cadrumo.application.live.filed_register_ledger import FiledRegisterLedger
from cadrumo.application.live.filed_register_sweep import (
    FiledRegisterAnswerKind,
    FiledRegisterFailureReason,
    FiledRegisterSweepResult,
    filed_register_answer,
)
from cadrumo.core.period import Period
from cadrumo.core.time.clock import today_madrid

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BUCKET_ID = "11111111-1111-4111-8111-111111111111"
_YEAR = today_madrid().year - 2
_ASKED_AT = datetime(_YEAR + 2, 3, 4, 9, 30, tzinfo=UTC)


@pytest.fixture
def active_profile(tmp_path: Path) -> Iterator[None]:
    """Bind a real isolated encrypted profile bucket for one test."""
    with isolated_profile_storage_root(tmp_path=tmp_path), open_test_profile_session(_BUCKET_ID):
        register_minimal_profile(profile_id=_BUCKET_ID)
        yield


def _ledger() -> FiledRegisterLedger:
    row = ExpedientesDeclaration(
        modelo="303",
        ejercicio=_YEAR,
        period=Period.from_year_and_code(_YEAR, "1T"),
        expediente_id="00000000000000000001",
        estado="ALTA",
        presented_at=_ASKED_AT,
        justificante_link_text="Ver",
    )
    sweep = FiledRegisterSweepResult(
        answers=(
            filed_register_answer("303", _YEAR, FiledRegisterAnswerKind.ROWS, rows=(row,)),
            filed_register_answer("390", _YEAR, FiledRegisterAnswerKind.NOT_READABLE_WITH_SIGN_IN),
            filed_register_answer("130", _YEAR + 2, FiledRegisterAnswerKind.NOT_OFFERED),
            filed_register_answer(
                "111", _YEAR, FiledRegisterAnswerKind.FAILED, failure_reason=FiledRegisterFailureReason.TIMEOUT
            ),
            filed_register_answer("115", _YEAR, FiledRegisterAnswerKind.NOT_ASKED),
        ),
        offered_modelos=("111", "303", "390"),
    )
    return FiledRegisterLedger().with_sweep(sweep, asked_at=_ASKED_AT, sign_in_method="certificate")


@pytest.mark.usefixtures("active_profile")
def test_a_profile_with_no_ledger_reads_an_empty_one() -> None:
    assert FiledRegisterLedgerRepository().load() == FiledRegisterLedger()


@pytest.mark.usefixtures("active_profile")
def test_every_kind_of_answer_survives_the_encrypted_round_trip_and_a_later_store_replaces_it() -> None:
    ledger = _ledger()
    repository = FiledRegisterLedgerRepository()

    repository.store(ledger)

    loaded = FiledRegisterLedgerRepository().load()
    assert loaded == ledger
    assert {stored.answer.kind for stored in loaded.answers} == {
        FiledRegisterAnswerKind.ROWS,
        FiledRegisterAnswerKind.NOT_READABLE_WITH_SIGN_IN,
        FiledRegisterAnswerKind.NOT_OFFERED,
        FiledRegisterAnswerKind.FAILED,
    }
    assert loaded.planned_at == _ASKED_AT

    repository.store(FiledRegisterLedger(offered_modelos=("303",)))
    assert FiledRegisterLedgerRepository().load() == FiledRegisterLedger(offered_modelos=("303",))


@pytest.mark.usefixtures("active_profile")
def test_the_ledger_is_stored_encrypted_under_its_own_namespace() -> None:
    repository = FiledRegisterLedgerRepository()
    repository.store(_ledger())

    stored = secure_object_repository_for_bucket(_BUCKET_ID).load(
        LIVE_FILED_REGISTER_LEDGER_NAMESPACE.namespace,
        "filed-register",
        expected_class=LIVE_FILED_REGISTER_LEDGER_NAMESPACE.sensitivity,
        max_supported_version=LIVE_FILED_REGISTER_LEDGER_NAMESPACE.schema_version,
    )
    assert stored is not None
