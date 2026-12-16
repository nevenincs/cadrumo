"""Shared support surface for the :class:`ClaveMovilAuthProvider`.

The helpers here keep the live Cl@ve Movil page driver small: they build the
:class:`RemoteStateGuardPolicy` used for allowed browser actions, classify the
configured DNI/NIE identity, redact diagnostic URL fields, and attach the
closed :class:`ClaveMovilFailureMode` taxonomy to provider errors.
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Final, override
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import SecretStr

from .....application.auth.operator_probe_ports import (
    ClaveIdentityFailure,
    ClaveIdentityObservation,
    ClaveIdentityProbePort,
    ClaveIdentityProbeResult,
)
from .....application.live.errors import LiveIvaAcquisitionFailureMode
from .....core.errors.error_codes import resolve_error_message
from .....core.errors.hierarchy import AuthError
from .....core.hashing import sha256_hex
from .....core.identity.documents import IdentityDocument, IdentityError
from .....core.logging import get_logger
from .....core.operator_progress import OPERATOR_DISPLAY_CODE_PATTERN, OperatorProgress, emit_operator_progress
from .....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from .....domain.calculations.registry.remote_state_guard import RemoteStateGuardPolicy
from .....domain.calculations.registry.schema_base import EvidenceTier
from .....domain.calculations.registry.tax_id_runtime import validate_runtime_identity
from .errors import AuthConfigurationError

if TYPE_CHECKING:
    from .....core.config import Settings

log = get_logger(__name__)

DIAGNOSTIC_CAPTURE_TIMEOUT_SECONDS: Final[float] = 5.0


def mint_diagnostic_id(captured_at: datetime) -> str:
    """Return a collision-resistant, operator-safe Cl@ve diagnostic identifier."""
    return f"{captured_at:%Y%m%dT%H%M%S}.{captured_at.microsecond:06d}Z-{uuid4().hex}"


def auth_browser_action_policy(settings: Settings) -> RemoteStateGuardPolicy:
    """Build the remote-state guard policy for Cl@ve Movil browser actions.

    The page-flow mixin uses the returned :class:`RemoteStateGuardPolicy`
    before continuing through AEAT's own-name representation gate.
    """
    external = settings.external_constants()
    return RemoteStateGuardPolicy(
        id="aeat-clave-movil-auth-browser-actions",
        evidence_tier=EvidenceTier.OFFICIAL_SOURCE_GUIDANCE,
        classification="authenticated_read_surface",
        allowed_hosts=(
            urlsplit(external.aeat.domains.sede).netloc,
            urlsplit(external.aeat.domains.www6).netloc,
            urlsplit(external.aeat.domains.www12).netloc,
        ),
        # Widen to any subdomain under the AEAT apex so a ``www{n}`` load-balancer
        # dispatch (auth choreography landing on a sibling host beyond the
        # enumerated www6/www12) is tolerated, not refused; the closed
        # action-pattern set stays the sole action gate.
        allowed_host_suffixes=(external.aeat.domains.host_suffix,),
        allowed_browser_action_patterns=external.aeat.live_safety.auth_browser_action_patterns,
        synthetic_data_allowed=False,
        requires_authentication=True,
        requires_aeat_authorization=True,
    )


class ClaveMovilConfigurationError(AuthConfigurationError):
    """Configuration fault for the :class:`ClaveMovilAuthProvider`.

    Raised before or during form driving when required local Cl@ve Movil
    settings, such as DNI/NIE identity or non-QR contrast fields, are missing
    or malformed. It subclasses :class:`AuthConfigurationError` so callers can
    treat it as a local configuration error rather than a live AEAT timeout.
    """

    @property
    def live_iva_failure_mode(self) -> LiveIvaAcquisitionFailureMode:
        """Expose the application-level mode at the outbound boundary."""
        return LiveIvaAcquisitionFailureMode.WRONG_IDENTITY


class ClaveMovilApprovalTimeoutError(AuthError):
    """Live Cl@ve Movil timeout carrying provider failure diagnostics.

    :class:`ClaveMovilAuthProvider` and its page-flow mixin raise this
    :class:`AuthError` when AEAT browser state never reaches the expected
    selector, wait state, or post-auth landing page. ``failure_mode`` is stored
    both on the exception and in ``context`` as a :class:`ClaveMovilFailureMode`
    value; timeout contexts may also include a diagnostic id and operator phone
    state reporting options.
    """

    def __init__(
        self,
        message: str | None = None,
        *,
        failure_mode: ClaveMovilFailureMode | str | None = None,
        context: dict[str, object] | None = None,
        translated_message: str | None = None,
    ) -> None:
        """Initialize the timeout with its safe provider failure context."""
        enriched_context = dict(context) if context is not None else {}
        if failure_mode is not None:
            failure_mode_value = (
                failure_mode.value if isinstance(failure_mode, ClaveMovilFailureMode) else str(failure_mode)
            )
            enriched_context["failure_mode"] = failure_mode_value
            self.failure_mode: str | None = failure_mode_value
        else:
            self.failure_mode = None
        super().__init__(
            message,
            context=enriched_context or None,
            translated_message=translated_message,
        )

    @property
    def live_iva_failure_mode(self) -> LiveIvaAcquisitionFailureMode:
        """Translate the provider taxonomy into the live application contract."""
        context = self.context if isinstance(self.context, dict) else {}
        phone_state = str(context.get("phone_state") or "")
        auth_mode = str(context.get("auth_mode") or "")
        if phone_state == "app_did_not_prompt":
            return LiveIvaAcquisitionFailureMode.NO_CLAVE_PROMPT
        if self.failure_mode == ClaveMovilFailureMode.PENDING_PETITION_BLOCKED.value:
            return LiveIvaAcquisitionFailureMode.PENDING_CLAVE_REQUEST
        if self.failure_mode == ClaveMovilFailureMode.INITIAL_NAVIGATION_TIMEOUT.value:
            return LiveIvaAcquisitionFailureMode.LIVE_NAVIGATION_FAILED
        if self.failure_mode in {
            ClaveMovilFailureMode.AUTH_COMPLETION_TIMEOUT.value,
            ClaveMovilFailureMode.APPROVAL_TIMEOUT.value,
        }:
            return LiveIvaAcquisitionFailureMode.OPERATOR_TIMEOUT
        if auth_mode == "qr":
            return LiveIvaAcquisitionFailureMode.QR_REQUIRED
        if self.failure_mode == ClaveMovilFailureMode.PUSH_WAIT_STATE_NOT_REACHED.value:
            return LiveIvaAcquisitionFailureMode.DOM_DRIFT
        return LiveIvaAcquisitionFailureMode.UNKNOWN


class ClaveMovilApprovalNotReceivedError(ClaveMovilApprovalTimeoutError):
    """The operator's Cl@ve Movil approval did not arrive within the approval window.

    Raised only after AEAT showed the push waiting state and the operator was
    given the verification code. Every page the driver must observe was
    reached; the operator simply did not confirm the request on the phone in
    time. That is an expected operator outcome, so its registered error code is
    a refusal rather than an authentication fault: the operation settles as a
    refusal the operator can act on (approve faster or start again), not as a
    failed operation with a traceback. It stays a
    :class:`ClaveMovilApprovalTimeoutError` so callers that handle the timeout
    family and its live failure-mode translation are unchanged.
    """


class ClaveMovilFailureMode(StrEnum):
    """Closed failure taxonomy for :class:`ClaveMovilApprovalTimeoutError`."""

    INITIAL_NAVIGATION_TIMEOUT = "initial_navigation_timeout"
    PENDING_PETITION_BLOCKED = "pending_petition_blocked"
    PUSH_WAIT_STATE_NOT_REACHED = "push_wait_state_not_reached"
    AUTH_COMPLETION_TIMEOUT = "auth_completion_timeout"
    APPROVAL_TIMEOUT = "approval_timeout"


#: The Cl@ve kind name this flow reports for each document the domain
#: recognises. A document absent from this mapping is refused, which is how the
#: exclusion becomes a stated decision rather than a gap in a regex.
_CLAVE_KIND_BY_DOCUMENT: Final[dict[IdentityDocument, str]] = {
    IdentityDocument.NIF: "DNI",
    IdentityDocument.NIE: "NIE",
}
_HTML_TAG_RE: Final[re.Pattern[str]] = re.compile(r"<[^>]+>")
_VERIFICATION_CODE_TEXT_RE: Final[re.Pattern[str]] = re.compile(
    r"c[oó]digo\s+de\s+verificaci[oó]n\s+(?P<code>[A-Z0-9]{3,8})",
    re.IGNORECASE,
)


def classify_identity(raw: str, *, authority: GovernedFactSource) -> str:
    """Return the configured Cl@ve identity kind as ``DNI`` or ``NIE``.

    Classification is the domain's, through
    :func:`~cadrumo.domain.calculations.registry.tax_id_runtime.validate_runtime_identity`,
    which settles the shape and the
    checksum together. This function only maps the resulting document to the
    name Cl@ve uses and refuses what the flow does not serve: a CIF-style
    organization identifier is intentionally rejected, because Cl@ve Movil
    authenticates a natural person.

    It used to carry its own two regexes for the shape and call the checksum
    separately, and the copy was incomplete: it had no branch for a ``K``/``L``/
    ``M`` NIF, the number a natural person holds when they have no DNI or NIE.
    A checksum-valid identifier was refused with a message telling its holder it
    was not valid -- not a policy, since nothing stated it, but a gap in a
    hand-written pattern. Reading the kind from the domain removes the gap and
    the copy in the same move.

    If AEAT is found to bar a prefixed NIF from Cl@ve Movil specifically, the
    exclusion belongs in :data:`_CLAVE_KIND_BY_DOCUMENT` as a decision someone
    made, with the evidence beside it.

    ``raw`` is operator-entered configuration text, so a mistyped identifier is
    refused here rather than surfacing later as an opaque rejection from the
    live AEAT portal.
    """
    value = (raw or "").strip().upper()
    try:
        document = validate_runtime_identity(value, authority=authority)
    except IdentityError as exc:
        raise ClaveMovilConfigurationError(
            translated_message="errors.auth.clave_movil_identity_checksum",
            context={"detail": resolve_error_message(exc)},
        ) from exc
    kind = _CLAVE_KIND_BY_DOCUMENT.get(document)
    if kind is None:
        raise ClaveMovilConfigurationError(
            f"The value you entered is a {document.value}, and Cl@ve Movil "
            "authenticates a natural person. Configure the DNI or NIE of the "
            "person who holds the certificate instead.",
        )
    return kind


class ClaveIdentityProbeAdapter(ClaveIdentityProbePort):
    """Translate the concrete Cl@ve classifier for application probes."""

    @override
    def classify(self, raw: str, *, authority: GovernedFactSource) -> ClaveIdentityProbeResult:
        """Return an application DTO instead of leaking provider exceptions."""
        try:
            return ClaveIdentityObservation(kind=classify_identity(raw, authority=authority))
        except ClaveMovilConfigurationError as exc:
            return ClaveIdentityFailure(detail=str(exc))


def extract_verification_code_from_html(html: str) -> str | None:
    """Extract the AEAT Cl@ve Movil verification code from rendered HTML."""
    text = _HTML_TAG_RE.sub(" ", html.replace("\xa0", " "))
    normalized = " ".join(text.split())
    match = _VERIFICATION_CODE_TEXT_RE.search(normalized)
    if match is None:
        return None
    code = match.group("code")
    if not isinstance(code, str):
        return None
    return code.strip().upper() or None


def url_diagnostic(value: str) -> dict[str, object]:
    """Return redacted URL components for auth diagnostic contexts.

    The returned mapping keeps host, path, and query-key names only, so
    :class:`ClaveMovilApprovalTimeoutError` contexts can explain where the
    browser was without persisting query values.
    """
    try:
        parsed = urlsplit(value)
    except ValueError:
        return {"parse": "invalid"}
    query_keys = tuple(part.split("=", 1)[0] for part in parsed.query.split("&") if part)
    return {
        "host": parsed.netloc,
        "path": parsed.path,
        "query_keys": query_keys,
    }


def diagnostic_fingerprint(value: object) -> str:
    """Return a short stable fingerprint for values stored in diagnostics."""
    if isinstance(value, SecretStr):
        value = value.get_secret_value()
    text = str(value or "").strip().upper()
    if not text:
        return ""
    digest = sha256_hex(text.encode("utf-8"))[:12]
    return f"sha256:{digest}"


async def render_progress_banner(
    *,
    verification_code: str | None,
    timeout_seconds: int,
    used_non_qr_fallback: bool,
) -> None:
    """Log the operator-facing progress banner for a fresh Cl@ve attempt.

    Always records the banner to the runtime log. When an operator progress
    sink is armed for the current context (see
    :func:`~cadrumo.core.operator_progress.operator_progress_sink`), the same
    banner is additionally handed to that sink so the operator is prompted
    during the approval window rather than having to read the log file. Only
    the route's notice code and, when the page showed one in the comparison-code
    shape, the verification code cross a frontend contract; the free-text
    banner stays with the log and in-process sinks.
    """
    if used_non_qr_fallback:
        notice_code = "auth.clave-movil.approval-pending"
        instruction = "Open the Cl@ve app and confirm the pending AEAT request; a push notification may not appear"
    else:
        notice_code = "auth.clave-movil.qr-scan-pending"
        instruction = "Scan the QR code in the visible browser with the Cl@ve app and confirm the AEAT request"
    display_code: str | None = None
    if verification_code is not None and verification_code:
        instruction = f"{instruction}. Verify that code {verification_code} matches in both places"
        candidate = verification_code.strip().upper()
        if re.fullmatch(OPERATOR_DISPLAY_CODE_PATTERN, candidate):
            display_code = candidate
    progress = OperatorProgress(
        notice_code=notice_code,
        display_code=display_code,
        message=f"Cl@ve Movil: {instruction}.",
        timeout_seconds=timeout_seconds,
    )
    log.info("auth.waiting_banner banner=%r", progress.render())
    await emit_operator_progress(progress)


__all__ = [
    "DIAGNOSTIC_CAPTURE_TIMEOUT_SECONDS",
    "ClaveIdentityProbeAdapter",
    "ClaveMovilApprovalNotReceivedError",
    "ClaveMovilApprovalTimeoutError",
    "ClaveMovilConfigurationError",
    "ClaveMovilFailureMode",
    "auth_browser_action_policy",
    "classify_identity",
    "diagnostic_fingerprint",
    "extract_verification_code_from_html",
    "mint_diagnostic_id",
    "render_progress_banner",
    "url_diagnostic",
]
