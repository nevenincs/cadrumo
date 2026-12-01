"""Localized help retains executable choice values from their typed authorities."""

import re
from enum import Enum

import pytest

from cadrumo.application.live.snapshot_base import SnapshotStateFilter
from cadrumo.application.live.verify import VerifySurface
from cadrumo.application.modelo.m145_communication_period import M145CommunicationPeriod
from cadrumo.application.modelo.reconciliation_evidence_kind import ModeloReconciliationEvidenceKind
from cadrumo.application.modelo.selectors import ModeloCalculationRevisionSelector
from cadrumo.application.modelo.verify_selector import ModeloVerifySelector
from cadrumo.core.calculation_report_format import CalculationReportDocumentFormat
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import extract_placeholders, tr
from cadrumo.core.identity_check_verdict import IdentityCheckVerdict
from cadrumo.core.json_contract import Notice, NoticeSeverity
from cadrumo.core.ledger_sort import LedgerSortField, LedgerSortOrder
from cadrumo.core.output_rendering import OutputFormat
from cadrumo.core.rescate_type import RescateType
from cadrumo.core.storage_taxonomy import StorageArea
from cadrumo.core.toml import parse_toml
from cadrumo.domain.calculations.registry.schema_input_kind import InputKind
from cadrumo.domain.contribuyente.inventory.records import MovementKind, ValuationMethod
from cadrumo.domain.modelos.filing_record import FilingDeclarationKind
from cadrumo.domain.renta.actividad_asset.disposal import ADMITTED_DISPOSAL_REASONS
from cadrumo.domain.user_profile.plantilla_media import PlantillaMediaState
from dev.paths import REPO_ROOT

from ..signal_command_paths import command_graphs, executable_command_paths
from ..signal_spelling_segments import translation_spelling_segments

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]

_HELP_KEYS = [
    "cli.app.ledger.inventory.movement_kind_help",
    "cli.app.ledger.inventory.valuation_method_help",
    "cli.app.live.borrador.state_help",
    "cli.app.live.verify.expected_help",
    "cli.app.live.verify.expected_values_error",
    "cli.app.modelo.casillas.input_kind_help",
    "cli.app.ledger.account.role_help",
    "cli.config.custody.profile_auth_method_help",
    "cli.config.profile.automation.change.kind_help",
    "cli.config.profile.automation.deny.kind_help",
    "cli.config.profile.capabilities.state_help",
    "cli.ledger.list.sort_order_help",
    "cli.root.format_help",
    "cli.app.modelo.reconcile.file_kind_help",
    "cli.app.modelo.reconcile.source_help",
    "cli.app.modelo.work.verify_selector_help",
    "application.workflow.errors.resume_revision_selector_invalid",
    "cli.app.modelo.work.document_format_help",
    "cli.app.modelo.list.domain_help",
    "cli.app.modelo.filing_record.import_declared_kind_help",
    "cli.app.live.verify.latest_surface_help",
    "cli.app.live.verify.surface_help",
    "cli.config.storage.view.area_argument_help",
    "cli.config.profile.plantilla_media.state_help",
    "cli.root.language_help",
    "cli.app.modelo.work.rescate_type_help",
    "cli.app.modelo.m145.period_help",
    "tui.ledger.activity_asset.disposal_reason",
    "cli.ledger.list.sort_by_help",
]


_DECLARED_AXES: tuple[type[Enum], ...] = (
    MovementKind,
    SnapshotStateFilter,
    InputKind,
    LedgerSortOrder,
    OutputFormat,
    ModeloReconciliationEvidenceKind,
    CalculationReportDocumentFormat,
    ModeloVerifySelector,
    VerifySurface,
    StorageArea,
    PlantillaMediaState,
    OutputLanguage,
    RescateType,
    M145CommunicationPeriod,
    FilingDeclarationKind,
)


@pytest.fixture(scope="module")
def accepted_choice_values() -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    declared_axes = {f"{axis.__module__}:{axis.__qualname__}": axis for axis in _DECLARED_AXES}
    fallback_axes = {
        "cli.app.live.verify.expected_help": IdentityCheckVerdict,
        "cli.app.live.verify.expected_values_error": IdentityCheckVerdict,
        "application.workflow.errors.resume_revision_selector_invalid": ModeloCalculationRevisionSelector,
    }
    for key, axis in fallback_axes.items():
        result[key] = {member.value for member in axis}
    # Keep the two names advertised by this help, checked against their actual
    # enum members; this copy repair does not expand the advertised choices.
    result["cli.app.ledger.inventory.valuation_method_help"] = {ValuationMethod.FIFO.value, ValuationMethod.PMP.value}
    result["tui.ledger.activity_asset.disposal_reason"] = {reason.value for reason in ADMITTED_DISPOSAL_REASONS}
    result["cli.ledger.list.sort_by_help"] = {
        field.value
        for field in (
            LedgerSortField.DATE,
            LedgerSortField.AMOUNT,
            LedgerSortField.DESCRIPTION,
            LedgerSortField.CREATED_AT,
            LedgerSortField.MODIFIED_AT,
        )
    }
    result["cli.app.modelo.list.domain_help"] = {
        parse_toml(
            (REPO_ROOT / "src/cadrumo/_data/registry/aeat/modelos" / modelo / "manifest.toml").read_text(
                encoding="utf-8"
            )
        )["modelo"]["tax_domain"]
        for modelo in ("303", "100", "200")
    }
    for graph in command_graphs():
        for node in graph.nodes():
            for parameter in node.spec.parameters:
                if parameter.help_key is None:
                    continue
                key = parameter.help_key.value
                if key not in _HELP_KEYS or key in result:
                    continue
                contract = parameter.value
                if contract.choices:
                    result[key] = {str(choice) for choice in contract.choices}
                else:
                    declared_axis = declared_axes[contract.annotation.identity]
                    result[key] = {str(member.value) for member in declared_axis}
    assert set(result) == set(_HELP_KEYS)
    return result


@pytest.mark.parametrize("locale", ["ca", "en", "es", "hu"])
@pytest.mark.parametrize("key", _HELP_KEYS)
def test_help_code_values_match_the_executable_choice_axis(
    locale: str, key: str, accepted_choice_values: dict[str, set[str]]
) -> None:
    value = tr(key, locale=locale, selector="example")
    literals = set(re.findall(r"`([^`]+)`", value))
    assert literals == accepted_choice_values[key]
    assert not extract_placeholders(value)
    words = {
        word for _, words, _ in translation_spelling_segments(value + " misspellledd", key, locale) for word in words
    }
    assert "misspellledd" in words
    assert not literals & words
    assert all(token + "x" not in accepted_choice_values[key] for token in literals)


@pytest.mark.parametrize(
    "locale,key,required,retired",
    [
        ("en", "cli.app.ledger.account.role_help", "direct debit", "domiciliación"),
        ("en", "cli.app.modelo.reconcile.file_kind_help", "tax return PDF", "declaración"),
        ("hu", "cli.app.modelo.list.domain_help", "Szűrd", "Szűrje"),
    ],
)
def test_explanations_use_native_prose_and_informal_singular(
    locale: str, key: str, required: str, retired: str
) -> None:
    value = tr(key, locale=locale)
    assert required in value
    assert retired not in value


@pytest.mark.parametrize("locale", ["ca", "en", "es", "hu"])
@pytest.mark.parametrize(
    "key,command",
    [
        (
            "cli.app.modelo.spreadsheet.push.capability_disabled",
            "aeat config profile capabilities set google_export on",
        ),
        ("cli.config.google.export_capability_disabled", "aeat config profile capabilities set google_export on"),
        (
            "cli.app.modelo.spreadsheet.push.saved_review_required",
            "aeat app modelo spreadsheet publish --calculation-revision-id <id>",
        ),
        ("errors.refused.refused_modelo_360_solicitud_account_bic_missing", "aeat app ledger account update"),
        ("cli.config.profile.create_recovery_skipped", "cadrumo-runtime config profile recovery enable"),
        ("cli.app.modelo.work.discard_requires_yes", "aeat app modelo work discard work-example --yes"),
        ("cli.config.profile.row.row_help", "aeat config profile view"),
        ("tui.ledger.import.invoice_book_unavailable", "aeat app ledger invoice import"),
        ("cli.app.ledger.evidence.confirm_expected_draft_review_sha256_help", "aeat app ledger evidence extract"),
        ("cli.app.ledger.evidence.confirm_expected_source_sha256_help", "aeat app ledger evidence extract"),
    ],
)
def test_command_help_preserves_complete_registered_paths_and_interpolated_arguments(
    locale: str, key: str, command: str
) -> None:
    value = tr(
        key, locale=locale, profile="profile-example", work_unit_id="work-example", own_account_id="account-example"
    )
    literals = set(re.findall(r"`([^`]+)`", value))
    assert command in literals
    words = tuple(command.split())
    assert any(words[: len(path)] == path for path in executable_command_paths())
    assert not extract_placeholders(value)
    prose_words = {
        word for _, words, _ in translation_spelling_segments(value + " misspellledd", key, locale) for word in words
    }
    assert "misspellledd" in prose_words


@pytest.mark.parametrize("locale", ["ca", "en", "es", "hu"])
def test_profile_creation_login_notice_is_safe_interpolated_prose(locale: str) -> None:
    # The producer supplies the executable as a typed, profile-bound action;
    # test_profile_password_inbound_matrix covers that actual action and quoting.
    value = tr("cli.config.profile.create_login_required", locale=locale, profile="profile-example")
    notice = Notice(code="PROFILE_LOGIN_REQUIRED", severity=NoticeSeverity.WARNING, message=value)
    assert "profile-example" in notice.message
    assert "aeat config" not in notice.message.casefold()
    assert not extract_placeholders(notice.message)
