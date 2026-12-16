"""Cross-package acceptance of the profile wizard over native encrypted storage."""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from uuid import UUID

import pytest
from textual.pilot import Pilot
from textual.widgets import Button, Input, OptionList, Select, Static

from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
from cadrumo.application.user_profile.overview import ProfileOverview
from cadrumo.core.bucket_pointer import require_active_bucket_id
from cadrumo.core.credentials import assess_profile_password
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import tr
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.user_profile.values import ProfileSetupState
from cadrumo.entrypoints.tui.components.host import ScreenHostApp
from cadrumo.entrypoints.tui.profile.aeat_auth_setup import AeatAuthSetupScreen
from cadrumo.entrypoints.tui.profile.edit_screens import FieldEditScreen, RepeatableRowAddScreen
from cadrumo.entrypoints.tui.profile.overview import ProfileManagerScreen
from cadrumo.entrypoints.tui.profile.setup_journey import ProfileSetupStage
from cadrumo.entrypoints.tui.secret.registration import (
    RegistrationScreen,
    build_profile_recovery_enrollment_attempt,
    build_profile_registration_attempt,
)
from cadrumo.entrypoints.tui.tests.settling import settle, settle_until
from cadrumo_client.contracts.contracts import ClientHello
from cadrumo_client.transport.framing import VerifiedConnection
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.posix_endpoint import PosixEndpoint
from cadrumo_client.transport.windows import WindowsEndpoint
from cadrumo_runtime.host.tests.native_commands.runtime_profile_cli_fixture import (
    native_cli_profile_scope,
    native_cli_profile_server,
)

from ....frontend.tui.profile.manager_client import ProfileManagerClientComposition

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
]

_ANSWERS = {
    "identity.name": "Wizard",
    "identity.surnames": "Journey",
    "tax_residence.ccaa": "madrid",
    "tax_residence.jurisdiction_scope": "common_regime",
    "taxpayer_type.entity_type": "natural_person",
    "taxpayer_type.irpf_income_categories": "trabajo",
    "taxpayer_type.fiscal_residency": "resident_irpf",
    "activities.description": "Wizard verification",
    "irpf.estimation_regime": "directa_normal",
    "iva.regime": "GENERAL",
    "iva.m303_regime_composition": "general",
    "iva.redeme_enrolled": "false",
    "iva.cash_accounting_regime_enrolled": "false",
    "iva.voluntary_sii_enrolled": "false",
    "iva.hydrocarbon_deposit_advance_payment_deduction_entitled": "false",
    "provenance.source": "manual_cli",
    "preferences.output_language": "en",
}


async def register_profile_through_installed_tui(*, profile_label: str, passphrase: str) -> None:
    """Drive the product registration screen from its managing runtime's test."""
    screen = RegistrationScreen(
        assess=assess_profile_password,
        register=build_profile_registration_attempt,
        enroll_recovery=build_profile_recovery_enrollment_attempt,
    )
    async with ScreenHostApp(screen).run_test(size=(160, 60)) as pilot:
        await settle(pilot)
        screen.query_one("#field-username", Input).value = profile_label
        screen.query_one("#field-password", Input).value = passphrase
        screen.query_one("#field-confirm", Input).value = passphrase
        await _click(pilot, "#btn-create")
        await settle(pilot)
        await _until(pilot, lambda: bool(pilot.app.screen.query("#btn-skip-recovery")), "registration recovery choice")
        await _click(pilot, "#btn-skip-recovery")
        await settle(pilot)
    assert screen.outcome is not None


async def _until[Result](pilot: Pilot[Result], condition: Callable[[], bool], stage: str) -> None:
    print(f"Wizard step: {stage}", flush=True)
    await settle_until(pilot, condition, f"wizard step: {stage}", workers=False)


async def _click[Result](pilot: Pilot[Result], selector: str) -> None:
    button = pilot.app.screen.query_one(selector, Button)
    button.scroll_visible(immediate=True)
    await settle(pilot, workers=False)
    assert await pilot.click(button), f"Wizard control could not be clicked: {selector}"


async def _enter_get_data_stage[Result](pilot: Pilot[Result], screen: ProfileManagerScreen) -> None:
    await _until(pilot, lambda: screen.query_one("#onboarding-continue", Button).is_attached, "overview")
    assert screen.overview.setup_state is ProfileSetupState.INCOMPLETE
    assert screen._setup_stage is ProfileSetupStage.OVERVIEW
    await _click(pilot, "#onboarding-continue")
    await _until(pilot, lambda: screen._setup_stage is ProfileSetupStage.GET_DATA, "get data")
    await _until(pilot, lambda: screen._auth_readiness is not None, "initial authentication requirements")
    assert screen.query_one("#source-censal_review Button", Button).disabled


async def _save_authentication_settings[Result](pilot: Pilot[Result], screen: ProfileManagerScreen) -> None:
    """An incomplete, an invalid and finally a complete authentication setting are each saved and judged."""
    await _click(pilot, "#manager-auth-edit")
    await _until(pilot, lambda: isinstance(pilot.app.screen, AeatAuthSetupScreen), "open authentication")
    editor = pilot.app.screen
    assert isinstance(editor, AeatAuthSetupScreen)
    await _until(pilot, lambda: not editor.query_one("#aeat-auth-save", Button).disabled, "load saved settings")
    editor.query_one("#aeat-auth-method", Select).value = "clave_movil"
    editor.query_one("#aeat-auth-route", Select).value = "app_request"
    # The profile's own tax identifier is the Cl@ve identity; field 1 is the DNI validity date.
    editor.query_one("#aeat-auth-field-0", Input).value = "12345678Z"
    await _click(pilot, "#aeat-auth-save")
    await _until(pilot, lambda: not editor._busy, "save incomplete authentication")
    assert editor._snapshot is not None
    assert not editor._snapshot[1].ready
    assert any(item.field == "auth.fecha_validez" and not item.satisfied for item in editor._snapshot[1].requirements)
    editor.query_one("#aeat-auth-field-1", Input).value = "not-a-date"
    await _click(pilot, "#aeat-auth-save")
    await _until(pilot, lambda: not editor._busy, "reject invalid validity date")
    assert str(editor.query_one("#aeat-auth-message", Static).render()).strip()
    assert not editor._snapshot[1].ready
    editor.query_one("#aeat-auth-field-1", Input).value = "2030-01-01"
    await _click(pilot, "#aeat-auth-save")
    await _until(pilot, lambda: not editor._busy, "save complete authentication")
    assert editor._snapshot is not None and editor._snapshot[1].ready, str(
        editor.query_one("#aeat-auth-message", Static).render()
    )
    await _click(pilot, "#aeat-auth-close")
    await _until(pilot, lambda: pilot.app.screen is screen, "return to get data")
    await _until(
        pilot,
        lambda: any(not button.disabled for button in screen.query(Button).filter("#source-censal_review Button")),
        "enable sync",
    )
    assert tr("tui.aeat_auth.ready") in str(screen.query_one("#manager-auth-readiness", Static).render())


async def _change_method_and_protected_password[Result](pilot: Pilot[Result], screen: ProfileManagerScreen) -> None:
    await _click(pilot, "#manager-auth-edit")
    await _until(pilot, lambda: isinstance(pilot.app.screen, AeatAuthSetupScreen), "reopen authentication")
    reopened = pilot.app.screen
    assert isinstance(reopened, AeatAuthSetupScreen)
    await _until(pilot, lambda: reopened._snapshot is not None, "reload persisted authentication")
    assert reopened._snapshot is not None and reopened._snapshot[1].ready
    assert reopened.query_one("#aeat-auth-method", Select).value == "clave_movil"
    assert reopened.query_one("#aeat-auth-route", Select).value == "app_request"
    reopened.query_one("#aeat-auth-method", Select).value = "clave_permanente"
    await settle(pilot, workers=False)
    reopened.query_one("#aeat-auth-secret", Input).value = "synthetic-wizard-password"
    await _click(pilot, "#aeat-auth-save")
    await _until(pilot, lambda: not reopened._busy, "save changed method and protected password")
    assert reopened._snapshot is not None and reopened._snapshot[1].ready
    assert reopened._snapshot[1].provider == "clave_permanente"
    assert reopened.query_one("#aeat-auth-secret", Input).value == ""
    await _click(pilot, "#aeat-auth-close")
    await _until(pilot, lambda: pilot.app.screen is screen, "return from reopened authentication")
    await _until(
        pilot,
        lambda: bool(screen.query("#manager-auth-edit")),
        "authentication editor available after method change",
    )


async def _read_back_protected_credentials[Result](pilot: Pilot[Result], screen: ProfileManagerScreen) -> None:
    await _click(pilot, "#manager-auth-edit")
    await _until(pilot, lambda: isinstance(pilot.app.screen, AeatAuthSetupScreen), "reopen protected credentials")
    protected = pilot.app.screen
    assert isinstance(protected, AeatAuthSetupScreen)
    await _until(pilot, lambda: protected._snapshot is not None, "read back saved protected credentials")
    assert protected._snapshot is not None and protected._snapshot[1].ready
    assert protected.query_one("#aeat-auth-method", Select).value == "clave_permanente"
    assert protected.query_one("#aeat-auth-secret", Input).value == ""
    await _click(pilot, "#aeat-auth-close")
    await _until(pilot, lambda: pilot.app.screen is screen, "return to wizard after credential readback")


async def _answer_row_form[Result](pilot: Pilot[Result], dialog: RepeatableRowAddScreen) -> None:
    """A required fact of an empty repeatable section is asked on that section's new-row form."""
    owed = [(index, field) for index, field in enumerate(dialog._fields) if field.required]
    assert owed, "A row form opened by the setup walk must owe at least one answer"
    for index, field in owed:
        assert field.path in _ANSWERS, f"No verified answer supplied for wizard field {field.path}"
        answer = _ANSWERS[field.path]
        if field.choices:
            values = [choice.value for choice in field.choices]
            assert answer in values, f"Wizard field {field.path} has different choices: {values}"
            dialog.query_one(f"#row-option-{index}", OptionList).highlighted = values.index(answer)
        else:
            dialog.query_one(f"#row-input-{index}", Input).value = answer
    await _click(pilot, "#btn-row-save")
    await settle(pilot, workers=False)


async def _answer_required_fields_and_finish[Result](pilot: Pilot[Result], screen: ProfileManagerScreen) -> None:
    """Answer each required field with its verified answer, review, and complete setup."""
    await _click(pilot, "#onboarding-continue")
    await _until(pilot, lambda: screen._setup_stage is ProfileSetupStage.REQUIRED, "required answers")
    print("wizard required fields:", ", ".join(screen.overview.missing_required))
    await _click(pilot, "#onboarding-continue")
    for _ in range(50):
        await _until(
            pilot,
            lambda: (
                (
                    isinstance(pilot.app.screen, FieldEditScreen)
                    and bool(pilot.app.screen.query("#edit-options, #edit-input"))
                )
                or (
                    isinstance(pilot.app.screen, RepeatableRowAddScreen)
                    and bool(pilot.app.screen.query("#btn-row-save"))
                )
                or (screen._pending_write is None and not screen.overview.missing_required)
            ),
            "next required answer",
        )
        if isinstance(pilot.app.screen, RepeatableRowAddScreen):
            await _answer_row_form(pilot, pilot.app.screen)
            continue
        if not isinstance(pilot.app.screen, FieldEditScreen):
            break
        dialog = pilot.app.screen
        field = dialog._field
        assert field.path in _ANSWERS, f"No verified answer supplied for wizard field {field.path}"
        answer = _ANSWERS[field.path]
        if field.choices:
            values = [choice.value for choice in field.choices]
            assert answer in values, f"Wizard field {field.path} has different choices: {values}"
            dialog.query_one("#edit-options", OptionList).highlighted = values.index(answer)
        else:
            dialog.query_one("#edit-input", Input).value = answer
        await _click(pilot, "#btn-edit-save")
        await settle(pilot, workers=False)
    assert not screen.overview.missing_required, screen.overview.missing_required
    await _until(pilot, lambda: screen._setup_stage is ProfileSetupStage.REVIEW, "review")
    assert screen.overview.setup_state is ProfileSetupState.INCOMPLETE
    await _click(pilot, "#onboarding-continue")
    await _until(pilot, lambda: screen.overview.setup_state is ProfileSetupState.COMPLETE, "finish setup")
    assert screen._setup_stage is ProfileSetupStage.READY


async def _edit_profile_after_reopening(client: FrontendClient, label: str, cached: ProfileOverview) -> None:
    reopened = ProfileManagerClientComposition(
        client, profile_label=label, output_language=OutputLanguage.EN
    ).compose_from_overview(cached)
    async with ScreenHostApp(reopened).run_test(size=(160, 60)) as pilot:
        await _until(
            pilot,
            lambda: reopened.overview.setup_state is ProfileSetupState.COMPLETE,
            "refresh cached wizard on reopen",
        )
        revision = reopened.overview.record_revision
        field = next(
            field for section in reopened.overview.sections for field in section.fields if field.path == "identity.name"
        )
        reopened._open_field_editor(field)
        await _until(
            pilot,
            lambda: isinstance(pilot.app.screen, FieldEditScreen) and bool(pilot.app.screen.query("#edit-input")),
            "edit reopened profile",
        )
        pilot.app.screen.query_one("#edit-input", Input).value = "Edited after reopening"
        await _click(pilot, "#btn-edit-save")
        await _until(pilot, lambda: reopened.overview.record_revision > revision, "persist reopened profile field")
        assert (
            next(
                field.value
                for section in reopened.overview.sections
                for field in section.fields
                if field.path == "identity.name"
            )
            == "Edited after reopening"
        )


async def _walk(client: FrontendClient, label: str) -> None:
    composition = ProfileManagerClientComposition(client, profile_label=label, output_language=OutputLanguage.EN)
    screen = await asyncio.to_thread(composition.compose)
    cached = screen.overview
    async with ScreenHostApp(screen).run_test(size=(160, 60)) as pilot:
        await _enter_get_data_stage(pilot, screen)
        await _save_authentication_settings(pilot, screen)
        await _change_method_and_protected_password(pilot, screen)
        await _read_back_protected_credentials(pilot, screen)
        await _answer_required_fields_and_finish(pilot, screen)

    await _edit_profile_after_reopening(client, label, cached)


def test_native_wizard_registration_authentication_and_completion(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """Create through the screen, save through native operations, and finish the wizard."""
    with native_cli_profile_scope(tmp_path) as profile:
        label = "Wizard step verification"
        asyncio.run(register_profile_through_installed_tui(profile_label=label, passphrase=profile.passphrase))
        profile_id = UUID(require_active_bucket_id())
        close_active_bucket_session()
        with native_cli_profile_server(profile.storage_root):
            endpoint = (
                WindowsEndpoint(storage_root=profile.storage_root)
                if sys.platform == "win32"
                else PosixEndpoint(storage_root=profile.storage_root)
            )
            connection = VerifiedConnection(
                endpoint.connect(timeout=10),
                expected=ClientHello(product_version=version("cadrumo"), storage_identity=endpoint.storage_identity),
                deadline=time.monotonic() + 10,
            )
            client = FrontendClient(connection, profile_id=profile_id, frontend=OperationFrontendProjection.TUI)
            try:
                client.login_password(bytearray(profile.passphrase, "utf-8"))
                asyncio.run(_walk(client, label))
            finally:
                client.close()
