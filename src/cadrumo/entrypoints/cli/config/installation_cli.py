"""The ``config installation`` commands: the served installation catalogue and one act at a time.

A frontend that renders only what it is served reads the catalogue, collects
a form, and runs the act here. The form and any passphrase arrive only on the
machine-secret channel, never as arguments. An act that hands out a recovery
code delivers it on the inherited handoff descriptor and reads the person's
copy back from the verification descriptor; the code never enters the
envelope, standard output, an argument or a log.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import typer
from pydantic import SecretBytes, SecretStr, ValidationError

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.output import activate_subcommand_output_language
from cadrumo_client.commands.recovery_handover import (
    close_recovery_descriptors,
    exchange_recovery_code,
    validated_recovery_descriptors,
)
from cadrumo_client.commands.secure_input import (
    MachineSecretPayload,
    read_machine_secret_payload,
    select_machine_secret_channel,
)
from cadrumo_client.contracts.installation_requests import INSTALLATION_ACT_CONTRACTS, InstallationAct
from cadrumo_client.transport.client_event_loop import run_client_coroutine

from ...installation.served import (
    InstallationActInputV1,
    InstallationActOutcomeV1,
    installation_catalogue,
    perform_served_act,
)
from ..common import emit_envelope
from ..invocation_services import invocation_services

if TYPE_CHECKING:
    from cadrumo.core.external_constants import OutputLanguage
    from cadrumo_client.transport.installation_client import InstallationSecretHolder

_ENCODING = "utf-8"


class InstallationActSecrets(MachineSecretPayload):
    """Machine-channel material for ``config installation act``.

    ``form`` is a JSON object of the act's form members; blank is an empty
    form. ``passphrase`` is blank when the act takes none.
    """

    form: str = ""
    passphrase: SecretStr = SecretStr("")


def config_installation_catalogue(ctx: typer.Context, output_language: OutputLanguage | None = None) -> None:
    """Print every installation act the runtime serves, with its form and wording."""
    activate_subcommand_output_language(ctx, output_language)
    catalogue = installation_catalogue()
    emit_envelope(
        ctx,
        command="config.installation.catalogue",
        result=catalogue,
        lines=[f"{offer.act.value}\t{offer.label}" for family in catalogue.families for offer in family.acts],
    )


def _act_input(act: InstallationAct, *, confirmed: bool, secrets: InstallationActSecrets) -> InstallationActInputV1:
    """Validate the form the channel carried into the act's served input."""
    passphrase = secrets.passphrase.get_secret_value()
    try:
        values = json.loads(secrets.form) if secrets.form.strip() else {}
        return InstallationActInputV1.model_validate(
            {
                "act": act,
                "values": values,
                "confirmed": confirmed,
                "passphrase": passphrase or None,
            }
        )
    except (ValueError, ValidationError) as error:
        raise CliRefusedBoundaryError(
            translated_message="cli.config.custody.errors.secrets_fd_invalid_json",
            context={"expected_fields": "form"},
        ) from error


def _recovery_holder(descriptors: tuple[int, int] | None) -> InstallationSecretHolder | None:
    """Hand a delivered code to the caller on the descriptor pair, and bring back its copy.

    A caller that closes the verification descriptor without a copy declines
    the code, and the act then installs nothing that depended on it.
    """
    if descriptors is None:
        return None

    def hold(delivered: bytearray) -> SecretBytes | None:
        try:
            supplied = exchange_recovery_code(descriptors, delivered.decode(_ENCODING))
        except CliRefusedBoundaryError:
            return None
        return SecretBytes(supplied.encode(_ENCODING))

    return hold


def _outcome_lines(outcome: InstallationActOutcomeV1) -> list[str]:
    """Print a served outcome as the plain text it is: its status, then each section's words, rows and ways out."""
    lines = [outcome.status]
    if outcome.refusal_words is not None:
        lines.append(outcome.refusal_words)
    for section in outcome.sections:
        if section.heading is not None:
            lines.append(section.heading)
        lines.extend(section.lines)
        lines.extend(
            "\t".join((row.label, row.value) if row.note is None else (row.label, row.value, row.note))
            for row in section.rows
        )
        if section.table is not None:
            lines.append("\t".join(section.table.columns))
            lines.extend("\t".join(cells) for cells in section.table.rows)
        lines.extend(remedy.words for remedy in section.remedies)
    return lines


def config_installation_act(
    ctx: typer.Context,
    act: InstallationAct,
    confirmed: bool = False,
    secrets_stdin: bool = False,
    secrets_fd: int | None = None,
    recovery_handoff_fd: int | None = None,
    recovery_verification_fd: int | None = None,
    output_language: OutputLanguage | None = None,
) -> None:
    """Run one installation act from a served form and print how it settled."""
    activate_subcommand_output_language(ctx, output_language)
    from cadrumo.core.operations import OperationFrontendProjection
    from cadrumo_client.transport.installation_client import open_installed_installation_client

    if recovery_handoff_fd is None and INSTALLATION_ACT_CONTRACTS[act].delivers_secret:
        raise CliRefusedBoundaryError(translated_message="cli.config.profile.recovery.channel_absent")
    descriptors = validated_recovery_descriptors(
        passphrase_fd=secrets_fd,
        handoff_fd=recovery_handoff_fd,
        verification_fd=recovery_verification_fd,
    )
    try:
        selection = select_machine_secret_channel(secrets_stdin=secrets_stdin, secrets_fd=secrets_fd)
        secrets = (
            InstallationActSecrets()
            if selection is None
            else read_machine_secret_payload(InstallationActSecrets, selection=selection)
        )
        document = _act_input(act, confirmed=confirmed, secrets=secrets)
        outcome: InstallationActOutcomeV1 = run_client_coroutine(
            perform_served_act(
                document,
                open_client=open_installed_installation_client,
                frontend=OperationFrontendProjection.CLI,
                hold_secret=_recovery_holder(descriptors),
                open_profile=(
                    invocation_services(ctx).open_signed_in_profile if act is InstallationAct.REPAIR_REPORT else None
                ),
            )
        )
    finally:
        close_recovery_descriptors(descriptors)
    emit_envelope(
        ctx,
        command="config.installation.act",
        result=outcome,
        lines=_outcome_lines(outcome),
    )


__all__ = ["InstallationActSecrets", "config_installation_act", "config_installation_catalogue"]
