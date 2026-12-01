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
from .door import ActCompleted, ActFailed, ActOutcome, ActUnreachable, InstallationClientOpener, perform_act
from .presentation import ActPresentation, ActTone, present_outcome
from .texts import act_label, act_summary, family_label, field_label

#: The most members one act's form may carry in a served request.
_MAX_FORM_MEMBERS: Final[int] = 32

type FormValue = bool | int | str | None
"""One form member as a frontend holds it: a switch, a number, or text."""


class InstallationFieldV1(BaseModel):
    """One member of an act's form."""

    model_config = STRICT_FROZEN_CONFIG

    name: str
    label: str
    kind: ActFieldKind
    required: bool
    default: FormValue = None
    choices: tuple[str, ...] = ()
    hint: str | None = None
    """What the person is told about the member: optional, a path, a JSON value, or read first."""


class InstallationActOfferV1(BaseModel):
    """One act as a frontend offers it."""

    model_config = STRICT_FROZEN_CONFIG

    act: InstallationAct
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
    lines: tuple[str, ...] = ()
    table: InstallationResultTableV1 | None = None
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


def _hint(field: ActField) -> str | None:
    if field.supplied_by is not None:
        return tr("tui.installation.hint.supplied")
    if field.kind is ActFieldKind.PATH:
        return tr("tui.installation.hint.path")
    if field.kind is ActFieldKind.JSON:
        return tr("tui.installation.hint.json")
    if not field.required and field.kind is not ActFieldKind.BOOLEAN:
        return tr("tui.installation.hint.optional")
    return None


def _offer(offered: OfferedAct) -> InstallationActOfferV1:
    contract = offered.contract
    return InstallationActOfferV1(
        act=offered.act,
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
                choices=field.choices,
                hint=_hint(field),
            )
            for field in offered.fields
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
        ),
        families=families,
    )


def served_outcome(
    presentation: ActPresentation, act: InstallationAct, *, preview: bool, may_have_changed_records: bool
) -> InstallationActOutcomeV1:
    """Serve one presented outcome."""
    table = presentation.table
    detail = presentation.refusal_detail
    read_by = presentation.outcome_read_by
    return InstallationActOutcomeV1(
        act=act,
        stage="preview" if preview else "settled",
        tone=presentation.tone,
        status=presentation.status,
        lines=presentation.lines,
        table=None if table is None else InstallationResultTableV1(columns=table.columns, rows=table.rows),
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
) -> InstallationActOutcomeV1:
    """Run one act from a served form and serve how it settled.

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
    "InstallationFamilyV1",
    "InstallationFieldV1",
    "InstallationNamedActV1",
    "InstallationNamedFieldV1",
    "InstallationResultTableV1",
    "InstallationWordsV1",
    "installation_catalogue",
    "invalid_outcome",
    "perform_served_act",
    "served_outcome",
]
