"""The command line a profile worker starts its second process with."""

from __future__ import annotations

import pytest

from cadrumo.core.package_interpreter import INTERPRETER_ROLE, ROLE_IMAGE_OPTION

from ..second_process import SECOND_PROCESS_ARGUMENT, second_process_command

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_WORKER = ("-I", "-B", "-m", "cadrumo_runtime.host.worker", "--storage-root", "root", "--worker-id", "id")


def test_a_worker_the_binary_hosts_starts_its_second_process_in_the_binary_interpreter_role() -> None:
    binary = "package/cadrumo"
    # What a hosted worker reports: the packaged interpreter's own name, then the option the binary added.
    own = ("package/python", "-X", f"{ROLE_IMAGE_OPTION}={binary}", *_WORKER)

    command = second_process_command(own, (binary, *INTERPRETER_ROLE))

    assert command == [binary, *INTERPRETER_ROLE, *_WORKER, SECOND_PROCESS_ARGUMENT]


def test_a_hosted_worker_keeps_an_interpreter_option_that_is_not_the_binary_marker() -> None:
    own = ("package/python", "-X", "utf8", *_WORKER)

    command = second_process_command(own, ("package/cadrumo", *INTERPRETER_ROLE))

    assert command == ["package/cadrumo", *INTERPRETER_ROLE, "-X", "utf8", *_WORKER, SECOND_PROCESS_ARGUMENT]


def test_any_other_worker_starts_the_interpreter_it_runs_in_with_its_whole_command_line() -> None:
    own = ("base/python", *_WORKER)

    command = second_process_command(own, ("environment/python",))

    assert command == [*own, SECOND_PROCESS_ARGUMENT]
