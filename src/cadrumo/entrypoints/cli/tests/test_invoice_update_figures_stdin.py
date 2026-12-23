"""The invoice update CLI only reads private figures after exact admission."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from io import BytesIO
from types import SimpleNamespace
from typing import BinaryIO
from uuid import UUID

import pytest
import typer
import typer.testing
from click.testing import Result
from typer.core import TyperCommand

from cadrumo_client.commands import secure_input
from cadrumo_client.commands.errors import CliOperationContractStaleError, CliRefusedBoundaryError
from cadrumo_client.commands.secure_input import MachineSecretChannel, MachineSecretSelection, ProfileSecretSelection
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode
from cadrumo_client.contracts.operation_access import OperationSubmit
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError
from cadrumo_client.transport.transport_cleanup import TransportCleanup, close_transport_after_failure

from ....application.invoices.catalogue_lifecycle import CatalogueInvoicePatch
from ....application.invoices.catalogue_update_operation import (
    InvoiceUpdatePatch,
    InvoiceUpdateRequest,
    build_invoice_update_definition,
    build_invoice_update_registration,
)
from ....application.operations.capabilities import OperationRequestStoragePolicy
from ....core.async_cleanup import AsyncResourceCleanupError
from ....core.operations import OperationFrontendProjection, profile_operation_subject
from ....core.request_faults import RequestFault
from .. import ledger_business_invoice_commands as handler
from .. import operation_invoice_catalogue as bridge
from ..errors import render_error_payload
from ..profile_authentication_gate import preflight_sources

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")
_INVOICE_ID = "b" * 64
_FIGURE = "937.14"


def _ctx() -> typer.Context:
    return typer.Context(TyperCommand("test"))


def _admit(monkeypatch: pytest.MonkeyPatch, client: SimpleNamespace) -> None:
    monkeypatch.setattr(bridge, "require_active_bucket_id", lambda: str(_PROFILE))

    def bind(_ctx: typer.Context, *, expected_profile_id: UUID) -> SimpleNamespace:
        assert expected_profile_id == _PROFILE
        return client

    monkeypatch.setattr(bridge, "require_profile_client", bind)


def _contract():
    definition = build_invoice_update_definition(lambda **_kwargs: pytest.fail("unexpected worker execution"))
    return build_invoice_update_registration(definition).contract


def _stdin(monkeypatch: pytest.MonkeyPatch, raw: bytes) -> BytesIO:
    stream = BytesIO(raw)
    monkeypatch.setattr(secure_input.sys, "stdin", SimpleNamespace(buffer=stream, isatty=lambda: False))
    return stream


def test_stdin_builds_the_existing_submission_and_preserves_field_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = _stdin(monkeypatch, b'{"iva_rate":"21","iva_amount":"0.00","total":"937.14","fx_rate":"0.1234"}')
    captured: list[OperationSubmit] = []

    def contract(*_args: object, **_kwargs: object):
        assert stream.tell() == 0
        return _contract()

    def submit(request: OperationSubmit, *, deadline: float) -> None:
        assert deadline > 0
        captured.append(request)
        raise FrontendRefusedError(
            AccessDenialCode.OPERATION_DENIED,
            request_faults=(
                RequestFault(location=("patch", "total"), type="value_error", message=f"private total {_FIGURE}"),
            ),
        )

    _admit(
        monkeypatch,
        SimpleNamespace(
            profile_id=_PROFILE,
            session_id=UUID(int=5),
            frontend=OperationFrontendProjection.CLI,
            contract=contract,
            operation=submit,
        ),
    )
    with pytest.raises(FrontendRefusedError) as refused:
        bridge.update_invoice_catalogue(
            _ctx(),
            invoice_id=_INVOICE_ID[:8],
            patch=InvoiceUpdatePatch.from_patch(CatalogueInvoicePatch(notes="synthetic")),
            figures_stdin=True,
        )
    assert _FIGURE not in render_error_payload(refused.value, as_json=True)
    (submission,) = captured
    assert submission.definition_id == "ledger.invoice.update"
    assert submission.subject_ref == profile_operation_subject(str(_PROFILE))
    assert submission.idempotency_key is None
    assert submission.omit_failure_detail
    request = InvoiceUpdateRequest.model_validate_json(submission.payload_json)
    assert request.profile_id == _PROFILE
    assert request.invoice_id == _INVOICE_ID[:8]
    assert request.patch.fields == {"notes", "iva_rate", "iva_amount", "total", "declared_fx_rate"}
    assert request.patch.values.notes == "synthetic"
    assert request.patch.values.iva_rate is not None
    assert request.patch.values.iva_rate.decimal == "21"
    assert request.patch.values.iva_amount is not None
    assert request.patch.values.iva_amount.decimal == "0.00"
    assert request.patch.values.total is not None
    assert request.patch.values.total.decimal == _FIGURE


def test_operation_denied_before_the_read(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = _stdin(monkeypatch, b'{"total":"937.14"}')

    def deny(*_args: object, **_kwargs: object) -> None:
        raise FrontendRefusedError(AccessDenialCode.OPERATION_DENIED)

    _admit(
        monkeypatch,
        SimpleNamespace(
            profile_id=_PROFILE, session_id=UUID(int=5), frontend=OperationFrontendProjection.CLI, contract=deny
        ),
    )
    with pytest.raises(FrontendRefusedError):
        handler.invoice_update(_ctx(), _INVOICE_ID, figures_stdin=True)
    assert stream.tell() == 0


def test_submission_refusal_keeps_public_facts_and_retry_ownership(monkeypatch: pytest.MonkeyPatch) -> None:
    _stdin(monkeypatch, b'{"total":"937.14"}')
    original = FrontendRefusedError(
        AutomationCustodyCode.INVALID,
        request_faults=(RequestFault(location=("patch", "total"), type="value_error", message=_FIGURE),),
    )

    class RetryableResource:
        close_attempts = 0

        def close(self) -> None:
            self.close_attempts += 1
            if self.close_attempts == 1:
                raise OSError("synthetic transport close failure")

    resource = RetryableResource()

    def submit(*_args: object, **_kwargs: object) -> None:
        try:
            raise original from ValueError(_FIGURE)
        except FrontendRefusedError as error:
            close_transport_after_failure(resource, error)
            error.__dict__["cleanup_error"] = error.__dict__["async_cleanup_error"]
            raise

    _admit(
        monkeypatch,
        SimpleNamespace(
            profile_id=_PROFILE,
            session_id=UUID(int=5),
            frontend=OperationFrontendProjection.CLI,
            contract=lambda *_args, **_kwargs: _contract(),
            operation=submit,
        ),
    )
    with pytest.raises(FrontendRefusedError) as refused:
        handler.invoice_update(_ctx(), _INVOICE_ID, figures_stdin=True)
    error = refused.value
    assert error.reason == AutomationCustodyCode.INVALID
    assert error.request_faults == ()
    assert error.__context__ is None and error.__cause__ is None
    rendered = render_error_payload(error, as_json=True)
    assert _FIGURE not in rendered
    envelope_error = json.loads(rendered)["error"]
    assert envelope_error["code"] == "REFUSED_RUNTIME_FRONTEND"
    assert envelope_error["context"] == {"reason": AutomationCustodyCode.INVALID.value}
    owner = error.__dict__["_transport_cleanup"]
    assert isinstance(owner, TransportCleanup)
    assert owner is original.__dict__["_transport_cleanup"]
    cleanup = error.__dict__["async_cleanup_error"]
    assert isinstance(cleanup, AsyncResourceCleanupError)
    assert cleanup is error.__dict__["cleanup_error"]
    assert cleanup.resources == (owner,)
    assert cleanup.__dict__["_failures"] == ()
    assert cleanup.__cause__ is None and cleanup.__context__ is None
    assert resource.close_attempts == 1
    asyncio.run(cleanup.retry_cleanup())
    assert owner.released
    assert resource.close_attempts == 2


def test_stale_request_storage_refuses_before_the_read(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = _stdin(monkeypatch, b'{"total":"937.14"}')
    contract = _contract().model_copy(update={"request_storage": OperationRequestStoragePolicy.CREDENTIAL_FREE_JOURNAL})
    _admit(
        monkeypatch,
        SimpleNamespace(
            profile_id=_PROFILE,
            session_id=UUID(int=5),
            frontend=OperationFrontendProjection.CLI,
            contract=lambda *_args, **_kwargs: contract,
        ),
    )
    with pytest.raises(CliOperationContractStaleError):
        handler.invoice_update(_ctx(), _INVOICE_ID, figures_stdin=True)
    assert stream.tell() == 0


@pytest.mark.parametrize(
    "frame",
    (
        b"",
        b"{}",
        b'{"total":937.14}',
        b'{"total":null}',
        b'{"total":"937.14","total":"1.00"}',
        b'{"unknown":"937.14"}',
        b'{"total":"937.14-private"}',
        b'{"total":"937.14"} {"total":"1.00"}',
        b'{"total":"937.14' + b" " * secure_input.MACHINE_SECRET_MAX_BYTES,
    ),
)
def test_invalid_figures_refuse_without_submission_or_value(monkeypatch: pytest.MonkeyPatch, frame: bytes) -> None:
    stream = _stdin(monkeypatch, frame)
    _admit(
        monkeypatch,
        SimpleNamespace(
            profile_id=_PROFILE,
            session_id=UUID(int=5),
            frontend=OperationFrontendProjection.CLI,
            contract=lambda *_args, **_kwargs: _contract(),
            operation=lambda *_args, **_kwargs: pytest.fail("invalid frame was submitted"),
        ),
    )
    with pytest.raises(CliRefusedBoundaryError) as refused:
        handler.invoice_update(_ctx(), _INVOICE_ID, figures_stdin=True)
    assert refused.value.translated_message == "cli.app.ledger.invoice.update_figures_stdin_refused"
    assert _FIGURE not in render_error_payload(refused.value, as_json=True)
    assert stream.tell() == min(len(frame), secure_input.MACHINE_SECRET_MAX_BYTES + 1)


@pytest.mark.parametrize(
    "option", ("--taxable-base", "--iva-amount", "--total", "--retention-rate", "--retention-amount", "--fx-rate")
)
def test_argv_figures_conflict_without_parsing_the_value(run_cadrumo_cli: Callable[..., Result], option: str) -> None:
    result = run_cadrumo_cli(
        ["--language", "en", "app", "ledger", "invoice", "update", _INVOICE_ID,
         "--figures-stdin", option, _FIGURE + "-private"],
        input=b'{"total":"937.14"}',
    )  # fmt: skip
    assert result.exit_code == 2, result.output
    assert "one source per correction" in result.output
    assert _FIGURE not in result.output


@pytest.mark.parametrize("root", (("--profile-secrets-stdin",), ("--profile-secrets-fd", "0")))
def test_root_stdin_owner_is_refused_by_parsed_dispatch(
    run_cadrumo_cli: Callable[..., Result], root: tuple[str, ...]
) -> None:
    result = run_cadrumo_cli(
        ["--language", "en", *root, "app", "ledger", "invoice", "update", _INVOICE_ID, "--figures-stdin"],
        input=b'{"total":"937.14"}',
    )
    assert result.exit_code == 2, result.output
    assert "Standard input cannot carry both" in result.output
    assert _FIGURE not in result.output


def _pipe_input(payload: bytes) -> BinaryIO:
    reader, writer = os.pipe()
    with os.fdopen(writer, "wb") as stream:
        stream.write(payload)
    return os.fdopen(reader, "rb")


def test_root_fd_alias_of_figures_pipe_is_refused_unread_by_parsed_dispatch(
    monkeypatch: pytest.MonkeyPatch, run_cadrumo_cli: Callable[..., Result]
) -> None:
    figures = b'{"total":"937.14"}'
    with _pipe_input(figures) as stdin, os.fdopen(os.dup(stdin.fileno()), "rb") as alias:
        with os.fdopen(stdin.fileno(), "rb", closefd=False) as runner_input:
            monkeypatch.setattr(typer.testing, "make_input_stream", lambda _input, _charset: runner_input)
            result = run_cadrumo_cli(
                [
                    "--language", "en", "--format", "json", "--profile-secrets-fd", str(alias.fileno()),
                    "app", "ledger", "invoice", "update", _INVOICE_ID, "--figures-stdin",
                ],
            )  # fmt: skip
        assert result.exit_code == 2, result.output
        refusal = json.loads(result.output)["error"]
        assert refusal["code"] == "REFUSED_CLI_BOUNDARY"
        assert "Standard input cannot carry both" in refusal["message"]
        assert _FIGURE not in result.output
        assert os.read(alias.fileno(), len(figures) + 1) == figures


def test_distinct_credential_and_figures_pipes_pass_ownership_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    figures = b'{"total":"937.14"}'
    root_payload = b"synthetic credential input"
    with _pipe_input(figures) as stdin, _pipe_input(root_payload) as credential:
        monkeypatch.setattr(secure_input.sys, "stdin", SimpleNamespace(buffer=stdin))
        preflight_sources(
            root=ProfileSecretSelection(secure_input.ProfileSecretChannel.FILE_DESCRIPTOR, credential.fileno()),
            leaf=MachineSecretSelection(MachineSecretChannel.STDIN),
        )
        assert credential.read() == root_payload
        assert stdin.read() == figures
