"""Certificate secret-set conformance with the canonical machine channels."""

from __future__ import annotations

import pytest
from pydantic import SecretStr
from pydantic_core import ValidationError

from cadrumo_client.commands.parameters import OptionSpec
from cadrumo_runtime.commands.auth_specs import AUTH_COMMAND_SPECS
from cadrumo_runtime.commands.certificate import CertificateSecretSetSecrets

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def test_certificate_payload_exposes_the_hard_cut_field() -> None:
    assert tuple(CertificateSecretSetSecrets.model_fields) == ("certificate_passphrase",)
    payload = CertificateSecretSetSecrets(certificate_passphrase=SecretStr("not-a-real-passphrase"))
    assert "not-a-real-passphrase" not in repr(payload)

    with pytest.raises(ValidationError):
        CertificateSecretSetSecrets.model_validate({"secret": "retired-field"})


def test_certificate_secret_set_declares_the_canonical_channel_pair_once() -> None:
    (spec,) = (row for row in AUTH_COMMAND_SPECS if row.key == "config_auth_certificate_secret_set")
    channel_parameters = [
        (parameter.name, parameter.declarations)
        for parameter in spec.parameters
        if isinstance(parameter, OptionSpec) and parameter.name in {"secrets_stdin", "secrets_fd"}
    ]

    assert channel_parameters == [
        ("secrets_stdin", ("--secrets-stdin",)),
        ("secrets_fd", ("--secrets-fd",)),
    ]


_SECRET_LEAVES = {
    "config_auth_certificate_secret_set": ("certificate", ("certificate_passphrase",)),
    "config_auth_credential_set": ("credential", ("password",)),
    "config_auth_apoderado_configure": ("apoderado", ("represented_nif",)),
}


@pytest.mark.parametrize("key", sorted(_SECRET_LEAVES))
def test_secret_leaves_take_their_secret_only_through_the_canonical_channels(key: str) -> None:
    """No option of a secret-bearing leaf can carry the secret: it has the channel pair and no value spelling."""
    (spec,) = (row for row in AUTH_COMMAND_SPECS if row.key == key)
    assert spec.machine_secret is not None
    ((variant_key, fields),) = (
        (variant.key, tuple(field.name for field in variant.fields)) for variant in spec.machine_secret.variants
    )
    assert (variant_key, fields) == _SECRET_LEAVES[key]
    declarations = {
        declaration
        for parameter in spec.parameters
        if isinstance(parameter, OptionSpec)
        for declaration in parameter.declarations
    }
    assert {"--secrets-stdin", "--secrets-fd"} <= declarations
    for field in fields:
        assert f"--{field.replace('_', '-')}" not in declarations
    assert "--represented-nif" not in declarations
    assert "--password" not in declarations


def test_credential_and_apoderado_payloads_hide_their_secret_and_refuse_extra_fields() -> None:
    from cadrumo_runtime.commands.apoderado import ApoderadoConfigureSecrets
    from cadrumo_runtime.commands.auth import AuthCredentialSetSecrets

    credential = AuthCredentialSetSecrets(password=SecretStr("not-a-real-password"))
    assert "not-a-real-password" not in repr(credential)
    represented = ApoderadoConfigureSecrets(represented_nif=SecretStr("X0001502F"))
    assert "X0001502F" not in repr(represented)
    with pytest.raises(ValidationError):
        AuthCredentialSetSecrets.model_validate({"password": "x", "provider": "certificate"})
    with pytest.raises(ValidationError):
        ApoderadoConfigureSecrets.model_validate({"nif": "X0001502F"})


@pytest.mark.parametrize(
    ("handler_name", "refusal_key"),
    [
        ("certificate_remove", "cli.config.auth.certificate.remove.requires_yes"),
        ("certificate_secret_remove", "cli.config.auth.certificate.secret.remove.requires_yes"),
    ],
)
def test_certificate_removals_refuse_before_the_runtime_without_yes(
    monkeypatch: pytest.MonkeyPatch, handler_name: str, refusal_key: str
) -> None:
    from typing import cast

    import typer

    from cadrumo_client.commands.errors import CliRefusedBoundaryError
    from cadrumo_runtime.commands import certificate, runtime_certificate

    def unreachable(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("an unconfirmed removal must not reach the runtime")

    monkeypatch.setattr(certificate, "activate_subcommand_output_language", lambda *_args: None)
    monkeypatch.setattr(runtime_certificate, "remove_source", unreachable)
    monkeypatch.setattr(runtime_certificate, "remove_source_passphrase", unreachable)
    handler = getattr(certificate, handler_name)
    context = cast(typer.Context, cast(object, None))

    with pytest.raises(CliRefusedBoundaryError) as error:
        handler(context, name="personal")
    assert error.value.translated_message == refusal_key


@pytest.mark.parametrize(
    ("key", "yes_declaration"),
    [
        ("config_auth_apoderado_clear", "--yes"),
        ("config_auth_certificate_remove", "--yes"),
        ("config_auth_certificate_secret_remove", "--yes"),
    ],
)
def test_destructive_auth_removals_declare_a_confirmation_flag(key: str, yes_declaration: str) -> None:
    (spec,) = (row for row in AUTH_COMMAND_SPECS if row.key == key)
    declarations = {
        declaration
        for parameter in spec.parameters
        if isinstance(parameter, OptionSpec)
        for declaration in parameter.declarations
    }
    assert yes_declaration in declarations
