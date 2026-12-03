"""Native CLI attestation stores encrypted M303 evidence without a work unit."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, time
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.storage.attachment import AttachmentStore
from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
from cadrumo.application.modelo.m303_exonerado_390_applicability_attestation import modelo_390_attestation_first_day
from cadrumo.application.user_profile.login_session import authenticate_profile_for_invocation
from cadrumo.core.period import Period
from cadrumo.core.time.clock import MADRID_TZ
from cadrumo.domain.attachments.m303_filing_evidence import (
    M303Exonerado390ApplicabilityAssertion,
    parse_m303_exonerado_390_applicability_attestation,
)
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.tests.cli_envelope import unwrap_schema_envelope
from cadrumo_runtime.host.tests.native_commands.runtime_profile_cli_fixture import native_cli_profile_scope

from ...native_profile_facts import native_general_iva_facts
from .cli_runner import invoke_cached_cli

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers"),
    pytest.mark.usefixtures("authority_operation"),
]


def test_cli_attests_period_before_any_work_unit_and_refuses_other_periods(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    with native_cli_profile_scope(tmp_path) as fixture:
        fixture.register(
            label="operator",
            facts={
                **native_general_iva_facts(),
                "identity.name": "Operator",
                "identity.surnames": "Operator",
                "activities.description": "design",
                "censo.activity_start_date": "2025-01-01",
            },
        )
        assert fixture.label is not None
        label = fixture.label
        close_active_bucket_session()

        # The confirmation is admitted from the day after the 4T closes, in peninsular time.
        attested = Period.from_year_and_code(2025, "4T")
        first_day = modelo_390_attestation_first_day(attested)
        observed_at = datetime.combine(first_day, time(12), tzinfo=MADRID_TZ).astimezone(UTC).isoformat()

        def invoke(period: str):
            result = invoke_cached_cli(
                (
                    "--format",
                    "json",
                    "--profile",
                    label,
                    "--profile-secrets-stdin",
                    "app",
                    "modelo",
                    "work",
                    "attest-m303-exonerado-390",
                    "--year",
                    "2025",
                    "--period",
                    period,
                    "--observed-at",
                    observed_at,
                ),
                input=json.dumps({"profile_passphrase": fixture.passphrase}),
            )
            assert fixture.passphrase not in result.output
            return result

        accepted = invoke("4T")
        assert accepted.exit_code == 0, accepted.output
        payload = unwrap_schema_envelope(accepted.output)
        assert payload["filing_year"] == 2025
        assert "sha256" not in payload
        assert isinstance(payload["attested"], str) and payload["attested"]
        rejected = invoke("3T")
        assert rejected.exit_code != 0

        close_active_bucket_session()
        authenticate_profile_for_invocation(
            name=label,
            passphrase_callback=lambda: fixture.passphrase,
            profile_decode_context=authority_operation.profile_decode_context(),
        )
        try:
            assert not WorkUnitCatalogueRepository().load().work_units
            store = AttachmentStore()
            manifests = tuple(store.iter_manifests())
            assert len(manifests) == 1
            assert payload["attachment_id"] == manifests[0].attachment_id == manifests[0].sha256
            evidence = parse_m303_exonerado_390_applicability_attestation(store.read_bytes(payload["attachment_id"]))
            assert evidence.period == attested
            assert evidence.asserted_value is M303Exonerado390ApplicabilityAssertion.NOT_APPLICABLE
        finally:
            close_active_bucket_session()
