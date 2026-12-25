"""Structured error-code registry and CLI rendering helpers.

Centralises Cadrumo's stable CLI error taxonomy. Every
:class:`core.errors.hierarchy.CadrumoError` subclass binds to a predeclared
:class:`ErrorCode` row through :func:`bind_error_code`, so the public
contract stays explicit, reviewable, and grep-stable. Rendering helpers
:func:`render_error_text` and :func:`render_error_json` produce the
human-readable and machine-readable stderr payloads that downstream tools
consume; :func:`build_error_envelope` constructs the underlying
:class:`ErrorEnvelope`.

Secret-looking context keys are classified by
:func:`core.redaction.rules.is_sensitive_redaction_key` and redacted before they
ever reach stderr — see :func:`scrub_error_context`.
Non-secret context values are also passed through
:func:`core.redaction.rules.redact_for_log` so NIF, URL, and bearer-token
shapes share the same rule vocabulary as logs and observability.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from enum import Enum, StrEnum
from pathlib import PurePath
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, cast

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from ..json_contract import Notice, ResolvedPreconditionAction

# Context keys that are internal implementation detail and must not be
# surfaced in user-facing error output (text mode or JSON envelope).
# They remain accessible on the exception's `.context` attribute for
# internal diagnostics and tests.
#
# `flow_id` and `missing` are wizard internals: the wizard flow's
# identifier and the raw tuple of question ids. The operator-facing
# refusal names the missing flags inside its own message body
# (`missing_flags`, also internal once interpolated) instead of leaking
# a raw `('tax-id', 'activity')` tuple as a stray context line.
# Policy verdicts are projected through the typed action channel, not as object-valued context.
INTERNAL_CONTEXT_KEYS: frozenset[str] = frozenset(
    {"prompt_key", "question_id", "flow_id", "missing", "missing_flags", "terminal_precondition_verdict"}
)

ERROR_CONTEXT_LABEL_KEYS: Final[tuple[str, ...]] = (
    "accepted",
    "actual_value",
    "area",
    "candidate",
    "casilla_id",
    "casilla_ids",
    "casillas",
    "cause",
    "count",
    "currency",
    "detail",
    "door",
    "ejercicio",
    "entry_count",
    "expected",
    "export_format",
    "fact",
    "field",
    "fields",
    "filing_period",
    "filing_year",
    "got",
    "key",
    "kind",
    "limit",
    "match_count",
    "modelo",
    "name",
    "operation",
    "path",
    "period",
    "position",
    "profile",
    "provider",
    "reason",
    "remedy",
    "revision",
    "row",
    "schema_version",
    "section",
    "source",
    "state",
    "status",
    "tax_year",
    "terminal_condition",
    "value",
    "year",
)
"""Finite vocabulary translated for human-facing error context labels.

Error contexts themselves remain extensible structured data.  Only this
declared operator-facing label subset is sent through the locale catalogue;
unknown context keys use a humanized fallback without constructing an
unregistered translation key.  The fallback is English-shaped, so a key an
operator reads in a refusal belongs in this vocabulary; the fallback is
reserved for diagnostic identifiers whose label carries no meaning to translate.
"""


class ErrorCategory(StrEnum):
    """Closed catalogue of stable CLI error categories."""

    ERROR = "ERROR"
    REFUSED = "REFUSED"
    AUTH = "AUTH"
    INTEGRITY = "INTEGRITY"
    FAIL = "FAIL"
    INTERNAL = "INTERNAL"
    LOCKED = "LOCKED"


def category_text_prefix(category: ErrorCategory) -> str:
    """Return the sentence-case stderr prefix for ``category``."""
    from ..i18n.render import tr

    return tr(f"errors.prefix.{category.value.lower()}")


class ErrorCode(BaseModel):
    """Stable metadata attached to an :class:`core.errors.hierarchy.CadrumoError` type."""

    model_config = ConfigDict(
        frozen=True,
        strict=True,
        validate_assignment=True,
        extra="forbid",
    )

    code: str
    category: ErrorCategory
    message_key: str
    retryable: bool
    """Whether repeating the IDENTICAL call may succeed with nothing else changed.

    True means time alone, or another party finishing, can make the same
    request work: a held lock, a network failure, a rate limit, a
    compare-and-swap conflict, a login throttle. False means the call cannot
    succeed until something else changes -- a different argument, an operator
    action, a state that only another command can create.

    This is not decoration. A caller of this CLI may be non-interactive,
    and this field is the instruction it acts on, so "retryable" on a
    permanently-failing call is an invitation to loop with no terminating
    condition. The field carried no stated meaning for a long time, and a
    refusal for a profile label already bound to a committed capsule inherited
    ``True`` from a sibling condition that genuinely was a stale-witness
    conflict; the identical restore could never have succeeded.

    "Retryable after the operator fixes something" is FALSE by this definition.
    The automation cannot distinguish it from the transient case, and telling it to
    retry is what produces the loop.
    """
    public_message_from_registry: bool = False
    """Ignore positional diagnostic text when rendering a public envelope."""
    runbook_id: str | None


class ErrorEnvelope(BaseModel):
    """Machine-readable error body nested under the shared envelope spine.

    Rendered as the ``error`` member of the stderr error document. The
    document-level spine (``schema_version``, ``command``, ``status``,
    ``notices``) is added by :func:`render_error_json` so the error
    document and the success :class:`core.json_contract.SchemaEnvelope`
    share one outer shape.
    """

    model_config = ConfigDict(
        frozen=True,
        strict=True,
        validate_assignment=True,
        extra="forbid",
    )

    code: str
    category: str
    message: str
    action: ResolvedPreconditionAction | None = None
    retryable: bool
    runbook_id: str | None
    context: dict[str, str] | None
    trace_id: str | None


def complete_error_envelope_model() -> None:
    """Resolve the canonical action DTO into the envelope model.

    ``ErrorEnvelope`` names ``ResolvedPreconditionAction``, which lives in
    :mod:`cadrumo.core.json_contract`. This module cannot import that at
    definition time: the exception hierarchy binds its codes here while it is
    still being defined, so reaching for ``json_contract`` from module scope
    re-enters a half-built hierarchy.

    ``json_contract`` calls this at the bottom of its own module, once both
    halves exist. :func:`build_error_envelope` calls it too, so a caller that
    never touches ``json_contract`` still gets a complete model; it is
    idempotent and returns immediately when already complete.
    """
    if ErrorEnvelope.__pydantic_complete__:
        return
    from ..json_contract import ResolvedPreconditionAction

    ErrorEnvelope.model_rebuild(
        _types_namespace={"ResolvedPreconditionAction": ResolvedPreconditionAction},
    )


_ERROR_REGISTRY_MUTABLE: dict[str, ErrorCode] = {}
CLASS_CODE_REGISTRY: dict[type[BaseException], ErrorCode] = {}

# Collects CadrumoError subclasses created before the declared-code catalogue
# was loaded. The catalogue spans every layer's declaration module, so loading
# it at import would make any exception import walk all of them; the first
# lookup loads it and drains this set instead.
DEFERRED_BIND: set[type[BaseException]] = set()


def register(code: ErrorCode) -> ErrorCode:
    """Register ``code`` in the global catalogue.

    Args:
        code: The :class:`ErrorCode` record to add.

    Returns:
        The same :class:`ErrorCode` object for fluent use at declaration
        sites.

    Raises:
        InternalInvariantError: If a duplicate code identifier is encountered.
    """
    existing = _ERROR_REGISTRY_MUTABLE.get(code.code)
    if existing is not None:
        from .hierarchy import InternalInvariantError

        raise InternalInvariantError(f"duplicate ErrorCode registration for {code.code!r}")
    _ERROR_REGISTRY_MUTABLE[code.code] = code
    return code


def _build_declared_code_map(rows: tuple[tuple[str, ErrorCode], ...]) -> Mapping[str, ErrorCode]:
    """Register raw declarations while refusing duplicate class ownership."""
    declared: dict[str, ErrorCode] = {}
    for qualname, code in rows:
        if qualname in declared:
            from .hierarchy import InternalInvariantError

            raise InternalInvariantError(f"duplicate ErrorCode declaration for {qualname!r}")
        declared[qualname] = register(code)
    return MappingProxyType(declared)


_declared_code_map: Mapping[str, ErrorCode] | None = None


def declared_error_codes_by_qualname() -> Mapping[str, ErrorCode]:
    """Return the declared-code catalogue, loading and registering it on first use."""
    global _declared_code_map
    if _declared_code_map is None:
        from .registry.declared_codes import ALL_DECLARED_ERROR_CODES

        _declared_code_map = _build_declared_code_map(ALL_DECLARED_ERROR_CODES)
    return _declared_code_map


def get_registered_error_code_by_code(code: str) -> ErrorCode:
    """Resolve one stable code through the sole declared ErrorCode authority."""
    declared = declared_error_codes_by_qualname()
    matches = tuple(error_code for error_code in declared.values() if error_code.code == code)
    if len(matches) != 1:
        from .hierarchy import InternalInvariantError

        raise InternalInvariantError(f"error code {code!r} is not uniquely registered (found {len(matches)})")
    return matches[0]


RETIRED_ERROR_CODE_SUCCESSORS: Final[Mapping[str, str]] = MappingProxyType(
    {
        # A blocked IVA wallet became a refusal with no effect rather than a failure.
        "ERROR_MODELO_IVA_WALLET_RECONCILIATION_BLOCKED": "REFUSED_MODELO_IVA_WALLET_RECONCILIATION_BLOCKED",
        # An amendment of a baseline AEAT never attested became a refusal whose door is the import.
        "ERROR_MODELO_AMENDMENT_EVIDENCE_MISSING": "REFUSED_MODELO_AMENDMENT_EVIDENCE_MISSING",
        # A calculation missing an input the operator supplies became a refusal whose door is that input.
        "ERROR_MODELO_WORK_INPUT_REQUIRED": "REFUSED_MODELO_WORK_INPUT_REQUIRED",
        # The interim refusal of a savings return ended when the export placed its detail records;
        # a record settled under it reads as an export the product did not support.
        "REFUSED_MODELO_EXPORT_SAVINGS_DETAIL_RECORDS_UNWRITABLE": "REFUSED_MODELO_EXPORT_UNSUPPORTED",
        # An export refused for the filer's unstated identity became the readiness refusal naming each fact.
        "REFUSED_MODELO_EXPORT_PRODUCER_FACTS": "REFUSED_MODELO_PROFILE_READINESS",
        # The review package became the export archive under the same refusals.
        "ERROR_MODELO_REVIEW_PACKAGE": "ERROR_MODELO_EXPORT_ARCHIVE",
        "REFUSED_MODELO_REVIEW_PACKAGE_REVISION_STATE": "REFUSED_MODELO_EXPORT_ARCHIVE_REVISION_STATE",
        # The export archive has no checksum manifest to verify; a recorded integrity
        # refusal of a former review package reads as an export-archive failure.
        "REFUSED_MODELO_REVIEW_PACKAGE_INTEGRITY": "ERROR_MODELO_EXPORT_ARCHIVE",
        # The evidence bundle export, the review package's counter-signing and feedback
        # round trip, and its recipient encryption and registry were removed for the
        # export archive; a record settled under any of them reads as an export-archive failure.
        "REFUSED_EVIDENCE_BUNDLE_VERIFICATION": "ERROR_MODELO_EXPORT_ARCHIVE",
        "ERROR_MODELO_REVIEW_PACKAGE_COUNTER_SIGNING": "ERROR_MODELO_EXPORT_ARCHIVE",
        "ERROR_MODELO_REVIEW_PACKAGE_FEEDBACK": "ERROR_MODELO_EXPORT_ARCHIVE",
        "REFUSED_MODELO_REVIEW_PACKAGE_FEEDBACK_COUNTERSIGN_INVALID": "ERROR_MODELO_EXPORT_ARCHIVE",
        "ERROR_MODELO_RECIPIENT_ENCRYPTION": "ERROR_MODELO_EXPORT_ARCHIVE",
        "ERROR_MODELO_RECIPIENT_FINGERPRINT_REGISTRY": "ERROR_MODELO_EXPORT_ARCHIVE",
        "ERROR_MODELO_RECIPIENT_REPLAY_GUARD": "ERROR_MODELO_EXPORT_ARCHIVE",
        "REFUSED_MODELO_RECIPIENT_ALREADY_REGISTERED": "ERROR_MODELO_EXPORT_ARCHIVE",
        "REFUSED_MODELO_RECIPIENT_DECRYPTION": "ERROR_MODELO_EXPORT_ARCHIVE",
        "REFUSED_MODELO_RECIPIENT_NOT_REGISTERED": "ERROR_MODELO_EXPORT_ARCHIVE",
        "REFUSED_MODELO_RECIPIENT_PACKAGE_EXPIRED": "ERROR_MODELO_EXPORT_ARCHIVE",
        "REFUSED_MODELO_RECIPIENT_PACKAGE_REPLAYED": "ERROR_MODELO_EXPORT_ARCHIVE",
        # The evidence bundle reads (`audit view`, `audit check`) were removed with the
        # bundle service: a missing bundle reads as the export-archive failure its export
        # already settles under, and a bundle store failure reads as a storage failure.
        "REFUSED_EVIDENCE_BUNDLE_NOT_FOUND": "ERROR_MODELO_EXPORT_ARCHIVE",
        "FAIL_EVIDENCE_BUNDLE_PERSISTENCE": "FAIL_STORAGE_PERSISTENCE",
        # The review package's signing key became the profile signing key.
        "ERROR_MODELO_REVIEW_PACKAGE_SIGNING": "ERROR_PROFILE_SIGNING_KEY",
        # A year outside the declared filing years is answered from the nearest edition; the one
        # year refusal left is a modelo's declared inception, which reads as no revision for the period.
        "ERROR_CALCULATIONS_REGISTRY_FILING_YEAR_OUTSIDE_SUPPORT_ENVELOPE": (
            "ERROR_CALCULATIONS_REGISTRY_NO_REVISION_FOR_PERIOD"
        ),
        # Off-host evidence reads no longer ask a person's consent: the agent operates them through the MCP.
        # A read refused for want of consent reads as the one off-host refusal left, the installation's bar,
        # and a consent offered for a local classification lane reads as a refused job request.
        "REFUSED_LLM_CONSENT": "REFUSED_LLM_OFF_HOST_BARRED",
        "REFUSED_LEDGER_OFF_HOST_CONSENT_REQUIRED": "REFUSED_LLM_OFF_HOST_BARRED",
        "REFUSED_LEDGER_CLASSIFICATION_JOB_CONSENT_NOT_NEEDED": "REFUSED_LEDGER_CLASSIFICATION_JOB_STATE",
        # The figures of an AEAT notification PDF are no longer read; a code the reading could have
        # settled under reads as content from the AEAT that could not be read.
        "FAIL_NOTIFICACION_PARSE": "FAIL_SEDE_PARSE",
        "FAIL_SANCION_PARSE": "FAIL_SEDE_PARSE",
        "FAIL_SANCION_ARITHMETIC": "FAIL_SEDE_PARSE",
        # The corpus bundle manifest had no production caller and was removed; a code it could have
        # settled under reads as the corpus integrity failure left.
        "INTEGRITY_STORAGE_CORPUS_MANIFEST": "INTEGRITY_CORPUS_ANCHOR_RESOLUTION",
        "INTEGRITY_STORAGE_CORPUS_MANIFEST_TAMPER": "INTEGRITY_CORPUS_ANCHOR_RESOLUTION",
        "INTEGRITY_STORAGE_CORPUS_BUNDLE": "INTEGRITY_CORPUS_ANCHOR_RESOLUTION",
        "INTEGRITY_MANIFEST_PAYLOAD_VALIDATION": "INTEGRITY_CORPUS_ANCHOR_RESOLUTION",
        "INTEGRITY_MALFORMED_MANIFEST_PAYLOAD": "INTEGRITY_CORPUS_ANCHOR_RESOLUTION",
        "INTEGRITY_UNSUPPORTED_MANIFEST_VERSION": "INTEGRITY_CORPUS_ANCHOR_RESOLUTION",
        "INTEGRITY_TAMPERED_MANIFEST_PAYLOAD": "INTEGRITY_CORPUS_ANCHOR_RESOLUTION",
    }
)
"""Every code no longer declared that a persisted record can still hold, with the code it now reads as.

Operation journals, receipts and refusal evidence keep the code they were
settled under for as long as the record lives. Retiring a code therefore
names its successor here, so that history still reads as settled.
"""


def current_error_code(code: str) -> str:
    """The code a persisted record's ``code`` reads as today: itself, or a retired code's successor."""
    return RETIRED_ERROR_CODE_SUCCESSORS.get(code, code)


def flush_deferred_binds() -> None:
    """Bind every class created before the declared-code catalogue loaded.

    Loads the catalogue first; a class still unbound afterwards has no
    declaration and stays pending for its caller to refuse.
    """
    declared = declared_error_codes_by_qualname()
    if not DEFERRED_BIND:
        return
    still_pending: set[type[BaseException]] = set()
    for error_type in list(DEFERRED_BIND):
        code = declared.get(_qualname(error_type))
        if code is not None:
            CLASS_CODE_REGISTRY[error_type] = code
            type.__setattr__(error_type, "code", code)
        else:
            still_pending.add(error_type)
    DEFERRED_BIND.clear()
    DEFERRED_BIND.update(still_pending)


def bind_error_code(error_type: type[BaseException]) -> ErrorCode | None:
    """Bind a stable :class:`ErrorCode` to ``error_type``.

    Called from ``CadrumoError.__init_subclass__`` at class-creation
    time. Until the declared-code catalogue has been loaded, including while
    it is loading, the class is added to :data:`DEFERRED_BIND` and bound on
    first use via :func:`get_registered_error_code`; once it is loaded, an
    undeclared class is refused at creation.

    Args:
        error_type: Error class being declared.

    Returns:
        The registered :class:`ErrorCode` for ``error_type``.

    Raises:
        InternalInvariantError: When the mapping is available but contains no entry
            for this class.
    """
    bound = CLASS_CODE_REGISTRY.get(error_type)
    if bound is not None:
        return bound
    declared = _declared_code_map
    if declared is None:
        DEFERRED_BIND.add(error_type)
        return None
    qualname = _qualname(error_type)
    code = declared.get(qualname)
    if not isinstance(code, ErrorCode):
        from .hierarchy import InternalInvariantError

        raise InternalInvariantError(
            f"CadrumoError subclass {qualname} is missing a declared ErrorCode "
            f"registry entry. If this class was just added, declare it in the "
            f"error-code registry alongside the class. If you encountered this "
            f"during a test run, the class may have been added by a concurrent "
            f"process mid-flight: run `git status` and rerun once the working "
            f"tree settles.",
        )
    CLASS_CODE_REGISTRY[error_type] = code
    type.__setattr__(error_type, "code", code)
    return code


def get_registered_error_code(error: BaseException | type[BaseException]) -> ErrorCode:
    """Return the registered :class:`ErrorCode` for ``error``.

    Loads the declared-code catalogue and drains the deferred binds before
    the lookup, so classes created before the catalogue loaded are bound
    here on first use.
    """
    flush_deferred_binds()
    from .hierarchy import RecordedRegisteredError

    if isinstance(error, RecordedRegisteredError):
        return get_registered_error_code_by_code(error.recorded_code)
    error_type = error if isinstance(error, type) else type(error)
    code = CLASS_CODE_REGISTRY.get(error_type)
    if code is None:
        resolved = bind_error_code(error_type)
        # The catalogue is loaded by now, so None means it is still loading:
        # a lookup from inside a declaration module has nothing to return.
        if resolved is None:
            from .hierarchy import InternalInvariantError

            raise InternalInvariantError(
                f"CadrumoError subclass {_qualname(error_type)} has no registered ErrorCode "
                f"even after deferred-bind drain; ensure it is declared in the error-code registry.",
            )
        code = resolved
    return code


def scrub_error_context(context: Mapping[str, object] | None) -> dict[str, str] | None:
    """Redact secret-looking keys and strip internal keys from ``context``.

    Keys classified by :func:`is_sensitive_redaction_key` are replaced with
    ``"<redacted>"``. Keys in :data:`INTERNAL_CONTEXT_KEYS` are dropped
    entirely — they are implementation detail (e.g. widget prompt identifiers)
    and must not appear in operator-facing output.
    """
    if not (context is not None and context):
        return None
    from ..redaction.rules import is_sensitive_redaction_key, redact_for_log

    scrubbed: dict[str, str] = {}
    for key, value in sorted(context.items()):
        if key in INTERNAL_CONTEXT_KEYS:
            continue
        if is_sensitive_redaction_key(key):
            scrubbed[key] = "<redacted>"
        else:
            scrubbed[key] = redact_for_log(_stringify_context_value(value))
    return scrubbed or None


def public_error_context(error: BaseException) -> dict[str, str] | None:
    """Return the scrubbed context the error envelope would emit for ``error``.

    The same merge of ``context`` and public attributes, and the same
    redaction, as :func:`build_error_envelope`, so a process that records the
    context for another process to render discloses nothing the envelope would
    not have disclosed itself. Keys the error's class declares process-local
    are left out as well: the envelope may show them, the record never does.
    """
    merged = _merge_error_context(error, None)
    local = frozenset[str](getattr(type(error), "process_local_context_keys", ()))
    if merged is not None and local:
        merged = {key: value for key, value in merged.items() if key not in local} or None
    return scrub_error_context(merged)


def build_error_envelope(
    error: BaseException,
    *,
    action: ResolvedPreconditionAction | None = None,
    context: Mapping[str, object] | None = None,
    trace_id: str | None = None,
) -> ErrorEnvelope:
    """Build the deterministic JSON stderr envelope for ``error``.

    Returns:
        A frozen :class:`ErrorEnvelope` suitable for serialisation to
        the machine-readable stderr payload.
    """
    complete_error_envelope_model()
    code = get_registered_error_code(error)
    merged_context = _merge_error_context(error, context)
    if code.category is ErrorCategory.INTERNAL:
        diagnostic_context = _internal_root_cause_context(error)
        if diagnostic_context:
            merged_context = {**diagnostic_context, **(merged_context or {})}
            trace_id = trace_id or diagnostic_context.get("trace_id")
    return ErrorEnvelope(
        code=code.code,
        category=code.category.value,
        message=resolve_error_message(error, code),
        action=action,
        retryable=code.retryable,
        runbook_id=code.runbook_id,
        context=scrub_error_context(merged_context),
        trace_id=trace_id,
    )


def _internal_root_cause_context(error: BaseException) -> dict[str, str]:
    """Name an internal failure's root cause, never its message, for the operator.

    An internal failure's public message is deliberately generic, so without
    this the operator learns nothing about where or why it happened. The
    summary shares its correlation id with the boundary's log record.
    """
    try:
        from .failure_report import root_cause_context

        return root_cause_context(error)
    except Exception:
        return {}


def render_error_text(
    error: BaseException,
    *,
    context: Mapping[str, object] | None = None,
) -> str:
    """Render the human-readable stderr payload for ``error``."""
    code = get_registered_error_code(error)
    prefix = category_text_prefix(code.category)
    message = resolve_error_message(error, code)
    first_line = f"{prefix} {message}"
    lines = [first_line]
    merged_context = _merge_error_context(error, context)
    if code.category is ErrorCategory.INTERNAL:
        merged_context = {**_internal_root_cause_context(error), **(merged_context or {})}
    scrubbed_context = scrub_error_context(merged_context)
    if scrubbed_context is not None and scrubbed_context:
        for key, value in scrubbed_context.items():
            lines.append(f"  {_text_context_label(key)}: {_text_context_value(key, value)}")
    return "\n".join(lines) + "\n"


def _text_context_label(key: str) -> str:
    """Localize common human-facing context labels without changing JSON keys."""
    if key not in ERROR_CONTEXT_LABEL_KEYS:
        return key.replace("_", " ").capitalize()
    from ..i18n.render import tr

    return tr(f"errors.context_labels.{key}")


def _text_context_value(key: str, value: str) -> str:
    """Localize stable storage tokens in text mode without changing JSON values."""
    if key == "area":
        from ..i18n.render import tr

        return tr(f"cli.config.storage.values.area.{value}")
    return value


def render_error_json(
    error: BaseException,
    *,
    action: ResolvedPreconditionAction | None = None,
    context: Mapping[str, object] | None = None,
    trace_id: str | None = None,
    active_profile: str | None = None,
    command: str | None = None,
    notices: Sequence[Notice] = (),
) -> str:
    """Serialize ``error`` to a deterministic single-line JSON document.

    The document carries the shared envelope spine (``schema_version``,
    ``command``, ``active_profile``, ``status``, ``notices``) so it is
    shape-compatible with the success
    :class:`core.json_contract.SchemaEnvelope`. The error detail is nested
    under ``error``. ``command`` is the dotted identifier of the command that
    failed (byte-identical to the ``command=`` its success envelope would
    emit), resolved by the CLI boundary from the live click context and passed
    here; it is ``None`` only when no command has resolved yet — an argv parse
    failure before dispatch, or a direct render without a command. The ``core``
    layer never touches the click context, so the CLI boundary resolves the
    identifier and passes it. ``active_profile`` is the human label of the
    active taxpayer profile (the identity anchor), ``None`` for a
    non-profile-bound failure or when the CLI error boundary cannot resolve it;
    the ``core`` layer never scans profile manifests, so the CLI boundary
    resolves the label and passes it here. ``notices`` carries the same typed
    diagnostics the success envelope's ``notices`` channel does — the
    sandbox-active indicator above all, so a failure inside a discardable
    sandbox bucket is distinguishable from the same failure against the
    operator's real profile. ``core`` never resolves them for the same reason it
    never resolves ``active_profile``: it may not scan buckets. ``status`` stays
    :attr:`EnvelopeStatus.ERROR` regardless of notice severity — this document
    reports a failure, and no notice can soften that. The
    :data:`core.json_contract.ENVELOPE_SCHEMA_VERSION` import is function-local
    to avoid the ``json_contract`` <-> ``errors`` import cycle
    (``json_contract`` imports :class:`CadrumoError`).
    """
    from ..json_contract import ENVELOPE_SCHEMA_VERSION, EnvelopeStatus
    from ..output_rendering import jsonable_output_payload

    envelope = build_error_envelope(error, action=action, context=context, trace_id=trace_id)
    document = {
        "schema_version": ENVELOPE_SCHEMA_VERSION,
        "command": command,
        "active_profile": active_profile,
        "status": EnvelopeStatus.ERROR.value,
        "error": envelope.model_dump(mode="json"),
        "notices": [jsonable_output_payload(notice) for notice in notices],
    }
    return json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"


def get_error_exit_code(category: ErrorCategory) -> int:
    """Return the canonical process exit code for ``category``.

    The exit-code family is the operator's coarse outcome signal:

    * ``ERROR`` -> 1: an expected, operator-actionable failure or refusal of
      a *domain outcome*. A modelo verification that resolves not-granted —
      whether ``BLOCKED`` (a blocking-rule finding) or ``INCOMPLETE``
      (missing required casillas) — exits 1: both are expected verification
      verdicts, surfaced through ``typer.Exit(code=1)`` in the verify
      handler, never as an ``INTERNAL`` crash.
    * ``REFUSED`` -> 2, ``AUTH`` -> 3, ``INTEGRITY`` -> 4, ``FAIL`` -> 5,
      ``LOCKED`` -> 7: the remaining expected, registered refusal classes.
    * ``INTERNAL`` -> 6 is reserved exclusively for an *unexpected internal
      crash* (the ``INTERNAL_*`` registry codes:
      ``INTERNAL_CLI_UNEXPECTED_BOUNDARY``, ``INTERNAL_WORKFLOW_UNHANDLED``,
      etc.). An expected domain outcome MUST NOT map to ``INTERNAL`` — a
      not-granted verification verdict is a result the operator must act on,
      not a program defect, so it never exits 6.
    """
    return {
        ErrorCategory.ERROR: 1,
        ErrorCategory.REFUSED: 2,
        ErrorCategory.AUTH: 3,
        ErrorCategory.INTEGRITY: 4,
        ErrorCategory.FAIL: 5,
        ErrorCategory.INTERNAL: 6,
        ErrorCategory.LOCKED: 7,
    }[category]


def resolve_error_message(error: BaseException, code: ErrorCode | None = None, *, locale: str | None = None) -> str:
    """Resolve the user-facing message for ``error``.

    ``translated_message`` is a translation key (e.g.
    ``"profile.errors.not_configured"``) by convention; it is rendered
    through the i18n backend, which falls back to the key itself when
    no matching translation exists.
    """
    resolved_code = code or get_registered_error_code(error)
    from ..i18n.render import tr

    interpolation = _coerce_interpolation_kwargs(getattr(error, "context", None))
    if resolved_code.public_message_from_registry or ".canonical_" in resolved_code.message_key:
        return tr(resolved_code.message_key, locale=locale, **interpolation)
    translated_message = getattr(error, "translated_message", None)
    if isinstance(translated_message, str) and translated_message:
        return tr(translated_message, locale=locale, **interpolation)
    if error.args and isinstance(error.args[0], str) and error.args[0]:
        return error.args[0]
    return tr(resolved_code.message_key, locale=locale, **interpolation)


def _coerce_interpolation_kwargs(
    context: Mapping[str, object] | None,
) -> dict[str, object]:
    """Reduce a structured error context to safe kwargs for `tr(...)`.

    Preserves keys that are valid Python identifiers; drops anything
    else so a free-form context entry can never break the
    interpolation contract. Values are passed through unchanged so
    `{value}` placeholders see the same Decimal / int / str the
    error site recorded.
    """
    if context is None:
        return {}
    safe: dict[str, object] = {}
    for key, value in context.items():
        if key.isidentifier():
            safe[key] = value
    return safe


def _qualname(error_type: type[BaseException]) -> str:
    return f"{error_type.__module__}.{error_type.__name__}"


def _merge_error_context(
    error: BaseException,
    context: Mapping[str, object] | None,
) -> dict[str, object] | None:
    merged: dict[str, object] = {}
    error_context = getattr(error, "context", None)
    if isinstance(error_context, Mapping):
        for key, value in cast("Mapping[object, object]", error_context).items():
            if isinstance(key, str):
                merged[key] = value
    attributes: Mapping[str, object] = vars(error)
    for key, value in attributes.items():
        if key.startswith("_") or key in {"code", "context", "translated_message", "suggestion", "original_exception"}:
            continue
        if value is None or (isinstance(value, (str, tuple, list, set, frozenset, dict)) and not value):
            continue
        if not _renders_verbatim(cast("object", value)):
            # An unset or empty attribute says nothing to the operator, and a typed object
            # would reach them as a bare type-name placeholder; the error's own
            # context mapping carries whatever words it means them to read.
            continue
        merged[key] = value
    if context is not None and context:
        merged.update(context)
    return merged or None


def _renders_verbatim(value: object) -> bool:
    """Report whether ``value`` stringifies to its content rather than a type-name placeholder."""
    if _stringify_scalar_context_value(value) is not None:
        return True
    if isinstance(value, (list, tuple, frozenset, set)):
        return all(_renders_verbatim(item) for item in cast("Iterable[object]", value))
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        return all(_renders_verbatim(key) and _renders_verbatim(item) for key, item in mapping.items())
    return False


def _stringify_context_value(value: object) -> str:
    """Render one error-context value as an operator-safe string.

    This is the single defensive funnel for the CLI error boundary. An
    :class:`core.errors.hierarchy.CadrumoError` subclass can — accidentally or
    by design — carry a non-primitive object in its ``context`` mapping
    or as a public instance attribute (which
    :func:`_merge_error_context` folds into the context via
    ``vars(error)``). A bare ``str(value)`` on such an object emits a
    raw Python repr — ``datetime.datetime(...)`` constructor calls,
    ``<Enum.X: 'X'>`` reprs, nested pydantic/tuple structures — straight
    at a non-technical operator. That is an error-boundary
    serialization leak.

    Only primitives, the time types (rendered ISO-8601),
    :class:`enum.Enum` (rendered as ``.value``), and flat collections of
    those are stringified verbatim. Any other object is replaced with a
    stable ``<type-name>`` placeholder so the operator never sees a raw
    object dump regardless of which error class produced the context.
    """
    scalar = _stringify_scalar_context_value(value)
    if scalar is not None:
        return scalar
    collection = _stringify_collection_context_value(value)
    if collection is not None:
        return collection
    return f"<{type(value).__name__}>"


def _stringify_scalar_context_value(value: object) -> str | None:
    """Render one supported non-collection context value, if applicable."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, str)):
        return str(value)
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, PurePath):
        return str(value)
    return None


def _stringify_collection_context_value(value: object) -> str | None:
    """Render one supported collection, preserving its native iteration order."""
    if isinstance(value, (list, tuple, frozenset, set)):
        return ", ".join(_stringify_context_value(item) for item in cast("Iterable[object]", value))
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        return ", ".join(
            f"{_stringify_context_value(key)}={_stringify_context_value(item)}" for key, item in mapping.items()
        )
    return None


def _install_binder() -> None:
    # Imported here, after every binding name exists: the hierarchy may be
    # mid-import itself when it first reaches this module.
    from .hierarchy import install_error_code_binder

    install_error_code_binder(bind_error_code)


_install_binder()


__all__ = [
    "ERROR_CONTEXT_LABEL_KEYS",
    "RETIRED_ERROR_CODE_SUCCESSORS",
    "ErrorCategory",
    "ErrorCode",
    "ErrorEnvelope",
    "bind_error_code",
    "build_error_envelope",
    "current_error_code",
    "get_error_exit_code",
    "get_registered_error_code",
    "get_registered_error_code_by_code",
    "public_error_context",
    "register",
    "render_error_json",
    "render_error_text",
    "resolve_error_message",
    "scrub_error_context",
]
