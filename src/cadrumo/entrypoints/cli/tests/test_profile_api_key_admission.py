"""An explicit CLI API key uses only the protected runtime login path."""

from __future__ import annotations

import io
import os
import sys
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from typing import cast
from uuid import uuid4

import pytest
import typer
from click.testing import Result

from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import tr
from cadrumo.entrypoints.cli import profile_authentication_gate, profile_session_gate
from cadrumo.entrypoints.cli.command_specs import COMMAND_GRAPH
from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.profile_authentication import (
    ProfileAuthenticationMethod,
    ProfileSecretSourceOptions,
)
from cadrumo_client.commands.secure_input import ProfileSecretChannel, ProfileSecretSelection
from cadrumo_client.contracts.command_ports import ProfileAuthenticationPosture

from ..profile_authentication_policy import profile_authentication_posture

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_API_AUTH_KEYS = (
    "cli.config.custody.profile_auth_method_help",
    "cli.config.custody.errors.profile_secrets_api_key_requires_channel",
    "cli.config.custody.errors.profile_secrets_api_key_inapplicable",
    "cli.config.custody.errors.profile_secrets_method_mismatch",
)

# These leaves read their own document from standard input, so the root key can
# reach them only through a descriptor that is a different source; each one's
# own stdin switch is set, as an operator invoking it must.
_STDIN_DOCUMENT_LEAVES: Mapping[str, Mapping[str, object]] = {
    "app_ledger_evidence_add_stream": {},
    "app_ledger_import_stream": {},
    "app_ledger_invoice_import_stream": {},
    "app_ledger_actividad_asset_create": {"asset_stdin": True},
    "config_profile_set_effective": {"fact_stdin": True},
}


@contextmanager
def _distinct_key_descriptor() -> Generator[int]:
    """Yield a root-key descriptor beside a standard input that is another real pipe; neither is read."""
    key_reader, key_writer = os.pipe()
    document_reader, document_writer = os.pipe()
    document = os.fdopen(document_reader, "rb")
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(sys, "stdin", io.TextIOWrapper(document))
            yield key_reader
    finally:
        document.close()
        for descriptor in (key_reader, key_writer, document_writer):
            os.close(descriptor)


@pytest.mark.parametrize("language", tuple(OutputLanguage))
def test_api_auth_help_and_refusals_are_localised(language: OutputLanguage) -> None:
    for key in _API_AUTH_KEYS:
        value = tr(key, locale=language)
        assert value and value != key


def _context(source: ProfileSecretSourceOptions) -> typer.Context:
    app = typer.Typer()

    @app.command()
    def noop() -> None:
        return

    context = typer.Context(typer.main.get_command(app))
    cast("dict[str, object]", context.ensure_object(dict))["profile_secret_source"] = source
    return context


@pytest.mark.parametrize(
    "command",
    (
        ("config", "profile", "view"),
        ("config", "profile", "resume"),
        ("config", "profile", "archive", "export", "--output", "ignored.bundle"),
    ),
)
def test_api_method_without_protected_root_channel_refuses_before_admission(
    command: tuple[str, ...], run_cadrumo_cli: Callable[..., Result]
) -> None:
    result = run_cadrumo_cli(("--profile-auth-method", "api-key", *command))
    assert result.exit_code == 2
    assert "profile_secrets_api_key_requires_channel" not in result.output


def test_api_method_refuses_local_leaf_before_reading_the_root_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    """A verb invoked in a mode that opens no runtime client refuses the key.

    ``app modelo work report verify --document-only`` authenticates against
    the runtime in its ordinary mode, so the posture alone does not settle
    this. The invocation is what decides: a local run has no protected runtime
    login for the key to reach, and the refusal must land before the root
    secret is read or a local session is admitted.
    """
    events: list[str] = []
    monkeypatch.setattr(
        profile_authentication_gate, "read_and_stage_leaf", lambda **_kwargs: events.append("read_leaf")
    )
    monkeypatch.setattr(
        profile_session_gate, "activate_profile_session", lambda *_args, **_kwargs: events.append("admit_local")
    )
    source = ProfileSecretSourceOptions(stdin=True, method=ProfileAuthenticationMethod.API_KEY)
    with pytest.raises(CliRefusedBoundaryError) as refused:
        profile_authentication_gate.preflight_parsed_leaf(
            _context(source),
            graph=COMMAND_GRAPH,
            spec=COMMAND_GRAPH.node("app_modelo_work_report_verify").spec,
            arguments={"document_only": True},
        )
    assert refused.value.translated_message is not None
    assert refused.value.translated_message.endswith("profile_secrets_api_key_inapplicable")
    assert events == []


def test_runtime_leaf_receives_explicit_api_method_before_local_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[object, ...]] = []
    monkeypatch.setattr("cadrumo.application.cli_provisioning.provision_cli_storage", lambda **_kwargs: None)
    monkeypatch.setattr(profile_session_gate, "normalize_ambient_profile", lambda _ctx: None)
    monkeypatch.setattr("cadrumo.core.bucket_pointer.resolve_active_bucket_id", lambda: str(uuid4()))
    monkeypatch.setattr(profile_authentication_gate, "diagnose_unregistered_profile", lambda **_kwargs: False)
    source = ProfileSecretSourceOptions(stdin=True, method=ProfileAuthenticationMethod.API_KEY)
    # A grant change requires a stored reference for its independent fresh
    # reconciliation, so the raw-key route remains available to other leaves.
    raw_key_leaves = {
        node.spec.key
        for node in COMMAND_GRAPH.nodes()
        if profile_authentication_posture(node) is ProfileAuthenticationPosture.RESUME_FALLBACK
        and node.spec.key in profile_authentication_gate.PROFILE_CONNECTION_KEYS
    } - {"config_profile_automation_change"}
    # Two leaves gate their own dispatch before the secret source is read: a
    # discard demands its audited confirmation, and a censo import reaches the
    # runtime only when it applies rather than previews. Supplying both is how
    # the invocation gets as far as runtime admission, which is the subject
    # here; neither value relaxes the authentication route under test.
    confirmations: Mapping[str, object] = {"confirmed": True, "apply": True}
    assert set(_STDIN_DOCUMENT_LEAVES) <= raw_key_leaves
    for key in raw_key_leaves - set(_STDIN_DOCUMENT_LEAVES):
        spec = COMMAND_GRAPH.node(key).spec
        assert profile_authentication_posture(COMMAND_GRAPH.node(key)) is ProfileAuthenticationPosture.RESUME_FALLBACK
        profile_authentication_gate.preflight_parsed_leaf(
            _context(source),
            graph=COMMAND_GRAPH,
            spec=spec,
            arguments=cast(Mapping[str, object], confirmations),
            load_connection_activator=lambda: (
                lambda ctx, **kwargs: events.append((kwargs["root_selection"], kwargs["method"]))
            ),
        )
    assert events == [(ProfileSecretSelection(ProfileSecretChannel.STDIN), ProfileAuthenticationMethod.API_KEY)] * len(
        raw_key_leaves - set(_STDIN_DOCUMENT_LEAVES)
    )
    for key, own_input in _STDIN_DOCUMENT_LEAVES.items():
        events.clear()
        with _distinct_key_descriptor() as descriptor:
            profile_authentication_gate.preflight_parsed_leaf(
                _context(ProfileSecretSourceOptions(descriptor=descriptor, method=ProfileAuthenticationMethod.API_KEY)),
                graph=COMMAND_GRAPH,
                spec=COMMAND_GRAPH.node(key).spec,
                arguments={**confirmations, **own_input},
                load_connection_activator=lambda: (
                    lambda ctx, **kwargs: events.append((kwargs["root_selection"], kwargs["method"]))
                ),
            )
        assert events == [
            (
                ProfileSecretSelection(ProfileSecretChannel.FILE_DESCRIPTOR, descriptor),
                ProfileAuthenticationMethod.API_KEY,
            )
        ], key
