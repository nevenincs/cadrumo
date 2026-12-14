"""Central settings facade for Cadrumo.

The :class:`Settings` model is the environment authority for Cadrumo
configuration: operators and tests override fields here, and downstream code
obtains the effective model through :func:`load_settings` or
:func:`override_settings`. Runtime-tunable Cadrumo settings stay in this schema,
while AEAT and Sede route and selector defaults come from
:mod:`core.external_constants` through the default factories below.

The storage boundary exposed here is also deliberate. Database URL derivation,
active-profile bucket routing, and route classification are surfaced through
:class:`~core.config_support.StorageRouteClassification`,
:func:`classify_storage_route`, and
:func:`settings_for_active_profile_bucket` so write guards do not re-parse SQL
URLs or active-profile pointers independently.
"""

from __future__ import annotations

import contextvars
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal, override

from pydantic import AliasChoices, BeforeValidator, Field, SecretStr, ValidationInfo, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    EnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from . import config_live_tests, config_runtime, config_support, config_validation
from .auth_provider import DEFAULT_CLAVE_MOVIL_ROUTE, AuthProviderKind, ClaveMovilRoute
from .config_google import GoogleOAuthClientSettings
from .config_llm_fields import CadrumoLlmSettings
from .config_state_root import (
    default_storage_root,
)
from .config_storage_route import classify_storage_route_for_settings, settings_for_bucket_route
from .config_support import (
    JustificanteParserBackendSetting,
    default_aeat_sede_origin_with_slash,
    default_clave_permanente_sede_access_url_template,
    default_clave_sede_access_url_template,
    default_sede_expedientes_path,
)
from .errors.hierarchy import pydantic_validation_boundary
from .external_constants import DEFAULT_OUTPUT_LANGUAGE, OutputLanguage
from .paths import normalize_project_relative_path
from .resources.bundled_data import bundled_path
from .storage_environment import (
    STORAGE_ROOT,
    configured_root_value,
    storage_root_override,
)
from .storage_taxonomy import STORAGE_ROOT_SETTINGS_FIELD
from .unread_settings import SETTINGS_OWNED_NAME_PREFIXES, require_no_unread_setting_names

if TYPE_CHECKING:
    from .bucket_pointer import BucketPointer
    from .external_constants import ExternalConstants


# Project root: four levels up from src/cadrumo/core/config.py
# (file → core/ → cadrumo/ → src/ → REPO_ROOT).
DEV_TEST_DATABASE_PASSWORD = "aeat-dev-test-database-password"
"""Shared development/test password for database-backed secure-storage tests."""
"""Environment variable backing :attr:`Settings.cadrumo_dev_test_database_password`."""
LIVE_READ_TEST_OPT_IN_VALUE = config_live_tests.LIVE_READ_TEST_OPT_IN_VALUE
LIVE_READ_TEST_GOOGLE_OPT_IN_SETTINGS_FIELD = config_live_tests.LIVE_READ_TEST_GOOGLE_OPT_IN_SETTINGS_FIELD
LIVE_READ_TEST_GOOGLE_OPT_IN_ENV_VAR = config_live_tests.LIVE_READ_TEST_GOOGLE_OPT_IN_ENV_VAR

_NON_ENVIRONMENT_SELECTION_NAMES: Final[frozenset[str]] = frozenset(
    {"CADRUMO_ACTIVE_PROFILE", "CADRUMO_GOOGLE_OAUTH_CLIENT_JSON"}
)
"""Settings names that no environment source may populate.

Profile SELECTION is not an environment concern. ``CADRUMO_ACTIVE_PROFILE``
was a development override that operators adopted as the operating
mechanism, which made a shell variable outrank the on-disk pointer and left
``logout`` unable to clear a selection the application boundary could not
unset. Selection now has exactly two writers: the ``active-profile`` pointer
file, and the in-process override channel that ``--profile`` and
:func:`override_settings` use.

The FIELD survives -- only its environment source is severed -- because the
in-process channel is how ``--profile`` and tests scope a selection. The
sanctioned environment surface is ``CADRUMO_SECRET_PASSPHRASE``: secrets,
never selection.
"""


def _without_severed_names(env_vars: Mapping[str, str | None]) -> dict[str, str | None]:
    """Drop the names no environment source may populate."""
    return {name: value for name, value in env_vars.items() if name.upper() not in _NON_ENVIRONMENT_SELECTION_NAMES}


class _CadrumoEnvSettingsSource(EnvSettingsSource):
    """Ignore severed names in the process environment, and refuse an unread one in a family it owns."""

    @override
    def __call__(self) -> dict[str, Any]:
        original_env_vars = self.env_vars
        # An empty value configures nothing and the model ignores it, so only a set name can be unread.
        set_names = [name for name, value in original_env_vars.items() if value is not None and value != ""]
        if any(name.upper().startswith(SETTINGS_OWNED_NAME_PREFIXES) for name in set_names):
            require_no_unread_setting_names(set_names, Settings.env_var_names())
        normalized_env_vars = _without_severed_names(original_env_vars)
        self.env_vars = normalized_env_vars
        _normalize_storage_controls(normalized_env_vars)
        try:
            return super().__call__()
        finally:
            self.env_vars = original_env_vars


def _normalize_storage_controls(env_vars: dict[str, str | None]) -> None:
    """Trim storage controls and bind the canonical root before Pydantic reads them."""
    controls = Settings.storage_env_var_names()
    for key, value in tuple(env_vars.items()):
        if key.upper() in controls and isinstance(value, str):
            if cleaned := value.strip():
                env_vars[key] = cleaned
            else:
                env_vars.pop(key)
    variables = {name.upper(): value for name, value in env_vars.items() if isinstance(value, str)}
    root = configured_root_value(variables)
    if root is not None:
        env_vars[STORAGE_ROOT.variable.lower()] = root
    else:
        env_vars.pop(STORAGE_ROOT.variable.lower(), None)


class AuthorityRootSettings(BaseSettings):
    """The registry authority location, read from the process environment alone.

    The published authority is product data, not taxpayer state, so locating it
    must not depend on the storage root or the active-profile pointer. Both of
    those refuse on a machine that still carries retired ``aeat`` state, and a
    :class:`Settings` construction resolves both; reading the authority root
    through it would stop the command surface and the external client server from starting
    on such a machine even though neither touches storage to describe itself.

    :class:`Settings` inherits the field, so the variable has one declaration
    and one parse whichever model reads it. Both models normalise it through
    the same path normaliser: :class:`Settings` names it in its own
    ``_normalize_repo_relative_paths``, which replaces this one there, because
    that validator is where every path setting's normalisation is enumerated.
    :func:`configured_authority_root` is the reader that constructs this model
    and nothing else.
    """

    model_config = SettingsConfigDict(
        env_ignore_empty=True,
    )

    cadrumo_authority_root: Path | None = Field(
        default=None,
        description=(
            "Directory holding the published registry authority descriptor "
            "``authority.current.json`` and the content-addressed SQLite "
            "generation it selects. The ``None`` default is the installed "
            "posture: the authority ships inside the distribution and "
            "resolves through the bundled-data boundary, so an unset "
            "``CADRUMO_AUTHORITY_ROOT`` leaves resolution exactly as the "
            "packaged product performs it. A development checkout sets it to "
            "the generated authority tree it keeps outside the packaged "
            "location; the descriptor must exist under the named directory."
        ),
    )

    @field_validator("cadrumo_authority_root", mode="after")
    @classmethod
    def _normalize_repo_relative_paths(cls, value: Path | None, info: ValidationInfo) -> Path | None:
        del info
        return config_validation.normalize_repo_relative_paths(value, normalizer=normalize_project_relative_path)


class Settings(CadrumoLlmSettings, AuthorityRootSettings, GoogleOAuthClientSettings):
    """Application settings populated from process environment variables.

    Field names map directly to env var names (uppercased). For example,
    ``cadrumo_log_level`` reads ``CADRUMO_LOG_LEVEL``. There is no ``.env`` file
    support: the process environment is the sole external override channel,
    alongside the in-process ``init_settings`` source that ``--profile`` and
    :func:`override_settings` write through. The model is declarative: it
    carries operator choices, timeouts, storage roots, live-read opt-ins, and
    provider selectors, but does not open secret stores, build outbound
    providers, or execute AEAT browser flows.

    Every storage member resolves beneath ``cadrumo_storage_root`` (see
    :func:`~cadrumo.core.storage_taxonomy_locations.storage_path`), and a
    validator derives ``cadrumo_database_url`` from either an explicit field,
    the active profile, or the cold root fallback. Tests and CLI scopes should prefer
    :func:`override_settings` over process-wide environment mutation whenever
    they are not explicitly testing environment parsing.
    """

    model_config = SettingsConfigDict(
        env_ignore_empty=True,
    )

    @classmethod
    @override
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Sever forbidden names from the process environment; no dotenv source.

        There is no ``.env`` support: production configuration comes from the
        process environment only. ``env_settings`` is replaced by a filtering
        subclass so a severed name (see :data:`_NON_ENVIRONMENT_SELECTION_NAMES`)
        cannot reach the model from the process environment.
        ``dotenv_settings`` is accepted because ``pydantic_settings`` always
        constructs it, but it is never returned: no source reads a dotenv
        file. ``init_settings`` is deliberately untouched: it is the
        in-process channel ``--profile`` and :func:`override_settings` write
        through.
        """
        del dotenv_settings
        if not isinstance(env_settings, EnvSettingsSource):
            raise TypeError(
                "the environment settings source must be an EnvSettingsSource for the severed-name "
                f"filter to replace it; got {type(env_settings).__name__}",
            )
        filtered_env_settings = _CadrumoEnvSettingsSource(
            settings_cls,
            case_sensitive=env_settings.case_sensitive,
            env_prefix=env_settings.env_prefix,
            env_nested_delimiter=env_settings.env_nested_delimiter,
            env_nested_max_split=env_settings.env_nested_max_split,
            env_ignore_empty=env_settings.env_ignore_empty,
            env_parse_none_str=env_settings.env_parse_none_str,
            env_parse_enums=env_settings.env_parse_enums,
        )
        return init_settings, filtered_env_settings, file_secret_settings

    # ── Token Storage ───────────────────────────────────────────────────────

    cadrumo_log_level: str = Field(
        default="",
        description=(
            "Log severity override: DEBUG, INFO, WARNING, ERROR, or CRITICAL. "
            "Log views default to INFO and use this as their initial minimum level. "
            "CLI verbosity names quiet, default, verbose, and debug remain supported."
        ),
    )
    # ── Multilingual i18n ───────────────────────────────────────────────────
    cadrumo_output_language: Annotated[
        OutputLanguage | None,
        BeforeValidator(config_support.coerce_output_language_setting),
    ] = Field(
        default=DEFAULT_OUTPUT_LANGUAGE,
        description=(
            "Target ISO 639-1 language code for user-facing content. Invalid values coerce to None "
            "and fall back to the default."
        ),
    )

    # ── Storage ─────────────────────────────────────────────────────────────
    cadrumo_database_url: str = Field(
        default="",
        description=(
            "SQLAlchemy URL for the primary persistence backend. When empty, "
            "the model validator resolves the URL through the active-profile "
            "precedence chain to "
            "``sqlite:///<cadrumo_storage_root>/buckets/<bucket-id>/db/cadrumo.db``; "
            "with no active profile it derives a root-level fallback at "
            "``sqlite:///<cadrumo_storage_root>/cadrumo.db`` so the URL is "
            "never empty when the storage root is set. Tests that need a "
            "deterministic location supply this field explicitly; production "
            "reads the computed value."
        ),
    )
    cadrumo_dev_test_database_password: SecretStr = Field(
        default=SecretStr(DEV_TEST_DATABASE_PASSWORD),
        description="Development/test-only password used by secure-storage subprocess tests.",
    )
    cadrumo_dev_runtime_session_override: str = Field(
        default="",
        description=(
            "Development-only: exactly '1' disables native desktop/login-session admission "
            "for the manually started runtime. Native same-account transport identity, "
            "profile authentication, grants and connection binding remain required."
        ),
    )

    @property
    def dev_runtime_session_override_enabled(self) -> bool:
        """Require an explicit literal-1 opt-in at the runtime owner."""
        return self.cadrumo_dev_runtime_session_override == "1"

    # ── Outbound storage provider ───────────────────────────────────────────
    cadrumo_storage_provider_kind: str = Field(
        default="local_filesystem",
        description=(
            "Backend for `cadrumo.adapters.outbound.storage`. "
            "Accepted values: local_filesystem (default), google_drive, in_memory. "
            "google_drive additionally requires a Google sign-in for the profile "
            "through `cadrumo-runtime config google login`."
        ),
    )
    cadrumo_storage_root: Path = Field(
        default_factory=default_storage_root,
        description=(
            "The storage root: the one control over where Cadrumo stores anything. Every "
            "storage member sits at a fixed relative subpath beneath it, and the "
            "LocalFileSystemProvider backend keeps each namespace in a subdirectory of it. "
            "It must be an absolute directory; a relative value is refused. Unset, it is "
            "the per-user, per-channel application-data directory."
        ),
    )

    cadrumo_profile_kdf_measure_calibration: bool = Field(
        default=True,
        description=(
            "Whether profile-custody KDF calibration MEASURES the parameter grid on this host. "
            "True (the default, and the only production posture) samples real supervised "
            "derivations to pick the strongest grid point that still lands inside the operator "
            "latency band. False skips the measurement loop and adopts the fixed fallback point "
            "the calibrator already falls back to when no point can be confirmed in time. "
            "Measuring can only strengthen a wrap: calibration never selects a point weaker "
            "than the fallback, so False leaves every new profile at the fallback's strength. "
            "The derivation itself is the same real Argon2id through the same supervised worker."
        ),
    )

    # ── Live tests ──────────────────────────────────────────────────────────
    # Typed as ``str`` to preserve the strict literal-"1" opt-in predicate.
    cadrumo_live_tests_enabled: str = Field(
        default="",
        description="Opt-in flag (set to '1') to run @pytest.mark.aeat_live tests against real external services",
    )
    cadrumo_live_tests_google: str = Field(
        default="",
        description=(
            "Opt-in flag (set to '1') to run @pytest.mark.aeat_live Google "
            "(OAuth / Drive) tests against real Google services"
        ),
    )

    @property
    def live_tests_enabled(self) -> bool:
        """Whether the pytest live-read opt-in is enabled.

        This is a strict ``"1"`` predicate for test selection only; production
        live-read access gates consume their own policy and capability checks.
        """
        return config_live_tests.strict_live_test_opt_in(self.cadrumo_live_tests_enabled)

    # ── TTY / colour ────────────────────────────────────────────────────────
    cadrumo_force_color: bool = Field(
        default=False,
        description=(
            "Force ANSI colour output even when stdout is not a TTY. "
            "Operators set this when piping Cadrumo output through a terminal "
            "renderer (less -R, gh actions, etc.). Defaults to False; the "
            "should_use_color() helper consults this and the standard NO_COLOR "
            "convention through Settings rather than reading os.environ directly."
        ),
    )
    no_color: bool = Field(
        default=False,
        description=(
            "Disable ANSI colour output regardless of TTY state. Mirrors the "
            "widely-adopted no-color.org convention via the NO_COLOR environment "
            "variable; pydantic-settings reads NO_COLOR (uppercased field name) "
            "out of os.environ on Settings() instantiation, so the no-color "
            "convention is honoured without per-call-site os.environ reads."
        ),
    )
    cadrumo_cli_reveal_identifiers: bool = Field(
        default=False,
        description=(
            "Reveal raw profile and bucket identifiers in CLI success output "
            "instead of the paste-safe ``<profile-id>`` / ``<bucket-id>`` "
            "placeholders. Default off keeps the centralised-output-redaction "
            "policy (profile/bucket UUIDs are redacted so diagnostics are safe "
            "to paste into shared notes). An operator with several profiles who must "
            "disambiguate which bucket a command addressed sets "
            "``CADRUMO_CLI_REVEAL_IDENTIFIERS=1`` to opt out. This only un-redacts "
            "the opaque profile/bucket UUIDs; NIF/NIE/CIF tax identities, "
            "bearer tokens, URLs, and secure-object keys stay redacted "
            "unconditionally."
        ),
    )

    # ── Diagnostic logging ──────────────────────────────────────────────────

    # ── Master-key passphrase (live-write security perimeter) ───────────────
    cadrumo_secret_passphrase: SecretStr | None = Field(
        default=None,
        description=(
            "Passphrase that derives the encrypted-secret-store master key. "
            "With the default of None, the master-key loader refuses operation on None or "
            "empty values to preserve fail-closed behaviour. The environment name "
            "CADRUMO_SECRET_PASSPHRASE belongs to the separately governed "
            "programmatic substrate; CLI secret input uses explicit stdin or "
            "descriptor channels and does not fall back to this setting."
        ),
    )

    # ── Manuals corpus ───────────────────────────────────────────────────────────────
    aeat_manuals_root: Path = Field(
        default_factory=lambda: bundled_path("corpus", "manuals"),
        description="Root directory for the structured AEAT Manual práctico corpus",
    )
    aeat_normatives_root: Path = Field(
        default_factory=lambda: bundled_path("corpus", "normatives"),
        description="Root directory for the bundled legal normatives corpus",
    )

    # ── Browser Automation ──────────────────────────────────────────────────

    cadrumo_browser_headless: bool = Field(
        default=True,
        description="Run browser in headless mode",
    )
    cadrumo_wallet_diagnostic_dump_dir: Path | None = Field(
        default=None,
        description=(
            "Opt-in diagnostic capture directory for the IVA compensation "
            "wallet (cartera) read. The ``None`` default disables capture and "
            "is the only production posture: with it unset the wallet read "
            "path is byte-for-byte unchanged. When set via "
            "``CADRUMO_WALLET_DIAGNOSTIC_DUMP_DIR`` the read writes one redacted "
            "structural-shape summary per captured page and frame (URL "
            "without query, heading/table/form/input counts, form action "
            "paths, input identifiers, and a content hash) to this directory "
            "so AEAT DOM drift on the cartera surface can be diagnosed "
            "offline. It never writes raw HTML, frame HTML, screenshots, "
            "input values, or wallet amounts, so the capture carries no live "
            "taxpayer figures; it is written only to this operator-chosen "
            "directory and must never be committed or reused as a fixture "
            "without sanitisation."
        ),
    )
    cadrumo_wallet_diagnostic_retention_days: int = Field(
        default=30,
        ge=1,
        description=(
            "Retention window in days for wallet diagnostic dump files; when the "
            "opt-in dump directory is configured, dump files older than this are pruned"
        ),
    )
    cadrumo_active_profile: str | None = Field(
        default=None,
        description=(
            "In-process override for the active operator profile, written by "
            "the --profile flag and by override_settings in tests. When set, "
            "wins over the <cadrumo-root>/active-profile pointer file in the "
            "active-profile precedence chain. No environment variable "
            "populates this field: profile selection belongs to the pointer "
            "file, which 'aeat config login' writes. The pointer file is the "
            "canonical default."
        ),
    )
    cadrumo_proxy_url: str = Field(
        default="",
        description=(
            "Proxy URL (e.g., 'http://proxy.example.com:8080'); it may carry 'user:password@', "
            "and is then treated as a credential"
        ),
    )
    cadrumo_proxy_username: str = Field(
        default="",
        description="Username for proxy authentication",
    )
    cadrumo_proxy_password_secret: SecretStr | None = Field(
        default=None,
        description="Password for proxy authentication",
    )
    cadrumo_proxy_bypass: str = Field(
        default="",
        description="Comma-separated list of domains to bypass the proxy",
    )

    # ── Site-health detection ───────────────────────────────────────────────
    site_health_probe_url: str = Field(
        default_factory=default_aeat_sede_origin_with_slash,
        description="AEAT Sede URL the site-health probe navigates to",
    )
    site_health_rate_limit_retry_after_default: int = Field(
        default=300,
        ge=1,
        description="Fallback Retry-After seconds when a 429/503 omits the header",
    )

    # ── AEAT certificate authentication ─────────────────────────────────────
    cadrumo_certificate_path: Path | None = Field(
        default=None,
        description="Filesystem path to the operator's PKCS#12 (.p12/.pfx) bundle",
    )
    cadrumo_certificate_password_secret: SecretStr | None = Field(
        default=None,
        description="PKCS#12 passphrase (env only, never logged or persisted)",
    )
    cadrumo_certificate_friendly_name: str | None = Field(
        default=None,
        description="Optional human-readable label for the certificate",
    )
    cadrumo_cert_warn_days: int = Field(
        default=60,
        gt=0,
        description=(
            "Warning threshold (days) for the certificate pre-expiry gate: "
            "certificates with <= this many days remaining are surfaced as WARN"
        ),
    )
    cadrumo_cert_critical_days: int = Field(
        default=14,
        gt=0,
        description=(
            "Critical threshold (days) for the certificate pre-expiry gate: "
            "certificates with <= this many days remaining are CRITICAL and "
            "must be renewed before authenticated AEAT work continues"
        ),
    )

    # ── AEAT auth provider default ──────────────────────────────────────────
    cadrumo_auth_provider: AuthProviderKind | None = Field(
        default=None,
        description=(
            "Default auth provider for `cadrumo-runtime config auth status` / `test` when "
            "--provider is omitted. When None, the CLI auto-selects the "
            "first configured provider from the canonical registry order."
        ),
    )

    # ── Cl@ve Móvil ─────────────────────────────────────────────────────────
    cadrumo_clave_movil_dni_nie: SecretStr | None = Field(
        default=None,
        description=(
            "Taxpayer DNI/NIE for `cadrumo-runtime config auth configure --provider clave_movil`. "
            "Used to stamp the persisted session with the operator's "
            "identity and to fill the default app-request form. AEAT-regulated "
            "personal identifier under Spanish tax law; typed as SecretStr to "
            "prevent leakage through repr / model_dump / ValidationError."
        ),
    )
    cadrumo_clave_movil_dni_fecha: str | None = Field(
        default=None,
        description=(
            "DNI validity / expiry date (YYYY-MM-DD) used by the "
            "default app-request Cl@ve Móvil form. Applies when the "
            "configured identity is a DNI."
        ),
    )
    cadrumo_clave_movil_nie_soporte: SecretStr | None = Field(
        default=None,
        description=(
            "NIE support number (número de soporte) used by the "
            "default app-request Cl@ve Móvil form. Applies when the "
            "configured identity is a NIE. AEAT-regulated personal "
            "identifier; typed as SecretStr to prevent leakage."
        ),
    )
    cadrumo_clave_prefer_non_qr: bool = Field(
        default=DEFAULT_CLAVE_MOVIL_ROUTE is ClaveMovilRoute.APP_REQUEST,
        description=(
            "Cl@ve Móvil route used when the active profile has not chosen "
            "one. True (the default) identifies with DNI/NIE + contraste and "
            "sends an approval request to the Cl@ve app, which works in a "
            "terminal and keeps the CADRUMO_BROWSER_HEADLESS setting. Set "
            "false to scan a QR code instead; the QR route always opens a "
            "visible browser because the code must be seen."
        ),
    )
    cadrumo_clave_movil_timeout_ms: int = Field(
        default=120_000,
        ge=1_000,
        le=120_000,
        description=(
            "Maximum time (milliseconds) the Cl@ve Móvil provider waits for "
            "AEAT browser-side authentication completion "
            "before aborting. Production runs must fail fast enough for an "
            "operator to retry deliberately rather than leaving a pending "
            "request dangling."
        ),
    )
    aeat_clave_sede_access_url_template: str = Field(
        default_factory=default_clave_sede_access_url_template,
        description=(
            "URL template for AEAT's auth-method selector page. `{target}` "
            "is replaced with the URL-encoded target path. The default "
            "template is sourced from the external constants registry."
        ),
    )
    aeat_sede_expedientes_path: str = Field(
        default_factory=default_sede_expedientes_path,
        description=(
            "AEAT Sede path for 'Mis expedientes'; the default post-auth "
            "target used by Cl@ve Móvil login and the expedientes reader."
        ),
    )

    # ── Cl@ve Permanente ────────────────────────────────────────────────────
    cadrumo_clave_permanente_dni_nie: SecretStr | None = Field(
        default=None,
        description=(
            "Taxpayer DNI/NIE for `cadrumo-runtime config auth configure "
            "--provider clave_permanente`. Used as the Cl@ve IdP login "
            "username and to stamp the persisted session with the "
            "operator's identity. AEAT-regulated personal identifier "
            "under Spanish tax law; typed as SecretStr to prevent "
            "leakage through repr / model_dump / ValidationError."
        ),
    )
    cadrumo_clave_permanente_password: SecretStr | None = Field(
        default=None,
        description=(
            "Cl@ve Permanente password for the DNI/NIE + password login "
            "form. Same treatment as the certificate passphrase: env var "
            "only, never stored in a committed env file, never logged."
        ),
    )
    cadrumo_clave_permanente_timeout_ms: int = Field(
        default=60_000,
        ge=1_000,
        le=120_000,
        description=(
            "Maximum time (milliseconds) the Cl@ve Permanente provider "
            "waits for the AEAT/Cl@ve IdP login form round-trip to "
            "complete before aborting. Routine Cl@ve Permanente login is "
            "headless-automatable (DNI/NIE + password, no SMS), so this "
            "window is shorter than the human-in-the-loop Cl@ve Móvil "
            "timeout."
        ),
    )
    aeat_clave_permanente_sede_access_url_template: str = Field(
        default_factory=default_clave_permanente_sede_access_url_template,
        description=(
            "URL template for AEAT's auth-method selector page used by "
            "the Cl@ve Permanente login flow. `{target}` is replaced with "
            "the URL-encoded target path. The default template is "
            "sourced from the external constants registry."
        ),
    )

    # ── Off-host evidence reading: opt-in consent posture ───────────────────
    # The two flags a cloud read of a taxpayer's document must clear before the
    # per-invocation acknowledgement is even consulted. Both default to the
    # refusing value, so a deployment that configures nothing at all cannot
    # transmit evidence: the permitted flag is False and no acknowledgement can
    # rescue a barred installation. They are settings rather than a runtime
    # argument because the posture is a property of the DEPLOYMENT -- an
    # operator's per-call acknowledgement narrows it and can never widen it
    # (sensitive-financial-data-secure-storage-only).
    cadrumo_evidence_cloud_upload_permitted: bool = Field(
        default=False,
        description=(
            "Whether this deployment permits reading taxpayer evidence at an off-host model at all. "
            "Default off: every evidence read stays on the host. When True, an explicit per-invocation "
            "operator acknowledgement is still required for each read, and an installation that bars "
            "off-host reads stays barred."
        ),
    )
    cadrumo_evidence_off_host_barred: bool = Field(
        default=False,
        description=(
            "Whether this installation bars off-host evidence reading outright. When True, an off-host evidence "
            "read is categorically refused regardless of cadrumo_evidence_cloud_upload_permitted or any "
            "per-invocation acknowledgement."
        ),
    )

    # ── Submission engine ───────────────────────────────────────────────────

    # ── Workflow engine ─────────────────────────────────────────────────────
    # ── Filing draft engine ─────────────────────────────────────────────────

    # ── Observability ──────────────────────────────────────────────────────
    cadrumo_runs_retention_days: int = Field(
        default=30,
        ge=1,
        description="Retention window in days for per-run trace directories; older run directories are pruned",
    )
    cadrumo_runs_max_total_bytes: int = Field(
        default=256 * 1024 * 1024,
        ge=1,
        description="Trace-store byte cap; after age pruning, remove oldest runs but always retain the newest",
    )
    # ── Justificante parser ─────────────────────────────────────────────────
    cadrumo_justificante_parser_backend: JustificanteParserBackendSetting = Field(
        default=JustificanteParserBackendSetting.PDFPLUMBER,
        description="Parser backend for `cadrumo.adapters.inbound.justificante`",
    )

    # ── Filing history ──────────────────────────────────────────────────────

    # ── Introspection ───────────────────────────────────────────────────────

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_live_iva_timeout_hierarchy(self) -> Settings:
        return config_validation.validate_live_iva_timeout_hierarchy(self)

    @model_validator(mode="after")
    def _resolve_database_url_for_active_profile(self) -> Settings:
        return config_validation.resolve_database_url_for_active_profile(
            self, pointer_observation=_settings_pointer_observation.get()
        )

    @field_validator(
        "cadrumo_certificate_path",
        mode="before",
    )
    @classmethod
    def _empty_optional_paths_are_none(cls, value: object) -> object:
        return config_validation.empty_optional_paths_are_none(value)

    @field_validator(
        "cadrumo_certificate_password_secret",
        mode="before",
    )
    @classmethod
    def _empty_optional_secrets_are_none(cls, value: object) -> object:
        return config_validation.empty_optional_secrets_are_none(value)

    @field_validator(
        "cadrumo_clave_movil_dni_nie",
        "cadrumo_clave_movil_dni_fecha",
        "cadrumo_clave_movil_nie_soporte",
        "cadrumo_clave_permanente_dni_nie",
        "cadrumo_clave_permanente_password",
        mode="before",
    )
    @classmethod
    def _empty_optional_clave_fields_are_none(cls, value: object) -> object:
        return config_validation.empty_optional_clave_fields_are_none(value)

    @field_validator("cadrumo_clave_movil_dni_fecha")
    @classmethod
    @pydantic_validation_boundary
    def _clave_dni_fecha_is_iso_date(cls, value: str | None) -> str | None:
        return config_validation.clave_dni_fecha_is_iso_date(value)

    @field_validator(
        "aeat_clave_sede_access_url_template",
        "aeat_clave_permanente_sede_access_url_template",
    )
    @classmethod
    @pydantic_validation_boundary
    def _clave_sede_access_url_template_has_target(cls, value: str) -> str:
        return config_validation.clave_sede_access_url_template_has_target(value)

    @classmethod
    def env_var_names(cls) -> set[str]:
        """Return the set of environment variable names this model reads.

        Severed names are excluded: a field whose environment source has
        been cut is still a field, but no environment variable reaches it,
        so listing it here would document a control that does nothing.
        """
        names = {
            environment_name
            for field_name in cls.model_fields
            for environment_name in cls.environment_names_for_field(field_name)
        } | {STORAGE_ROOT.variable}
        return names - _NON_ENVIRONMENT_SELECTION_NAMES

    @classmethod
    def environment_names_for_field(cls, field_name: str) -> set[str]:
        """Include each field's canonical name and explicit environment aliases."""
        names = {field_name.upper()}
        alias = cls.model_fields[field_name].validation_alias
        if isinstance(alias, str):
            names.add(alias.upper())
        elif isinstance(alias, AliasChoices):
            names.update(choice.upper() for choice in alias.choices if isinstance(choice, str))
        return names

    @classmethod
    def storage_env_var_names(cls) -> frozenset[str]:
        """Return the one location setting this command line reads: its storage root.

        Every other location resolves at a fixed subpath beneath the root.
        Development tool locations are not settings of this command line.
        """
        return frozenset({STORAGE_ROOT.variable})

    @classmethod
    def evidence_posture_env_var_names(cls) -> frozenset[str]:
        """Return the deployment's evidence posture: its off-host opt-in and its off-host bar.

        The posture is a property of the deployment, and a profile worker decides every off-host read, so the
        worker must see the posture its runtime was started under: an opt-in it never received would refuse
        every read, and an off-host bar it never received would leave the deployment's absolute bar unchecked.
        """
        return frozenset(
            environment_name
            for field_name in ("cadrumo_evidence_cloud_upload_permitted", "cadrumo_evidence_off_host_barred")
            for environment_name in cls.environment_names_for_field(field_name)
        )

    @classmethod
    def diagnostic_log_level_env_var_names(cls) -> frozenset[str]:
        """Return the levels of the diagnostic log file: its handler's and the root logger's.

        A profile worker writes the same diagnostic log as its runtime, so it must
        write it at the levels its runtime was started under; otherwise a DEBUG
        observation the operator asked for is dropped wherever the worker emits it.
        """
        return frozenset(
            environment_name
            for field_name in ("cadrumo_log_file_level", "cadrumo_log_root_level")
            for environment_name in cls.environment_names_for_field(field_name)
        )

    @classmethod
    def proxy_env_var_names(cls, *, secret_fields: bool = True) -> frozenset[str]:
        """Return the proxy settings the browser and network requests Cadrumo starts follow.

        The address and the password can carry credentials, so a process that
        holds them keeps them out of the environment its own children inherit.
        ``secret_fields=False`` leaves out the password setting, which no
        process boundary relays: across one, the password travels in the address.
        """
        return frozenset(
            environment_name
            for field_name in cls.model_fields
            if field_name.startswith("cadrumo_proxy_") and (secret_fields or not field_name.endswith("_secret"))
            for environment_name in cls.environment_names_for_field(field_name)
        )

    @staticmethod
    def external_constants() -> ExternalConstants:
        """Return the parsed external-constants registry.

        Bridges :mod:`core.external_constants` to the settings facade
        so callers reach third-party hostnames, AEAT service paths, OAuth
        scopes, and LLM endpoints through a single accessor.

        Returns:
            The process-wide cached :class:`ExternalConstants` instance.
        """
        from .external_constants import load_external_constants

        return load_external_constants()

    @field_validator(
        "cadrumo_storage_root",
        "aeat_manuals_root",
        "aeat_normatives_root",
        "cadrumo_authority_root",
        "cadrumo_certificate_path",
        "cadrumo_wallet_diagnostic_dump_dir",
        mode="after",
    )
    @classmethod
    @override
    def _normalize_repo_relative_paths(cls, value: Path | None, info: ValidationInfo) -> Path | None:
        if info.field_name == STORAGE_ROOT_SETTINGS_FIELD and value is not None:
            return normalize_project_relative_path(storage_root_override(value))
        return config_validation.normalize_repo_relative_paths(value, normalizer=normalize_project_relative_path)


settings_override: contextvars.ContextVar[Settings | None] = contextvars.ContextVar(
    "settings_override",
    default=None,
)
settings_override_fields: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "settings_override_fields",
    default=frozenset(),
)
"""Fields explicitly changed by active override scopes, excluding inherited environment values."""
_settings_pointer_observation: contextvars.ContextVar[tuple[Path, BucketPointer] | None] = contextvars.ContextVar(
    "_settings_pointer_observation",
    default=None,
)


def classify_storage_route(settings: Settings | None = None) -> config_support.StorageRouteClassification:
    """Classify the effective primary SQL route.

    The returned :class:`~core.config_support.StorageRouteClassification` distinguishes explicit
    database URLs, active-profile bucket databases, and cold root-fallback
    SQLite routes. Application write guards consume this facade instead of
    re-parsing ``cadrumo_database_url`` or duplicating active-profile pointer
    rules.
    """
    return classify_storage_route_for_settings(settings or load_settings())


def settings_for_active_profile_bucket(bucket_id: str, source: Settings | None = None) -> Settings:
    """Return settings routed to ``bucket_id``'s active-profile database.

    Non-route fields are preserved from ``source`` (or :func:`load_settings`),
    while ``cadrumo_database_url`` is re-derived through the same validators used
    by normal settings construction. Explicit database URLs are refused by the
    lower-level route helper because they already define the storage authority.

    Returns:
        A :class:`Settings` instance whose database route targets ``bucket_id``.
    """
    return settings_for_bucket_route(bucket_id, source or load_settings())


def _active_profile_pointer_observation() -> tuple[Path, BucketPointer]:
    """Identify the current active-profile pointer through its native coordinate."""
    return config_runtime.active_profile_pointer_observation(
        normalizer=normalize_project_relative_path,
        storage_root=default_storage_root,
    )


@lru_cache(maxsize=8)
def constructed_settings(
    root: Path,
    selection: Literal["absent", "selected"],
    bucket_id: str | None,
    transition_revision: int,
) -> Settings:
    """Build the settings for one active-profile pointer state and hold them.

    Construction is expensive out of proportion to what it produces: the model
    validates 92 fields and resolves 28 configured paths, and on Windows each
    of those resolutions is a filesystem round trip. Measured on a developer
    machine it costs roughly 300 ms, and :func:`load_settings` is called from
    over two hundred production sites — around ten times for a single profile
    field edit, which is how a keystroke came to cost seconds.

    The transition coordinate arguments are not read; they are the cache key.
    Keying on the pointer keeps
    the hold from outliving a bucket switch, which is what the profile-bucket
    lifecycle requires of any cache that could otherwise strand a stale route.
    A handful of entries is enough for the few profiles one process touches.

    Tests that exercise environment parsing construct :class:`Settings`
    directly and so never reach this cache; tests that need different values
    use :func:`override_settings`, which is consulted ahead of it.
    """
    from .bucket_pointer import BucketPointer

    pointer = BucketPointer(
        selection=selection,
        bucket_id=bucket_id,
        transition_revision=transition_revision,
        schema_version=2,
    )
    token = _settings_pointer_observation.set((root, pointer))
    try:
        return Settings()
    finally:
        _settings_pointer_observation.reset(token)


@lru_cache(maxsize=8)
def settings_for_profile_at_root(root: Path, bucket_id: str) -> Settings:
    """Build the settings that route to ``bucket_id`` beneath ``root`` and hold them.

    A caller that names both the storage root and the profile needs no pointer,
    so these are held on the two alone. Every read of a profile's own record
    asks for them, and building them anew each time cost more than the read.
    """
    return Settings(cadrumo_storage_root=root, cadrumo_active_profile=bucket_id)


def reset_settings_cache() -> None:
    """Drop every held settings instance so the next load rebuilds.

    The pointer key already covers profile switches. This is for the rare
    caller that changes the process environment and needs it observed;
    prefer :func:`override_settings`, which scopes the change to a block and
    does not disturb the cache at all.
    """
    constructed_settings.cache_clear()
    settings_for_profile_at_root.cache_clear()


def load_settings() -> Settings:
    """Return the effective :class:`Settings` instance.

    Context-local overrides installed by :func:`override_settings` win inside
    their block; otherwise this returns the process-wide settings built once by
    :func:`constructed_settings`.
    """
    override = settings_override.get()
    if override is not None:
        return override
    root, pointer = _active_profile_pointer_observation()
    return constructed_settings(
        root,
        pointer.selection,
        pointer.bucket_id,
        pointer.transition_revision,
    )


def configured_authority_root() -> Path | None:
    """Return the configured registry authority root, or ``None`` for the packaged one.

    Inside an :func:`override_settings` block the override answers, as it does
    for every field. Outside one the answer comes from the process environment
    through :class:`AuthorityRootSettings`, without deriving the storage root or
    reading the active-profile pointer. That is what lets the product read its
    own registry on a machine whose storage refuses to resolve; every storage
    and profile access still goes through :func:`load_settings` and still
    refuses there.
    """
    override = settings_override.get()
    if override is not None:
        return override.cadrumo_authority_root
    return AuthorityRootSettings().cadrumo_authority_root


@contextmanager
def override_settings(**overrides: object) -> Generator[Settings]:
    """Override one or more :class:`Settings` fields for the with-block.

    Overrides use normal model validation to keep derived paths coherent.
    A lone, already typed output language can reuse the validated settings
    because language neither derives paths nor changes other fields.

    Every storage member resolves beneath ``cadrumo_storage_root``, so
    overriding the root moves them all; the database URL is the one derived
    field that must be re-derived under the new root.
    """
    new_settings = _settings_with_overrides(load_settings(), overrides)
    # The output-language cache keys an override block by ``id(override)``; a
    # GC'd block's Settings address can be reused by the next block, so the
    # cache must be invalidated at both boundaries or a stale language leaks
    # across blocks. The one exception is a block opened by the language
    # resolution itself, which the invalidator recognises and skips -- see
    # ``clear_output_language_cache_for_settings_override``. Lazy import:
    # ``i18n._render`` imports this module.
    from .i18n.render import clear_output_language_cache_for_settings_override

    token = settings_override.set(new_settings)
    fields_token = settings_override_fields.set(settings_override_fields.get() | frozenset(overrides.keys()))
    clear_output_language_cache_for_settings_override()
    try:
        yield new_settings
    finally:
        settings_override_fields.reset(fields_token)
        settings_override.reset(token)
        clear_output_language_cache_for_settings_override()


def _holds_value(current: Settings, field: str, value: object) -> bool:
    """Whether ``current`` already holds exactly ``value``, of the same type, in ``field``."""
    if field not in type(current).model_fields:
        return False
    held: object = getattr(current, field)
    return type(held) is type(value) and bool(held == value)


def _settings_with_overrides(current: Settings, overrides: dict[str, object]) -> Settings:
    language = overrides.get("cadrumo_output_language")
    if len(overrides) == 1 and isinstance(language, OutputLanguage):
        return current.model_copy(update={"cadrumo_output_language": language})

    if all(_holds_value(current, field, value) for field, value in overrides.items()):
        # An override that restates what already holds changes no value and derives nothing anew,
        # so there is nothing to validate: only the fields it names become explicitly set.
        restated = current.model_copy()
        object.__setattr__(restated, "__pydantic_fields_set__", current.model_fields_set | overrides.keys())
        return restated

    # ``model_copy(update=)`` skips validators in Pydantic v2; route the
    # merged dict through ``model_validate`` so a malformed override
    # fails fast at entry, before the ContextVar is set.
    merged = current.model_dump()
    route_overrides = {"cadrumo_active_profile", "cadrumo_storage_root"}
    if (
        "cadrumo_database_url" not in overrides
        and "cadrumo_database_url" not in current.model_fields_set
        and route_overrides.intersection(overrides)
    ):
        merged.pop("cadrumo_database_url", None)
    merged.update(overrides)
    new_settings = Settings.model_validate(merged)
    # ``model_validate`` marks every key in the merged dict as set,
    # losing the distinction between "operator set this explicitly"
    # and "default flowed through unchanged". Restore the proper
    # fields_set: the union of what the source instance already had
    # explicitly set plus the override keys themselves.
    explicit_fields = current.model_fields_set | set(overrides.keys())
    object.__setattr__(new_settings, "__pydantic_fields_set__", explicit_fields)
    return new_settings
