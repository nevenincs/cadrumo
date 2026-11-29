"""Certificate-source registry CLI command surface.

Mounted on ``config auth`` as ``cadrumo-runtime config auth certificate ...``.
Register, enumerate, select, remove, and check the expiry/rotation
health of named PKCS#12 certificate sources — multi-cert support lets
a gestor managing several taxpayers register one certificate per
entity and select the active one, rather than re-running
``auth configure --file`` on every switch. ``secret`` is the
per-source passphrase slice: instead of one global, env-only
``CADRUMO_CERTIFICATE_PASSWORD_SECRET`` shared by whichever source happens
to be active, ``certificate secret set`` binds a passphrase to one
named source through the sole
:class:`~application.auth.certificate_secret_backend.CertificateSecretBackend`.

See Also:
    :func:`~application.auth.certificate_source_operations.register_operator_certificate_source`
        Application service behind ``certificate register``.
    :func:`~application.auth.certificate_source_operations.list_operator_certificate_sources`
        Application service behind ``certificate list``.
    :func:`~application.auth.certificate_source_operations.select_operator_certificate_source`
        Application service behind ``certificate select``.
    :class:`~application.auth.certificate_secret_backend.CertificateSecretBackend`
        Per-source encrypted passphrase owner used by ``certificate secret`` verbs.
    :mod:`~cadrumo_client.commands.payloads`
        Typed JSON payload schemas shared by config auth command results.
"""

from __future__ import annotations

from pathlib import Path

import typer
from pydantic import SecretStr

from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import tr
from cadrumo.core.json_contract import Notice, NoticeSeverity
from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.output import activate_subcommand_output_language
from cadrumo_client.commands.secure_input import MachineSecretPayload

from .presentation import emit_envelope


class CertificateSecretSetSecrets(MachineSecretPayload):
    """Strict machine-channel payload for ``certificate secret set``.

    One bounded JSON object carrying only the PKCS#12 passphrase as a
    :class:`~pydantic.SecretStr`; ``extra="forbid"`` refuses an unexpected
    field. The passphrase is never accepted as an ``argv`` value.
    """

    certificate_passphrase: SecretStr


def certificate_register(
    ctx: typer.Context,
    name: str,
    file: Path,
    friendly_name: str | None = None,
    output_language: OutputLanguage | None = None,
) -> None:
    """Register (or re-point) a named certificate source for the active profile."""
    activate_subcommand_output_language(ctx, output_language)
    from .runtime_certificate import register_source

    result = register_source(ctx, name=name, file=file, friendly_name=friendly_name)

    from cadrumo_client.commands.payloads import CertificateSourceMutationPayload

    payload = CertificateSourceMutationPayload(name=result.name, certificate_path=result.certificate_path)
    emit_envelope(
        ctx,
        command="config.auth.certificate.register",
        result=payload,
        lines=(
            f"name\t{result.name}",
            f"certificate_path\t{result.certificate_path}",
        ),
    )


def certificate_list(
    ctx: typer.Context,
    output_language: OutputLanguage | None = None,
) -> None:
    """Enumerate every registered certificate source for the active profile."""
    activate_subcommand_output_language(ctx, output_language)
    from cadrumo_client.commands.payloads import CertificateSourceListPayload, CertificateSourcePayloadEntry

    from .runtime_certificate import list_sources

    report = list_sources(ctx)
    payload = CertificateSourceListPayload(
        sources=[
            CertificateSourcePayloadEntry(
                name=source.name,
                certificate_path=source.certificate_path,
                friendly_name=source.friendly_name,
                active=source.active,
                registered_at=source.registered_at,
            )
            for source in report.sources
        ],
        active_source=report.active_source,
    )
    if not report.sources:
        lines = ["sources\t<none>"]
    else:
        lines = [f"active_source\t{report.active_source or '<none>'}"]
        for source in report.sources:
            marker = "*" if source.active else " "
            label = f" ({source.friendly_name})" if source.friendly_name else ""
            lines.append(f"{marker}\t{source.name}{label}\t{source.certificate_path}")
    emit_envelope(ctx, command="config.auth.certificate.list", result=payload, lines=lines)


def certificate_select(
    ctx: typer.Context,
    name: str,
    output_language: OutputLanguage | None = None,
) -> None:
    """Mark ``name`` the active certificate source; its path becomes the certificate-provider path."""
    activate_subcommand_output_language(ctx, output_language)
    from .runtime_certificate import select_source

    result = select_source(ctx, name=name)

    from cadrumo_client.commands.payloads import CertificateSourceMutationPayload

    payload = CertificateSourceMutationPayload(
        name=result.name,
        certificate_path=result.certificate_path,
        active=result.active,
    )
    emit_envelope(
        ctx,
        command="config.auth.certificate.select",
        result=payload,
        lines=(
            f"name\t{result.name}",
            f"certificate_path\t{result.certificate_path}",
            f"active\t{result.active}",
        ),
    )


def certificate_remove(
    ctx: typer.Context,
    name: str,
    yes: bool = False,
    output_language: OutputLanguage | None = None,
) -> None:
    """Remove ``name`` from the certificate-source registry, only with ``--yes``. A no-op when it is not registered."""
    activate_subcommand_output_language(ctx, output_language)
    if not yes:
        raise CliRefusedBoundaryError(translated_message="cli.config.auth.certificate.remove.requires_yes")
    from .runtime_certificate import remove_source

    result = remove_source(ctx, name=name)

    from cadrumo_client.commands.payloads import CertificateSourceMutationPayload

    payload = CertificateSourceMutationPayload(name=result.name, removed=result.removed)
    emit_envelope(
        ctx,
        command="config.auth.certificate.remove",
        result=payload,
        lines=(
            f"name\t{result.name}",
            f"removed\t{result.removed}",
        ),
    )


def certificate_check(
    ctx: typer.Context,
    output_language: OutputLanguage | None = None,
) -> None:
    """Report expiry/rotation status for every registered certificate source.

    Reuses the same local PKCS#12 expiry probe ``auth test`` runs for the
    active certificate provider, applied per named source rather than
    only the currently selected one. A source within the warning or
    critical renewal window surfaces a non-blocking warning
    :class:`~core.json_contract.Notice` naming it, so a gestor
    managing several apoderado certificates gets a reminder for each one
    individually rather than only the active certificate.
    """
    activate_subcommand_output_language(ctx, output_language)
    from cadrumo.application.auth.probes import PROBE_RESULTS_NEEDING_ATTENTION
    from cadrumo_client.commands.payloads import CertificateSourceCheckEntryPayload, CertificateSourceCheckPayload

    from .runtime_certificate import check_sources

    report = check_sources(ctx)
    payload = CertificateSourceCheckPayload(
        entries=[
            CertificateSourceCheckEntryPayload(
                name=entry.name,
                certificate_path=entry.certificate_path,
                friendly_name=entry.friendly_name,
                active=entry.active,
                result=entry.result,
                summary=entry.summary,
                days_until_expiry=entry.days_until_expiry,
            )
            for entry in report.entries
        ],
        has_warnings=report.has_warnings,
    )

    # Expiry is an observation, not proof that selecting this source is safe:
    # renewal or replacement remains the operator's decision, so these notices
    # intentionally expose no executable action.
    notices = [
        Notice(
            severity=NoticeSeverity.WARNING,
            code=f"config.auth.certificate.check.{entry.result}",
            message=entry.summary,
            context={"name": entry.name, "result": entry.result},
        )
        for entry in report.entries
        if entry.result in PROBE_RESULTS_NEEDING_ATTENTION
    ]

    if not report.entries:
        lines: list[str] = ["sources\t<none>"]
    else:
        lines = []
        for entry in report.entries:
            marker = "*" if entry.active else " "
            label = f" ({entry.friendly_name})" if entry.friendly_name else ""
            lines.append(f"{marker}\t{entry.name}{label}\t{entry.result}\t{entry.summary}")
        for notice in notices:
            lines.append(f"WARNING\t{notice.message}")

    emit_envelope(
        ctx,
        command="config.auth.certificate.check",
        result=payload,
        lines=lines,
        notices=notices,
    )


def certificate_secret_set(
    ctx: typer.Context,
    name: str,
    secrets_stdin: bool = False,
    secrets_fd: int | None = None,
    output_language: OutputLanguage | None = None,
) -> None:
    """Bind (or rotate) the passphrase for the named certificate source.

    The passphrase is never an ``argv`` value (the process table and shell
    history must not see it): it arrives via a hidden no-echo prompt or one
    bounded strict-JSON object through one canonical machine-secret channel.
    """
    activate_subcommand_output_language(ctx, output_language)
    from cadrumo_client.commands.secure_input import (
        prompt_secret_no_echo,
        read_machine_secret_payload,
        select_machine_secret_channel,
    )

    selection = select_machine_secret_channel(
        secrets_stdin=secrets_stdin,
        secrets_fd=secrets_fd,
    )
    if selection is not None:
        secret = read_machine_secret_payload(
            CertificateSecretSetSecrets,
            selection=selection,
        ).certificate_passphrase.get_secret_value()
    else:
        secret = prompt_secret_no_echo(
            tr(
                "cli.config.auth.certificate.secret.set.secret_prompt",
            ),
        )

    from .runtime_certificate import set_source_passphrase

    try:
        result = set_source_passphrase(ctx, name=name, secret=bytearray(secret.encode("utf-8")))
    finally:
        secret = ""

    from cadrumo_client.commands.payloads import CertificateSourceSecretMutationPayload

    payload = CertificateSourceSecretMutationPayload(
        name=result.name,
        has_secret=result.has_secret,
        rotated=result.rotated,
    )
    emit_envelope(
        ctx,
        command="config.auth.certificate.secret.set",
        result=payload,
        lines=(
            f"name\t{result.name}",
            f"rotated\t{result.rotated}",
        ),
    )


def certificate_secret_remove(
    ctx: typer.Context,
    name: str,
    yes: bool = False,
    output_language: OutputLanguage | None = None,
) -> None:
    """Remove the passphrase bound to the named certificate source, only with ``--yes``. A no-op when unset."""
    activate_subcommand_output_language(ctx, output_language)
    if not yes:
        raise CliRefusedBoundaryError(translated_message="cli.config.auth.certificate.secret.remove.requires_yes")
    from .runtime_certificate import remove_source_passphrase

    result = remove_source_passphrase(ctx, name=name)

    from cadrumo_client.commands.payloads import CertificateSourceSecretMutationPayload

    payload = CertificateSourceSecretMutationPayload(
        name=result.name,
        has_secret=result.has_secret,
        removed=result.removed,
    )
    emit_envelope(
        ctx,
        command="config.auth.certificate.secret.remove",
        result=payload,
        lines=(
            f"name\t{result.name}",
            f"removed\t{result.removed}",
        ),
    )


__all__ = [
    "certificate_check",
    "certificate_list",
    "certificate_register",
    "certificate_remove",
    "certificate_secret_remove",
    "certificate_secret_set",
    "certificate_select",
]
