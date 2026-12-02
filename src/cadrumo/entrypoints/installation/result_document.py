"""What one completed act's reply says, as a document a person reads.

Each reply of the runtime's act table is turned into sections of plain
sentences, labelled rows and tables in the language now in use: areas,
states and verdicts are worded, sizes and counts take the language's marks,
and no path, identifier, digest or vocabulary token reaches the reader. A way
out is a sentence with, where one exists, a door: an act of the same table,
or the folder that holds the activity log.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal

from cadrumo_client.contracts.installation_requests import (
    ArchiveImportPrepareReply,
    ArchiveImportReply,
    ArchiveInspectReply,
    InstallationAct,
    InstallationCompleted,
    ProfileCreateReply,
    ProfileListReply,
    RecoveryDisableReply,
    RecoveryEnrollReply,
    RepairLogsReply,
    RepairProfileReply,
    RepairReportReply,
    ReportVerifyDocumentReply,
    ResetResumeReply,
    ResetStartReply,
    ResetStatusReply,
    StorageCheckReply,
    StorageInitReply,
    StorageInventoryReply,
    StorageReclaimReply,
)

from ...application.config_reset_documents import ConfigResetOperationPayload
from ...application.diagnostics_repair_documents import (
    RepairActionDocument,
    RepairCheckDocument,
    RepairProfileHealthDocument,
)
from ...application.modelo.value_presentation import date_words, format_casilla_value, group_decimal_text
from ...core.external_constants import OutputLanguage
from ...core.i18n.render import output_language, tr
from ...core.storage_taxonomy import StorageArea
from .texts import act_label

type RowTone = Literal["success", "warning", "error"]
"""How one row reads: in order, to look at, or failed."""


#: The operator actions an act of the table performs, so a way out the backend names opens that act.
_ACT_OF_ACTION: Final[Mapping[str, InstallationAct]] = {
    "operator.storage.init": InstallationAct.STORAGE_INIT,
    "operator.profile.list": InstallationAct.PROFILE_LIST,
    "operator.profile.create": InstallationAct.PROFILE_CREATE,
    "operator.profile.repair_clear_active": InstallationAct.REPAIR_PROFILE,
    "operator.profile.repair_active_pointer": InstallationAct.REPAIR_PROFILE,
}

#: The repair checks the report states in a row of their own words; any other is a generic check.
_CHECK_LABEL_LOCALE_KEYS: Final[Mapping[str, str]] = {
    "secure_state.load": "tui.installation.result.report.check.secure_state",
    "secure_objects.integrity": "tui.installation.result.report.check.secure_objects",
    "profile.storage": "tui.installation.result.report.check.profile_storage",
    "profile.readiness": "tui.installation.result.report.check.profile_readiness",
    "auth.readiness": "tui.installation.result.report.check.auth_readiness",
}

#: How many bytes make the next size unit up.
_BYTES_PER_KILOBYTE: Final = 1024

#: The words of each size unit.
_SIZE_LOCALE_KEYS: Final[Mapping[str, str]] = {
    "bytes": "tui.installation.result.size.bytes",
    "kb": "tui.installation.result.size.kb",
    "mb": "tui.installation.result.size.mb",
    "gb": "tui.installation.result.size.gb",
    "tb": "tui.installation.result.size.tb",
}

#: The name of each storage area.
_AREA_LOCALE_KEYS: Final[Mapping[str, str]] = {
    "state": "tui.installation.result.area.state",
    "logs": "tui.installation.result.area.logs",
    "cache": "tui.installation.result.area.cache",
    "exports": "tui.installation.result.area.exports",
}

#: How full each storage area is, in words.
_OCCUPANCY_LOCALE_KEYS: Final[Mapping[str, str]] = {
    "populated": "tui.installation.result.occupancy.populated",
    "empty": "tui.installation.result.occupancy.empty",
    "absent": "tui.installation.result.occupancy.absent",
    "unresolved": "tui.installation.result.occupancy.unresolved",
}

#: What each storage issue means, in words.
_ISSUE_LOCALE_KEYS: Final[Mapping[str, str]] = {
    "missing_path": "tui.installation.result.storage_check.issue.missing_path",
    "path_type_mismatch": "tui.installation.result.storage_check.issue.path_type_mismatch",
    "permissions_drifted": "tui.installation.result.storage_check.issue.permissions_drifted",
}

#: Where a reset stands, in words.
_RESET_STATUS_LOCALE_KEYS: Final[Mapping[str, str]] = {
    "complete": "tui.installation.result.reset.status.complete",
    "incomplete": "tui.installation.result.reset.status.incomplete",
    "paused": "tui.installation.result.reset.status.paused",
}

#: Why a reset paused, in words.
_RESET_PAUSE_LOCALE_KEYS: Final[Mapping[str, str]] = {
    "pointer_changed": "tui.installation.result.reset.pause.pointer_changed",
    "retention_unresolved": "tui.installation.result.reset.pause.retention_unresolved",
    "target_state_changed": "tui.installation.result.reset.pause.target_state_changed",
}

#: The word for each check status.
_CHECK_STATUS_LOCALE_KEYS: Final[Mapping[str, str]] = {
    "ok": "tui.installation.result.report.status.ok",
    "not_checked": "tui.installation.result.report.status.not_checked",
    "warn": "tui.installation.result.report.status.warn",
    "fail": "tui.installation.result.report.status.fail",
}

#: The sentence for each overall report status.
_OVERALL_LOCALE_KEYS: Final[Mapping[str, str]] = {
    "ok": "tui.installation.result.report.overall.ok",
    "not_checked": "tui.installation.result.report.overall.not_checked",
    "warn": "tui.installation.result.report.overall.warn",
    "fail": "tui.installation.result.report.overall.fail",
}

#: What each profile health status means, in words.
_PROFILE_HEALTH_LOCALE_KEYS: Final[Mapping[str, str]] = {
    "ready": "tui.installation.result.profile_health.ready",
    "none": "tui.installation.result.profile_health.none",
    "incomplete": "tui.installation.result.profile_health.incomplete",
    "profile_locked": "tui.installation.result.profile_health.profile_locked",
    "dangling_pointer": "tui.installation.result.profile_health.dangling_pointer",
    "pointer_unreadable": "tui.installation.result.profile_health.pointer_unreadable",
    "capsule_unreadable": "tui.installation.result.profile_health.capsule_unreadable",
    "missing_profile_record": "tui.installation.result.profile_health.missing_profile_record",
    "profile_record_unreadable": "tui.installation.result.profile_health.profile_record_unreadable",
}

#: The tone of each check status; a check that read nothing is neutral, never a failure.
_CHECK_TONES: Final[Mapping[str, RowTone | None]] = {
    "ok": "success",
    "not_checked": None,
    "warn": "warning",
    "fail": "error",
}

#: Checks whose summary is a sentence written for the person; any other summary names raw members.
_WORDED_SUMMARIES: Final[frozenset[str]] = frozenset(
    {"secure_state.load", "secure_objects.integrity", "profile.readiness", "auth.readiness"}
)

#: Checks whose summary is a version or a path, read elsewhere in the report or not at all.
_TECHNICAL_CHECKS: Final[frozenset[str]] = frozenset({"environment.python", "package.version", "logging.file"})

#: Verification reasons by the one sentence a refused summary is told in, most specific first.
_VERIFY_REFUSALS: Final[tuple[tuple[str, frozenset[str]], ...]] = (
    ("tui.installation.result.verify.refused.unreadable", frozenset({"pdf_unreadable"})),
    (
        "tui.installation.result.verify.refused.not_cadrumo",
        frozenset({"not_a_cadrumo_report", "unsupported_statement_schema", "statement_unreadable"}),
    ),
    (
        "tui.installation.result.verify.refused.signature",
        frozenset({"signature_invalid", "signing_key_untrusted", "signing_key_not_this_profile"}),
    ),
    (
        "tui.installation.result.verify.refused.store",
        frozenset(
            {
                "calculation_revision_not_found",
                "work_unit_mismatch",
                "registry_snapshot_mismatch",
                "verification_report_mismatch",
                "filing_record_mismatch",
                "authority_generation_unavailable",
                "report_rebuild_mismatch",
                "source_provenance_mismatch",
            }
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class ResultDoor:
    """What a way out opens: an act of the table, or the folder of the activity log."""

    kind: Literal["act", "reveal_logs"]
    label: str
    act: InstallationAct | None = None


@dataclass(frozen=True, slots=True)
class ResultRemedy:
    """One way out, as a sentence, and the door that takes it when there is one."""

    words: str
    door: ResultDoor | None = None


@dataclass(frozen=True, slots=True)
class ResultRow:
    """One labelled value, with a sentence beside it when the value needs one."""

    label: str
    value: str
    note: str | None = None
    tone: RowTone | None = None


@dataclass(frozen=True, slots=True)
class ResultTable:
    """Rows a reply is easier to read as a table."""

    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


@dataclass(frozen=True, slots=True)
class ResultSection:
    """One part of a document: a heading, sentences, rows, a table and ways out."""

    heading: str | None = None
    lines: tuple[str, ...] = ()
    rows: tuple[ResultRow, ...] = ()
    table: ResultTable | None = None
    remedies: tuple[ResultRemedy, ...] = ()


def _language() -> OutputLanguage:
    return OutputLanguage(output_language())


def count_text(value: int) -> str:
    """A count with the language's grouping marks."""
    return group_decimal_text(str(value), _language()) or str(value)


def size_text(value: int) -> str:
    """A size in bytes as a person reads it: the largest whole unit, one decimal place."""
    units = ("bytes", "kb", "mb", "gb", "tb")
    amount = Decimal(value)
    unit = 0
    while amount >= _BYTES_PER_KILOBYTE and unit < len(units) - 1:
        amount /= _BYTES_PER_KILOBYTE
        unit += 1
    if unit == 0:
        return tr(_SIZE_LOCALE_KEYS[units[0]], amount=count_text(value))
    figure = group_decimal_text(str(amount.quantize(Decimal("0.1"))), _language()) or str(amount)
    return tr(_SIZE_LOCALE_KEYS[units[unit]], amount=figure)


def _yes_no(value: bool) -> str:
    return format_casilla_value(value, data_type="boolean", language=_language())


def area_label(area: StorageArea | str) -> str:
    """Name one storage area."""
    return tr(_AREA_LOCALE_KEYS[StorageArea(area).value])


def act_door(act: InstallationAct) -> ResultDoor:
    """A door that opens one act of the table."""
    return ResultDoor(kind="act", label=act_label(act), act=act)


def worded_remedy(words: str | None, action_id: str | None) -> ResultRemedy | None:
    """The way out served ``words`` name, with a door when the action they serve is one of the table's acts."""
    if words is None or not words.strip():
        return None
    act = None if action_id is None else _ACT_OF_ACTION.get(action_id)
    return ResultRemedy(words=words.strip(), door=None if act is None else act_door(act))


def action_remedy(action: RepairActionDocument | None) -> ResultRemedy | None:
    """The way out a recovery verdict names, in its served words, never its command."""
    if action is None:
        return None
    return worded_remedy(action.action_words or action.no_recovery_words, action.action_id)


def _inventory(reply: StorageInventoryReply) -> tuple[ResultSection, ...]:
    areas = [reply.area] if reply.area is not None else list(reply.areas or [])
    table = ResultTable(
        columns=(
            tr("tui.installation.result.inventory.column.area"),
            tr("tui.installation.result.inventory.column.state"),
            tr("tui.installation.result.inventory.column.entries"),
            tr("tui.installation.result.inventory.column.size"),
            tr("tui.installation.result.inventory.column.reclaimable"),
        ),
        rows=tuple(
            (
                area_label(row.area),
                tr(_OCCUPANCY_LOCALE_KEYS[row.occupancy.value]),
                count_text(row.entry_count),
                size_text(row.footprint_bytes),
                _yes_no(row.reclaimable),
            )
            for row in areas
        ),
    )
    total = tr(
        "tui.installation.result.inventory.total",
        entries=count_text(sum(row.entry_count for row in areas)),
        size=size_text(sum(row.footprint_bytes for row in areas)),
    )
    return (ResultSection(lines=(total,), table=table),)


def _storage_check(reply: StorageCheckReply) -> tuple[ResultSection, ...]:
    if reply.healthy:
        return ()
    issues = tuple(
        tr(_ISSUE_LOCALE_KEYS[issue.kind.value])
        if issue.area is None
        else tr(
            "tui.installation.result.storage_check.area_issue",
            area=area_label(issue.area),
            issue=tr(_ISSUE_LOCALE_KEYS[issue.kind.value]),
        )
        for issue in reply.issues
    )
    remedies = (
        (
            ResultRemedy(
                words=tr("tui.installation.result.storage_check.remedy"), door=act_door(InstallationAct.STORAGE_INIT)
            ),
        )
        if any(issue.kind.value == "missing_path" for issue in reply.issues)
        else ()
    )
    return (ResultSection(lines=tuple(dict.fromkeys(issues)), remedies=remedies),)


def _storage_init(reply: StorageInitReply) -> tuple[ResultSection, ...]:
    return (
        ResultSection(
            rows=(
                ResultRow(tr("tui.installation.result.storage_init.created"), count_text(reply.created_count)),
                ResultRow(
                    tr("tui.installation.result.storage_init.already_present"), count_text(reply.already_present)
                ),
            )
        ),
    )


def _storage_reclaim(reply: StorageReclaimReply) -> tuple[ResultSection, ...]:
    return (
        ResultSection(
            rows=(
                ResultRow(tr("tui.installation.result.storage_reclaim.area"), area_label(reply.area)),
                ResultRow(tr("tui.installation.result.storage_reclaim.removed"), count_text(reply.removed_entries)),
                ResultRow(tr("tui.installation.result.storage_reclaim.retained"), count_text(reply.retained_entries)),
            )
        ),
    )


def _profile_list(reply: ProfileListReply) -> tuple[ResultSection, ...]:
    if not reply.profiles:
        return (
            ResultSection(
                lines=(tr("tui.installation.result.profile_list.empty"),),
                remedies=(
                    ResultRemedy(
                        words=tr("tui.installation.result.profile_list.create"),
                        door=act_door(InstallationAct.PROFILE_CREATE),
                    ),
                ),
            ),
        )
    return (
        ResultSection(
            table=ResultTable(
                columns=(
                    tr("tui.installation.result.profile_list.column.name"),
                    tr("tui.installation.result.profile_list.column.active"),
                ),
                rows=tuple((str(profile.name), _yes_no(profile.active)) for profile in reply.profiles),
            )
        ),
    )


def _profile_create(reply: ProfileCreateReply) -> tuple[ResultSection, ...]:
    lines = [tr("tui.installation.result.profile_create.created", label=str(reply.label))]
    if reply.selected:
        lines.append(tr("tui.installation.result.profile_create.selected"))
    lines.append(tr("tui.installation.result.profile_create.sign_in"))
    return (ResultSection(lines=tuple(lines)),)


def _archive_inspect(reply: ArchiveInspectReply) -> tuple[ResultSection, ...]:
    created = date_words(reply.created_at.date(), _language())
    return (ResultSection(lines=(tr("tui.installation.result.archive_inspect.summary", date=created),)),)


def _archive_import(reply: ArchiveImportReply) -> tuple[ResultSection, ...]:
    lines = [tr("tui.installation.result.archive_import.restored", label=str(reply.label))]
    lines.append(
        tr(
            "tui.installation.result.archive_import.recovery_enrolled"
            if reply.recovery_enrolled
            else "tui.installation.result.archive_import.no_recovery"
        )
    )
    return (ResultSection(lines=tuple(lines)),)


def _recovery(reply: RecoveryEnrollReply | RecoveryDisableReply) -> tuple[ResultSection, ...]:
    if isinstance(reply, RecoveryEnrollReply):
        key = (
            "tui.installation.result.recovery.enrolled"
            if reply.changed
            else "tui.installation.result.recovery.already_enrolled"
        )
    else:
        key = "tui.installation.result.recovery.disabled" if reply.changed else "tui.installation.result.recovery.none"
    return (ResultSection(lines=(tr(key),)),)


def _reset(operation: ConfigResetOperationPayload | None) -> tuple[ResultSection, ...]:
    if operation is None:
        return (ResultSection(lines=(tr("tui.installation.result.reset.none"),)),)
    lines = [tr(_RESET_STATUS_LOCALE_KEYS[operation.status.value])]
    if operation.pause_reason is not None:
        lines.append(tr(_RESET_PAUSE_LOCALE_KEYS[operation.pause_reason.value]))
    deleted = sum(target.phase.value == "deleted" for target in operation.targets)
    rows = (
        ResultRow(tr("tui.installation.result.reset.profiles"), count_text(len(operation.targets))),
        ResultRow(tr("tui.installation.result.reset.deleted"), count_text(deleted)),
        ResultRow(tr("tui.installation.result.reset.remaining"), count_text(len(operation.targets) - deleted)),
    )
    remedies = (
        (ResultRemedy(words=tr("tui.installation.result.reset.resume"), door=act_door(InstallationAct.RESET_RESUME)),)
        if operation.status.value != "complete"
        else ()
    )
    return (ResultSection(lines=tuple(lines), rows=rows, remedies=remedies),)


def _check_label(name: str) -> str:
    key = _CHECK_LABEL_LOCALE_KEYS.get(name)
    return tr("tui.installation.result.report.check.other") if key is None else tr(key)


def _check_row(check: RepairCheckDocument) -> ResultRow:
    status = check.status if check.status in _CHECK_TONES else "fail"
    tone = _CHECK_TONES[status]
    note = check.summary if check.name in _WORDED_SUMMARIES and check.summary else None
    return ResultRow(label=_check_label(check.name), value=tr(_CHECK_STATUS_LOCALE_KEYS[status]), note=note, tone=tone)


def reply_verdict(reply: InstallationCompleted) -> tuple[str, RowTone] | None:
    """The one sentence a reply that judges something is told in, with its tone; none for any other."""
    if isinstance(reply, StorageCheckReply):
        return (
            (tr("tui.installation.result.storage_check.healthy"), "success")
            if reply.healthy
            else (tr("tui.installation.result.storage_check.drifted"), "warning")
        )
    if isinstance(reply, RepairReportReply):
        overall = reply.overall if reply.overall in _CHECK_TONES else "fail"
        # A report that read nothing has not failed: it is told plainly, without an error tone.
        return tr(_OVERALL_LOCALE_KEYS[overall]), _CHECK_TONES[overall] or "warning"
    if isinstance(reply, ReportVerifyDocumentReply):
        sentence, refuses = verification_verdict(reply)
        return sentence, "warning" if refuses else "success"
    return None


def _repair_report(reply: RepairReportReply) -> tuple[ResultSection, ...]:
    shown = tuple(check for check in reply.checks if check.name not in _TECHNICAL_CHECKS)
    remedies = tuple(
        remedy
        for check in shown
        if check.status not in {"ok", "not_checked"}
        for remedy in (action_remedy(check.precondition_action),)
        if remedy is not None
    )
    log_missing = any(check.name == "logging.file" and check.status != "ok" for check in reply.checks)
    lines = (tr("tui.installation.result.report.log_missing"),) if log_missing else ()
    return (
        ResultSection(
            lines=lines,
            rows=(ResultRow(tr("tui.installation.result.report.version"), reply.package_version),),
        ),
        ResultSection(
            heading=tr("tui.installation.result.report.checks"),
            rows=tuple(_check_row(check) for check in shown),
            remedies=tuple(dict.fromkeys(remedies)),
        ),
    )


def _logs(_reply: RepairLogsReply) -> tuple[ResultSection, ...]:
    return (
        ResultSection(
            lines=(tr("tui.installation.result.logs.where"),),
            remedies=(
                ResultRemedy(
                    words=tr("tui.installation.result.logs.open_hint"),
                    door=ResultDoor(kind="reveal_logs", label=tr("tui.installation.result.logs.open")),
                ),
            ),
        ),
    )


def _health_line(health: RepairProfileHealthDocument) -> str:
    return tr(_PROFILE_HEALTH_LOCALE_KEYS.get(health.status, "tui.installation.result.profile_health.incomplete"))


def _repair_profile(reply: RepairProfileReply) -> tuple[ResultSection, ...]:
    if reply.before is not None:
        lines = [_health_line(reply.before)]
        if reply.cleared_pointer is True:
            lines.append(tr("tui.installation.result.repair_profile.cleared"))
        elif reply.before.repairable_by_clearing_pointer:
            lines.append(tr("tui.installation.result.repair_profile.can_clear"))
        remedy = action_remedy((reply.after or reply.before).precondition_action)
        return (ResultSection(lines=tuple(lines), remedies=() if remedy is None else (remedy,)),)
    remedy = action_remedy(reply.precondition_action)
    name = reply.display_name or tr("tui.installation.result.repair_profile.unnamed")
    key = (
        "tui.installation.result.repair_profile.record_readable"
        if reply.profile_record_present is True
        else "tui.installation.result.repair_profile.record_unreadable"
    )
    return (ResultSection(lines=(tr(key, name=name),), remedies=() if remedy is None else (remedy,)),)


def verification_verdict(reply: ReportVerifyDocumentReply) -> tuple[str, bool]:
    """The one sentence a verified summary is told in, and whether it refuses the file."""
    if reply.outcome == "verified":
        return tr("tui.installation.result.verify.verified"), False
    if reply.outcome == "verified_with_later_changes":
        return tr("tui.installation.result.verify.verified_with_later_changes"), False
    if reply.outcome == "valid_unpinned":
        return tr("tui.installation.result.verify.valid_unpinned"), False
    reasons = set(reply.reasons)
    for sentence, family in _VERIFY_REFUSALS:
        if reasons & family:
            return tr(sentence), True
    return tr("tui.installation.result.verify.refused.content"), True


def _archive_prepare(_reply: ArchiveImportPrepareReply) -> tuple[ResultSection, ...]:
    return (ResultSection(lines=(tr("tui.installation.result.archive_prepare.read"),)),)


def refusal_sections(context: Mapping[str, str], *, preview: bool) -> tuple[ResultSection, ...]:
    """What a refused act's recorded context says in words: a storage area and how much it holds.

    Only the members a person can read are worded; any other context stays
    with the recorded detail and is never shown as it was recorded.
    """
    area = context.get("area")
    entries = context.get("entry_count")
    if area is None or area not in {member.value for member in StorageArea} or entries is None or not entries.isdigit():
        return ()
    key = (
        "tui.installation.result.storage_reclaim.would_remove"
        if preview
        else "tui.installation.result.storage_reclaim.refused"
    )
    return (ResultSection(lines=(tr(key, area=area_label(area), entries=count_text(int(entries))),)),)


def reply_sections(reply: InstallationCompleted) -> tuple[ResultSection, ...]:
    """Render one completed reply as the sections a person reads."""
    match reply:
        case StorageInventoryReply():
            return _inventory(reply)
        case StorageCheckReply():
            return _storage_check(reply)
        case StorageInitReply():
            return _storage_init(reply)
        case StorageReclaimReply():
            return _storage_reclaim(reply)
        case ProfileListReply():
            return _profile_list(reply)
        case ProfileCreateReply():
            return _profile_create(reply)
        case ArchiveInspectReply():
            return _archive_inspect(reply)
        case ArchiveImportPrepareReply():
            return _archive_prepare(reply)
        case ArchiveImportReply():
            return _archive_import(reply)
        case RecoveryEnrollReply() | RecoveryDisableReply():
            return _recovery(reply)
        case ResetStartReply() | ResetResumeReply():
            return _reset(reply.operation)
        case ResetStatusReply():
            return _reset(reply.operation)
        case RepairReportReply():
            return _repair_report(reply)
        case RepairLogsReply():
            return _logs(reply)
        case RepairProfileReply():
            return _repair_profile(reply)
        case ReportVerifyDocumentReply():
            # Its one verdict sentence is the outcome's status; nothing more is shown.
            return ()
        case _:
            return ()


__all__ = [
    "ResultDoor",
    "ResultRemedy",
    "ResultRow",
    "ResultSection",
    "ResultTable",
    "RowTone",
    "act_door",
    "action_remedy",
    "area_label",
    "count_text",
    "refusal_sections",
    "reply_sections",
    "reply_verdict",
    "size_text",
    "verification_verdict",
    "worded_remedy",
]
