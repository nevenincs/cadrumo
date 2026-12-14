"""A completed reply is served as a plain document: worded verdicts, human sizes, no identifiers or raw members."""

from __future__ import annotations

import re
from uuid import uuid4

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo_client.contracts.installation_requests import (
    INSTALLATION_ACT_CONTRACTS,
    InstallationAct,
    InstallationCompleted,
    ProfileListReply,
    ProfileListRow,
    RepairReportReply,
    ReportVerifyDocumentReply,
    StorageCheckReply,
)

from ....application.diagnostic_models import diagnostic_action_verdict
from ....application.diagnostics_repair_documents import RepairCheckDocument
from ....application.operator_actions.projection import PreconditionVerdictSnapshot
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ..door import ActCompleted
from ..presentation import present_outcome
from ..result_document import size_text
from ..served import InstallationActOutcomeV1, served_outcome
from ..texts import worded_in

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_RESULT = "tui.installation.result"
_PROFILE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def _served(act: InstallationAct, reply: InstallationCompleted) -> InstallationActOutcomeV1:
    return served_outcome(
        present_outcome(ActCompleted(reply), INSTALLATION_ACT_CONTRACTS[act]),
        act,
        preview=False,
        may_have_changed_records=False,
    )


def _check(name: str, status: str) -> RepairCheckDocument:
    return RepairCheckDocument(name=name, status=status, summary="-", audience="operator", findings=())


def _report(overall: str, *checks: RepairCheckDocument) -> RepairReportReply:
    return RepairReportReply(
        request_id=uuid4(),
        runtime_boot_id=uuid4(),
        connection_id=uuid4(),
        overall=overall,
        package_name="cadrumo",
        package_version="1.2.3",
        python_version="3.13.0",
        log_file="C:/synthetic/logs/cadrumo.log",
        setup=None,
        # A store the report could not read has no totals at all, never zero.
        secure_objects=None,
        checks=checks,
    )


def test_a_size_reads_in_the_largest_whole_unit_with_the_languages_marks() -> None:
    with worded_in(OutputLanguage.ES.value):
        assert size_text(215501906) == "205,5 MB"
        assert size_text(512) == "512 bytes"
    with worded_in(OutputLanguage.EN.value):
        assert size_text(215501906) == "205.5 MB"


@pytest.mark.parametrize("language", list(OutputLanguage))
def test_a_report_that_checked_nothing_is_neutral_and_never_a_failure(language: OutputLanguage) -> None:
    with worded_in(language.value):
        outcome = _served(
            InstallationAct.REPAIR_REPORT,
            _report("not_checked", _check("secure_objects.integrity", "not_checked"), _check("auth.readiness", "ok")),
        )
        overall = tr(f"{_RESULT}.report.overall.not_checked")
        not_checked = tr(f"{_RESULT}.report.status.not_checked")
        version = tr(f"{_RESULT}.report.version")

    assert outcome.status == overall and outcome.tone != "error"
    rows = [row for section in outcome.sections for row in section.rows]
    unread = next(row for row in rows if row.value == not_checked)
    assert unread.tone is None
    assert not any(remedy for section in outcome.sections for remedy in section.remedies)
    assert [row.value for row in rows if row.label == version] == ["1.2.3"]
    shown = outcome.model_dump_json()
    for raw in ("cadrumo.log", "3.13.0", "not_checked", "secure_objects", "auth.readiness", '"0"'):
        assert raw not in shown


def test_a_failed_check_offers_its_way_out_in_words_and_a_door_never_a_command() -> None:
    failing = RepairCheckDocument(
        name="profile.storage",
        status="fail",
        summary="active_profile=- source=none status=none",
        precondition_action=PreconditionVerdictSnapshot.from_verdict(
            diagnostic_action_verdict(
                condition_id="diagnostics.storage.ready",
                evidence_id="diagnostics.storage.observation",
                values={"ready": False},
                action_id="operator.storage.init",
            ),
            OutputLanguage.EN,
        ),
        audience="operator",
        findings=(),
    )

    outcome = _served(InstallationAct.REPAIR_REPORT, _report("fail", failing))

    assert outcome.tone == "error"
    remedies = [remedy for section in outcome.sections for remedy in section.remedies]
    assert [remedy.words for remedy in remedies] == ["Set up local storage"]
    assert remedies[0].door is not None and remedies[0].door.act is InstallationAct.STORAGE_INIT
    shown = outcome.model_dump_json()
    for raw in ("cli_path", "action_id", "evidence", "active_profile=", "config"):
        assert raw not in shown


def test_the_profile_list_names_profiles_and_their_state_and_never_an_identifier() -> None:
    reply = ProfileListReply(
        request_id=uuid4(),
        runtime_boot_id=uuid4(),
        connection_id=uuid4(),
        active_profile="Synthetic",
        profiles=(ProfileListRow(name="Synthetic", bucket_id=_PROFILE, active=True),),
    )

    outcome = _served(InstallationAct.PROFILE_LIST, reply)

    table = next(section.table for section in outcome.sections if section.table is not None)
    assert table.columns == (tr(f"{_RESULT}.profile_list.column.name"), tr(f"{_RESULT}.profile_list.column.active"))
    assert _PROFILE not in outcome.model_dump_json()


def test_a_storage_check_is_one_verdict_and_its_plain_issues() -> None:
    healthy = StorageCheckReply(
        request_id=uuid4(),
        runtime_boot_id=uuid4(),
        connection_id=uuid4(),
        storage_root="C:/synthetic/root",
        healthy=True,
        root_mode_enforced=False,
        checked_areas=4,
    )

    outcome = _served(InstallationAct.STORAGE_CHECK, healthy)

    assert outcome.status == tr(f"{_RESULT}.storage_check.healthy") and outcome.sections == ()
    assert "synthetic" not in outcome.model_dump_json()


def test_a_refused_summary_is_one_sentence_however_many_checks_refused_it() -> None:
    reply = ReportVerifyDocumentReply(
        request_id=uuid4(),
        runtime_boot_id=uuid4(),
        connection_id=uuid4(),
        operation="modelo.work.report_verify",
        path="C:/synthetic/summary.pdf",
        outcome="refused",
        store_checked=False,
        reasons=["text_layer_mismatch"] * 30,
        checks=[],
        calculation_revision_id="a" * 64,
        signing_key_fingerprint="b" * 64,
    )
    unpinned = reply.model_copy(update={"outcome": "valid_unpinned", "reasons": []})

    refused = _served(InstallationAct.REPORT_VERIFY_DOCUMENT, reply)
    valid = _served(InstallationAct.REPORT_VERIFY_DOCUMENT, unpinned)

    assert refused.status == tr(f"{_RESULT}.verify.refused.content") and refused.tone == "warning"
    assert valid.status == tr(f"{_RESULT}.verify.valid_unpinned") and valid.tone == "success"
    for outcome in (refused, valid):
        assert outcome.sections == ()
        shown = outcome.model_dump_json()
        assert "a" * 64 not in shown and "b" * 64 not in shown and "text_layer" not in shown


#: A dotted storage path such as ``censo.activity_start_date``.
_DOTTED_KEY = re.compile(r"\b[a-z][a-z0-9_]*\.[a-z][a-z0-9_.]*\b")

#: Words of the storage layer a person never needs, in every supported language.
_INTERNAL_TERMS = (
    "objetos seguros",
    "espacios de nombres",
    "almacén",
    "flujo de trabajo",
    "secure object",
    "namespace",
    "store",
    "workflow",
    "objectes segurs",
    "espais de noms",
    "emmagatzematge",
    "flux de treball",
    "objektum",
    "névt",
    "állapot-tár",
)


def _worded_rows(language: OutputLanguage) -> tuple[str, ...]:
    """The notes of the four worded report rows, as the diagnosis words them for a signed-in profile."""
    from ....application.diagnostics import auth_check, build_profile_check
    from ....application.wizard.status import WizardStatusReport

    with bundled_indexed_authority().operation() as operation:
        decode = operation.profile_decode_context()
    status = WizardStatusReport(
        active_profile="operator",
        profile_ready=False,
        identity_ready=True,
        enrolment_ready=False,
        missing_required=(),
        missing_enrolment=("censo.activity_start_date",),
        profile_present_keys=4,
        profile_total_keys=5,
        auth_provider="certificate",
        login_ready=False,
        next_action=None,
    )
    with worded_in(language.value):
        with bundled_indexed_authority().operation() as operation:
            profile = build_profile_check(status, profile_decode_context=decode, operation=operation)
        auth = auth_check(status)
        checks = (
            RepairCheckDocument(
                name="secure_state.load",
                status="ok",
                summary=tr("cli.diagnostics.summary.state_backend_readable"),
                audience="operator",
                findings=(),
            ),
            RepairCheckDocument(
                name="secure_objects.integrity",
                status="ok",
                summary=tr("cli.diagnostics.summary.secure_objects_readable"),
                audience="operator",
                findings=(),
            ),
            RepairCheckDocument(
                name="profile.readiness", status="warn", summary=profile.summary, audience="operator", findings=()
            ),
            RepairCheckDocument(
                name="auth.readiness", status="warn", summary=auth.summary, audience="operator", findings=()
            ),
        )
        outcome = _served(InstallationAct.REPAIR_REPORT, _report("warn", *checks))
    return tuple(row.note for section in outcome.sections for row in section.rows if row.note is not None)


@pytest.mark.parametrize("language", list(OutputLanguage))
def test_the_reports_worded_rows_carry_no_storage_path_and_no_storage_terms(language: OutputLanguage) -> None:
    notes = _worded_rows(language)

    assert len(notes) == 4
    for note in notes:
        assert _DOTTED_KEY.search(note) is None, note
        lowered = note.lower()
        assert not any(term in lowered for term in _INTERNAL_TERMS), note
        assert not note.endswith(": certificate.")


def test_a_missing_profile_field_is_named_by_the_label_the_profile_editor_shows() -> None:
    from ....application.user_profile.preflight import build_profile_preflight_requirement

    with bundled_indexed_authority().operation() as operation:
        schema = operation.profile_schema()
    with worded_in(OutputLanguage.ES.value):
        label = build_profile_preflight_requirement("censo.activity_start_date", schema=schema).label
        notes = _worded_rows(OutputLanguage.ES)

    assert label != "censo.activity_start_date"
    assert f"Al perfil le falta 1 campo obligatorio: {label}" in notes
