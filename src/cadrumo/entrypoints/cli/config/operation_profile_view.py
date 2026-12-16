"""CLI projection of one complete view authorized by the bound profile connection."""

from __future__ import annotations

import time
from dataclasses import dataclass

import typer

from cadrumo_client.commands.output import activate_subcommand_output_language
from cadrumo_client.commands.payloads import (
    ConfigProfileValidateResult,
    ConfigProfileViewResult,
    ProfileFactPayload,
    ProfileFactStatementPayload,
    ProfileIssuePayload,
)
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.contracts.deadline_budget import remaining_budget
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import ProfileViewCollection

from ....application.user_profile.language_resolver import resolve_profile_output_language_hint
from ....application.user_profile.validation import COMPLETENESS_ISSUE_CODES
from ....application.user_profile.view_operation import (
    ProfileViewFactItem,
    ProfileViewIssueItem,
    ProfileViewNoticeItem,
    ProfileViewPageKind,
)
from ....core.config import load_settings
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import normalise_supported_language, tr
from ....core.json_contract import Notice
from ....domain.user_profile.setup_answers import PROFILE_OUTPUT_LANGUAGE_PATH
from ....domain.user_profile.values import ProfileSetupState

_VIEW_TIMEOUT_SECONDS = 60.0


def _profile_view_values(
    details: ProfileViewCollection, issues: tuple[ProfileViewIssueItem, ...], facts: tuple[ProfileViewFactItem, ...]
) -> tuple[int, tuple[ProfileViewFactItem, ...]]:
    """Profile view values."""
    blocking_count = sum(
        issue.severity.value == "error"
        and (details.setup_state is ProfileSetupState.COMPLETE or issue.code not in COMPLETENESS_ISSUE_CODES)
        for issue in issues
    )
    if details.valid == bool(blocking_count):
        raise RefusalError(RefusalCode.INVALID_FRAME)
    ordered_facts = tuple(sorted(facts, key=lambda fact: fact.path))
    if len({fact.path for fact in ordered_facts}) != len(ordered_facts):
        raise RefusalError(RefusalCode.INVALID_FRAME)
    return blocking_count, ordered_facts


def _fact_lines(fact: ProfileViewFactItem) -> tuple[str, ...]:
    """Render one fact, or one line per ejercicio for a fact stated per ejercicio."""
    if not fact.statements:
        return (f"{fact.path}\t{fact.value}",)
    return tuple(f"{fact.path}\t{statement.value}\t{statement.ejercicio}" for statement in fact.statements)


def _profile_view_presentation(
    client: FrontendClient,
    display_name: str,
    details: ProfileViewCollection,
    issues: tuple[ProfileViewIssueItem, ...],
    notices: tuple[ProfileViewNoticeItem, ...],
    blocking_count: int,
    ordered_facts: tuple[ProfileViewFactItem, ...],
) -> CliProfileView:
    """Profile view presentation."""
    result = ConfigProfileViewResult(
        profile_id=str(client.profile_id),
        display_name=display_name,
        setup_state=details.setup_state,
        valid=details.valid,
        schema_version=details.schema_version,
        issues=[
            ProfileIssuePayload(
                severity=issue.severity,
                code=issue.code,
                path=issue.path,
                message=issue.message,
            )
            for issue in issues
        ],
        facts=[
            ProfileFactPayload(
                path=fact.path,
                value=fact.value,
                statements=[
                    ProfileFactStatementPayload(ejercicio=statement.ejercicio, value=statement.value)
                    for statement in fact.statements
                ],
            )
            for fact in ordered_facts
        ],
    )
    if blocking_count:
        prose = tr(
            "cli.config.profile.show.summary_invalid.one"
            if blocking_count == 1
            else "cli.config.profile.show.summary_invalid.other",
            count=blocking_count,
        )
        verdict = f"record_validity\tinvalid\tissues={blocking_count}"
    else:
        prose = tr("cli.config.profile.show.summary_valid")
        verdict = f"record_validity\tvalid\tissues={len(issues)}"
    lines = (
        prose,
        verdict,
        f"profile_id\t{client.profile_id}",
        f"display_name\t{display_name}",
        f"setup_state\t{details.setup_state.value}",
        *(f"{issue.severity.value}\t{issue.code}\t{issue.path or '-'}\t{issue.message}" for issue in issues),
        *(line for fact in ordered_facts for line in _fact_lines(fact)),
    )
    return CliProfileView(
        result=result,
        lines=lines,
        notices=profile_view_cli_notices(notices),
        blocking=bool(blocking_count),
    )


def profile_view_cli_notices(notices: tuple[ProfileViewNoticeItem, ...]) -> tuple[Notice, ...]:
    """Carry served profile notices onto the envelope's notices channel as they were served."""
    return tuple(
        Notice(
            severity=notice.severity,
            code=notice.code,
            message=notice.message,
            context=None if notice.context is None else {entry.key: entry.value for entry in notice.context},
        )
        for notice in notices
    )


@dataclass(frozen=True, slots=True)
class CliProfileView:
    """Complete existing CLI output parts, ready for the one envelope owner."""

    result: ConfigProfileViewResult
    lines: tuple[str, ...]
    notices: tuple[Notice, ...]
    blocking: bool


@dataclass(frozen=True, slots=True)
class CliProfileValidation:
    """Report-only CLI output from the same authenticated view revision."""

    result: ConfigProfileValidateResult
    lines: tuple[str, ...]
    blocking: bool


def _output_language(facts: tuple[ProfileViewFactItem, ...], *, requested: OutputLanguage | None) -> OutputLanguage:
    """Honor explicit CLI settings, then the exact profile fact, then default."""
    profile_value = next((fact.value for fact in facts if fact.path == PROFILE_OUTPUT_LANGUAGE_PATH), None)
    return _selected_language(profile_value, requested=requested)


def _selected_language(profile_value: str | None, *, requested: OutputLanguage | None) -> OutputLanguage:
    """Apply one precedence order to a protected fact or its nonsecret hint."""
    settings = load_settings()
    if requested is not None:
        return requested
    if "cadrumo_output_language" in settings.model_fields_set and settings.cadrumo_output_language is not None:
        return settings.cadrumo_output_language
    normalized = normalise_supported_language(profile_value)
    if normalized is not None:
        return OutputLanguage(normalized)
    return settings.cadrumo_output_language or OutputLanguage.ES


def resolve_profile_output_language(client: FrontendClient, *, requested: OutputLanguage | None) -> OutputLanguage:
    """Resolve one selected profile's language without reading its private facts."""
    return _selected_language(resolve_profile_output_language_hint(str(client.profile_id)), requested=requested)


def _typed_items[ItemT](items: tuple[object, ...], expected: type[ItemT]) -> tuple[ItemT, ...]:
    if not all(isinstance(item, expected) for item in items):
        raise RefusalError(RefusalCode.INVALID_FRAME)
    return tuple(item for item in items if isinstance(item, expected))


def project_profile_view(
    ctx: typer.Context,
    client: FrontendClient,
    *,
    display_name: str,
    requested_output_language: OutputLanguage | None,
) -> CliProfileView:
    """Assemble facts, validation and notices only from one settled revision."""
    deadline = time.monotonic() + _VIEW_TIMEOUT_SECONDS
    facts_collection = client.read_profile_view((ProfileViewPageKind.FACTS,), timeout=remaining_budget(deadline))
    facts = _typed_items(facts_collection.items(ProfileViewPageKind.FACTS), ProfileViewFactItem)
    language = _output_language(facts, requested=requested_output_language)
    activate_subcommand_output_language(ctx, language)
    details = client.read_profile_view(
        (ProfileViewPageKind.ISSUES, ProfileViewPageKind.OVERVIEW),
        output_language=language,
        expected_revision=facts_collection.record_revision,
        expected_content_digest=facts_collection.content_digest,
        timeout=remaining_budget(deadline),
    )
    if (
        details.profile_id != facts_collection.profile_id
        or details.setup_state != facts_collection.setup_state
        or details.schema_version != facts_collection.schema_version
        or details.valid != facts_collection.valid
    ):
        raise RefusalError(RefusalCode.INVALID_FRAME)
    issues = _typed_items(details.items(ProfileViewPageKind.ISSUES), ProfileViewIssueItem)
    notices = tuple(
        item for item in details.items(ProfileViewPageKind.OVERVIEW) if isinstance(item, ProfileViewNoticeItem)
    )
    blocking_count, ordered_facts = _profile_view_values(details, issues, facts)
    return _profile_view_presentation(client, display_name, details, issues, notices, blocking_count, ordered_facts)


def project_profile_validate(
    ctx: typer.Context,
    client: FrontendClient,
    *,
    display_name: str,
    requested_output_language: OutputLanguage | None,
) -> CliProfileValidation:
    """Render only canonical issues; every error remains blocking for validate."""
    language = resolve_profile_output_language(client, requested=requested_output_language)
    activate_subcommand_output_language(ctx, language)
    deadline = time.monotonic() + _VIEW_TIMEOUT_SECONDS
    collection = client.read_profile_view(
        (ProfileViewPageKind.READINESS_ISSUES,), output_language=language, timeout=remaining_budget(deadline)
    )
    issues = _typed_items(collection.items(ProfileViewPageKind.READINESS_ISSUES), ProfileViewIssueItem)
    blocking = any(issue.severity.value == "error" for issue in issues)
    result = ConfigProfileValidateResult(
        profile_id=str(collection.profile_id),
        display_name=display_name,
        setup_state=collection.setup_state,
        valid=not blocking,
        schema_version=collection.schema_version,
        issues=[
            ProfileIssuePayload(
                severity=issue.severity,
                code=issue.code,
                path=issue.path,
                message=issue.message,
            )
            for issue in issues
        ],
    )
    lines = (
        f"readiness\t{'blocked' if blocking else 'ready'}\tissues={len(issues)}",
        f"profile_id\t{result.profile_id}",
        f"display_name\t{display_name}",
        f"setup_state\t{result.setup_state.value}",
        f"schema_version\t{result.schema_version}",
        f"valid\t{not blocking}",
        *(f"{issue.severity.value}\t{issue.code}\t{issue.path or '-'}\t{issue.message}" for issue in issues),
    )
    return CliProfileValidation(result=result, lines=lines, blocking=blocking)


__all__ = [
    "CliProfileValidation",
    "CliProfileView",
    "profile_view_cli_notices",
    "project_profile_validate",
    "project_profile_view",
    "resolve_profile_output_language",
]
