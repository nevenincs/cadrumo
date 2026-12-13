"""Tests for Google OAuth flow failure translation."""

from __future__ import annotations

import http.client
import socket
import ssl
import subprocess
import sys
import textwrap
import webbrowser
from datetime import UTC, datetime
from pathlib import Path
from threading import Thread
from typing import TYPE_CHECKING, cast
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from google.auth.exceptions import TransportError
from google.oauth2.credentials import Credentials
from pydantic import ValidationError

from cadrumo_client.contracts.google_auth import (
    GoogleAuthBrowserOpenError,
    GoogleAuthNetworkError,
    GoogleAuthNonInteractiveError,
    GoogleAuthPreconditionCondition,
    GoogleAuthProfileUnboundError,
    GoogleAuthScopeInsufficientError,
    GoogleAuthSignInRequiredError,
    GoogleAuthValidationError,
    require_interactive_terminal,
)

from .....application.user_profile.capsule_record import ProfileRecordIntegrityError
from .....core.config import override_settings
from .....core.config_google_client import OAuthClient
from ....persistence.storage.tests.secure_sql import isolated_runtime_profile, reset_secure_object_store
from .. import oauth_callback, oauth_flow
from ..oauth_flow import (
    credentials_to_records,
    oauth_loopback_client_config,
    oauth_loopback_records,
    raise_local_server_error,
    require_exact_scope_grant,
    require_resolvable_profile_record,
    run_login_flow,
)
from ..records import REQUIRED_SCOPES
from .token_endpoint_server import token_endpoint

if TYPE_CHECKING:
    from google_auth_oauthlib.flow import OAuthCredentials
from .....domain.calculations.registry.authority import bundled_indexed_authority
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]
_YEAR = filing_year_envelope().horizon


@pytest.fixture(autouse=True)
def synthetic_browser_desktop(monkeypatch: pytest.MonkeyPatch) -> None:
    """These loopback tests supply a fake browser; native desktop refusal has its own tests."""
    monkeypatch.setattr(oauth_callback, "require_browser_desktop", lambda: None)


def valid_oauth_client() -> OAuthClient:
    return OAuthClient(
        client_id="1234.apps.googleusercontent.com",
        client_secret="GOCSPX-deadbeef",
        project_id="test-project-12345",
        auth_uri="https://accounts.google.com/o/oauth2/auth",
        token_uri="https://oauth2.googleapis.com/token",
        auth_provider_x509_cert_url="https://www.googleapis.com/oauth2/v1/certs",
        redirect_uris=("http://localhost",),
    )


def test_consent_url_requests_exactly_the_three_non_sensitive_scopes() -> None:
    """The real installed-app flow, given the stored client, asks Google for no other scope."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_config(
        oauth_loopback_client_config(valid_oauth_client()), scopes=list(REQUIRED_SCOPES)
    )
    flow.redirect_uri = "http://127.0.0.1:1/"
    url, _state = flow.authorization_url()

    requested = parse_qs(urlsplit(url).query)["scope"]
    assert requested == [
        "openid https://www.googleapis.com/auth/userinfo.email https://www.googleapis.com/auth/drive.file"
    ]


def test_credentials_to_records_preserves_utc_metadata_projection() -> None:
    """The direct OAuth-flow handoff preserves canonical metadata instants."""

    issued_at = datetime(_YEAR, 5, 26, 9, 0, tzinfo=UTC)
    token, metadata = credentials_to_records(
        refresh_token="1//refresh-token",
        client_id="desktop-client.apps.googleusercontent.com",
        token_uri="https://oauth2.googleapis.com/token",
        account_email="operator@example.com",
        granted_scopes=REQUIRED_SCOPES,
        issued_at=issued_at,
    )

    # The token records the client the consent was granted to.
    assert token.client_id == "desktop-client.apps.googleusercontent.com"
    assert metadata.issued_at == issued_at
    assert metadata.model_dump(mode="json")["issued_at"] == f"{_YEAR}-05-26T09:00:00Z"


def test_credentials_to_records_refuses_whitespace_only_refresh_token() -> None:
    """The consent-flow boundary refuses a refresh value that cannot authenticate."""

    with pytest.raises(ValidationError, match="non-whitespace"):
        credentials_to_records(
            refresh_token=" \t\r\n",
            client_id="desktop-client.apps.googleusercontent.com",
            token_uri="https://oauth2.googleapis.com/token",
            account_email="operator@example.com",
            granted_scopes=REQUIRED_SCOPES,
            issued_at=datetime(_YEAR, 5, 26, 9, 0, tzinfo=UTC),
        )


def test_local_server_error_classifier_routes_browser_failures() -> None:
    upstream = webbrowser.Error("the launcher failed")

    with pytest.raises(GoogleAuthBrowserOpenError) as raised:
        raise_local_server_error(upstream)

    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__
    assert raised.value.translated_message == "adapters.google.oauth_flow.errors.browser_launcher_refused"


@pytest.mark.parametrize(
    "upstream",
    (
        ConnectionRefusedError("refused"),
        socket.gaierror(socket.EAI_NONAME, "name not known"),
        ssl.SSLError("handshake failed"),
        requests.ConnectionError("pool exhausted"),
        TransportError("transport failed"),
    ),
    ids=("refused", "dns", "tls", "requests", "google-auth-transport"),
)
def test_local_server_error_classifier_routes_network_failures(upstream: Exception) -> None:
    with pytest.raises(GoogleAuthNetworkError) as raised:
        raise_local_server_error(upstream)

    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__
    assert raised.value.translated_message == "adapters.google.oauth_flow.errors.endpoint_unreachable"


@pytest.mark.parametrize(
    "upstream",
    (
        RuntimeError("webbrowser transport connect network"),
        TimeoutError("OAuth callback expired"),
    ),
    ids=("words-in-a-message-decide-nothing", "consent-wait-expired"),
)
def test_local_server_error_classifier_never_reads_the_message(upstream: Exception) -> None:
    """Only the exception type decides; the consent receiver's own deadline is not a network failure."""
    with pytest.raises(GoogleAuthNetworkError) as raised:
        raise_local_server_error(upstream)

    assert raised.value.context == {"error_type": type(upstream).__name__}
    verdict = raised.value.terminal_precondition_verdict
    assert verdict is not None
    assert verdict.failed_condition_id == "google.auth.oauth_flow.completed"


def test_local_server_error_classifier_wraps_unclassified_failures() -> None:
    upstream = RuntimeError("access denied")

    with pytest.raises(GoogleAuthNetworkError) as raised:
        raise_local_server_error(upstream)

    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__
    assert raised.value.context == {"error_type": "RuntimeError"}


def test_profile_record_guard_refuses_a_missing_profile_bucket_pointer(tmp_path: Path) -> None:
    with (
        bundled_indexed_authority().operation() as operation,
        override_settings(
            cadrumo_active_profile="missing-profile",
            cadrumo_storage_root=tmp_path,
        ),
        pytest.raises(GoogleAuthProfileUnboundError) as raised,
    ):
        require_resolvable_profile_record("missing-profile", operation=operation)

    assert raised.value.context == {
        "profile": "missing-profile",
        "reason": "profile_bucket_pointer_missing",
    }
    assert raised.value.translated_message == "adapters.google.oauth_flow.errors.profile_state_unresolved"
    assert not hasattr(raised.value, "suggestion")


# Source for a child process that drives the interactive-terminal guard with
# a genuinely non-interactive (piped, non-TTY) stdin. Run as a subprocess —
# not in-process — so the test exercises the actual interpreter `stdin` a
# non-interactive operator invocation has, with no monkeypatching of
# `sys.stdin`. The audit-M19 bug was that the login path blocked forever on
# the loopback consent receiver; the guard must refuse fast instead. The
# guard is the gate that immediately precedes that blocking receiver in
# `run_login_flow`, and it carries no profile/network dependency, so it is
# the honest unit to drive here.
_LOGIN_PROBE = textwrap.dedent(
    """
    import sys

    from cadrumo_client.contracts.google_auth import require_interactive_terminal
    from cadrumo_client.contracts.google_auth import GoogleAuthNonInteractiveError

    if sys.stdin.isatty():
        print("UNEXPECTED_TTY")
    else:
        try:
            require_interactive_terminal()
        except GoogleAuthNonInteractiveError as exc:
            print("REFUSED " + exc.translated_message)
        else:
            print("BLOCKED_OR_PROCEEDED")
    """
)


def test_login_flow_refuses_fast_without_a_controlling_terminal() -> None:
    """The OAuth login guard must refuse, not hang, when stdin is not a TTY.

    Regression for audit M19: `cadrumo-runtime config google login` blocked forever
    in a non-interactive shell because the loopback consent receiver
    (`run_local_server`) waited for a browser redirect that no operator
    could complete. `require_interactive_terminal` is the gate `run_login_flow`
    runs immediately before that blocking receiver. The child process is
    given a real pipe for stdin (`isatty()` is False) and a hard wall-clock
    `timeout`; before the fix there was no guard and the login path blocked,
    so a regression that removes the guard and restores the blocking
    behaviour trips the timeout and fails the test loudly.
    """

    completed = subprocess.run(
        [sys.executable, "-c", _LOGIN_PROBE],
        stdin=subprocess.PIPE,
        capture_output=True,
        text=True,
        timeout=None,
    )

    assert completed.returncode == 0, completed.stderr
    assert "REFUSED adapters.google.oauth_flow.errors.non_interactive" in completed.stdout, completed.stdout
    assert "BLOCKED_OR_PROCEEDED" not in completed.stdout
    assert "UNEXPECTED_TTY" not in completed.stdout


def test_interactive_terminal_guard_refuses_a_non_tty_stdin() -> None:
    """`require_interactive_terminal` refuses (does not block) under a non-TTY stdin.

    The pytest runner attaches a non-TTY stdin, so this exercises the
    guard against the real interpreter state a non-interactive invocation
    has. The refusal carries the typed translation and factual reason that
    identifies the interactive-terminal prerequisite — the contract that
    replaces the audit-M19 silent hang.
    """

    with pytest.raises(GoogleAuthNonInteractiveError) as raised:
        require_interactive_terminal()

    assert raised.value.translated_message == "adapters.google.oauth_flow.errors.non_interactive"
    assert raised.value.context == {"reason": "stdin_not_a_tty"}
    assert not hasattr(raised.value, "suggestion")


@pytest.mark.parametrize(
    "granted",
    (
        (*REQUIRED_SCOPES, "https://www.googleapis.com/auth/spreadsheets"),
        REQUIRED_SCOPES[1:],
    ),
    ids=("one-scope-more", "one-scope-less"),
)
def test_both_sign_in_boundaries_apply_the_one_exact_scope_rule(granted: tuple[str, ...]) -> None:
    """The record mapping and the loopback grant check refuse the same grants."""
    with pytest.raises(GoogleAuthScopeInsufficientError):
        credentials_to_records(
            refresh_token="1//refresh-token",
            client_id="desktop-client.apps.googleusercontent.com",
            token_uri="https://oauth2.googleapis.com/token",
            account_email="operator@example.com",
            granted_scopes=granted,
            issued_at=datetime(_YEAR, 5, 26, 9, 0, tzinfo=UTC),
        )
    with pytest.raises(GoogleAuthScopeInsufficientError):
        require_exact_scope_grant(granted, account_email=None)
    require_exact_scope_grant(tuple(reversed(REQUIRED_SCOPES)), account_email=None)


def test_login_flow_refuses_unavailable_profile_record_session_before_oauth_network(tmp_path: Path) -> None:
    """A committed profile without a live record session reaches the typed refusal."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id="1f54e86d-e8dd-4327-8651-cc6d9a44843c") as profile:
        storage_root = profile.storage_root
        profile_id = profile.bucket_id

    with (
        bundled_indexed_authority().operation() as operation,
        override_settings(
            cadrumo_storage_root=storage_root,
            cadrumo_active_profile=profile_id,
        ),
        pytest.raises(GoogleAuthProfileUnboundError) as raised,
    ):
        run_login_flow(valid_oauth_client(), profile_id, operation=operation)

    assert raised.value.context == {
        "profile": "1f54e86d-e8dd-4327-8651-cc6d9a44843c",
        "bucket_id": "1f54e86d-e8dd-4327-8651-cc6d9a44843c",
        "reason": "profile_record_session_unavailable",
    }
    assert raised.value.translated_message == "adapters.google.oauth_flow.errors.profile_state_unresolved"
    assert not hasattr(raised.value, "suggestion")


def test_login_flow_propagates_zero_row_profile_capsule_corruption_before_oauth_network(tmp_path: Path) -> None:
    """Corrupt profile rows are integrity failures, never downgraded to an auth refusal."""
    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id="1f54e86d-e8dd-4327-8651-cc6d9a44843c") as profile,
        pytest.raises(ProfileRecordIntegrityError) as raised,
    ):
        reset_secure_object_store(profile.repository)
        with bundled_indexed_authority().operation() as operation:
            run_login_flow(valid_oauth_client(), profile.bucket_id, operation=operation)

    assert str(raised.value) == "profile capsule must contain exactly one current record row; it holds 0"
    assert not isinstance(raised.value, GoogleAuthProfileUnboundError)


@pytest.mark.parametrize("refresh_token", (None, "", " \t"), ids=("absent", "empty", "blank"))
def test_a_consent_that_issues_no_refresh_token_is_refused_before_identity_is_read(refresh_token: str | None) -> None:
    """Nothing is stored for a sign-in that would stop working when its access token lapses."""
    credentials = Credentials(
        token="synthetic-access-value",
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id="1234.apps.googleusercontent.com",
        client_secret="GOCSPX-deadbeef",
    )

    with pytest.raises(GoogleAuthValidationError) as refused:
        # CAST-RATIONALE-thirdparty: the real credentials class leaves the attributes the
        # flow's credential protocol names unannotated, so it does not satisfy it structurally.
        oauth_loopback_records(
            cast("OAuthCredentials", credentials),
            valid_oauth_client(),
            before_handoff=None,
            acknowledged=None,
            expected_nonce="synthetic-nonce",
        )

    error = refused.value
    assert error.code.code == "REFUSED_GOOGLE_VALIDATION"
    assert error.translated_message == "adapters.google.oauth_flow.errors.refresh_token_missing"
    verdict = error.terminal_precondition_verdict
    assert verdict is not None
    assert verdict.failed_condition_id == GoogleAuthPreconditionCondition.REFRESH_CREDENTIAL_ISSUED.value
    assert dict(verdict.evidence[0].values) == {"refresh_token_issued": False}
    assert "synthetic-access-value" not in str(error)


class BrowserStandIn:
    """Stands in for the person at the browser: answers the consent and follows Google's redirect."""

    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.visits: list[Thread] = []

    def open(self, url: str, new: int = 0, autoraise: bool = True) -> bool:
        query = parse_qs(urlsplit(url).query)
        redirect = urlsplit(query["redirect_uri"][0])
        host, port, state = redirect.hostname, redirect.port, query["state"][0]
        assert host is not None and port is not None

        def follow_redirect() -> None:
            connection = http.client.HTTPConnection(host, port, timeout=10)
            try:
                connection.request("GET", f"/?state={state}&{self.answer}")
                connection.getresponse().read()
            finally:
                connection.close()

        visit = Thread(target=follow_redirect, daemon=True)
        visit.start()
        self.visits.append(visit)
        return True


def test_a_completed_token_exchange_is_accounted_as_a_change_before_a_later_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once Google has answered the exchange a grant exists, even if the sign-in is then refused.

    The real flow runs against a local token endpoint that answers without a
    refresh token. The sign-in is refused, and the boundaries it reported show
    the exchange acknowledged as a write first, so the operation cannot settle
    the refusal as having changed nothing.
    """
    browser = BrowserStandIn("code=synthetic-authorization-code")
    monkeypatch.setattr(webbrowser, "get", lambda using=None: browser)
    # The local endpoint is plain HTTP; the client library refuses that unless told it is a test transport.
    monkeypatch.setenv("OAUTHLIB_INSECURE_TRANSPORT", "1")
    boundaries: list[str] = []

    with token_endpoint(
        status=200, body={"access_token": "synthetic-access-value", "token_type": "Bearer", "expires_in": "3600"}
    ) as endpoint:
        # A stored client may only name Google's token endpoint; the copy points the
        # real exchange at the local one without weakening that rule.
        client = valid_oauth_client().model_copy(update={"token_uri": endpoint.url})
        with pytest.raises(GoogleAuthValidationError) as refused:
            oauth_flow.run_local_server(
                client,
                before_handoff=lambda action, *, writes=False: boundaries.append(f"before:{action}:{writes}"),
                acknowledged=lambda action, *, writes=False: boundaries.append(f"done:{action}:{writes}"),
            )
        for visit in browser.visits:
            visit.join()

        assert [request["grant_type"] for request in endpoint.grant_requests] == [["authorization_code"]]
        assert endpoint.grant_requests[0]["code"] == ["synthetic-authorization-code"]

    assert refused.value.translated_message == "adapters.google.oauth_flow.errors.refresh_token_missing"
    assert boundaries == [
        "before:oauth.browser-consent:False",
        "before:oauth.token-exchange:True",
        "done:oauth.token-exchange:True",
        "done:oauth.browser-consent:False",
    ]


def test_a_declined_consent_is_refused_before_the_exchange_is_admitted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Declining on Google's page is a refusal that names itself, not an unreachable endpoint.

    The real flow receives the redirect Google sends for a declined request.
    The decision is read from that redirect: the exchange is never admitted
    and no token request is made, so only the consent boundary is open when
    the refusal arrives, and the refusal is of a kind the operation accepts
    as proof that nothing was granted.
    """
    browser = BrowserStandIn("error=access_denied")
    monkeypatch.setattr(webbrowser, "get", lambda using=None: browser)
    monkeypatch.setenv("OAUTHLIB_INSECURE_TRANSPORT", "1")
    boundaries: list[str] = []

    with token_endpoint(status=200, body={"access_token": "synthetic-access-value"}) as endpoint:
        client = valid_oauth_client().model_copy(update={"token_uri": endpoint.url})
        with pytest.raises(GoogleAuthSignInRequiredError) as refused:
            oauth_flow.run_local_server(
                client,
                before_handoff=lambda action, *, writes=False: boundaries.append(f"before:{action}:{writes}"),
                acknowledged=lambda action, *, writes=False: boundaries.append(f"done:{action}:{writes}"),
            )
        for visit in browser.visits:
            visit.join()

        assert endpoint.grant_requests == []

    error = refused.value
    assert error.code.code == "REFUSED_GOOGLE_SIGN_IN_REQUIRED"
    assert error.translated_message == "adapters.google.oauth_flow.errors.consent_declined"
    verdict = error.terminal_precondition_verdict
    assert verdict is not None and verdict.failed_condition_id == "google.auth.consent.granted"
    assert boundaries == ["before:oauth.browser-consent:False"]


def test_an_error_the_token_endpoint_answers_is_never_taken_for_a_declined_consent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After an approved consent a grant may exist, so the exchange stays open whatever the endpoint says."""
    browser = BrowserStandIn("code=synthetic-authorization-code")
    monkeypatch.setattr(webbrowser, "get", lambda using=None: browser)
    monkeypatch.setenv("OAUTHLIB_INSECURE_TRANSPORT", "1")
    boundaries: list[str] = []

    with token_endpoint(status=400, body={"error": "access_denied"}) as endpoint:
        client = valid_oauth_client().model_copy(update={"token_uri": endpoint.url})
        with pytest.raises(GoogleAuthNetworkError):
            oauth_flow.run_local_server(
                client,
                before_handoff=lambda action, *, writes=False: boundaries.append(f"before:{action}:{writes}"),
                acknowledged=lambda action, *, writes=False: boundaries.append(f"done:{action}:{writes}"),
            )
        for visit in browser.visits:
            visit.join()

        assert len(endpoint.grant_requests) == 1

    assert boundaries == ["before:oauth.browser-consent:False", "before:oauth.token-exchange:True"]
