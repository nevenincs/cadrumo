# serial: shares the process-global master-key-provider / active-profile state
# that flakes under `-n auto` worker interleaving; runs in the serial (-n0) pass.
import json
import os
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import StringConstraints, ValidationError

from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root
from cadrumo.application.auth.apoderado_text import ApoderadoNotes
from cadrumo_client.commands.payloads import (
    ApoderadoCheckResult,
    ApoderadoClearResult,
    ApoderadoConfigureResult,
    ApoderadoStatusResult,
)

from ....commands.tests.config.runtime_cli import invoke_runtime_cli
from .diagnostics_native_support import (
    diagnostics_native_profile,
    invoke_diagnostics_cli,
)
from .runtime_profile_cli_fixture import NativeCliProfileFixture

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.serial,
    pytest.mark.usefixtures("authority_operation"),
]

__all__ = ["diagnostics_native_profile"]

_SYNTHETIC_NIF = "X0001502F"


def _nif_descriptor(represented_nif: str) -> int:
    """Stage the represented NIF on an inherited descriptor; profile admission already owns stdin."""
    read_end, write_end = os.pipe()
    try:
        os.write(write_end, json.dumps({"represented_nif": represented_nif}).encode("utf-8"))
    finally:
        os.close(write_end)
    return read_end


def _configure(represented_nif: str, *arguments: str):
    descriptor = _nif_descriptor(represented_nif)
    try:
        return invoke_diagnostics_cli(
            ["config", "auth", "apoderado", "configure", *arguments, "--secrets-fd", str(descriptor)]
        )
    finally:
        # A refusal before the read leaves the descriptor open; a read closes it.
        with suppress(OSError):
            os.close(descriptor)


def test_apoderado_status_refuses_when_runtime_is_unavailable(tmp_path: Path) -> None:
    """An unavailable runtime cannot authoritatively declare that a profile is absent."""
    with isolated_profile_storage_root(tmp_path=tmp_path):
        result = invoke_runtime_cli(["--format", "json", "--language", "en", "config", "auth", "apoderado", "status"])
    assert result.exit_code == 2, result.output
    envelope = json.loads(result.output)
    assert envelope["error"]["code"] == "REFUSED_LOCAL_RUNTIME", result.output
    assert envelope["error"]["context"] == {"reason": "runtime_unavailable"}, result.output


def test_apoderado_scopes_list_remains_public() -> None:
    result = invoke_runtime_cli(["config", "auth", "apoderado", "scopes", "list"])
    assert result.exit_code == 0
    assert "GENERAL" in result.output


def test_apoderado_happy_path_uses_exact_encrypted_profile_worker(
    diagnostics_native_profile: NativeCliProfileFixture,
) -> None:
    """Every private verb stays bound to the registered profile worker."""
    status = invoke_diagnostics_cli(["config", "auth", "apoderado", "status"])
    assert status.exit_code == 0, f"apoderado status failed: {status.output}"
    assert "configured\tFalse" in status.output

    configure = _configure(_SYNTHETIC_NIF, "--scope", "RENT")
    assert configure.exit_code == 0, f"apoderado configure failed: {configure.output}"
    assert "represented_nif\tsha256:" in configure.output
    assert _SYNTHETIC_NIF not in configure.output, f"raw NIF leaked into CLI output: {configure.output!r}"
    assert "RENT" in configure.output

    status_after = invoke_diagnostics_cli(["config", "auth", "apoderado", "status"])
    assert status_after.exit_code == 0, status_after.output
    assert "configured\tTrue" in status_after.output

    check = invoke_diagnostics_cli(["config", "auth", "apoderado", "check"])
    assert check.exit_code != 0, f"apoderado check should refuse, got: {check.output}"
    assert "configured\tTrue" not in check.output, (
        f"check leaked a stored-config status as a live result: {check.output!r}"
    )

    unconfirmed = invoke_diagnostics_cli(["config", "auth", "apoderado", "clear"])
    assert unconfirmed.exit_code != 0, unconfirmed.output
    assert "--yes" in unconfirmed.output, unconfirmed.output
    still_configured = invoke_diagnostics_cli(["config", "auth", "apoderado", "status"])
    assert "configured\tTrue" in still_configured.output, still_configured.output

    clear = invoke_diagnostics_cli(["config", "auth", "apoderado", "clear", "--yes"])
    assert clear.exit_code == 0, f"apoderado clear failed: {clear.output}"
    assert "cleared\tTrue" in clear.output


def test_apoderado_configure_refuses_the_represented_nif_as_an_argument(
    diagnostics_native_profile: NativeCliProfileFixture,
) -> None:
    """The represented party's NIF is private data and has no argv spelling, not even a retired alias."""
    result = invoke_diagnostics_cli(
        ["config", "auth", "apoderado", "configure", "--represented-nif", _SYNTHETIC_NIF, "--scope", "RENT"],
    )
    assert result.exit_code == 2, result.output
    assert "Traceback" not in result.output, result.output
    assert _SYNTHETIC_NIF not in result.output, result.output
    status = invoke_diagnostics_cli(["config", "auth", "apoderado", "status"])
    assert "configured\tFalse" in status.output, status.output


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param(("--scope", "RENT"), id="hidden-prompt"),
        pytest.param((), id="paged-flow"),
    ],
)
def test_apoderado_configure_without_a_channel_refuses_naming_the_secret_channel(
    diagnostics_native_profile: NativeCliProfileFixture, arguments: tuple[str, ...]
) -> None:
    """Under a non-interactive host both console doors refuse and name the machine channel as the recovery."""
    result = invoke_diagnostics_cli(["config", "auth", "apoderado", "configure", *arguments])
    assert result.exit_code != 0, result.output
    assert "Traceback" not in result.output, result.output
    assert "--secrets-stdin" in result.output, result.output


def test_apoderado_configure_without_scope_lists_the_accepted_codes(
    diagnostics_native_profile: NativeCliProfileFixture,
) -> None:
    """A missing --scope refuses by enumerating the accepted catalogue codes."""
    result = _configure(_SYNTHETIC_NIF)
    assert result.exit_code != 0, result.output
    assert "Traceback" not in result.output, result.output
    # The refusal enumerates the accepted set (never a bare "value required").
    assert "RENT" in result.output, result.output
    assert "GENERALNT" in result.output, result.output


def test_apoderado_configure_rejects_invalid_nif_on_the_machine_channel(
    diagnostics_native_profile: NativeCliProfileFixture,
) -> None:
    """The machine-channel path validates the represented NIF through the same identity authority.

    A malformed represented NIF refuses (parity with the interactive page
    validator) and never echoes the raw value.
    """
    result = _configure("NOTANIF", "--scope", "RENT")
    assert result.exit_code != 0, result.output
    assert "Traceback" not in result.output, result.output
    assert "NOTANIF" not in result.output, f"raw represented NIF leaked: {result.output!r}"


def test_apoderado_configure_leaves_profile_facts_untouched(
    diagnostics_native_profile: NativeCliProfileFixture,
    run_cadrumo_cli,
) -> None:
    """Profile facts remain stable while delegation state uses its own namespace."""
    assert diagnostics_native_profile.label is not None
    profile_view = [
        "--format",
        "json",
        "--profile",
        diagnostics_native_profile.label,
        "--profile-secrets-stdin",
        "config",
        "profile",
        "view",
    ]
    before = run_cadrumo_cli(
        profile_view,
        input=json.dumps({"profile_passphrase": diagnostics_native_profile.passphrase}),
    )
    assert before.stdout
    before_document = json.loads(before.stdout)
    before_facts = before_document["result"]["facts"]

    configure = _configure(_SYNTHETIC_NIF, "--scope", "RENT")
    assert configure.exit_code == 0, f"apoderado configure failed: {configure.output}"

    after = run_cadrumo_cli(
        profile_view,
        input=json.dumps({"profile_passphrase": diagnostics_native_profile.passphrase}),
    )
    assert after.stdout
    after_document = json.loads(after.stdout)
    after_facts = after_document["result"]["facts"]
    assert after_facts == before_facts, (
        f"apoderado configure changed profile facts: before={before_facts!r} after={after_facts!r}"
    )

    status = invoke_diagnostics_cli(["config", "auth", "apoderado", "status"])
    assert status.exit_code == 0, status.output
    assert "configured\tTrue" in status.output
    assert "RENT" in status.output


class TestApoderadoEnvelopeContractParity:
    """The wire envelopes carry the canonical models' own constraints.

    ``ApoderadoConfiguration`` and ``ApoderadoStatus`` enforce a canonical
    ``BucketId``, a bounded represented identity, a non-empty catalogue
    version, bounded notes, and real ``datetime`` instants. The four CLI
    envelopes redeclared those fields as bare strings, so a blank,
    whitespace-only, or 129-character bucket, a ``configured_at`` of
    ``"not-time"``, an empty catalogue version, and a 501-character notes
    value all passed the wire boundary the canonical models refuse.
    """

    _CANONICAL_BUCKET = "26262626-2626-4262-8262-262626262626"
    _INSTANT = datetime(2026, 5, 14, 12, 0, tzinfo=UTC)

    def _status(self, **overrides: object) -> ApoderadoStatusResult:
        fields: dict[str, object] = {"bucket_id": self._CANONICAL_BUCKET, "configured": False}
        fields.update(overrides)
        return ApoderadoStatusResult.model_validate(fields)

    def _configure(self, **overrides: object) -> ApoderadoConfigureResult:
        fields: dict[str, object] = {
            "bucket_id": self._CANONICAL_BUCKET,
            "represented_nif": "12345678Z",
            "catalogue_version": "v1",
            "configured_at": self._INSTANT,
        }
        fields.update(overrides)
        return ApoderadoConfigureResult.model_validate(fields)

    @pytest.mark.parametrize("bad", ["", "   ", "x" * 129])
    def test_every_envelope_refuses_a_non_canonical_bucket(self, bad: str) -> None:
        with pytest.raises(ValidationError):
            self._status(bucket_id=bad)
        with pytest.raises(ValidationError):
            self._configure(bucket_id=bad)
        with pytest.raises(ValidationError):
            ApoderadoClearResult(bucket_id=bad, cleared=True)
        with pytest.raises(ValidationError):
            ApoderadoCheckResult(bucket_id=bad, configured=False)

    def test_configured_at_must_be_a_real_instant(self) -> None:
        with pytest.raises(ValidationError):
            self._configure(configured_at="not-time")
        with pytest.raises(ValidationError):
            self._status(configured_at="not-time")

    def test_catalogue_version_must_be_populated(self) -> None:
        with pytest.raises(ValidationError):
            self._configure(catalogue_version="")
        with pytest.raises(ValidationError):
            self._status(catalogue_version="")

    def test_notes_and_represented_identity_stay_bounded(self) -> None:
        # The bound is the notes type's own, so this tracks it rather than a copy that goes stale.
        (constraint,) = (item for item in ApoderadoNotes.__metadata__ if isinstance(item, StringConstraints))
        bound = constraint.max_length
        assert bound is not None
        assert self._configure(notes="x" * bound).notes == "x" * bound
        with pytest.raises(ValidationError):
            self._configure(notes="x" * (bound + 1))
        with pytest.raises(ValidationError):
            self._configure(represented_nif="x" * 17)
        with pytest.raises(ValidationError):
            self._configure(represented_nif="")

    def test_a_canonical_projection_round_trips(self) -> None:
        """Anti-tautology: the refusals discriminate rather than always-refusing."""
        configure = self._configure(notes="within bounds")

        assert configure.bucket_id == self._CANONICAL_BUCKET
        assert configure.configured_at == self._INSTANT
        assert ApoderadoConfigureResult.model_validate_json(configure.model_dump_json()) == configure

    def test_a_padded_bucket_is_canonicalized_like_the_domain_model(self) -> None:
        assert self._status(bucket_id=f"  {self._CANONICAL_BUCKET}  ").bucket_id == self._CANONICAL_BUCKET
