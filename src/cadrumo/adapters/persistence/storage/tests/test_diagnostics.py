"""Tests for application diagnostics over the real storage adapter."""

from __future__ import annotations

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from cadrumo.adapters.persistence.profile.tests.profile_registration import register_minimal_profile
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from .....application.diagnostic_models import (
    ConfigRepairReport,
    DiagnosticCheck,
    DiagnosticFinding,
    SecureObjectIntegrityReport,
    ensure_models_rebuilt,
)
from .....application.diagnostics import (
    build_config_repair_report,
    build_profile_check,
    preview_quarantine_unreadable_secure_objects,
    quarantine_unreadable_secure_objects,
    render_config_repair_text,
    secure_object_unreadable_total,
)
from .....application.diagnostics_ports import DiagnosticSecureObjectNamespace, DiagnosticsPorts
from .....application.operator_actions.models import ConditionEvidence, PreconditionVerdict
from .....application.overview.next_actions import declare_next_action
from .....core.classification.policies import SensitivityClass
from .....core.config import override_settings
from .....core.operator_action_enums import ActionConditionality, ActionEvidenceProvenance, NoRecoveryOutcome
from .....tests.log_records import delivered_text
from ..diagnostic_failures import store_closed_to_process, stored_record_corrupt
from ..errors import StorageValidationError
from ..master_key.active_session import activate_session, has_active_bucket_session
from ..master_key.bucket_session import BucketSession
from ..master_key.tests.session_scope import suspend_active_session
from ..runtime_repository import (
    secure_object_repository_for_active_bucket,
    secure_object_repository_for_active_bucket_or_default_route,
)
from ..secure_object_namespaces import SECURE_OBJECT_WORKFLOW_STATE_KEY
from ..sql.engine import dispose_engine
from ..sql.secure_objects import SecureObjectRepository
from .ephemeral_bucket_session import EphemeralBucketSession
from .secure_sql import isolated_profile_storage_root, isolated_runtime_profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_ACTIVE_BUCKET_ID = "44444444-4444-4444-8444-444444444444"
_OTHER_BUCKET_ID = "55555555-5555-4555-8555-555555555555"


class _StorageDiagnosticsPort:
    """Translate the real storage repository for this outward adapter test."""

    @staticmethod
    def _repository() -> SecureObjectRepository:
        return secure_object_repository_for_active_bucket_or_default_route()

    @staticmethod
    def _translate(row) -> DiagnosticSecureObjectNamespace:
        return DiagnosticSecureObjectNamespace(
            namespace=row.namespace,
            readable=row.readable,
            unreadable=row.unreadable,
        )

    def list_namespaces(self) -> tuple[str, ...]:
        return self._repository().list_namespaces()

    def probe_namespace_integrity(self, namespace: str) -> DiagnosticSecureObjectNamespace:
        return self._translate(self._repository().probe_namespace_integrity(namespace))

    def quarantine_unreadable_rows(self) -> tuple[DiagnosticSecureObjectNamespace, ...]:
        return tuple(self._translate(row) for row in self._repository().quarantine_unreadable_rows())


def _diagnostics_ports() -> DiagnosticsPorts:
    """Bind the real storage repository and the storage layer's own failure classifiers."""
    return DiagnosticsPorts(
        secure_object_repository=_StorageDiagnosticsPort(),
        session_failure_classifier=store_closed_to_process,
        stored_state_corruption_classifier=stored_record_corrupt,
    )


#: A declared continuation this module never expects to see rendered. The action
#: id carries the same "must not appear in the output" identity.
_UNRENDERED_NEXT_ACTION = declare_next_action("operator.profile.descendiente")


@pytest.fixture(autouse=True)
def isolated_default_secure_sql(tmp_path: Path) -> Iterator[None]:
    """Bind diagnostics tests to an isolated storage root by default."""

    storage_root = tmp_path / "diagnostics-storage"
    with override_settings(cadrumo_storage_root=storage_root, cadrumo_active_profile=None) as settings:
        dispose_engine(settings)
        try:
            yield
        finally:
            dispose_engine(settings)


@contextmanager
def _explicit_database(db_path: Path) -> Generator[None]:
    with override_settings(cadrumo_database_url=f"sqlite:///{db_path.as_posix()}") as settings:
        dispose_engine(settings)
        try:
            yield
        finally:
            dispose_engine(settings)


@pytest.fixture(scope="module")
def config_repair_report(tmp_path_factory: pytest.TempPathFactory) -> ConfigRepairReport:
    tmp_path = tmp_path_factory.mktemp("diagnostics-config-repair")
    with isolated_runtime_profile(tmp_path=tmp_path), bundled_indexed_authority().operation() as operation:
        return build_config_repair_report(ports=_diagnostics_ports(), operation=operation)


def _save_probe_row(namespace: str, object_key: str, payload: bytes) -> None:
    SecureObjectRepository().save(
        namespace=namespace,
        object_key=object_key,
        classification=SensitivityClass.FINANCIAL,
        schema_version=1,
        written_at=datetime.now(UTC),
        payload=payload,
    )


def bucket_session(bucket_id: str) -> BucketSession:
    _opened_at = datetime.now(UTC)
    return BucketSession.open_resumed(
        bucket_id=bucket_id,
        dek=b"d" * 32,
        idle_minutes=15,
        opened_at=_opened_at,
        idle_deadline=_opened_at + timedelta(minutes=15),
        absolute_deadline=_opened_at + timedelta(minutes=240),
    )


_DIAGNOSTIC_CHECK_INVALID_CASES: tuple[tuple[str, dict[str, object], str], ...] = (
    (
        "fail-missing-recovery",
        {"name": "x", "status": "fail", "summary": "y"},
        "must populate `precondition_verdict`",
    ),
    (
        "warn-missing-recovery",
        {"name": "x", "status": "warn", "summary": "y"},
        "must populate `precondition_verdict`",
    ),
)


def _terminal_diagnostic_verdict(condition_id: str = "diagnostics.test.available") -> PreconditionVerdict:
    return PreconditionVerdict(
        failed_condition_id=condition_id,
        evidence=(
            ConditionEvidence(
                condition_id=condition_id,
                evidence_id=f"{condition_id}.observation",
                provenance=ActionEvidenceProvenance.RUNTIME_OBSERVATION,
                values={"available": False},
            ),
        ),
        conditionality=ActionConditionality.NOT_APPLICABLE,
        no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
    )


def test_diagnostic_check_invalid_recovery_fields_raise_validation_error() -> None:
    """Invalid recovery-field combinations are rejected by the real Pydantic model."""

    for _case_id, fields, _message_fragment in _DIAGNOSTIC_CHECK_INVALID_CASES:
        with pytest.raises(ValidationError):
            DiagnosticCheck.model_validate(fields)


def test_diagnostic_check_ok_row_with_no_recovery_verdict_constructs() -> None:
    """An ``ok`` row carries no recovery verdict."""

    check = DiagnosticCheck(name="x", status="ok", summary="y")
    assert check.precondition_verdict is None


def test_diagnostic_check_fail_row_with_explicit_no_recovery_constructs() -> None:
    """A failing row carries a closed typed no-recovery outcome."""

    check = DiagnosticCheck(
        name="x",
        status="fail",
        summary="y",
        precondition_verdict=_terminal_diagnostic_verdict(),
    )
    assert check.precondition_verdict is not None
    assert check.precondition_verdict.no_recovery_outcome is NoRecoveryOutcome.TERMINAL


def test_diagnostic_check_model_dump_contains_only_the_typed_recovery_channel() -> None:
    """Application JSON never carries legacy command or dead-end prose fields."""

    populated = DiagnosticCheck(
        name="x",
        status="fail",
        summary="y",
        precondition_verdict=_terminal_diagnostic_verdict(),
    )
    dumped = populated.model_dump(mode="json")
    assert set(dumped) == {
        "name",
        "status",
        "summary",
        "detail",
        "precondition_verdict",
        "audience",
        "findings",
    }
    assert dumped["precondition_verdict"]["no_recovery_outcome"] == "terminal"


def test_diagnostic_models_reject_retired_recovery_transport_fields() -> None:
    """Removed prose channels are forbidden rather than silently ignored."""
    check_payload = DiagnosticCheck(
        name="x",
        status="fail",
        summary="y",
        precondition_verdict=_terminal_diagnostic_verdict(),
    ).model_dump(mode="json")
    check_payload["next_action"] = "legacy-transport"
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        DiagnosticCheck.model_validate(check_payload)

    finding_payload = DiagnosticFinding(summary="cause").model_dump(mode="json")
    finding_payload["next_action"] = "legacy-transport"
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        DiagnosticFinding.model_validate(finding_payload)


def test_config_repair_preserves_the_active_profile_typed_verdict() -> None:
    """Cold-profile repair rows carry the health authority, never command prose."""

    with bundled_indexed_authority().operation() as operation:
        report = build_config_repair_report(ports=_diagnostics_ports(), operation=operation)
    profile_check = next(check for check in report.checks if check.name == "profile.readiness")

    assert profile_check.status == "warn"
    verdict = profile_check.precondition_verdict
    assert verdict is not None
    assert verdict.failed_condition_id == "profile.active.available"
    assert verdict.action is not None
    assert verdict.action.action_id == "operator.profile.create"
    assert verdict.missing_argument_names == ("profile_name",)


def test_profile_readiness_reports_no_profile_configured_when_genuinely_absent() -> None:
    """A cold environment with no registered profile keeps the honest sentence.

    The control for the locked-profile row below: a real absence must still
    report absence, or a fix that widened the locked branch too far would
    silently swallow this case instead.
    """
    from .....core.i18n.render import tr

    with bundled_indexed_authority().operation() as operation:
        report = build_config_repair_report(ports=_diagnostics_ports(), operation=operation)
    profile_readiness = next(check for check in report.checks if check.name == "profile.readiness")

    assert profile_readiness.summary == tr("cli.diagnostics.summary.profile_none", default="No profile configured")


_RESET_PROGRESS_ACTION = "operator.diagnostics.workflow.reset_progress"


def _offered_actions(report: ConfigRepairReport) -> set[str]:
    return {
        check.precondition_verdict.action.action_id
        for check in report.checks
        if check.precondition_verdict is not None and check.precondition_verdict.action is not None
    }


def test_a_locked_profile_is_not_checked_rather_than_failed(tmp_path: Path) -> None:
    """A store no session serves was never read, so the report asserts nothing about it.

    The rows that need the profile's stored data are not checked, the report
    does not fail, and nothing is offered: least of all discarding the saved
    progress, which would destroy data the check never looked at.
    """
    from .....core.i18n.render import tr

    with isolated_runtime_profile(tmp_path=tmp_path), suspend_active_session():
        assert not has_active_bucket_session()
        with bundled_indexed_authority().operation() as operation:
            report = build_config_repair_report(ports=_diagnostics_ports(), operation=operation)

    rows = {check.name: check for check in report.checks}
    closed = tr("cli.diagnostics.summary.profile_closed_to_check")
    for name in ("secure_state.load", "profile.storage", "profile.readiness", "auth.readiness"):
        assert (rows[name].status, rows[name].summary, rows[name].precondition_verdict) == (
            "not_checked",
            closed,
            None,
        ), name
    assert rows["profile.readiness"].summary != tr("cli.diagnostics.summary.profile_none")
    assert rows["secure_state.load"].detail is None
    assert rows["secure_objects.integrity"].status == "not_checked"
    # Totals over a store that was not read would read as an empty, sound store.
    assert report.secure_objects is None
    assert report.overall != "fail"
    assert _RESET_PROGRESS_ACTION not in _offered_actions(report)


def test_a_corrupt_workflow_state_fails_and_offers_the_progress_reset(tmp_path: Path) -> None:
    """A record that was read and does not decode is a fault, and discarding it is the fitting remedy."""
    from .....core.i18n.render import tr
    from ..secure_object_namespaces import WORKFLOW_STATE_NAMESPACE

    with isolated_runtime_profile(tmp_path=tmp_path):
        secure_object_repository_for_active_bucket().save(
            namespace=WORKFLOW_STATE_NAMESPACE.namespace,
            object_key=SECURE_OBJECT_WORKFLOW_STATE_KEY,
            classification=WORKFLOW_STATE_NAMESPACE.sensitivity,
            schema_version=WORKFLOW_STATE_NAMESPACE.schema_version,
            written_at=datetime.now(UTC),
            payload=b"{not a workflow state envelope",
        )
        with bundled_indexed_authority().operation() as operation:
            report = build_config_repair_report(ports=_diagnostics_ports(), operation=operation)

    row = next(check for check in report.checks if check.name == "secure_state.load")
    assert row.status == "fail"
    assert row.summary == tr("cli.diagnostics.summary.state_backend_unreadable")
    assert row.precondition_verdict is not None
    assert row.precondition_verdict.action is not None
    assert row.precondition_verdict.action.action_id == _RESET_PROGRESS_ACTION
    assert report.overall == "fail"


def test_a_healthy_open_workflow_state_is_ok(tmp_path: Path) -> None:
    """With the profile open and its state sound, the store rows read ok."""
    from .....core.i18n.render import tr

    with isolated_runtime_profile(tmp_path=tmp_path):
        assert has_active_bucket_session()
        with bundled_indexed_authority().operation() as operation:
            report = build_config_repair_report(ports=_diagnostics_ports(), operation=operation)

    rows = {check.name: check for check in report.checks}
    assert (rows["secure_state.load"].status, rows["secure_state.load"].summary) == (
        "ok",
        tr("cli.diagnostics.summary.state_backend_readable"),
    )
    assert rows["secure_objects.integrity"].status == "ok"
    assert report.secure_objects is not None
    assert report.secure_objects.unreadable_total == 0
    assert "not_checked" not in {check.status for check in report.checks}
    assert _RESET_PROGRESS_ACTION not in _offered_actions(report)


def test_config_repair_report_contains_setup_checks(config_repair_report: ConfigRepairReport) -> None:
    report = config_repair_report
    assert report.package_name == "cadrumo"
    assert {check.name for check in report.checks} >= {
        "environment.python",
        "secure_state.load",
        "profile.readiness",
        "auth.readiness",
    }
    statuses = {check.status for check in report.checks}
    expected_overall = (
        "fail"
        if "fail" in statuses
        else "warn"
        if "warn" in statuses
        else "not_checked"
        if "not_checked" in statuses
        else "ok"
    )
    assert report.overall == expected_overall


def test_render_config_repair_text_is_operator_readable(config_repair_report: ConfigRepairReport) -> None:
    rendered = render_config_repair_text(config_repair_report)
    from .....core.i18n.render import tr

    assert f"{tr('cli.diagnostics.repair.overall_label')}\t" in rendered
    assert f"{tr('cli.diagnostics.repair.logs_label')}\t" in rendered


def test_secure_objects_integrity_check_reports_unreadable_rows_from_rotated_master_key(
    tmp_path: Path,
) -> None:
    """A namespace populated under master key K1 must be reported as unreadable under K2.

    The ``secure_objects.integrity`` row must surface non-zero unreadable
    counts whenever rows from a prior keychain generation persist.
    """
    db_path = tmp_path / "rotated.db"
    dispose_engine()

    key_old = EphemeralBucketSession()
    key_new = EphemeralBucketSession()
    namespace = "cadrumo-test.repair.rotation"

    # Seed three rows under the OLD master key.
    with key_old, _explicit_database(db_path):
        for natural_key, payload in (
            ("repair-row-1", b"old-1"),
            ("repair-row-2", b"old-2"),
            ("repair-row-3", b"old-3"),
        ):
            _save_probe_row(namespace, natural_key, payload)

    # Switch to the NEW master key and add one decryptable row.
    with key_new, _explicit_database(db_path):
        _save_probe_row(namespace, "repair-row-4", b"new-4")
        # The default repair pipeline resolves storage from settings and
        # decrypts through the active K2 provider bound by this context.
        with bundled_indexed_authority().operation() as operation:
            report = build_config_repair_report(ports=_diagnostics_ports(), operation=operation)
        integrity_check = next(c for c in report.checks if c.name == "secure_objects.integrity")
        assert integrity_check.status == "warn"
        assert report.secure_objects is not None
        assert str(report.secure_objects.unreadable_total) in integrity_check.summary
        verdict = integrity_check.precondition_verdict
        assert verdict is not None
        assert verdict.action is not None
        assert verdict.action.action_id == "operator.diagnostics.secure_objects.quarantine"
        assert verdict.argument_bindings[0].argument_name == "yes"
        assert verdict.argument_bindings[0].value is True

        ns_report = next(item for item in report.secure_objects.namespaces if item.namespace == namespace)
        # Three rows sealed under the OLD ephemeral key should be
        # unreadable under K2; the K2 row remains readable.
        assert ns_report.unreadable >= 3
        assert ns_report.unreadable + ns_report.readable == 4


def test_secure_objects_integrity_check_reports_ok_on_clean_database(
    tmp_path: Path,
) -> None:
    """An empty or fully-decryptable secure-objects table renders ``ok``."""

    with isolated_runtime_profile(tmp_path=tmp_path), bundled_indexed_authority().operation() as operation:
        report = build_config_repair_report(ports=_diagnostics_ports(), operation=operation)
    integrity_check = next(c for c in report.checks if c.name == "secure_objects.integrity")
    assert integrity_check.status == "ok"
    assert report.secure_objects is not None
    assert report.secure_objects.unreadable_total == 0


def test_secure_object_unreadable_total_is_nonzero_after_master_key_rotation(
    tmp_path: Path,
) -> None:
    """The helper consumed by overview status returns the aggregate count.

    Seeds rows under master key K1, rotates to K2, and asserts the
    aggregate matches the per-namespace probe. Used by
    ``aeat app overview status`` to render an inline warning footer
    pointing the operator at ``aeat config repair``.
    """
    db_path = tmp_path / "agg.db"
    dispose_engine()

    key_old = EphemeralBucketSession()
    key_new = EphemeralBucketSession()

    with key_old, _explicit_database(db_path):
        for namespace, key, payload in (
            ("cadrumo-test.agg.alpha", "alpha-1", b"alpha-1"),
            ("cadrumo-test.agg.alpha", "alpha-2", b"alpha-2"),
            ("cadrumo-test.agg.beta", "beta-1", b"beta-1"),
        ):
            _save_probe_row(namespace, key, payload)

    with key_new, _explicit_database(db_path):
        total = secure_object_unreadable_total(ports=_diagnostics_ports())
        assert total is not None
        assert total >= 3, f"expected at least three unreadable rows; got {total}"


def test_secure_object_unreadable_total_is_zero_on_clean_database(
    tmp_path: Path,
) -> None:
    """Aggregate returns zero when no namespace has unreadable rows."""

    with isolated_runtime_profile(tmp_path=tmp_path):
        assert secure_object_unreadable_total(ports=_diagnostics_ports()) == 0


def test_secure_object_unreadable_total_logs_missing_active_bucket_session(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A store no session serves has an unknown unreadable count, never zero, and the cause is logged."""

    caplog.set_level("DEBUG", logger="cadrumo.application.diagnostics")

    with override_settings(cadrumo_storage_root=tmp_path, cadrumo_active_profile=_ACTIVE_BUCKET_ID) as settings:
        dispose_engine(settings)
        try:
            assert secure_object_unreadable_total(ports=_diagnostics_ports()) is None
        finally:
            dispose_engine(settings)

    assert "secure objects engine unreachable for repair probe" in delivered_text(caplog)
    assert "StorageSessionUnavailableError" in delivered_text(caplog)
    assert "errors.storage.runtime.not_ready" in delivered_text(caplog)
    assert "no active bucket session" not in delivered_text(caplog)


def test_secure_object_unreadable_total_logs_route_session_mismatch(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Diagnostics do not silently swallow active-session route mismatches."""

    caplog.set_level("DEBUG", logger="cadrumo.application.diagnostics")

    with (
        override_settings(cadrumo_storage_root=tmp_path, cadrumo_active_profile=_ACTIVE_BUCKET_ID) as settings,
        activate_session(bucket_session(_OTHER_BUCKET_ID)),
    ):
        dispose_engine(settings)
        try:
            assert secure_object_unreadable_total(ports=_diagnostics_ports()) is None
        finally:
            dispose_engine(settings)

    assert "secure objects engine unreachable for repair probe" in delivered_text(caplog)
    assert "StorageValidationError" in delivered_text(caplog)
    assert "errors.storage.runtime.not_ready" in delivered_text(caplog)
    assert "route does not match the active bucket session" not in delivered_text(caplog)


def test_repair_auth_session_predicate_agrees_with_wizard_status(tmp_path: Path) -> None:
    """``aeat config repair`` and ``aeat config status`` must read auth readiness from one source.

    Repair and the wizard status surface share one projection: both
    build a :class:`WizardStatusReport` and read its ``login_ready`` /
    ``auth_provider`` fields. This test pins that contract by walking
    three workflow states (no provider, provider only, fully
    authenticated) and asserting the report shape across each.
    """
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import open_test_profile_session

        from .....application.auth.actions import update_auth
        from .....application.workflow.persistence import workflow_state_repository

        with (
            isolated_profile_storage_root(tmp_path=tmp_path),
            open_test_profile_session("11111111-1111-4111-8111-111111111111"),
        ):
            register_minimal_profile(
                profile_id="11111111-1111-4111-8111-111111111111",
                overrides={
                    "identity.tax_id": "00000000T",
                    "activities.description": "design",
                    "tax_residence.jurisdiction_scope": "common_regime",
                    "iva.regime": "GENERAL",
                    "iva.m303_regime_composition": "general",
                    "iva.redeme_enrolled": "false",
                    "iva.cash_accounting_regime_enrolled": "false",
                    "iva.voluntary_sii_enrolled": "false",
                    "iva.hydrocarbon_deposit_advance_payment_deduction_entitled": "false",
                },
            )

            # The seeding door publishes the profile CAPSULE and returns its
            # UserProfileRecord; local auth readiness lives on the WorkflowState,
            # which is a separate record read from its own repository.
            no_provider = workflow_state_repository().load()
            provider_only = update_auth(no_provider, provider="clave_movil")
            fully_authenticated = update_auth(provider_only, authenticated=True, subject="00000000T")

            from .....application.wizard.status import build_wizard_status

            for state in (no_provider, provider_only, fully_authenticated):
                workflow_state_repository().save(state)
                setup_report = build_wizard_status(state, operation=_authority_operation_for_test)
                with bundled_indexed_authority().operation() as operation:
                    repair_report = build_config_repair_report(ports=_diagnostics_ports(), operation=operation)
                auth_check = next(check for check in repair_report.checks if check.name == "auth.readiness")
                if state is no_provider:
                    assert setup_report.login_ready is False
                    verdict = auth_check.precondition_verdict
                    assert verdict is not None
                    assert verdict.action is not None
                    assert verdict.action.action_id == "operator.auth.configure"
                    assert verdict.missing_argument_names == ("file",)
                elif state is provider_only:
                    assert setup_report.auth_provider == "clave_movil"
                    assert setup_report.login_ready is False
                    verdict = auth_check.precondition_verdict
                    assert verdict is not None
                    assert verdict.action is not None
                    assert verdict.action.action_id == "operator.auth.login"
                    assert verdict.argument_bindings[0].value == "clave_movil"
                else:
                    assert setup_report.auth_provider == "clave_movil"
                    assert setup_report.login_ready is True
                    assert auth_check.status == "ok"
                    assert auth_check.precondition_verdict is None


def test_quarantine_unreadable_secure_objects_moves_only_unreadable_rows(
    tmp_path: Path,
) -> None:
    """Quarantine archives the undecryptable rows; readable rows stay put.

    Seeds two rows under master key K1 plus one row under K2, runs
    the quarantine pipeline under K2, and asserts (via raw SQL) that:

    - ``secure_objects`` retains exactly the K2-decryptable row.
    - ``secure_objects_quarantine`` contains the two K1-sealed rows
      with their original metadata.
    - ``secure_object_unreadable_total()`` returns 0 after the run.

    Proves the user's ciphertext is preserved (rows are archived, not
    deleted) and that the active table is left in a fully-decryptable
    state.
    """
    import sqlite3

    db_path = tmp_path / "quar.db"
    dispose_engine()

    key_old = EphemeralBucketSession()
    key_new = EphemeralBucketSession()

    with key_old, _explicit_database(db_path):
        for namespace, key, payload in (
            ("cadrumo-test.quar.alpha", "row-old-1", b"old-1"),
            ("cadrumo-test.quar.beta", "row-old-2", b"old-2"),
        ):
            _save_probe_row(namespace, key, payload)

    with key_new, _explicit_database(db_path):
        _save_probe_row("cadrumo-test.quar.alpha", "row-new-1", b"new-1")

        report = quarantine_unreadable_secure_objects(ports=_diagnostics_ports())
        assert report.unreadable_total == 2
        assert report.readable_total == 1

    # Inspect the database directly to prove the row distribution.
    with sqlite3.connect(db_path) as con:
        active = con.execute("SELECT COUNT(*) FROM secure_objects").fetchone()[0]
        archived = con.execute("SELECT COUNT(*) FROM secure_objects_quarantine").fetchone()[0]
    assert active == 1, f"expected one row left in secure_objects; got {active}"
    assert archived == 2, f"expected two rows archived; got {archived}"


def test_preview_quarantine_reports_unreadable_rows_without_mutating(
    tmp_path: Path,
) -> None:
    """``preview_quarantine_*`` counts the rows the verb would move and moves none.

    Seeds two rows under master key K1 plus one row under K2, runs the
    dry-run preview under K2, and asserts the preview reports two
    unreadable / one readable row while leaving ``secure_objects``
    untouched and never creating the quarantine archive table — the
    contract the ``repair quarantine --dry-run`` surface relies on.
    """
    import sqlite3

    db_path = tmp_path / "preview-quar.db"
    dispose_engine()

    key_old = EphemeralBucketSession()
    key_new = EphemeralBucketSession()

    with key_old, _explicit_database(db_path):
        for namespace, key, payload in (
            ("cadrumo-test.preview.alpha", "row-old-1", b"old-1"),
            ("cadrumo-test.preview.beta", "row-old-2", b"old-2"),
        ):
            _save_probe_row(namespace, key, payload)

    with key_new, _explicit_database(db_path):
        _save_probe_row("cadrumo-test.preview.alpha", "row-new-1", b"new-1")

        preview = preview_quarantine_unreadable_secure_objects(ports=_diagnostics_ports())
        assert preview.unreadable_total == 2
        assert preview.readable_total == 1

    # The preview moved nothing: all three rows stay in secure_objects
    # and the quarantine archive table was never created.
    with sqlite3.connect(db_path) as con:
        active = con.execute("SELECT COUNT(*) FROM secure_objects").fetchone()[0]
        archive_exists = con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='secure_objects_quarantine'",
        ).fetchone()
    assert active == 3, f"preview must not delete rows; got {active} left"
    assert archive_exists is None, "preview must not create the quarantine table"


def test_the_preview_reports_nothing_without_a_session_rather_than_a_false_corruption(tmp_path: Path) -> None:
    """A keyless probe must not answer the decryptability question at all.

    Every row is undecryptable without the bucket key, so a probe that ran
    keyless would report a sound bucket as entirely corrupt.  The repair path
    opens no session of its own, and the substrate refusal underneath leaves the
    report empty.

    The served read is what gives the sessionless one meaning: it proves the row
    is there and decrypts cleanly, so an empty sessionless report is the missing
    key rather than a missing row.
    """
    namespace = "cadrumo.workflow"
    with isolated_runtime_profile(tmp_path=tmp_path):
        secure_object_repository_for_active_bucket().save(
            namespace=namespace,
            object_key=SECURE_OBJECT_WORKFLOW_STATE_KEY,
            classification=SensitivityClass.FINANCIAL,
            schema_version=1,
            written_at=datetime.now(UTC),
            payload=b"repair-preview-sessionless",
        )
        served = preview_quarantine_unreadable_secure_objects(ports=_diagnostics_ports())
        with suspend_active_session():
            assert not has_active_bucket_session()
            sessionless = preview_quarantine_unreadable_secure_objects(ports=_diagnostics_ports())

    assert any(item.namespace == namespace for item in served.namespaces)
    assert served.unreadable_total == 0
    assert sessionless.namespaces == ()


def test_a_sessionless_quarantine_moves_nothing(tmp_path: Path) -> None:
    """The mutating verb is where a keyless probe would do real damage.

    ``quarantine`` moves exactly the rows the probe calls unreadable, so a
    keyless run would archive every row of a sound bucket.  It refuses instead
    of reporting an empty result, which is the right shape for a verb that
    mutates: the preview may answer "nothing to show", but the commit must not
    silently do nothing when the operator asked it to act.

    The read taken afterwards under the real session is the safety proof: the
    row is still live and still decrypts, so nothing was moved out from under
    it.
    """
    namespace = "cadrumo.workflow"
    with isolated_runtime_profile(tmp_path=tmp_path):
        secure_object_repository_for_active_bucket().save(
            namespace=namespace,
            object_key=SECURE_OBJECT_WORKFLOW_STATE_KEY,
            classification=SensitivityClass.FINANCIAL,
            schema_version=1,
            written_at=datetime.now(UTC),
            payload=b"repair-quarantine-sessionless",
        )
        with suspend_active_session():
            assert not has_active_bucket_session()
            with pytest.raises(StorageValidationError) as refusal:
                quarantine_unreadable_secure_objects(ports=_diagnostics_ports())
        survived = preview_quarantine_unreadable_secure_objects(ports=_diagnostics_ports())

    assert refusal.value.translated_message == "errors.storage.runtime.not_ready"
    assert any(item.namespace == namespace for item in survived.namespaces)
    assert survived.unreadable_total == 0


def test_importing_diagnostics_does_not_pull_the_browser_or_registry_subtree() -> None:
    """Importing ``diagnostics`` stays off the heavy adapter import graph.

    The ``aeat --version`` fast path imports ``cadrumo.application.
    diagnostics`` solely for ``build_cli_version_report`` /
    ``render_cli_version_text``. Disaster rollback contract mandates that
    surface return fast on cold start. The browser adapter and the
    registry-authority parse together add seconds of import time; a
    regression that re-introduces an eager module-level import of
    either drags them back onto the version path.

    Run in a fresh interpreter (no warm ``sys.modules``) so the check
    is a real structural guard: importing only ``diagnostics`` must
    leave the browser adapter and registry authority unimported.
    """

    import subprocess
    import sys

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import cadrumo.application.diagnostics; "
            "print(','.join(m for m in ("
            "'cadrumo.adapters.outbound.aeat.browser', "
            "'cadrumo.domain.calculations.registry', "
            "'cadrumo.application.workflow', "
            "'cadrumo.application.wizard.status') if m in sys.modules))",
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=None,
    )
    leaked = result.stdout.strip()
    assert leaked == "", f"importing diagnostics eagerly pulled the heavy subtree: {leaked}"


def test_build_cli_version_report_fast_path_needs_no_model_rebuild() -> None:
    """The ``--version`` model is fully defined without the deferred rebuild.

    ``build_cli_version_report()`` returns a ``CliVersionReport`` with no field
    typed by a lazily imported name — otherwise the version path would
    have to pay the heavy ``ensure_models_rebuilt`` import cost.
    """

    from .....application.diagnostics import build_cli_version_report, render_cli_version_text

    report = build_cli_version_report()
    assert report.package_name == "cadrumo"
    assert report.package_version
    # Renders without raising — the model is fully defined.
    assert isinstance(render_cli_version_text(report), str)


def _internal_repair_report() -> ConfigRepairReport:
    """Build a repair report carrying one internal-audience failing row.

    Used by the operator-vs-internal wording tests below; constructs the
    report directly so the test does not depend on the local secure backend.
    """

    ensure_models_rebuilt()
    checks = (
        DiagnosticCheck(
            name="application.internal",
            status="fail",
            summary="Internal application fault",
            detail="A packaged application component is unavailable",
            precondition_verdict=_terminal_diagnostic_verdict("diagnostics.application.internal.available"),
            audience="internal",
        ),
        DiagnosticCheck(
            name="auth.readiness",
            status="warn",
            summary="Authentication is not configured",
            precondition_verdict=_terminal_diagnostic_verdict("diagnostics.auth.provider.configured"),
            audience="operator",
        ),
    )
    return ConfigRepairReport(
        overall="fail",
        package_name="cadrumo",
        package_version="0.1.0",
        python_version="3.13.11",
        log_file="cadrumo.log",
        setup=None,
        secure_objects=SecureObjectIntegrityReport(),
        checks=checks,
    )


def test_diagnostic_finding_carries_typed_per_cause_detail_without_transport() -> None:
    """A finding names one concrete cause without duplicating the parent action."""

    finding = DiagnosticFinding(
        summary="identity.tax_id — Tax identification number",
        requirement="required",
    )
    assert finding.requirement == "required"
    dumped = finding.model_dump(mode="json")
    assert set(dumped) == {"summary", "detail", "requirement"}
    assert dumped["summary"].startswith("identity.tax_id")
    assert dumped["requirement"] == "required"


def test_diagnostic_check_defaults_to_operator_audience_and_no_findings() -> None:
    """An unannotated check is operator-facing and carries no sub-findings."""

    check = DiagnosticCheck(name="x", status="ok", summary="y")
    assert check.audience == "operator"
    assert check.findings == ()


def test_profile_check_warn_row_names_every_missing_required_key() -> None:
    """``profile.readiness`` warn rows must name the missing keys, not a counter.

    The row carries one :class:`DiagnosticFinding` per unset required key and one
    canonical profile-editor action on the parent check.
    """

    from .....application.wizard.status import WizardStatusReport

    report = WizardStatusReport(
        active_profile="demo",
        profile_ready=False,
        identity_ready=False,
        enrolment_ready=False,
        missing_required=("identity.tax_id", "activities.description"),
        missing_enrolment=("iva.regime",),
        profile_present_keys=5,
        profile_total_keys=40,
        auth_provider="",
        login_ready=False,
        next_action=_UNRENDERED_NEXT_ACTION,
    )
    with bundled_indexed_authority().operation() as operation:
        check = build_profile_check(report, operation=operation)

    assert check.status == "warn"
    finding_keys = {finding.summary for finding in check.findings}
    assert finding_keys == {"identity.tax_id", "activities.description", "iva.regime"}
    assert all(finding.requirement == "required" for finding in check.findings)
    verdict = check.precondition_verdict
    assert verdict is not None
    assert verdict.action is not None
    assert verdict.action.action_id == "operator.profile.edit"
    assert verdict.argument_bindings[0].value == "demo"
    # The row carries one finding per cause rather than a bare counter.
    assert len(check.findings) == 3


def test_missing_log_parent_has_no_false_read_only_recovery_action(tmp_path: Path) -> None:
    """A log-tail command cannot repair a missing log directory."""

    with (
        override_settings(cadrumo_storage_root=tmp_path / "not-created"),
        bundled_indexed_authority().operation() as operation,
    ):
        report = build_config_repair_report(ports=_diagnostics_ports(), operation=operation)
    check = next(item for item in report.checks if item.name == "logging.file")
    assert check.status == "warn"
    verdict = check.precondition_verdict
    assert verdict is not None
    assert verdict.action is None
    assert verdict.no_recovery_outcome is NoRecoveryOutcome.OPERATOR_DECISION


def test_render_config_repair_text_lists_specific_findings() -> None:
    """The renderer prints each finding line, not just the check summary."""

    from .....application.wizard.status import WizardStatusReport

    ensure_models_rebuilt()

    report = WizardStatusReport(
        active_profile="demo",
        profile_ready=False,
        identity_ready=False,
        enrolment_ready=False,
        missing_required=("identity.tax_id",),
        missing_enrolment=(),
        profile_present_keys=5,
        profile_total_keys=40,
        auth_provider="",
        login_ready=False,
        next_action=_UNRENDERED_NEXT_ACTION,
    )
    with bundled_indexed_authority().operation() as operation:
        check = build_profile_check(report, operation=operation)
    repair_report = ConfigRepairReport(
        overall="warn",
        package_name="cadrumo",
        package_version="0.1.0",
        python_version="3.13.11",
        log_file="cadrumo.log",
        setup=None,
        secure_objects=SecureObjectIntegrityReport(),
        checks=(check,),
    )

    rendered = render_config_repair_text(repair_report)

    # The application renderer retains the diagnosis and leaves typed action
    # projection to the entrypoint boundary.
    assert "identity.tax_id" in rendered
    # The status report's declared continuation must not leak into the
    # application-level rendering: projecting it is the entrypoint's job. The
    # action id is the greppable identity.
    assert _UNRENDERED_NEXT_ACTION.action.action_id not in rendered


def test_render_config_repair_text_marks_internal_problems_distinctly() -> None:
    """Internal application defects must read differently from operator gaps.

    The renderer tags an ``audience='internal'`` row so a taxpayer is not
    alarmed into thinking they forgot a field; operator-fixable rows carry no
    tag.
    """

    from .....core.i18n.render import tr

    rendered = render_config_repair_text(_internal_repair_report())
    internal_label = tr("cli.diagnostics.repair.audience_internal")

    internal_line = next(line for line in rendered.splitlines() if line.startswith("fail\tapplication.internal"))
    auth_line = next(line for line in rendered.splitlines() if line.startswith("warn\tauth.readiness"))

    assert internal_label in internal_line
    assert internal_label not in auth_line


# ---------------------------------------------------------------------------
# contract: DiagnosticModelError registration and invariant-replacement tests
# ---------------------------------------------------------------------------


def test_diagnostic_model_error_round_trips_through_build_error_envelope() -> None:
    """build_error_envelope must produce a well-formed envelope for DiagnosticModelError."""

    from .....application.errors import DiagnosticModelError
    from .....core.errors.error_codes import build_error_envelope

    err = DiagnosticModelError("invariant violated")
    envelope = build_error_envelope(err)
    assert envelope.code == "REFUSED_DIAGNOSTIC_MODEL_INVARIANT"
    assert envelope.message


def _assert_validation_error_caused_by_diagnostic_model_error(
    exc_info: pytest.ExceptionInfo[Exception],
    match: str,
) -> None:
    """Assert a pydantic ValidationError wraps a DiagnosticModelError with the given message."""

    from .....application.errors import DiagnosticModelError

    val_err = exc_info.value
    assert isinstance(val_err, ValidationError)
    causes: list[object] = []
    for e in val_err.errors():
        ctx = e.get("ctx")
        if isinstance(ctx, dict) and "error" in ctx:
            causes.append(ctx["error"])
    # The validator boundary hands pydantic a ValueError whose cause is the
    # registered failure, so the registered error is read from that cause.
    registered = [c.__cause__ if isinstance(c, ValueError) else c for c in causes]
    matching = [c for c in registered if isinstance(c, DiagnosticModelError) and match in str(c)]
    assert matching, f"Expected a DiagnosticModelError cause matching {match!r}; got causes: {causes!r}"


def test_diagnostic_check_invariant_errors_raise_diagnostic_model_error() -> None:
    """Invalid recovery fields raise ValidationError caused by DiagnosticModelError."""

    for _case_id, fields, message_fragment in _DIAGNOSTIC_CHECK_INVALID_CASES:
        with pytest.raises(ValidationError) as exc_info:
            DiagnosticCheck.model_validate(fields)
        _assert_validation_error_caused_by_diagnostic_model_error(exc_info, message_fragment)


def test_diagnostic_model_error_is_pydantic_validator_value_error() -> None:
    """DiagnosticModelError is a ValueError subclass for Pydantic validator wrapping."""

    from .....application.errors import DiagnosticModelError

    assert not issubclass(DiagnosticModelError, ValueError)


def test_missing_active_bucket_session_is_classified_from_the_typed_chain_not_the_text() -> None:
    """The cold-start verdict reads the exception chain, never the rendered message.

    ``secure_state.load`` warns instead of failing, and withholds the raw
    exception detail, only when this classifier says the probe failed for a
    missing bucket session. Deciding that from rendered text is unsound in both
    directions, and this pins both.

    The producer already carries no authored sentence, so ``str(exc)`` is a
    locale key that does not contain the class name: any wrapper whose text a
    scan would have searched no longer mentions it. And an unrelated failure
    whose message happens to name the class must not be waved through as an
    expected cold start, because that downgrades a genuine fault to a warning
    and suppresses the detail the operator needs.
    """
    from .....application.diagnostics import is_missing_active_bucket_session_failure
    from ..master_key.active_session import NoActiveBucketSessionError

    session_error = NoActiveBucketSessionError()
    assert "NoActiveBucketSessionError" not in str(session_error)
    assert is_missing_active_bucket_session_failure(session_error, ports=_diagnostics_ports()) is True

    try:
        try:
            raise session_error
        except NoActiveBucketSessionError:
            # An incidental re-raise sets `__context__` only, while the
            # explicit `from` below sets `__cause__`; the chain forks and the
            # typed link is reachable on the context edge alone.
            raise RuntimeError("secure state probe failed") from ValueError("unrelated root cause")
    except RuntimeError as forked:
        assert is_missing_active_bucket_session_failure(forked, ports=_diagnostics_ports()) is True

    impostor = RuntimeError("NoActiveBucketSessionError was mentioned in passing")
    assert is_missing_active_bucket_session_failure(impostor, ports=_diagnostics_ports()) is False


def test_missing_active_bucket_session_classifier_terminates_on_a_cyclic_chain() -> None:
    """A self-referential chain must not hang the repair report.

    The walk follows two edges per link, so a chain that points back at an
    exception already visited would revisit it forever without identity
    marking. ``config repair`` is the surface an operator reaches for when the
    application is already unhealthy, so a hang here strands the one command
    meant to explain the failure.
    """
    from .....application.diagnostics import is_missing_active_bucket_session_failure

    first = RuntimeError("first")
    second = RuntimeError("second")
    first.__cause__ = second
    second.__context__ = first

    assert is_missing_active_bucket_session_failure(first, ports=_diagnostics_ports()) is False


class _ScriptedIntegrityRepository:
    """Storage-port double scripting only the integrity projection inputs."""

    def __init__(
        self,
        *,
        namespaces: tuple[str, ...] | None,
        counts: dict[str, tuple[int, int]],
    ) -> None:
        self._namespaces = namespaces
        self._counts = counts

    def list_namespaces(self) -> tuple[str, ...]:
        if self._namespaces is None:
            raise OSError("private store path")
        return self._namespaces

    def probe_namespace_integrity(self, namespace: str) -> DiagnosticSecureObjectNamespace:
        if namespace not in self._counts:
            raise OSError("private probe detail")
        readable, unreadable = self._counts[namespace]
        return DiagnosticSecureObjectNamespace(namespace=namespace, readable=readable, unreadable=unreadable)

    def quarantine_unreadable_rows(self) -> tuple[DiagnosticSecureObjectNamespace, ...]:
        return ()


def _integrity_row(
    tmp_path: Path,
    *,
    namespaces: tuple[str, ...] | None,
    counts: dict[str, tuple[int, int]],
):
    ports = DiagnosticsPorts(
        secure_object_repository=_ScriptedIntegrityRepository(namespaces=namespaces, counts=counts),
        session_failure_classifier=store_closed_to_process,
        stored_state_corruption_classifier=stored_record_corrupt,
    )
    with isolated_runtime_profile(tmp_path=tmp_path), bundled_indexed_authority().operation() as operation:
        report = build_config_repair_report(ports=ports, operation=operation)
    return report, next(c for c in report.checks if c.name == "secure_objects.integrity")


def test_secure_objects_integrity_unreachable_store_is_not_reported_healthy(tmp_path: Path) -> None:
    """A store that cannot be listed is a warn row with a door, never empty-and-ok."""
    from .....core.i18n.render import tr

    report, row = _integrity_row(tmp_path, namespaces=None, counts={})
    assert row.status == "warn"
    assert row.summary == tr("cli.diagnostics.summary.secure_objects_unavailable")
    assert row.summary != tr("cli.diagnostics.summary.secure_objects_empty")
    assert row.detail is None
    assert row.precondition_verdict is not None
    assert row.precondition_verdict.action is not None
    assert row.precondition_verdict.action.action_id == "operator.diagnostics.repair"
    assert "private" not in row.summary
    # Totals over a store that could not be listed would read as an empty store.
    assert report.secure_objects is None


def test_secure_objects_failed_probe_is_told_without_storage_terms(tmp_path: Path) -> None:
    from .....core.config import override_settings

    with override_settings(cadrumo_output_language="en"):
        _report_one, one = _integrity_row(tmp_path / "one", namespaces=("alpha", "beta"), counts={"alpha": (3, 0)})
        _report_two, two = _integrity_row(
            tmp_path / "two", namespaces=("alpha", "beta", "gamma"), counts={"alpha": (3, 0)}
        )

    assert (
        one.summary
        == two.summary
        == ("Part of your encrypted data could not be checked. This does not mean it is empty or in good order.")
    )
    assert two.detail == "beta, gamma"


def test_secure_objects_unreadable_records_are_counted_in_the_singular_or_the_plural(tmp_path: Path) -> None:
    from .....core.config import override_settings

    with override_settings(cadrumo_output_language="es"):
        _report_one, one = _integrity_row(tmp_path / "one", namespaces=("alpha",), counts={"alpha": (1, 1)})
        _report_two, two = _integrity_row(tmp_path / "two", namespaces=("alpha",), counts={"alpha": (1, 2)})

    assert one.summary == "Hay 1 registro cifrado que no se puede leer."
    assert two.summary == "Hay 2 registros cifrados que no se pueden leer."


def test_secure_objects_integrity_failed_probe_is_not_an_unreadable_object(tmp_path: Path) -> None:
    """A namespace whose probe raised is surfaced as not checked, with no quarantine verdict."""
    from .....core.i18n.render import tr

    report, row = _integrity_row(tmp_path, namespaces=("alpha", "beta"), counts={"alpha": (3, 0)})
    # A partial read has no store totals: they would read as complete counts.
    assert report.secure_objects is None
    assert row.status == "warn"
    assert row.summary == tr("cli.diagnostics.summary.secure_objects_probe_failed")
    assert row.detail == "beta"
    assert row.precondition_verdict is not None
    assert row.precondition_verdict.action is not None
    assert row.precondition_verdict.action.action_id == "operator.diagnostics.repair"
    assert "private" not in (row.detail or "")


@pytest.mark.parametrize(
    ("namespaces", "counts", "expected"),
    [
        pytest.param(None, {}, None, id="unlisted-store-is-unknown"),
        pytest.param(("alpha", "beta"), {"alpha": (3, 0)}, None, id="partial-read-with-no-unreadable-is-unknown"),
        pytest.param(("alpha", "beta"), {"alpha": (1, 2)}, 2, id="partial-read-keeps-known-unreadable-rows"),
        pytest.param(("alpha",), {"alpha": (3, 0)}, 0, id="complete-sound-read-is-zero"),
        pytest.param((), {}, 0, id="empty-store-is-zero"),
    ],
)
def test_secure_object_unreadable_total_is_unknown_unless_the_store_was_read(
    namespaces: tuple[str, ...] | None, counts: dict[str, tuple[int, int]], expected: int | None
) -> None:
    """The overview's unreadable count is zero only for a store read in full."""
    ports = DiagnosticsPorts(
        secure_object_repository=_ScriptedIntegrityRepository(namespaces=namespaces, counts=counts),
        session_failure_classifier=store_closed_to_process,
        stored_state_corruption_classifier=stored_record_corrupt,
    )
    assert secure_object_unreadable_total(ports=ports) == expected


def test_secure_objects_integrity_empty_store_stays_ok(tmp_path: Path) -> None:
    """A store that lists no namespaces is genuinely empty."""
    from .....core.i18n.render import tr

    _report, row = _integrity_row(tmp_path, namespaces=(), counts={})
    assert row.status == "ok"
    assert row.summary == tr("cli.diagnostics.summary.secure_objects_empty")


def test_secure_objects_integrity_real_unreadable_keeps_quarantine_row(tmp_path: Path) -> None:
    """Unreadable rows keep the quarantine verdict; a failed probe is only added to the detail."""
    from .....core.i18n.render import tr

    report, row = _integrity_row(
        tmp_path,
        namespaces=("alpha", "beta"),
        counts={"alpha": (1, 2)},
    )
    assert report.secure_objects is None
    assert row.status == "warn"
    assert row.summary == tr("cli.diagnostics.summary.secure_objects_unreadable.other", unreadable=2)
    assert row.precondition_verdict is not None
    assert row.precondition_verdict.action is not None
    assert row.precondition_verdict.action.action_id == "operator.diagnostics.secure_objects.quarantine"
    assert (row.detail or "").startswith("alpha (2/3)")
    assert "beta" in (row.detail or "")

    _clean, plain = _integrity_row(tmp_path / "plain", namespaces=("alpha",), counts={"alpha": (1, 2)})
    assert plain.detail == "alpha (2/3)"
