"""Terminal exception handling for the root ``cadrumo`` dispatch.

Typer's standalone ``main`` renders every :class:`~click.ClickException` (usage
errors, bad parameters, unknown options) as Rich text and lets unexpected
exceptions escape as raw Python tracebacks. Under ``--format json`` that
meant the shared-spine error document (``schema_version`` / ``command`` /
``status`` / ``error`` / ``notices``) never appeared on any parse-time
or crash failure — automation read prose, an empty stdout, or a traceback.

:func:`run_standalone_with_error_contract`
re-implements the standalone terminal handling around a non-standalone
dispatch:

- **Usage / Click errors** (either Click runtime's exception classes —
  Typer vendors its own fork under ``typer._click``): when the parse-time
  context chain (``exc.ctx``) or the raw argv requests JSON, the
  shared-spine error document is written to stderr; otherwise Typer's
  Rich rendering is preserved. The Click exit code (2 for usage errors)
  is preserved in both modes.
- **Unexpected exceptions**: wrapped in
  :class:`~cadrumo_client.commands.errors.CliUnexpectedBoundaryError`
  (INTERNAL, exit 6) and rendered through the same JSON/text funnel —
  never a raw traceback.
- **Abort** keeps the interactive text rendering: it is an operator
  keypress, not a machine-readable failure.

Honest boundary: a failure inside this module's own emission path still
falls back to Typer's default behaviour, and an argv too malformed for
the flag probe (e.g. ``--format`` with no value) renders text.
"""

from __future__ import annotations

import io
import re
import sys
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from typing import TYPE_CHECKING, NoReturn, cast

import click

if TYPE_CHECKING:
    from typer._click.exceptions import ClickException

    from cadrumo_client.commands.errors import CliRefusedBoundaryError

    from ...core.errors.error_codes import ErrorCode
    from ...core.errors.hierarchy import CadrumoError

from ...core.click_context import argv_requests_json, context_chain_requests_json
from ...core.errors.error_codes import get_error_exit_code, get_registered_error_code, render_error_json
from ...core.terminal_encoding import encode_terminal_text
from ...core.type_guards import is_object_tuple, is_str_keyed_dict

_ABORTED_EXIT_CODE = 1
_KEYBOARD_INTERRUPT_EXIT_CODE = 130

#: The raw argv slice of the active invocation, captured by
#: :func:`run_standalone_with_error_contract` so parse-time handling can read the
#: operator's ``--format`` and ``--language`` tokens even when no command context
#: resolved (a bad root option, a Choice failure whose ``BadParameter`` carries no
#: ``ctx``) and even under a test runner where ``sys.argv`` is the harness's own.
_INVOCATION_ARGV: ContextVar[tuple[str, ...] | None] = ContextVar("cadrumo_cli_invocation_argv", default=None)

_CHOICE_DETAIL_RE = re.compile(r"'([^']*)'\s+is not one of\s+(?P<accepted>.+?)\.?\s*$")
_NO_SUCH_COMMAND_RE = re.compile(r"No such command '([^']+)'")
_FIRST_QUOTED_RE = re.compile(r"'([^']+)'")


def _vendored_exceptions() -> tuple[type[BaseException], type[BaseException], type[BaseException]]:
    """Return (ClickException, UsageError, Abort) from Typer's vendored fork.

    ``Abort`` is read defensively because Typer's fork does not always export
    it: 0.27.1 did, 0.27.2 does not, and the attribute error that produced
    turned every invocation through
    :func:`run_standalone_with_error_contract` into an exit-1 with no output.
    Falling back to :class:`click.Abort` costs nothing -- every caller already
    catches the two together (see the ``except`` clause below), because Typer
    raises the upstream class anyway.
    """
    from typer._click import exceptions as ty_exceptions

    vendored_abort = cast("type[BaseException]", getattr(ty_exceptions, "Abort", click.Abort))
    return ty_exceptions.ClickException, ty_exceptions.UsageError, vendored_abort


def _invocation_argv() -> list[str]:
    """Return the active invocation's argv slice.

    Falls back to ``sys.argv[1:]`` when no invocation captured its argv (a
    direct call outside :func:`run_standalone_with_error_contract`).
    """
    captured = _INVOCATION_ARGV.get()
    return list(captured) if captured is not None else list(sys.argv[1:])


def _rejected_option_token(exc: BaseException) -> str | None:
    """Return the option token click rejected as unknown, if this is that failure.

    A ``NoSuchOption`` means click already ruled the token is not an option of
    the invoked command, so the token expresses no operator intent and must not
    be read back out of argv as an output-mode request.
    ``BadOptionUsage`` is deliberately excluded: there the option IS known and
    the operator's request stands, only its usage was wrong.
    """
    option_name = getattr(exc, "option_name", None)
    if option_name and _has_base(exc, "NoSuchOption"):
        return str(option_name)
    return None


def _json_requested_for(exc: BaseException) -> bool:
    """Return whether the failed invocation asked for JSON output.

    Prefers the parse-time context the exception carries (``exc.ctx`` on
    usage errors — the live stack is already unwound by the time the
    terminal handler runs); falls back to the captured invocation argv for
    failures that carry no context (a Choice ``BadParameter`` with no ``ctx``,
    a bad root option, or a crash before dispatch).

    An option click rejected as unknown is dropped before the argv fallback
    reads it. The fallback is syntactic, so it cannot tell a registered
    ``--json`` flag from an unknown token of the same spelling; without the
    drop, the retired command-local ``--json`` spelling made every
    ``aeat ... --json`` typo answer a text-mode operator with a JSON error
    document. An independent ``--format json`` elsewhere in argv still wins.
    """
    ctx = getattr(exc, "ctx", None)
    if ctx is not None and context_chain_requests_json(ctx):
        return True
    rejected = _rejected_option_token(exc)
    argv = _invocation_argv()
    if rejected is not None:
        argv = [token for token in argv if token != rejected]
    return argv_requests_json(argv)


def _parse_time_output_language() -> str:
    """Resolve the output language knowable at parse time.

    An explicit ``--language`` / ``--lang`` / ``--output-language`` token on the
    invocation is the most specific operator intent and wins; otherwise the i18n
    layer's own env-then-profile-then-default chain resolves the language. The
    argv token is honoured directly because the root callback's settings
    override is already torn down by the time this terminal handler runs, and a
    Choice ``BadParameter`` carries no context to walk.
    """
    from ...core.i18n.render import output_language
    from .language_argv import language_from_argv

    explicit = language_from_argv(_invocation_argv())
    if explicit is not None:
        return explicit
    return output_language()


@contextmanager
def _requested_output_language() -> Generator[None]:
    """Render inside the language the invocation explicitly requested.

    A subcommand's ``--output-language`` override is bound to its command
    context, which has already closed when a refusal escapes to this boundary,
    so the argv token is re-applied for the render.
    """
    from ...core.config import override_settings
    from ...core.i18n.render import clear_output_language_cache
    from .language_argv import language_from_argv

    explicit = language_from_argv(_invocation_argv())
    if explicit is None:
        yield
        return
    with override_settings(cadrumo_output_language=explicit):
        clear_output_language_cache()
        try:
            yield
        finally:
            clear_output_language_cache()


def _has_base(exc: BaseException, name: str) -> bool:
    """Return whether ``exc``'s class or any base is named ``name``.

    Matches by MRO class name so both Click runtimes (upstream ``click`` and
    Typer's vendored fork) are recognised without importing either exception
    module.
    """
    return any(base.__name__ == name for base in type(exc).__mro__)


def _parameter_hint(exc: BaseException) -> str | None:
    """Return the operator-facing parameter/option hint for ``exc``, if any."""
    param = getattr(exc, "param", None)
    ctx = getattr(exc, "ctx", None)
    if param is not None:
        try:
            hint = param.get_error_hint(ctx)
        except Exception:  # get_error_hint is best-effort structured detail
            hint = None
        if hint:
            return str(hint).strip("'")
    param_hint = getattr(exc, "param_hint", None)
    if param_hint:
        return str(param_hint).strip("'")
    return None


def _first_quoted(detail: str) -> str | None:
    """Return the first single-quoted token in ``detail``, if any."""
    match = _FIRST_QUOTED_RE.search(detail)
    if match is None:
        return None
    quoted = match.group(1)
    return quoted if isinstance(quoted, str) else None


def _localise_parse_failure(exc: BaseException, detail: str, locale: str) -> tuple[str, dict[str, str]] | None:
    """Render a click parse failure as a localised message plus structured facts.

    Returns ``(message, context)`` for the click-generated argv-parse failures
    whose native message is English (missing argument, unknown option, an
    invalid Choice value, an unknown command), or ``None`` to preserve the
    exception's own message verbatim. A ``BadParameter`` raised by a command
    callback already carries a localised, purpose-built message (rendered by
    ``tr`` at the raise site), so only the click-internal structured patterns are
    re-keyed here — a generic value refusal is left untouched. The offending
    option/parameter, value, and accepted-value set ride in ``context`` so the
    refusal names the accepted set the CLI-boundary contract requires, and the
    message renders in the parse-time-resolved ``locale``.
    """
    for recognise in (
        _missing_argument_failure,
        _unknown_option_failure,
        _invalid_choice_failure,
        _unknown_command_failure,
    ):
        localised = recognise(exc, detail, locale)
        if localised is not None:
            return localised
    return None


def _missing_argument_failure(exc: BaseException, detail: str, locale: str) -> tuple[str, dict[str, str]] | None:
    """Recognise click's missing-argument failure."""
    from ...core.i18n.render import tr

    if not _has_base(exc, "MissingParameter"):
        return None
    parameter = _parameter_hint(exc) or _first_quoted(detail) or ""
    facts = _drop_empty({"parameter": parameter})
    return tr("cli.common.errors.parse_missing_argument", locale=locale, parameter=parameter), facts


def _unknown_option_failure(exc: BaseException, _detail: str, locale: str) -> tuple[str, dict[str, str]] | None:
    """Recognise an unknown or misused option, carrying click's own suggestions."""
    from ...core.i18n.render import tr

    option_name = getattr(exc, "option_name", None)
    if not option_name or not (_has_base(exc, "NoSuchOption") or _has_base(exc, "BadOptionUsage")):
        return None
    facts = {"option": str(option_name)}
    possibilities = getattr(exc, "possibilities", None)
    if possibilities:
        facts["suggestions"] = ", ".join(str(candidate) for candidate in possibilities)
    return tr("cli.common.errors.parse_unknown_option", locale=locale, option=facts["option"]), facts


def _invalid_choice_failure(exc: BaseException, detail: str, locale: str) -> tuple[str, dict[str, str]] | None:
    """Recognise an invalid Choice value, carrying the accepted set.

    The accepted set is what the CLI-boundary contract requires a refusal to
    name, so it is parsed out of click's own rendering rather than dropped.
    """
    from ...core.i18n.render import tr

    choice = _CHOICE_DETAIL_RE.search(detail)
    if choice is None:
        return None
    accepted = ", ".join(match.group(1) for match in _FIRST_QUOTED_RE.finditer(choice.group("accepted")))
    facts = _drop_empty({"value": choice.group(1), "accepted": accepted, "parameter": _parameter_hint(exc)})
    message = tr("cli.common.errors.parse_invalid_choice", locale=locale, value=choice.group(1), accepted=accepted)
    return message, facts


def _unknown_command_failure(_exc: BaseException, detail: str, locale: str) -> tuple[str, dict[str, str]] | None:
    """Recognise an unknown command name."""
    from ...core.i18n.render import tr

    unknown_command = _NO_SUCH_COMMAND_RE.search(detail)
    if unknown_command is None:
        return None
    command = unknown_command.group(1)
    return tr("cli.common.errors.parse_unknown_command", locale=locale, command=command), {"command": command}


def _drop_empty(facts: dict[str, str | None]) -> dict[str, str]:
    """Return ``facts`` with empty values removed."""
    return {key: value for key, value in facts.items() if (value is not None and value)}


def render_click_exception_text(exc: BaseException) -> None:
    """Render ``exc`` the way Typer's standalone main would (Rich, else plain).

    Reads ``typer.core.HAS_RICH`` live rather than assuming Rich is available:
    the CLI package globally disables Rich rendering at import
    (:func:`cadrumo_client.commands.stdio.disable_rich_cli_rendering`), and
    this funnel must honour that the same way Typer's own standalone ``main``
    does, instead of unconditionally preferring Rich.
    """
    import typer.core as _typer_core

    if _typer_core.HAS_RICH:
        try:
            from typer import rich_utils

            # The vendored fork's ClickException satisfies the structural
            # contract rich_format_error reads (message, ctx, format_message).
            # CAST-RATIONALE-thirdparty: ``rich_format_error`` is annotated
            # against Click's ``ClickException`` but reads only the structural
            # contract (message, ctx, format_message) the vendored fork also
            # satisfies. The two Click runtimes share no nominal base.
            rich_utils.rich_format_error(cast("ClickException", exc))
            return
        except Exception as rich_error:  # pragma: no cover - rich unavailable or incompatible
            from ...core.logging import get_logger

            get_logger(__name__).debug(
                "rich_format_error failed, falling back to plain exc.show(): %s: %s",
                type(rich_error).__name__,
                rich_error,
            )
    # The attribute is ``show``. Reading ``view`` found nothing on any click
    # exception, so this funnel always fell through to the bare write below --
    # and the whole localised renderer went with it: the ``Error:`` prefix, the
    # usage block, the "Try ... for help" hint, and the parameter name the
    # refusal is supposed to state. An operator saw a value rejected without
    # being told which option had rejected it.
    show = getattr(exc, "show", None)
    if callable(show):
        # A parse refusal quotes the rejected argument, which a script may have
        # taken from imported data, so the rendering crosses the stderr funnel.
        from .errors import write_stderr

        rendered = io.StringIO()
        show(file=rendered)
        write_stderr(rendered.getvalue())
    else:
        sys.stderr.write(encode_terminal_text(str(exc)) + "\n")


def _resolved_command_identifier(exc: BaseException) -> str | None:
    """Return the dotted command identifier when click already resolved one.

    Not every parse failure happens before a command is known, and the spine
    was reporting as if it did. ``aeat frobnicate`` genuinely resolves nothing
    and null is the honest answer there; ``aeat config profile validate
    --bogus`` resolved the command and then rejected an option, and click
    carries that resolution on the exception's own context. Reading it names
    the failing command on the error spine exactly as its success envelope
    would, which is what the shared-spine contract asks for.

    Duck-typed on ``command_path`` for the same reason the sibling resolver is:
    the vendored Typer Context is not a guaranteed subclass of click's.
    """
    from .errors import command_identifier_from_path

    context = getattr(exc, "ctx", None)
    command_path = getattr(context, "command_path", None)
    if not isinstance(command_path, str):
        return None
    return command_identifier_from_path(command_path)


def _emit_click_exception(exc: BaseException) -> NoReturn:
    """Emit a Click/usage failure honouring the JSON error contract."""
    exit_code = int(getattr(exc, "exit_code", _ABORTED_EXIT_CODE))
    from cadrumo_client.commands.profile_authentication_notice import drain_profile_authentication_notices

    as_json = _json_requested_for(exc)
    command = _resolved_command_identifier(exc)
    if command == "app.ledger.actividad_asset.create":
        from typer._click.exceptions import UsageError

        from ...core.i18n.render import tr

        # Older callers may still pass the private revision in argv. Click's
        # generic usage errors can quote rejected arguments verbatim.
        exc = UsageError(
            tr("cli.app.ledger.actividad_asset.create_input_refused", locale=_parse_time_output_language()),
            ctx=getattr(exc, "ctx", None),
        )
    authentication_notices = drain_profile_authentication_notices()
    if as_json:
        from .errors import write_stderr

        boundary = _build_parse_time_refusal(exc)
        write_stderr(
            render_error_json(
                boundary,
                # A parse-time refusal never executes a handler and therefore
                # must not discover profile, sandbox, custody, or storage state
                # merely to decorate its transport envelope.
                active_profile=None,
                command=command,
                notices=authentication_notices,
            ),
        )
    else:
        if authentication_notices:
            from ...application.operator_output.text_transport import notice_lines
            from .errors import write_stderr

            write_stderr("\n".join(notice_lines(authentication_notices)) + "\n")
        render_click_exception_text(exc)
    sys.exit(exit_code)


def _build_parse_time_refusal(exc: BaseException) -> CliRefusedBoundaryError:
    """Build the localised, structured refusal for a JSON-mode parse failure.

    A click-generated argv-parse failure (missing argument, unknown option,
    invalid Choice value, unknown command) is re-keyed to a localised refusal
    that carries the parse failure's structured facts (offending option/param,
    value, and — for a Choice — the accepted-value set) in ``context`` and
    renders in the parse-time-resolved output language. Any other click failure
    keeps its own message verbatim: a callback-raised ``BadParameter`` already
    carries a purpose-built localised message, so re-keying it would discard the
    more specific text.
    """
    from cadrumo_client.commands.errors import CliRefusedBoundaryError

    format_message = getattr(exc, "format_message", None)
    detail = str(format_message()) if callable(format_message) else str(exc)
    localised = _localise_parse_failure(exc, detail, _parse_time_output_language())
    if localised is None:
        return CliRefusedBoundaryError(detail, context=_structured_refusal_context(exc))
    message, context = localised
    return CliRefusedBoundaryError(message, context=context or None)


def _structured_refusal_context(exc: BaseException) -> dict[str, str] | None:
    """Return structured facts a callback refusal attached to itself, if any.

    A callback-raised refusal may carry machine-readable facts for the error
    envelope's ``context`` beyond the click-internal parse patterns re-keyed by
    :func:`_localise_parse_failure`. The ledger ``--period`` refusal attaches the
    accepted span-shaped token set so automation reads the accepted grammar as
    data rather than scraping the rendered range notation. Read defensively so an
    ordinary click failure carrying no such attribute is unaffected.

    The emitted context key is ``accepted_periods`` rather than
    ``accepted_period_tokens``: the error-context scrubber redacts any key
    containing ``token``, so the attribute name is kept off the wire key.
    """
    raw_tokens = getattr(exc, "accepted_period_tokens", None)
    if is_object_tuple(raw_tokens) and raw_tokens:
        tokens = [token for token in raw_tokens if isinstance(token, str)]
        if len(tokens) == len(raw_tokens):
            return {"accepted_periods": ", ".join(tokens)}
    return None


def emit_crash(exc: Exception) -> NoReturn:
    """Emit a failure that escaped dispatch, preferring its own registered code.

    Most failures reaching here are genuine crashes and are wrapped in
    :class:`~cadrumo_client.commands.errors.CliUnexpectedBoundaryError` (INTERNAL, exit 6). A typed
    :class:`~core.errors.hierarchy.CadrumoError` is different: it is an *expected*,
    already-classified refusal that simply had no callback boundary to catch it,
    because it was raised during command resolution rather than inside a command
    body (the lazy command-group loader is the canonical raiser). Flattening it
    would discard its registered category, its instructive message, and its
    remedy, and would report an operator-actionable condition as a program
    defect. Forward it verbatim instead, with its own exit code.
    """
    from cadrumo_client.commands.errors import log_cli_boundary_failure

    from .errors import (
        project_cli_boundary_error,
        write_stderr,
    )

    boundary = project_cli_boundary_error(exc, emit_crash)
    # Types, frames and registered reasons only; the record stays off stderr
    # while the JSON error document is written there.
    log_cli_boundary_failure("cli_terminal", boundary)
    with _requested_output_language():
        payload, code = _render_crash_payload(exc, boundary)
    write_stderr(payload)
    sys.exit(get_error_exit_code(code.category))


def _render_crash_payload(exc: Exception, boundary: CadrumoError) -> tuple[str, ErrorCode]:
    """Render the terminal document for one escaped failure."""
    from .common import (
        cli_policy_refusal_projection,
        current_requested_cli_leaf,
        project_cli_policy_refusal,
    )
    from .errors import boundary_no_recovery_verdict, render_error_payload

    projection = cli_policy_refusal_projection(boundary)
    if projection is None:
        verdict = boundary_no_recovery_verdict(boundary)
        if verdict is not None:
            projection = project_cli_policy_refusal(requested_leaf=None, verdict=verdict)
    code = get_registered_error_code(boundary)
    # Name the failing command on the spine, as the command boundary does.
    # `render_error_payload` is deliberately the single renderer both funnels
    # share "so the two cannot drift on which spine fields an error document
    # carries" -- but sharing a renderer does not stop the CALLERS drifting on
    # what they hand it, and this one passed no `command` at all. Every refusal
    # reaching the process boundary therefore published `"command": null` even
    # when the leaf was known, which is what a preflight refusal raised before
    # the command callback runs always is now.
    #
    # The projection is the source here rather than the active-command context
    # var: that var is set at callback ENTRY, and this funnel exists precisely
    # for failures that never got that far.
    requested_leaf = None if projection is None else projection.requested_leaf
    if requested_leaf is None:
        # No projection, or one carrying no leaf: `ProfileNotFoundError` and the
        # label-ambiguity refusal both reach here that way. The invocation-scoped
        # holder still knows which leaf was requested, where the Click context no
        # longer does.
        requested_leaf = current_requested_cli_leaf()
    boundary_context = getattr(boundary, "context", None)
    boundary_command = boundary_context.get("command") if is_str_keyed_dict(boundary_context) else None
    payload = render_error_payload(
        boundary,
        as_json=_json_requested_for(exc),
        command=(
            requested_leaf.subject_leaf_key
            if requested_leaf is not None
            else boundary_command
            if isinstance(boundary_command, str)
            else None
        ),
        action=None if projection is None else projection.precondition_action,
    )
    return payload, code


def _emit_abort() -> NoReturn:
    """Render the interactive abort the way Typer's standalone main would.

    Reads ``typer.core.HAS_RICH`` live for the same reason
    :func:`render_click_exception_text` does — see its docstring.
    """
    import typer.core as _typer_core

    if _typer_core.HAS_RICH:
        try:
            from typer import rich_utils

            rich_utils.rich_abort_error()
            sys.exit(_ABORTED_EXIT_CODE)
        except Exception as rich_error:  # pragma: no cover - rich unavailable
            from ...core.logging import get_logger

            get_logger(__name__).debug(
                "rich_abort_error failed, falling back to plain abort text: %s: %s",
                type(rich_error).__name__,
                rich_error,
            )
    sys.stderr.write("Aborted.\n")
    sys.exit(_ABORTED_EXIT_CODE)


def run_standalone_with_error_contract(
    dispatch: Callable[[], object],
    *,
    argv: Sequence[str] | None = None,
) -> NoReturn:
    """Run a non-standalone Click dispatch with JSON-aware terminal handling.

    ``dispatch`` must call the underlying ``main`` with
    ``standalone_mode=False`` so every failure propagates here instead of
    being rendered by Typer's text-only standalone handler. Mirrors the
    standalone exit semantics: a normal return exits 0, an explicit
    ``typer.Exit`` (surfaced as the non-standalone integer return) exits
    with its code, ``KeyboardInterrupt`` exits 130.

    ``argv`` is the raw invocation argv slice. It is captured for the duration
    of the dispatch so parse-time handling can read the operator's ``--format``
    and ``--language`` tokens even when the failure carries no command context;
    it defaults to ``sys.argv[1:]`` for a console launch.
    """
    from .common import boundary_requested_leaf_scope

    captured = tuple(argv) if argv is not None else tuple(sys.argv[1:])
    if argv_requests_json(captured):
        from ...core.logging import operator_document_output

        diagnostic_scope = operator_document_output()
    else:
        diagnostic_scope = nullcontext()
    token = _INVOCATION_ARGV.set(captured)
    vendored_click_exception, _vendored_usage, vendored_abort = _vendored_exceptions()
    # Bounds the invocation-scoped requested leaf to THIS dispatch, the same
    # ownership `_INVOCATION_ARGV` already has above. Without the bound, a leaf
    # resolved here would still be readable during the next invocation and could
    # name the wrong command on an unrelated error.
    with boundary_requested_leaf_scope(), diagnostic_scope:
        try:
            result = dispatch()
        except (vendored_click_exception, click.ClickException) as exc:
            _emit_click_exception(exc)
        except (vendored_abort, click.Abort):
            _emit_abort()
        except KeyboardInterrupt:  # pragma: no cover - interactive only
            sys.exit(_KEYBOARD_INTERRUPT_EXIT_CODE)
        except Exception as exc:
            emit_crash(exc)
        finally:
            _INVOCATION_ARGV.reset(token)
    # Non-standalone dispatch RETURNS an explicit Exit's code as an int
    # (typer _main: `except Exit: ... return e.exit_code`); a successful
    # callback chain returns None. Mirror standalone exit semantics.
    sys.exit(result if isinstance(result, int) else 0)


__all__ = ["run_standalone_with_error_contract"]
