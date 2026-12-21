"""Human-password status, history, view, and track use the encrypted profile worker."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest
from click.testing import Result

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.participation_index import TransactionParticipationIndexRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.master_key.active_session import (
    close_active_bucket_session,
    current_active_bucket_session,
)
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    bound_test_profile_record,
    upsert_test_profile_facts,
)
from cadrumo.application.ledger.history_query import LEDGER_HISTORY_EVENT_TYPES
from cadrumo.application.ledger.manual_read import (
    get_manual_transaction,
    ledger_transaction_payload,
    ledger_transaction_result_payload,
    ledger_transaction_tracking_payload,
    summarize_manual_transactions,
)
from cadrumo.application.ledger.models import LedgerStatusReport
from cadrumo.application.ledger.preflight import preflight_ledger_tax_readiness
from cadrumo.application.ledger.readiness_query import LedgerReadinessIssueV1, ledger_readiness_issues
from cadrumo.application.ledger.stale_filing_query import LedgerStaleFilingV1, read_stale_ledger_filings
from cadrumo.application.ledger.status_operation import LEDGER_STATUS_OPERATION_DEFINITION_ID
from cadrumo.application.ledger.transaction_projection import LedgerTransactionProjection
from cadrumo.application.operations.frontend_requests import OPERATION_OBSERVATION_PROJECTION_ID
from cadrumo.application.user_profile.login_session import authenticate_profile_for_invocation, resolve_login_target
from cadrumo.application.user_profile.tests.profile_values import complete_profile_facts
from cadrumo.core.config import override_settings
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import output_language
from cadrumo.core.period import Period
from cadrumo.core.redaction.rules import redact_structured_for_cli_output
from cadrumo.domain.buckets.event import BucketEvent, BucketEventObjectType, BucketEventType
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.modelos.invoice_fingerprint import InvoiceFingerprintVerdict
from cadrumo.domain.modelos.participation_index import TransactionRevisionParticipationIndex
from cadrumo.domain.transactions.ledger_walk import every_transaction
from cadrumo.domain.transactions.models import Transaction
from cadrumo.domain.user_profile.values import ProfileSetupState, UserProfileFact
from cadrumo.entrypoints.cli.tests.modelo_work_scenarios import operator_profile_facts
from cadrumo.entrypoints.ledger_action_composition import compose_ledger_action_ports
from cadrumo.tests.cli_envelope import require_error_document, unwrap_cli_result
from cadrumo_client.contracts.access_vocabulary import (
    AccessAction,
    AccessScope,
    DisclosureCategory,
    DisclosurePermission,
)
from cadrumo_runtime.host.tests.native_commands.runtime_profile_cli_fixture import (
    NativeCliProfileFixture,
    native_cli_profile_scope,
)

from ...native_profile_facts import native_general_iva_facts
from .cli_runner import invoke_cached_cli
from .native_api_cli_support import native_api_cli_session

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.usefixtures("authority_operation"),
]


def _invoke_with_human_password(
    fixture: NativeCliProfileFixture,
    *,
    label: str,
    command: tuple[str, ...],
    output_format: str = "json",
) -> Result:
    """Run one named-profile CLI command through its protected password channel."""
    with override_settings(cadrumo_cli_reveal_identifiers=False):
        result = invoke_cached_cli(
            (
                "--format",
                output_format,
                "--profile",
                label,
                "--profile-secrets-stdin",
                *command,
            ),
            input=json.dumps({"profile_passphrase": fixture.passphrase}),
        )
    assert fixture.passphrase not in result.output
    return result


def _assert_status_matches_canonical_report(payload: dict[str, object], report: LedgerStatusReport) -> None:
    """Compare every summary field to the report built from decrypted rows."""
    expected = cast(
        "dict[str, object]",
        redact_structured_for_cli_output(report.model_dump(mode="json"), reveal_identifiers=False),
    )
    for field, value in expected.items():
        assert payload[field] == value


@dataclass(frozen=True)
class _CliReads:
    """Payloads returned by the human CLI surfaces under test."""

    unfiltered: dict[str, object]
    filtered: dict[str, object]
    history: dict[str, object]
    view: dict[str, object]
    track: dict[str, object]


@dataclass(frozen=True)
class _EncryptedOracle:
    """What the encrypted catalogue and event history say, read after the CLI sessions closed."""

    stored: Transaction
    all_report: LedgerStatusReport
    period_report: LedgerStatusReport
    readiness: tuple[LedgerReadinessIssueV1, ...]
    stale: tuple[LedgerStaleFilingV1, ...]
    canonical_view: dict[str, object]
    canonical_track: dict[str, object]
    participation: TransactionRevisionParticipationIndex
    history_events: tuple[BucketEvent, ...]


def _seed_ledger_transaction(fixture: NativeCliProfileFixture, label: str) -> tuple[str, str, str]:
    """Add one business transaction and check the CLI masks the profile identifier."""
    seeded = _invoke_with_human_password(
        fixture,
        label=label,
        command=(
            "app",
            "ledger",
            "add",
            "--date",
            "2026-02-10",
            "--amount",
            "242.00",
            "--direction",
            "OUTGOING",
            "--description",
            "Q1 business expense missing tax facts",
            "--classification",
            "BUSINESS",
            "--actor",
            "native-ledger-reader",
            "--idempotency-key",
            "native-ledger-status-history",
        ),
    )
    assert seeded.exit_code == 0, seeded.output
    seeded_payload = unwrap_cli_result(seeded)
    cli_bucket_id = cast(str, seeded_payload["bucket_id"])
    transaction_id = cast(str, seeded_payload["transaction_id"])
    assert len(transaction_id) == 64
    resolved_target = resolve_login_target(label)
    bucket_id = resolved_target.bucket_id
    expected_cli_bucket_id = redact_structured_for_cli_output({"bucket_id": bucket_id}, reveal_identifiers=False)[
        "bucket_id"
    ]
    assert cli_bucket_id == expected_cli_bucket_id
    assert seeded_payload["bucket_id"] == expected_cli_bucket_id
    return transaction_id, bucket_id, expected_cli_bucket_id


def _read_cli_surfaces(
    fixture: NativeCliProfileFixture, label: str, transaction_id: str, expected_cli_bucket_id: str
) -> _CliReads:
    """Read status, history, view and track as JSON and text under the human password."""
    unfiltered = _invoke_with_human_password(fixture, label=label, command=("app", "ledger", "status"))
    assert unfiltered.exit_code == 0, unfiltered.output
    unfiltered_payload = unwrap_cli_result(unfiltered)

    filtered = _invoke_with_human_password(
        fixture,
        label=label,
        command=("app", "ledger", "status", "--period", "1T", "--year", "2026"),
    )
    assert filtered.exit_code == 0, filtered.output
    filtered_payload = unwrap_cli_result(filtered)

    prefix = transaction_id[:12]
    history = _invoke_with_human_password(fixture, label=label, command=("app", "ledger", "history", prefix))
    assert history.exit_code == 0, history.output
    history_payload = unwrap_cli_result(history)

    view = _invoke_with_human_password(fixture, label=label, command=("app", "ledger", "view", prefix))
    assert view.exit_code == 0, view.output
    view_payload = unwrap_cli_result(view)

    track = _invoke_with_human_password(fixture, label=label, command=("app", "ledger", "track", prefix))
    assert track.exit_code == 0, track.output
    track_payload = unwrap_cli_result(track)

    view_text = _invoke_with_human_password(
        fixture, label=label, command=("app", "ledger", "view", prefix), output_format="text"
    )
    assert view_text.exit_code == 0, view_text.output
    assert transaction_id in view_text.output
    assert "Q1 business expense missing tax facts" in view_text.output

    track_text = _invoke_with_human_password(
        fixture, label=label, command=("app", "ledger", "track", prefix), output_format="text"
    )
    assert track_text.exit_code == 0, track_text.output
    assert transaction_id in track_text.output
    assert unfiltered_payload["bucket_id"] == expected_cli_bucket_id
    assert filtered_payload["bucket_id"] == expected_cli_bucket_id
    assert history_payload["bucket_id"] == expected_cli_bucket_id
    return _CliReads(unfiltered_payload, filtered_payload, history_payload, view_payload, track_payload)


def _read_encrypted_oracle(
    fixture: NativeCliProfileFixture,
    label: str,
    bucket_id: str,
    transaction_id: str,
    period: Period,
    authority_operation: PinnedAuthorityOperation,
) -> _EncryptedOracle:
    """Reauthenticate and read the catalogue and append-only history as the independent oracle."""
    # The CLI calls have closed their password-authenticated worker sessions.
    # Reauthenticate with the actual fixture password before reading the
    # encrypted catalogue and append-only event history as the oracle.
    close_active_bucket_session()
    login = authenticate_profile_for_invocation(
        name=label,
        passphrase_callback=lambda: fixture.passphrase,
        profile_decode_context=authority_operation.profile_decode_context(),
    )
    active_session = current_active_bucket_session()
    assert login.bucket_id == bucket_id
    assert active_session is not None
    assert active_session.bucket_id == bucket_id, (
        f"encrypted oracle session bound {active_session.bucket_id}, expected requested profile {bucket_id}"
    )
    try:
        ports = compose_ledger_action_ports(bucket_id=bucket_id, operation=authority_operation)
        catalogue = every_transaction(
            TransactionCatalogueRepository(bucket_id=bucket_id), operation=authority_operation
        )
        stored = catalogue.get(transaction_id)
        assert stored is not None
        assert stored.transaction_id == transaction_id
        assert stored.created_event_id is not None
        assert stored.raw.amount == 242

        all_report = summarize_manual_transactions(bucket_id=bucket_id, ports=ports, catalogue=catalogue)
        period_report = summarize_manual_transactions(
            bucket_id=bucket_id, period=period, ports=ports, catalogue=catalogue
        )
        readiness = ledger_readiness_issues(
            preflight_ledger_tax_readiness(
                bucket_id=bucket_id,
                period=period,
                transaction_repository=ports.transaction_repository,
                usage_ratio_profile_loader=ports.usage_ratio_profile_loader,
                invoice_reader=ports.invoice_repository,
                operation=authority_operation,
                catalogue=catalogue,
            ),
            catalogue,
        )
        stale = read_stale_ledger_filings(
            register_reader=lambda revision: revision.activity_asset_consumption,
            invoice_reader=lambda _revision: InvoiceFingerprintVerdict(),
            bucket_id=bucket_id,
            revisions=CalculationRevisionCatalogueRepository(bucket_id=bucket_id)
            .load(operation=authority_operation)
            .revisions,
            work_units=WorkUnitCatalogueRepository(bucket_id=bucket_id).load(),
            transactions=catalogue,
        )
        manual = get_manual_transaction(
            bucket_id=bucket_id, transaction_id=transaction_id, ports=ports, operation=authority_operation
        )
        canonical_view = ledger_transaction_result_payload(manual, authority=authority_operation).model_dump(
            mode="json"
        )
        # The in-process CLI names the link fields in the active output language, as ledger view does.
        canonical_view["transaction"] = LedgerTransactionProjection.from_payload(
            ledger_transaction_result_payload(manual, authority=authority_operation).transaction,
            language=OutputLanguage(output_language()),
        ).model_dump(mode="json")
        canonical_track = {
            "bucket_id": bucket_id,
            "transaction": LedgerTransactionProjection.from_payload(
                ledger_transaction_payload(manual.transaction, authority=authority_operation),
                language=OutputLanguage(output_language()),
            ).model_dump(mode="json"),
            "tracking": ledger_transaction_tracking_payload(manual.transaction).model_dump(mode="json"),
            "source_filename": None,
            "source_row_index": None,
            "participated_in": None,
        }
        participation = TransactionParticipationIndexRepository(bucket_id=bucket_id).load(transaction_id)
        events = (
            BucketEventHistoryRepository()
            .load()
            .for_object(
                object_type=BucketEventObjectType.LEDGER_TRANSACTION,
                object_id=transaction_id,
            )
        )
        history_events = tuple(event for event in events if event.event_type in LEDGER_HISTORY_EVENT_TYPES)
    finally:
        close_active_bucket_session()
    return _EncryptedOracle(
        stored,
        all_report,
        period_report,
        readiness,
        stale,
        canonical_view,
        canonical_track,
        participation,
        history_events,
    )


def _assert_status_reads_match_oracle(reads: _CliReads, oracle: _EncryptedOracle) -> None:
    _assert_status_matches_canonical_report(reads.unfiltered, oracle.all_report)
    _assert_status_matches_canonical_report(reads.filtered, oracle.period_report)
    assert reads.filtered["period"] == {"filing_year": 2026, "code": "1T"}
    assert reads.filtered["checked_transaction_count"] == oracle.period_report.checked_transaction_count == 1
    assert reads.filtered["readiness_issue_count"] == len(oracle.readiness)
    assert reads.filtered["readiness_issues"] == redact_structured_for_cli_output(
        [issue.model_dump(mode="json") for issue in oracle.readiness], reveal_identifiers=False
    )
    expected_stale_filings = redact_structured_for_cli_output(
        [finding.model_dump(mode="json") for finding in oracle.stale], reveal_identifiers=False
    )
    assert reads.unfiltered["stale_filings"] == expected_stale_filings
    assert reads.filtered["stale_filings"] == expected_stale_filings


def _assert_view_track_and_history_match_oracle(
    reads: _CliReads, oracle: _EncryptedOracle, transaction_id: str
) -> None:
    assert reads.view == redact_structured_for_cli_output(oracle.canonical_view, reveal_identifiers=False)
    assert oracle.participation.transaction_id == transaction_id
    assert oracle.participation.participations == ()
    assert reads.track == redact_structured_for_cli_output(oracle.canonical_track, reveal_identifiers=False)
    assert reads.track["participated_in"] is None

    history_events = oracle.history_events
    assert reads.history["transaction_id"] == oracle.stored.transaction_id
    assert reads.history["next_cursor"] is None
    assert len(history_events) == 1
    expected_history_events = redact_structured_for_cli_output(
        [event.model_dump(mode="json") for event in history_events], reveal_identifiers=False
    )
    assert reads.history["items"] == expected_history_events
    assert history_events[0].event_id == oracle.stored.created_event_id
    assert history_events[0].event_type is BucketEventType.LEDGER_TRANSACTION_CREATED
    assert history_events[0].actor == "native-ledger-reader"
    assert history_events[0].payload["source_command"] == "aeat app ledger add"


def test_native_human_cli_reads_encrypted_ledger_status_history_view_and_track(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """Read all four ledger surfaces through a real encrypted profile session."""
    with native_cli_profile_scope(tmp_path) as fixture:
        fixture.register(
            label="native-ledger-reader",
            facts={
                **native_general_iva_facts(),
                "identity.name": "Ledger",
                "identity.surnames": "Reader",
                "activities.description": "design",
                "censo.activity_start_date": "2025-01-01",
            },
        )
        assert fixture.label is not None
        label = fixture.label
        close_active_bucket_session()
        transaction_id, bucket_id, expected_cli_bucket_id = _seed_ledger_transaction(fixture, label)
        period = Period.from_year_and_code(2026, "1T")
        reads = _read_cli_surfaces(fixture, label, transaction_id, expected_cli_bucket_id)
        oracle = _read_encrypted_oracle(fixture, label, bucket_id, transaction_id, period, authority_operation)
        _assert_status_reads_match_oracle(reads, oracle)
        _assert_view_track_and_history_match_oracle(reads, oracle, transaction_id)


def test_native_api_ledger_status_requires_all_periods_even_when_query_selects_one(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
    run_cadrumo_cli,
) -> None:
    """A matching CLI period cannot narrow a grant for whole-profile status."""
    period = Period.from_year_and_code(2026, "1T")

    def prepare_profile(profile_id: UUID, root: Path) -> None:
        facts = complete_profile_facts(
            authority_operation.profile_schema(),
            facts=tuple(
                UserProfileFact(path=path, value=value)
                for path, value in operator_profile_facts(activity_start_date="2025-01-01").items()
            ),
        )
        populated = upsert_test_profile_facts(profile_id, facts, root=root)
        with bound_test_profile_record(profile_id, root=root) as repository:
            ready = repository.complete_setup(
                profile_id,
                expected_revision=populated.record_revision,
                expected_content_digest=populated.content_digest,
                authority=authority_operation,
            )
        assert ready.setup_state is ProfileSetupState.COMPLETE
        seeded = invoke_cached_cli(
            [
                "--format",
                "json",
                "app",
                "ledger",
                "add",
                "--date",
                "2026-02-10",
                "--amount",
                "242.00",
                "--direction",
                "OUTGOING",
                "--description",
                "Whole-profile status grant seed",
                "--classification",
                "BUSINESS",
                "--actor",
                "native-api-ledger-status",
                "--idempotency-key",
                "native-api-ledger-status-seed",
            ]
        )
        assert seeded.exit_code == 0, seeded.output

    def scope_for_destination(
        client_id: UUID,
        *,
        periods: frozenset[Period] | None,
    ) -> AccessScope:
        return AccessScope(
            operations=frozenset({LEDGER_STATUS_OPERATION_DEFINITION_ID}),
            actions=frozenset(
                {
                    AccessAction.SUBMIT,
                    AccessAction.START,
                    AccessAction.RESUME,
                    AccessAction.OBSERVE,
                    AccessAction.RESULT,
                    AccessAction.CANCEL,
                    AccessAction.DETACH,
                }
            ),
            disclosures=frozenset(
                {
                    DisclosurePermission(
                        destination_id=client_id,
                        projection_id=OPERATION_OBSERVATION_PROJECTION_ID,
                        category=DisclosureCategory.OPERATION_METADATA,
                    ),
                    DisclosurePermission(
                        destination_id=client_id,
                        projection_id=f"{LEDGER_STATUS_OPERATION_DEFINITION_ID}.result",
                        category=DisclosureCategory.TAX_VALUES,
                    ),
                }
            ),
            periods=periods,
            allow_period_independent=True,
            allow_delegation=False,
        )

    def finite_period_scope(client_id: UUID) -> AccessScope:
        return scope_for_destination(client_id, periods=frozenset({period}))

    def whole_profile_scope(client_id: UUID) -> AccessScope:
        return scope_for_destination(client_id, periods=None)

    command = ("app", "ledger", "status", "--period", "1T", "--year", "2026")
    with native_api_cli_session(
        tmp_path / "finite-period",
        scope_for_destination=finite_period_scope,
        prepare_profile=prepare_profile,
        invoke_cli=run_cadrumo_cli,
    ) as finite:
        refused = finite.invoke_credential_reference(*command)
        assert refused.exit_code == 2, refused.output
        error = require_error_document(refused.output)["error"]
        assert error["code"] == "REFUSED_RUNTIME_FRONTEND"
        assert error["context"]["reason"] == "period_denied", error
        assert "business_expense_total" not in refused.output

    with native_api_cli_session(
        tmp_path / "all-periods",
        scope_for_destination=whole_profile_scope,
        prepare_profile=prepare_profile,
        invoke_cli=run_cadrumo_cli,
    ) as whole_profile:
        accepted = whole_profile.invoke_credential_reference(*command)
        assert accepted.exit_code == 0, accepted.output
        result = unwrap_cli_result(accepted)
        assert result["period"] == {"filing_year": 2026, "code": "1T"}
        assert result["total_count"] == 1
        assert result["business_expense_total"] == "242"
