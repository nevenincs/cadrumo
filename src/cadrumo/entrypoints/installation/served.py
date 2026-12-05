"""The installation acts as served documents, for a frontend that renders only what it is given.

The catalogue names every act of the runtime's table with its form, its
wording and whether it previews, asks for a passphrase or hands out a secret.
An outcome says how one act settled in the same words the terminal interface
shows. Both are derived from :mod:`.acts` and :mod:`.presentation`, so a
frontend that renders them holds no installation logic or wording of its own.
Both documents are :class:`~cadrumo.core.json_contract.OutputSchema` results.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final, Literal

from pydantic import BaseModel, Field, SecretStr

from cadrumo_client.contracts.installation_requests import INSTALLATION_ACT_CONTRACTS, InstallationAct
from cadrumo_client.transport.installation_client import InstallationSecretHolder

from ...application.operations.error_detail import OperationErrorDetailV1, served_words_language
from ...application.operator_actions.served_actions import serve_precondition_verdict
from ...core.external_constants import OutputLanguage
from ...core.i18n.render import output_language, tr
from ...core.json_contract import OutputSchema
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.operations import OperationFrontendProjection
from .acts import (
    ActField,
    ActFieldKind,
    ActInputError,
    InstallationFamily,
    OfferedAct,
    offered_act,
    offered_acts,
    supplied_member,
)
from .door import (
    ActCompleted,
    ActFailed,
    ActOutcome,
    ActUnreachable,
    InstallationClientOpener,
    ProfileClientOpener,
    perform_act,
    with_open_profile_rows,
)
from .presentation import ActPresentation, ActTone, present_outcome
from .result_document import ResultDoor, ResultRemedy, ResultSection, area_label, worded_remedy
from .texts import act_label, act_summary, family_label, field_label

#: The most members one act's form may carry in a served request.
_MAX_FORM_MEMBERS: Final[int] = 32

type FormValue = bool | int | str | None
"""One form member as a frontend holds it: a switch, a number, or text."""

type InstallationSettingsSection = Literal["data-management", "diagnostics", "development", "danger-zone"]

_SETTINGS_SECTIONS: Final[Mapping[InstallationAct, InstallationSettingsSection]] = {
    InstallationAct.STORAGE_CHECK: "diagnostics",
    InstallationAct.REPAIR_REPORT: "diagnostics",
    InstallationAct.REPAIR_LOGS: "diagnostics",
    InstallationAct.STORAGE_INIT: "development",
    InstallationAct.ARCHIVE_IMPORT_PREPARE: "development",
    InstallationAct.STORAGE_RECLAIM: "danger-zone",
    InstallationAct.RESET_START: "danger-zone",
    InstallationAct.RESET_STATUS: "danger-zone",
    InstallationAct.RESET_RESUME: "danger-zone",
    InstallationAct.RECOVERY_DISABLE: "danger-zone",
    InstallationAct.REPAIR_PROFILE: "danger-zone",
}


class InstallationChoiceV1(BaseModel):
    """One option of a choice: the value the form sends and the words the person reads."""

    model_config = STRICT_FROZEN_CONFIG

    value: str
    label: str


class InstallationFieldV1(BaseModel):
    """One member of an act's form.

    ``empty_choice`` names what leaving an optional choice unset means, such as
    every area; a choice without it offers only its options.
    """

    model_config = STRICT_FROZEN_CONFIG

    name: str
    label: str
    kind: ActFieldKind
    required: bool
    default: FormValue = None
    choices: tuple[InstallationChoiceV1, ...] = ()
    empty_choice: str | None = None
    file_kinds: tuple[str, ...] = ()
    """For a file the person chooses, the extensions the chooser offers."""
    accepts_folder: bool = False
    """Whether the act also reads a folder in place of a file, so a folder chooser is offered beside the file one."""
    hint: str | None = None
    """What the person is told about the member: optional, a path, a JSON value, or read first."""


class InstallationActOfferV1(BaseModel):
    """One act as a frontend offers it."""

    model_config = STRICT_FROZEN_CONFIG

    act: InstallationAct
    settings_section: InstallationSettingsSection
    """Where the act's row appears in desktop Settings."""
    label: str
    summary: str
    effect: str
    """Whether the act only reads or changes records, in words."""
    reads_only: bool
    asks_confirmation: bool
    """Whether the act is sent once unconfirmed, to show what it would do, before the person confirms it."""
    confirm_title: str
    takes_passphrase: bool
    delivers_secret: bool
    """Whether the act hands out a recovery code that the person must type back before it settles."""
    fields: tuple[InstallationFieldV1, ...]


class InstallationFamilyV1(BaseModel):
    """The acts of one family, in table order."""

    model_config = STRICT_FROZEN_CONFIG

    family: InstallationFamily
    label: str
    acts: tuple[InstallationActOfferV1, ...]


class InstallationWordsV1(BaseModel):
    """The words of the installation screen that belong to no single act."""

    model_config = STRICT_FROZEN_CONFIG

    title: str
    intro: str
    run: str
    close: str
    progress: str
    confirm_question: str
    confirm_accept: str
    confirm_cancel: str
    passphrase_label: str
    passphrase_required: str
    recovery_heading: str
    recovery_warning: str
    recovery_prompt: str
    recovery_confirm: str
    recovery_cancel: str
    choose_file: str
    change_file: str
    file_filter: str
    choose_folder: str


class InstallationCatalogueV1(OutputSchema):
    """Every act the runtime serves, grouped by family, worded in one language."""

    model_config = STRICT_FROZEN_CONFIG

    language: OutputLanguage
    words: InstallationWordsV1
    families: tuple[InstallationFamilyV1, ...]


class InstallationResultTableV1(BaseModel):
    """Rows a reply is easier to read as a table."""

    model_config = STRICT_FROZEN_CONFIG

    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


class InstallationNamedActV1(BaseModel):
    """An act named with its label."""

    model_config = STRICT_FROZEN_CONFIG

    act: InstallationAct
    label: str


class InstallationResultDoorV1(BaseModel):
    """What a way out opens: ``act`` opens that act; ``reveal_logs`` opens the folder of the activity log."""

    model_config = STRICT_FROZEN_CONFIG

    kind: Literal["act", "reveal_logs"]
    label: str
    act: InstallationAct | None = None


class InstallationResultRemedyV1(BaseModel):
    """One way out: a sentence, and the door that takes it when there is one."""

    model_config = STRICT_FROZEN_CONFIG

    words: str
    door: InstallationResultDoorV1 | None = None


class InstallationResultRowV1(BaseModel):
    """One labelled value, with a sentence beside it when the value needs one."""

    model_config = STRICT_FROZEN_CONFIG

    label: str
    value: str
    note: str | None = None
    tone: ActTone | None = None


class InstallationResultSectionV1(BaseModel):
    """One part of an outcome: a heading, sentences, rows, a table and ways out, each in plain words."""

    model_config = STRICT_FROZEN_CONFIG

    heading: str | None = None
    lines: tuple[str, ...] = ()
    rows: tuple[InstallationResultRowV1, ...] = ()
    table: InstallationResultTableV1 | None = None
    remedies: tuple[InstallationResultRemedyV1, ...] = ()


class InstallationNamedFieldV1(BaseModel):
    """A form member named with its label."""

    model_config = STRICT_FROZEN_CONFIG

    name: str
    label: str


class InstallationActOutcomeV1(OutputSchema):
    """How one act settled, as the screen shows it.

    ``stage`` is ``preview`` for an act sent unconfirmed to show what it would
    do, ``settled`` for an act that ran, and ``invalid`` for a form that made
    no request; nothing was sent then.
    """

    model_config = STRICT_FROZEN_CONFIG

    act: InstallationAct
    stage: Literal["preview", "settled", "invalid"]
    tone: ActTone
    status: str
    sections: tuple[InstallationResultSectionV1, ...] = ()
    refusal_words: str | None = None
    """The sentence a refused act served, as served."""
    outcome_read_by: InstallationNamedActV1 | None = None
    """The read that says how the act ended, when its answer was lost."""
    invalid_fields: tuple[InstallationNamedFieldV1, ...] = ()
    may_have_changed_records: bool = False


class InstallationActInputV1(BaseModel):
    """What a frontend sends to run one act: the form, the confirmation and the passphrase.

    It travels only on a secret channel because it may carry the passphrase.
    """

    model_config = STRICT_FROZEN_CONFIG

    act: InstallationAct
    values: Mapping[str, FormValue] = Field(default_factory=dict, max_length=_MAX_FORM_MEMBERS)
    confirmed: bool = False
    passphrase: SecretStr | None = None


#: Members the window never asks for: an identifier or digest the act reads for
#: itself when it is left empty, a count of log lines it no longer shows, and a
#: key the person would have to judge.
_WITHHELD: Final[Mapping[InstallationAct, frozenset[str]]] = {
    InstallationAct.ARCHIVE_IMPORT: frozenset({"source_digest"}),
    InstallationAct.RECOVERY_ENROLL: frozenset({"profile_id"}),
    InstallationAct.RECOVERY_DISABLE: frozenset({"profile_id"}),
    InstallationAct.RESET_STATUS: frozenset({"operation_id"}),
    InstallationAct.RESET_RESUME: frozenset({"operation_id"}),
    InstallationAct.REPAIR_LOGS: frozenset({"lines"}),
    InstallationAct.REPORT_VERIFY_DOCUMENT: frozenset({"trusted_key"}),
}


#: The kinds of file each act that reads one is offered in the chooser.
_FILE_KINDS: Final[Mapping[InstallationAct, tuple[str, ...]]] = {
    InstallationAct.REPORT_VERIFY_DOCUMENT: ("pdf",),
    InstallationAct.ARCHIVE_INSPECT: ("gz",),
    InstallationAct.ARCHIVE_IMPORT_PREPARE: ("gz",),
    InstallationAct.ARCHIVE_IMPORT: ("gz",),
}

#: The acts that read a backup folder as well as a sealed archive; inspection reads only an archive.
_FOLDER_ACTS: Final[frozenset[InstallationAct]] = frozenset(
    {InstallationAct.ARCHIVE_IMPORT_PREPARE, InstallationAct.ARCHIVE_IMPORT}
)


def _choices(field: ActField) -> tuple[InstallationChoiceV1, ...]:
    if field.name == "area":
        return tuple(InstallationChoiceV1(value=choice, label=area_label(choice)) for choice in field.choices)
    return tuple(InstallationChoiceV1(value=choice, label=choice) for choice in field.choices)


def _empty_choice(field: ActField) -> str | None:
    if field.kind is not ActFieldKind.CHOICE or field.required:
        return None
    return tr("tui.installation.result.area.all") if field.name == "area" else tr("tui.installation.hint.optional")


def _hint(field: ActField) -> str | None:
    if field.supplied_by is not None:
        return tr("tui.installation.hint.supplied")
    if field.kind is ActFieldKind.PATH:
        return tr("tui.installation.hint.file")
    if field.kind is ActFieldKind.JSON:
        return tr("tui.installation.hint.json")
    if not field.required and field.kind not in {ActFieldKind.BOOLEAN, ActFieldKind.CHOICE}:
        return tr("tui.installation.hint.optional")
    return None


def _offer(offered: OfferedAct) -> InstallationActOfferV1:
    contract = offered.contract
    return InstallationActOfferV1(
        act=offered.act,
        settings_section=_SETTINGS_SECTIONS.get(offered.act, "data-management"),
        label=act_label(offered.act),
        summary=act_summary(offered.act),
        effect=tr("tui.installation.effect.reads" if offered.reads_only else "tui.installation.effect.changes"),
        reads_only=offered.reads_only,
        asks_confirmation=offered.asks_confirmation,
        confirm_title=tr("tui.installation.confirm.title", act=act_label(offered.act)),
        takes_passphrase=contract.takes_secret,
        delivers_secret=contract.delivers_secret,
        fields=tuple(
            InstallationFieldV1(
                name=field.name,
                label=field_label(field.name),
                kind=field.kind,
                required=field.required,
                default=field.default,
                choices=_choices(field),
                empty_choice=_empty_choice(field),
                file_kinds=_FILE_KINDS.get(offered.act, ()) if field.kind is ActFieldKind.PATH else (),
                accepts_folder=field.kind is ActFieldKind.PATH and offered.act in _FOLDER_ACTS,
                hint=_hint(field),
            )
            for field in offered.fields
            if field.name not in _WITHHELD.get(offered.act, frozenset())
        ),
    )


def installation_catalogue() -> InstallationCatalogueV1:
    """Serve every act of the runtime's table, worded in the language now in use."""
    acts = offered_acts()
    families = tuple(
        InstallationFamilyV1(
            family=family,
            label=family_label(family),
            acts=tuple(_offer(offered) for offered in acts if offered.family is family),
        )
        for family in InstallationFamily
        if any(offered.family is family for offered in acts)
    )
    return InstallationCatalogueV1(
        language=OutputLanguage(output_language()),
        words=InstallationWordsV1(
            title=tr("tui.installation.title"),
            intro=tr("tui.installation.intro"),
            run=tr("tui.installation.action.run"),
            close=tr("tui.installation.action.close"),
            progress=tr("tui.installation.status.progress"),
            confirm_question=tr("tui.installation.confirm.question"),
            confirm_accept=tr("tui.installation.confirm.accept"),
            confirm_cancel=tr("tui.installation.confirm.cancel"),
            passphrase_label=tr("tui.installation.passphrase.label"),
            passphrase_required=tr("tui.installation.passphrase.required"),
            recovery_heading=tr("cli.config.profile.recovery.code_heading"),
            recovery_warning=tr("cli.config.profile.recovery.code_warning"),
            recovery_prompt=tr("cli.config.profile.recovery.verification_prompt"),
            recovery_confirm=tr("flows.registration.recovery.confirm_button"),
            recovery_cancel=tr("flows.registration.recovery.cancel_button"),
            choose_file=tr("tui.installation.file.choose"),
            change_file=tr("tui.installation.file.change"),
            file_filter=tr("tui.installation.file.filter"),
            choose_folder=tr("tui.installation.file.choose_folder"),
        ),
        families=families,
    )


def _served_door(door: ResultDoor | None) -> InstallationResultDoorV1 | None:
    return None if door is None else InstallationResultDoorV1(kind=door.kind, label=door.label, act=door.act)


def _served_remedy(remedy: ResultRemedy) -> InstallationResultRemedyV1:
    return InstallationResultRemedyV1(words=remedy.words, door=_served_door(remedy.door))


def _served_section(section: ResultSection) -> InstallationResultSectionV1:
    table = section.table
    return InstallationResultSectionV1(
        heading=section.heading,
        lines=section.lines,
        rows=tuple(
            InstallationResultRowV1(label=row.label, value=row.value, note=row.note, tone=row.tone)
            for row in section.rows
        ),
        table=None if table is None else InstallationResultTableV1(columns=table.columns, rows=table.rows),
        remedies=tuple(_served_remedy(remedy) for remedy in section.remedies),
    )


def _refusal_ways(detail: OperationErrorDetailV1 | None) -> tuple[InstallationResultSectionV1, ...]:
    """The ways out a refusal's verdict names, in their served words, never their commands."""
    verdict = None if detail is None else detail.precondition_verdict()
    if verdict is None:
        return ()
    served = serve_precondition_verdict(verdict, served_words_language())
    remedies = [
        worded_remedy(
            served.action_words or served.no_recovery_words,
            None if served.action is None else served.action.action_id,
        ),
        *(
            worded_remedy(alternative.action_words, alternative.action.action_id)
            for alternative in served.alternative_actions
        ),
    ]
    shown = tuple(_served_remedy(remedy) for remedy in remedies if remedy is not None)
    return (InstallationResultSectionV1(remedies=shown),) if shown else ()


def served_outcome(
    presentation: ActPresentation, act: InstallationAct, *, preview: bool, may_have_changed_records: bool
) -> InstallationActOutcomeV1:
    """Serve one presented outcome."""
    detail = presentation.refusal_detail
    read_by = presentation.outcome_read_by
    return InstallationActOutcomeV1(
        act=act,
        stage="preview" if preview else "settled",
        tone=presentation.tone,
        status=presentation.status,
        sections=(
            *(_served_section(section) for section in presentation.sections),
            *_refusal_ways(detail),
        ),
        refusal_words=None if detail is None else detail.refusal_words,
        outcome_read_by=None if read_by is None else InstallationNamedActV1(act=read_by, label=act_label(read_by)),
        may_have_changed_records=may_have_changed_records,
    )


def invalid_outcome(act: InstallationAct, error: ActInputError) -> InstallationActOutcomeV1:
    """Serve a form that made no request: nothing was sent."""
    named = ", ".join(field_label(name) for name in error.fields)
    return InstallationActOutcomeV1(
        act=act,
        stage="invalid",
        tone="error",
        status=tr("tui.installation.status.invalid_fields", fields=named),
        invalid_fields=tuple(InstallationNamedFieldV1(name=name, label=field_label(name)) for name in error.fields),
    )


def _may_have_changed(outcome: ActOutcome, changes_records: bool) -> bool:
    if not changes_records:
        return False
    return isinstance(outcome, ActCompleted | ActFailed) or (
        isinstance(outcome, ActUnreachable) and outcome.effect_unknown
    )


async def _supplied_values(
    offered: OfferedAct,
    values: Mapping[str, FormValue],
    open_client: InstallationClientOpener,
    frontend: OperationFrontendProjection,
) -> dict[str, FormValue] | ActOutcome:
    """Read a member the person left empty from the act that supplies it, as the terminal interface does."""
    prerequisite = offered.prerequisite
    if prerequisite is None or str(values.get(prerequisite.request_member) or "").strip():
        return dict(values)
    supplier = offered_act(prerequisite.act)
    request = supplier.request({field.name: values.get(field.name) for field in supplier.fields}, frontend=frontend)
    outcome = await perform_act(open_client, request, INSTALLATION_ACT_CONTRACTS[prerequisite.act])
    if not isinstance(outcome, ActCompleted):
        return outcome
    return {**values, prerequisite.request_member: supplied_member(prerequisite, outcome.reply)}


async def perform_served_act(
    document: InstallationActInputV1,
    *,
    open_client: InstallationClientOpener,
    frontend: OperationFrontendProjection,
    hold_secret: InstallationSecretHolder | None,
    open_profile: ProfileClientOpener | None = None,
) -> InstallationActOutcomeV1:
    """Run one act from a served form and serve how it settled.

    A repair report fills the rows it could not check from the diagnosis of
    the profile ``open_profile`` connects to, when a person is signed in.

    An act that asks for confirmation and is not confirmed is sent unconfirmed,
    which changes nothing; when the confirmed request would change records,
    its outcome is a preview the person confirms before it is sent again. The
    passphrase is passed to the act once, which wipes it on every path.
    """
    offered = offered_act(document.act)
    try:
        supplied = await _supplied_values(offered, document.values, open_client, frontend)
        if not isinstance(supplied, dict):
            prerequisite = offered.prerequisite
            contract = offered.contract if prerequisite is None else INSTALLATION_ACT_CONTRACTS[prerequisite.act]
            return served_outcome(
                present_outcome(supplied, contract), document.act, preview=False, may_have_changed_records=False
            )
        request = offered.request(supplied, frontend=frontend, confirmed=document.confirmed)
        # Only a request that would change records once confirmed is worth showing first.
        preview = (
            offered.asks_confirmation
            and not document.confirmed
            and offered.changes_records(offered.request(supplied, frontend=frontend, confirmed=True))
        )
    except ActInputError as error:
        return invalid_outcome(document.act, error)
    changes_records = offered.changes_records(request)
    # Copied out of the document only here, where the act consumes and wipes it on every path.
    secret = document.passphrase
    outcome = await perform_act(
        open_client,
        request,
        offered.contract,
        passphrase=None if secret is None else bytearray(secret.get_secret_value().encode("utf-8")),
        hold_secret=hold_secret if offered.contract.delivers_secret else None,
    )
    outcome = await with_open_profile_rows(outcome, open_profile)
    return served_outcome(
        present_outcome(outcome, offered.contract, preview=preview),
        document.act,
        preview=preview,
        may_have_changed_records=_may_have_changed(outcome, changes_records),
    )


__all__ = [
    "FormValue",
    "InstallationActInputV1",
    "InstallationActOfferV1",
    "InstallationActOutcomeV1",
    "InstallationCatalogueV1",
    "InstallationChoiceV1",
    "InstallationFamilyV1",
    "InstallationFieldV1",
    "InstallationNamedActV1",
    "InstallationNamedFieldV1",
    "InstallationResultDoorV1",
    "InstallationResultRemedyV1",
    "InstallationResultRowV1",
    "InstallationResultSectionV1",
    "InstallationResultTableV1",
    "InstallationWordsV1",
    "installation_catalogue",
    "invalid_outcome",
    "perform_served_act",
    "served_outcome",
]
