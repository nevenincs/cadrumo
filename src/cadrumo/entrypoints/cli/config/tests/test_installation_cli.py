"""The served installation commands read their form only from the secret channel and hand a code over the pair."""

from __future__ import annotations

import json
import os
import threading

import pytest
from pydantic import SecretStr

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.contracts.installation_requests import InstallationAct

from ..installation_cli import InstallationActSecrets, _act_input, _recovery_holder

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_CODE = "SYNTH-0000-1111-2222"


def test_the_form_and_passphrase_become_the_served_input_and_a_blank_passphrase_is_none() -> None:
    secrets = InstallationActSecrets(form=json.dumps({"label": "synthetic"}), passphrase=SecretStr("typed-41c9"))

    document = _act_input(InstallationAct.PROFILE_CREATE, confirmed=True, secrets=secrets)

    assert document.act is InstallationAct.PROFILE_CREATE
    assert dict(document.values) == {"label": "synthetic"} and document.confirmed
    assert document.passphrase is not None and document.passphrase.get_secret_value() == "typed-41c9"
    blank = _act_input(InstallationAct.STORAGE_INVENTORY, confirmed=False, secrets=InstallationActSecrets())
    assert dict(blank.values) == {} and blank.passphrase is None and not blank.confirmed


@pytest.mark.parametrize("form", ["[1, 2]", "{not json", json.dumps({"nested": {"a": 1}})])
def test_a_form_that_is_not_a_flat_object_is_refused_before_anything_is_sent(form: str) -> None:
    with pytest.raises(CliRefusedBoundaryError):
        _act_input(InstallationAct.STORAGE_INVENTORY, confirmed=False, secrets=InstallationActSecrets(form=form))


def _pipe_pair() -> tuple[tuple[int, int], int, int]:
    """Return the command's (handoff write, verification read) pair and the caller's opposite ends."""
    handoff_read, handoff_write = os.pipe()
    verification_read, verification_write = os.pipe()
    return (handoff_write, verification_read), handoff_read, verification_write


def _read_line(descriptor: int) -> bytes:
    received = bytearray()
    while not received.endswith(b"\n"):
        chunk = os.read(descriptor, 64)
        if not chunk:
            break
        received.extend(chunk)
    return bytes(received)


def test_a_delivered_code_goes_out_on_the_handoff_and_the_copy_read_back_is_returned() -> None:
    descriptors, handoff_read, verification_write = _pipe_pair()
    holder = _recovery_holder(descriptors)
    assert holder is not None
    seen: list[bytes] = []

    def caller() -> None:
        seen.append(_read_line(handoff_read))
        os.write(verification_write, json.dumps({"recovery_code": _CODE}).encode() + b"\n")
        os.close(verification_write)
        os.close(handoff_read)

    person = threading.Thread(target=caller)
    person.start()
    held = holder(bytearray(_CODE.encode()))
    person.join(timeout=10)

    assert held is not None and held.get_secret_value() == _CODE.encode()
    assert json.loads(seen[0]) == {"recovery_code": _CODE}


def test_a_caller_that_closes_the_verification_end_declines_the_code() -> None:
    descriptors, handoff_read, verification_write = _pipe_pair()
    holder = _recovery_holder(descriptors)
    assert holder is not None

    def caller() -> None:
        _read_line(handoff_read)
        os.close(verification_write)
        os.close(handoff_read)

    person = threading.Thread(target=caller)
    person.start()
    held = holder(bytearray(_CODE.encode()))
    person.join(timeout=10)

    assert held is None


def test_without_a_descriptor_pair_no_code_can_be_held() -> None:
    assert _recovery_holder(None) is None
