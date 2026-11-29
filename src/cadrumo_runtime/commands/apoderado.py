"""Apoderado CLI command surface."""

from __future__ import annotations

import typer
from pydantic import SecretStr

from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import tr
from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.output import activate_subcommand_output_language
from cadrumo_client.commands.profile_binding import bound_profile_client
from cadrumo_client.commands.secure_input import MachineSecretPayload

from .presentation import emit_envelope
from .runtime_auth_apoderado import (
    apoderado_catalogue,
    check_apoderado,
    clear_apoderado,
    configure_apoderado,
    read_apoderado_status,
)


class ApoderadoConfigureSecrets(MachineSecretPayload):
    """Strict machine-channel payload for ``apoderado configure``.

    The represented party's NIF is private taxpayer data, so it is never an
    ``argv`` value that the process table and shell history would keep.
    """

    represented_nif: SecretStr


def apoderado_scopes_list(
    ctx: typer.Context,
    output_language: OutputLanguage | None = None,
) -> None:
    """List all available representative scopes in the vocabulary."""
    activate_subcommand_output_language(ctx, output_language)
    from cadrumo.application.auth.apoderado_scopes import apoderado_scope_label_key
    from cadrumo.application.reference_catalogue import list_apoderado_scopes

    from .profile_support import authority_operation

    result = list_apoderado_scopes(operation=authority_operation(ctx))
    lines = [f"{s.code}\t{tr(apoderado_scope_label_key(s.code))}" for s in result.scopes]
    emit_envelope(ctx, command="config.auth.apoderado.scopes.list", result=result, lines=lines)


def apoderado_status(
    ctx: typer.Context,
    output_language: OutputLanguage | None = None,
) -> None:
    """Report the offline apoderado configuration status."""
    activate_subcommand_output_language(ctx, output_language)
    from cadrumo_client.commands.payloads import ApoderadoStatusResult

    result = read_apoderado_status(ctx)

    lines = [
        f"bucket_id\t{result.bucket_id}",
        f"configured\t{result.configured}",
    ]
    if result.configured:
        lines.append(f"represented_nif\t{result.represented_nif}")
        lines.append(f"granted_scopes\t{','.join(result.granted_scopes)}")

    # Project the canonical ApoderadoStatus field-by-field rather than through a
    # JSON round-trip: the envelope now carries the same typed contract, and a
    # JSON dump would hand it a stringified instant that the strict schema
    # correctly refuses.
    status_result = ApoderadoStatusResult(
        bucket_id=str(result.bucket_id),
        configured=result.configured,
        represented_nif=result.represented_nif,
        granted_scopes=list(result.granted_scopes),
        catalogue_version=result.catalogue_version,
        configured_at=result.configured_at,
    )
    emit_envelope(ctx, command="config.auth.apoderado.status", result=status_result, lines=lines)


def apoderado_configure(
    ctx: typer.Context,
    scope: list[str] | None = None,
    secrets_stdin: bool = False,
    secrets_fd: int | None = None,
    output_language: OutputLanguage | None = None,
) -> None:
    """Configure the active profile's apoderado representation.

    With ``--secrets-stdin`` or ``--secrets-fd`` the represented NIF arrives as
    one bounded strict-JSON object and ``--scope`` names the scopes (the
    automation and piped-host path). Without a channel, ``--scope`` asks for the
    NIF through a hidden prompt on a real console; with neither, the verb hosts
    the paged apoderado flow, whose reviewed answers commit through the same
    :class:`~cadrumo.application.auth.apoderado_service.ApoderadoService`. Either
    way the write lands only in the apoderado encrypted namespace -- never as a
    profile fact.
    """
    activate_subcommand_output_language(ctx, output_language)
    from cadrumo.application.auth.apoderado_flow import collect_apoderado_flow_answers
    from cadrumo.application.auth.apoderado_service import ApoderadoRepresentedNifInvalidError
    from cadrumo.application.flows.errors import FlowUnsupportedConsoleError
    from cadrumo_client.commands.secure_input import (
        prompt_secret_no_echo,
        read_machine_secret_payload,
        select_machine_secret_channel,
    )

    selection = select_machine_secret_channel(secrets_stdin=secrets_stdin, secrets_fd=secrets_fd)
    catalogue = apoderado_catalogue(ctx)
    scope_tokens = tuple(scope or ())
    if selection is None and not scope_tokens:
        try:
            represented_nif, scope_tokens = collect_apoderado_flow_answers(catalogue)
        except FlowUnsupportedConsoleError as exc:
            raise CliRefusedBoundaryError(
                translated_message="cli.config.auth.apoderado.configure.no_console_hint",
            ) from exc
        except ApoderadoRepresentedNifInvalidError as exc:
            raise CliRefusedBoundaryError(
                translated_message="errors.refused.refused_apoderado_invalid_represented_nif",
            ) from exc
    else:
        if not scope_tokens:
            # A late, catalogue-driven refusal must enumerate the accepted
            # scope set, never bare "value required" -- the CLI gate is the
            # operator's first instructive surface. It refuses before the
            # secret channel is read, so no NIF is consumed for nothing.
            raise CliRefusedBoundaryError(
                translated_message="cli.config.auth.apoderado.configure.scope_required",
                context={"codes": ", ".join(sorted(catalogue.code_set()))},
            )
        if selection is not None:
            secrets = read_machine_secret_payload(ApoderadoConfigureSecrets, selection=selection)
            represented_nif = secrets.represented_nif.get_secret_value()
        else:
            represented_nif = prompt_secret_no_echo(tr("cli.config.auth.apoderado.configure.represented_nif_prompt"))

    try:
        result = configure_apoderado(ctx, represented_nif=represented_nif, scope_tokens=scope_tokens)
    except ApoderadoRepresentedNifInvalidError as exc:
        # The NIF is sent only as an ephemeral operation operand and never enters
        # the request or refusal context.
        raise CliRefusedBoundaryError(
            translated_message="errors.refused.refused_apoderado_invalid_represented_nif",
        ) from exc

    from cadrumo_client.commands.payloads import ApoderadoConfigureResult

    lines = [
        f"bucket_id\t{result.bucket_id}",
        f"represented_nif\t{result.represented_nif}",
        f"granted_scopes\t{','.join(result.granted_scopes)}",
    ]
    configure_result = ApoderadoConfigureResult(
        bucket_id=str(result.bucket_id),
        represented_nif=result.represented_nif,
        granted_scopes=list(result.granted_scopes),
        catalogue_version=result.catalogue_version,
        configured_at=result.configured_at,
        notes=result.notes,
    )
    emit_envelope(ctx, command="config.auth.apoderado.configure", result=configure_result, lines=lines)


def apoderado_clear(
    ctx: typer.Context,
    yes: bool = False,
    output_language: OutputLanguage | None = None,
) -> None:
    """Clear the stored apoderado configuration of the bound profile, only with ``--yes``."""
    activate_subcommand_output_language(ctx, output_language)
    if not yes:
        raise CliRefusedBoundaryError(translated_message="cli.config.auth.apoderado.clear_requires_yes")
    from cadrumo_client.commands.payloads import ApoderadoClearResult

    profile_id = bound_profile_client(ctx).profile_id
    cleared = clear_apoderado(ctx)

    clear_result = ApoderadoClearResult(bucket_id=str(profile_id), cleared=cleared)
    lines = [
        f"bucket_id\t{profile_id}",
        f"cleared\t{cleared}",
    ]
    emit_envelope(ctx, command="config.auth.apoderado.clear", result=clear_result, lines=lines)


def apoderado_check(
    ctx: typer.Context,
    output_language: OutputLanguage | None = None,
) -> None:
    """Refuse the apoderado live check, which is not wired to live AEAT reads."""
    activate_subcommand_output_language(ctx, output_language)
    # ``check`` is the live-verification verb. The live AEAT-read path is not
    # wired (live reads are refused at this boundary per the safety gate), so
    # the service refuses rather than silently re-reading stored configuration
    # and presenting it as a live result. Surface the registered refusal copy;
    # ``status`` is the offline configuration read.
    check_apoderado(ctx)


__all__ = [
    "ApoderadoConfigureSecrets",
    "apoderado_check",
    "apoderado_clear",
    "apoderado_configure",
    "apoderado_scopes_list",
    "apoderado_status",
]
