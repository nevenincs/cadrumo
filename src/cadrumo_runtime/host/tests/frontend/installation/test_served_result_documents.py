"""Each read the Instalación screen offers serves a plain document: worded, localized, and free of raw members.

The acts run through the real client, the real transport and the acts the
installed runtime composes for itself, over a fresh storage root.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from cadrumo.core.i18n.render import tr
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.entrypoints.installation.served import (
    InstallationActInputV1,
    InstallationActOutcomeV1,
    installation_catalogue,
    perform_served_act,
)
from cadrumo.entrypoints.installation.texts import act_label, worded_in
from cadrumo.tests.env_scope import derived_storage_settings
from cadrumo_client.contracts.installation_requests import InstallationAct
from cadrumo_client.transport.installation_client import open_installed_installation_client
from cadrumo_client.transport.windows import WindowsEndpoint
from cadrumo_runtime.adapters.tests.profile_worker_support import owner_id
from cadrumo_runtime.host.tests.installation_registered_runtime import serving_installed_composition
from cadrumo_runtime.host.tests.installation_runtime import InstallationLogin

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires real Windows protected pipes"),
]

_RESULT = "tui.installation.result"
#: A vocabulary token, an identifier, a digest, a path or a raw member name; none belongs on the screen.
_RAW = re.compile(
    r"\b[a-z]+_[a-z0-9_]+\b|[0-9a-f]{64}|[0-9a-f]{8}-[0-9a-f]{4}-|[A-Za-z]:[\\/]|\\|cli_path|action_id|operator\."
)


def _shown(outcome: InstallationActOutcomeV1) -> Iterator[str]:
    """Every text the window shows for an outcome."""
    yield outcome.status
    if outcome.refusal_words is not None:
        yield outcome.refusal_words
    for section in outcome.sections:
        if section.heading is not None:
            yield section.heading
        yield from section.lines
        for row in section.rows:
            yield row.label
            yield row.value
            if row.note is not None:
                yield row.note
        if section.table is not None:
            yield from section.table.columns
            for cells in section.table.rows:
                yield from cells
        for remedy in section.remedies:
            yield remedy.words
            if remedy.door is not None:
                yield remedy.door.label


def _assert_plain(outcome: InstallationActOutcomeV1, root: Path) -> None:
    for text in _shown(outcome):
        assert _RAW.search(text) is None, text
        assert str(root) not in text and root.name not in text, text


async def _run(act: InstallationAct, **values: str) -> InstallationActOutcomeV1:
    return await perform_served_act(
        InstallationActInputV1(act=act, values=values),
        open_client=open_installed_installation_client,
        frontend=OperationFrontendProjection.DESKTOP,
        hold_secret=None,
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("authority_operation")
async def test_every_read_the_screen_offers_serves_a_plain_spanish_document(tmp_path: Path) -> None:
    root = tmp_path / "cadrumo-storage"
    root.mkdir()
    not_a_summary = tmp_path / "summary.pdf"
    not_a_summary.write_bytes(b"not a pdf")
    endpoint = WindowsEndpoint(storage_root=root)
    try:
        with (
            derived_storage_settings(root),
            serving_installed_composition(endpoint, root, InstallationLogin(owner=owner_id())),
            worded_in("es"),
        ):
            inventory = await _run(InstallationAct.STORAGE_INVENTORY)
            check = await _run(InstallationAct.STORAGE_CHECK)
            profiles = await _run(InstallationAct.PROFILE_LIST)
            report = await _run(InstallationAct.REPAIR_REPORT)
            logs = await _run(InstallationAct.REPAIR_LOGS)
            verified = await _run(InstallationAct.REPORT_VERIFY_DOCUMENT, path=str(not_a_summary))

            areas = {tr(f"{_RESULT}.area.{area}") for area in ("state", "logs", "cache", "exports")}
            verdicts = {tr(f"{_RESULT}.storage_check.{verdict}") for verdict in ("healthy", "drifted")}
            overall = {tr(f"{_RESULT}.report.overall.{verdict}") for verdict in ("ok", "warn", "fail")}
            refusals = {
                tr(f"{_RESULT}.verify.refused.{reason}")
                for reason in ("unreadable", "not_cadrumo", "signature", "store", "content")
            }
            columns = tuple(
                tr(f"{_RESULT}.inventory.column.{column}")
                for column in ("area", "state", "entries", "size", "reclaimable")
            )
            empty = tr(f"{_RESULT}.profile_list.empty")
            log_door = tr(f"{_RESULT}.logs.open")
            create = act_label(InstallationAct.PROFILE_CREATE)
    finally:
        endpoint.close()

    for outcome in (inventory, check, profiles, report, logs, verified):
        assert outcome.stage == "settled", outcome.status
        _assert_plain(outcome, root)
    table = next(section.table for section in inventory.sections if section.table is not None)
    assert table.columns == columns
    assert {cells[0] for cells in table.rows} <= areas
    assert all(re.fullmatch(r"[\d.,]+ (bytes|KB|MB|GB|TB)", cells[3]) for cells in table.rows)
    assert check.status in verdicts
    assert [line for section in profiles.sections for line in section.lines] == [empty]
    assert [remedy.door.act for section in profiles.sections for remedy in section.remedies if remedy.door] == [
        InstallationAct.PROFILE_CREATE
    ]
    assert all(
        remedy.door.label == create for section in profiles.sections for remedy in section.remedies if remedy.door
    )
    assert report.status in overall
    assert all(row.label and row.value for section in report.sections for row in section.rows)
    doors = [remedy.door for section in logs.sections for remedy in section.remedies if remedy.door]
    assert [(door.kind, door.label) for door in doors] == [("reveal_logs", log_door)]
    assert not any(section.table for section in logs.sections)
    assert verified.status in refusals and verified.sections == ()


def test_the_screen_asks_for_no_identifier_key_or_digest_and_words_its_choices() -> None:
    with worded_in("es"):
        catalogue = installation_catalogue()
        everything = tr(f"{_RESULT}.area.all")
        areas = [tr(f"{_RESULT}.area.{area}") for area in ("state", "logs", "cache", "exports")]
    offers = {offer.act: offer for family in catalogue.families for offer in family.acts}

    asked = {name for offer in offers.values() for name in (field.name for field in offer.fields)}
    assert not asked & {"trusted_key", "source_digest", "operation_id", "profile_id", "lines"}
    inventory_area = next(field for field in offers[InstallationAct.STORAGE_INVENTORY].fields if field.name == "area")
    reclaim_area = next(field for field in offers[InstallationAct.STORAGE_RECLAIM].fields if field.name == "area")
    assert [choice.label for choice in inventory_area.choices] == areas
    assert inventory_area.empty_choice == everything
    assert reclaim_area.empty_choice is None
    verify_path = next(field for field in offers[InstallationAct.REPORT_VERIFY_DOCUMENT].fields if field.name == "path")
    assert verify_path.kind == "path" and verify_path.file_kinds == ("pdf",)
    assert not verify_path.accepts_folder
    # A restore reads a backup folder as well as a sealed archive; an inspection reads only the archive.
    for act, folder in (
        (InstallationAct.ARCHIVE_IMPORT_PREPARE, True),
        (InstallationAct.ARCHIVE_IMPORT, True),
        (InstallationAct.ARCHIVE_INSPECT, False),
    ):
        path = next(field for field in offers[act].fields if field.name == "path")
        assert (path.file_kinds, path.accepts_folder) == (("gz",), folder)
