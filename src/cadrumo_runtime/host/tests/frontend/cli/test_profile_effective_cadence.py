"""A bounded cadence edit travels from protected CLI input to the encrypted profile."""

from __future__ import annotations

import json
import os
import sys
from contextlib import suppress
from datetime import date, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
from cadrumo.application.user_profile.login_session import authenticate_profile_for_invocation
from cadrumo.application.user_profile.profile_record_repository import ProfileRecordRepository
from cadrumo.application.user_profile.projections import record_to_path_values
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.tests.cli_envelope import unwrap_schema_envelope

from ...native_commands.runtime_profile_cli_fixture import native_cli_profile_scope
from .cli_runner import cadrumo_click_command, structured_result_channel

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers"),
]

_PATH = "iva.intracommunity_operations_exceed_50000_eur"
_VALID_FROM = date(filing_year_envelope().horizon, 3, 1)
_VALID_TO = date(filing_year_envelope().horizon, 5, 31)
_DAY = timedelta(days=1)


def test_cli_sets_bounded_cadence_in_the_native_worker(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    label = "synthetic-effective-cadence"
    with native_cli_profile_scope(tmp_path) as profile:
        profile.register(label=label, facts={"identity.tax_id": "00000000T", _PATH: "false"})
        reader, writer = os.pipe()
        input_reader, input_writer = os.pipe()
        try:
            with os.fdopen(writer, "wb") as stream:
                stream.write(json.dumps({"profile_passphrase": profile.passphrase}).encode("utf-8"))
            fact = {
                "path": _PATH,
                "value": "true",
                "effective_window": {"valid_from": _VALID_FROM.isoformat(), "valid_to": _VALID_TO.isoformat()},
            }
            with os.fdopen(input_writer, "wb") as stream:
                stream.write(json.dumps(fact).encode("utf-8"))
            with os.fdopen(input_reader, "rb") as source:
                args = [
                    "--format",
                    "json",
                    "--profile",
                    label,
                    "--profile-secrets-fd",
                    str(reader),
                    "config",
                    "profile",
                    "set-effective",
                    "--fact-stdin",
                ]
                result = structured_result_channel(
                    CliRunner().invoke(cadrumo_click_command(), args, input=source), args
                )
        finally:
            with suppress(OSError):
                os.close(reader)
        assert result.exit_code == 0, result.output
        receipt = unwrap_schema_envelope(result.output)
        assert isinstance(receipt, dict)
        assert receipt["changed"] is True

        decode = authority_operation.profile_decode_context()
        active = authenticate_profile_for_invocation(
            name=label,
            passphrase_callback=lambda: profile.passphrase,
            profile_decode_context=decode,
        )
        try:
            profile_id = active.bucket_id
            record = ProfileRecordRepository.for_current_session(profile_id, profile_decode_context=decode).load(
                profile_id
            )
        finally:
            close_active_bucket_session()
        assert record.record_revision == receipt["record_revision"]
        assert record_to_path_values(record, as_of=_VALID_FROM - _DAY)[_PATH] == "false"
        assert record_to_path_values(record, as_of=_VALID_FROM)[_PATH] == "true"
        assert record_to_path_values(record, as_of=_VALID_TO)[_PATH] == "true"
        assert record_to_path_values(record, as_of=_VALID_TO + _DAY)[_PATH] == "false"
