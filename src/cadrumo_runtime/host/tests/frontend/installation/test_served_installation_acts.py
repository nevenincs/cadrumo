"""A served form runs its act through the real client and a real runtime, and serves how it settled."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from pydantic import SecretStr

from cadrumo.application.storage_management.errors import StorageReclaimUnconfirmedError
from cadrumo.core.errors.error_codes import get_registered_error_code
from cadrumo.core.i18n.render import tr
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.core.storage_taxonomy import StorageArea
from cadrumo.entrypoints.installation.result_document import area_label, count_text
from cadrumo.entrypoints.installation.served import (
    InstallationActInputV1,
    InstallationActOutcomeV1,
    perform_served_act,
)
from cadrumo.entrypoints.installation.texts import act_label, field_label
from cadrumo_client.contracts.installation_requests import InstallationAct
from cadrumo_runtime.host.tests.installation_runtime import FAULT_TEXT

from ..tui.entrypoints.tui.installation.tests.runtime_support import (
    RECLAIMABLE_ENTRIES,
    ServedRuntime,
    serving_test_acts,
    source_digest_of,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires real Windows protected pipes"),
]

_FRONTEND = OperationFrontendProjection.DESKTOP
_TYPED = "synthetic-served-passphrase-41c9"


async def _run(served: ServedRuntime, document: InstallationActInputV1) -> InstallationActOutcomeV1:
    return await perform_served_act(document, open_client=served.open_client, frontend=_FRONTEND, hold_secret=None)


@pytest.mark.asyncio
async def test_a_read_act_settles_at_once_with_its_worded_table(tmp_path: Path) -> None:
    with serving_test_acts(tmp_path) as served:
        outcome = await _run(served, InstallationActInputV1(act=InstallationAct.STORAGE_INVENTORY))

        assert served.acts.inventories == [None]
    assert outcome.stage == "settled" and outcome.tone == "success"
    assert outcome.status == tr("tui.installation.status.completed")
    table = next(section.table for section in outcome.sections if section.table is not None)
    assert len(table.rows) == 1
    assert table.rows[0][0] == area_label(StorageArea.CACHE) and table.rows[0][2] == count_text(RECLAIMABLE_ENTRIES)
    assert not outcome.may_have_changed_records
    assert "request_id" not in outcome.model_dump_json() and str(served.root) not in outcome.model_dump_json()


@pytest.mark.asyncio
async def test_a_changing_act_is_previewed_unconfirmed_and_runs_only_when_confirmed(tmp_path: Path) -> None:
    refusal = get_registered_error_code(StorageReclaimUnconfirmedError).code
    would_remove = tr(
        "tui.installation.result.storage_reclaim.would_remove",
        area=area_label(StorageArea.CACHE),
        entries=count_text(RECLAIMABLE_ENTRIES),
    )
    with serving_test_acts(tmp_path) as served:
        preview = await _run(
            served, InstallationActInputV1(act=InstallationAct.STORAGE_RECLAIM, values={"area": "cache"})
        )
        assert served.acts.reclaims == [(StorageArea.CACHE, False)]
        confirmed = await _run(
            served,
            InstallationActInputV1(act=InstallationAct.STORAGE_RECLAIM, values={"area": "cache"}, confirmed=True),
        )
        assert served.acts.reclaims == [(StorageArea.CACHE, False), (StorageArea.CACHE, True)]

    assert preview.stage == "preview" and preview.tone == "warning"
    assert preview.status == tr("tui.installation.status.refused") and refusal not in preview.model_dump_json()
    assert [line for section in preview.sections for line in section.lines] == [would_remove]
    assert not preview.may_have_changed_records
    assert confirmed.stage == "settled" and confirmed.tone == "success"
    assert confirmed.may_have_changed_records
    rows = [(row.label, row.value) for section in confirmed.sections for row in section.rows]
    assert (tr("tui.installation.result.storage_reclaim.removed"), count_text(RECLAIMABLE_ENTRIES)) in rows


@pytest.mark.asyncio
async def test_an_act_that_changes_nothing_even_confirmed_is_not_previewed(tmp_path: Path) -> None:
    with serving_test_acts(tmp_path) as served:
        assessed = await _run(served, InstallationActInputV1(act=InstallationAct.REPAIR_PROFILE))
        clearing = await _run(
            served, InstallationActInputV1(act=InstallationAct.REPAIR_PROFILE, values={"clear_active": True})
        )

        assert served.acts.repairs == [(None, False, False), (None, True, False)]
    assert assessed.stage == "settled" and assessed.tone == "success"
    assert clearing.stage == "preview" and clearing.status == tr("tui.installation.status.preview")


@pytest.mark.asyncio
async def test_an_import_reads_its_source_first_and_its_passphrase_reaches_only_the_secret_frame(
    tmp_path: Path,
) -> None:
    source = str(tmp_path / "backup.tar")
    with serving_test_acts(tmp_path) as served:
        outcome = await _run(
            served,
            InstallationActInputV1(
                act=InstallationAct.ARCHIVE_IMPORT,
                values={"label": "Restored", "path": source},
                passphrase=SecretStr(_TYPED),
            ),
        )

        assert served.acts.prepared == [("Restored", source)]
        assert served.acts.imported == [("Restored", source, source_digest_of(source))]
        assert served.acts.passphrases == [_TYPED]
    assert outcome.stage == "settled" and outcome.tone == "success"
    assert _TYPED not in outcome.model_dump_json()


@pytest.mark.asyncio
async def test_an_incomplete_form_names_its_fields_and_sends_nothing(tmp_path: Path) -> None:
    with serving_test_acts(tmp_path) as served:
        outcome = await _run(served, InstallationActInputV1(act=InstallationAct.STORAGE_RECLAIM))

        assert served.acts.reclaims == []
    assert outcome.stage == "invalid" and outcome.tone == "error"
    assert [(field.name, field.label) for field in outcome.invalid_fields] == [("area", field_label("area"))]
    assert outcome.status == tr("tui.installation.status.invalid_fields", fields=field_label("area"))


@pytest.mark.asyncio
async def test_a_refused_reset_a_fault_and_an_unserved_act_serve_what_the_runtime_said(tmp_path: Path) -> None:
    with serving_test_acts(tmp_path) as served:
        reset = await _run(served, InstallationActInputV1(act=InstallationAct.RESET_START))
        creating = await _run(served, InstallationActInputV1(act=InstallationAct.STORAGE_INIT, confirmed=True))
        report = await _run(served, InstallationActInputV1(act=InstallationAct.REPAIR_REPORT))

        assert served.acts.resets == [False]
    assert reset.stage == "preview" and reset.tone == "warning"
    assert creating.stage == "settled" and creating.tone == "error" and creating.may_have_changed_records
    assert creating.status == tr("tui.installation.status.failed_unknown", act=act_label(InstallationAct.STORAGE_INIT))
    assert FAULT_TEXT not in creating.model_dump_json()
    assert report.tone == "error" and not report.may_have_changed_records
    assert report.status == tr("tui.installation.status.unreachable")
