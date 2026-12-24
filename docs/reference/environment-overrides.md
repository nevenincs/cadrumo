<!-- GENERATED FILE - DO NOT EDIT.
Regenerate with: uv run --no-sync python -m dev.docs.env_reference
Sources of truth: cadrumo.core.config.Settings and native/application-environment.toml -->

# Environment overrides

This page covers every environment variable the application reads, generated
from the live settings model. The last section states which names an installed
package passes to each program it ships, generated from the package's own
declaration. Environment overrides are advanced deployment
and development configuration: every user workflow works without them through
prompts, command flags, and `aeat config` commands. Set an override only when
you administer a deployment and know why the default does not fit.

The application reads only the process environment. `CADRUMO_STORAGE_ROOT`, an
absolute path, is the one variable that controls where it stores anything:
every other location is a relative path beneath it. When it is unset or empty,
the per-user default applies: `%LOCALAPPDATA%\cadrumo` on Windows,
`$XDG_DATA_HOME/cadrumo` or `~/.local/share/cadrumo` on Linux, and
`~/Library/Application Support/cadrumo` on macOS.

| Variable | Type | Default | What it controls |
| --- | --- | --- | --- |
| `AEAT_CLAVE_PERMANENTE_SEDE_ACCESS_URL_TEMPLATE` | str | (derived) | URL template for AEAT's auth-method selector page used by the Cl@ve Permanente login flow. `{target}` is replaced with the URL-encoded target path. The default template is sourced from the external constants registry. |
| `AEAT_CLAVE_SEDE_ACCESS_URL_TEMPLATE` | str | (derived) | URL template for AEAT's auth-method selector page. `{target}` is replaced with the URL-encoded target path. The default template is sourced from the external constants registry. |
| `AEAT_MANUALS_ROOT` | Path | (derived) | Root directory for the structured AEAT Manual práctico corpus |
| `AEAT_NORMATIVES_ROOT` | Path | (derived) | Root directory for the bundled legal normatives corpus |
| `AEAT_SEDE_EXPEDIENTES_PATH` | str | (derived) | AEAT Sede path for 'Mis expedientes'; the default post-auth target used by Cl@ve Móvil login and the expedientes reader. |
| `CADRUMO_AUTHORITY_ROOT` | Path | unset | Directory holding the published registry authority descriptor ``authority.current.json`` and the content-addressed SQLite generation it selects. The ``None`` default is the installed posture: the authority ships inside the distribution and resolves through the bundled-data boundary, so an unset ``CADRUMO_AUTHORITY_ROOT`` leaves resolution exactly as the packaged product performs it. A development checkout sets it to the generated authority tree it keeps outside the packaged location; the descriptor must exist under the named directory. |
| `CADRUMO_AUTH_CERTIFICATE_LOCK_TTL_S` | int | `180` | Acquisition lock TTL (seconds) for certificate-backed AEAT auth flows |
| `CADRUMO_AUTH_CLAVE_MOVIL_LOCK_BUFFER_S` | int | `90` | Headroom (seconds) added to ``cadrumo_clave_movil_timeout_ms`` for the acquisition lock TTL |
| `CADRUMO_AUTH_PROVIDER` | AuthProviderKind | unset | Default auth provider for `cadrumo-runtime config auth status` / `test` when --provider is omitted. When None, the CLI auto-selects the first configured provider from the canonical registry order. |
| `CADRUMO_BROWSER_BUSCAR_SETTLE_MS` | int | `3000` | Settle delay (ms) after the AEAT 'Buscar' button before reading the results table |
| `CADRUMO_BROWSER_CLOSE_TIMEOUT_MS` | int | `5000` | Best-effort timeout (ms) for Playwright browser context/session cleanup during AEAT live auth and read flows. Cleanup must not leave a command hanging after the primary operation has already failed or timed out. |
| `CADRUMO_BROWSER_FORM_INTERACTION_TIMEOUT_MS` | int | `10000` | Timeout for individual form interactions (fill/click/wait) in milliseconds |
| `CADRUMO_BROWSER_HEADLESS` | bool | `true` | Run browser in headless mode |
| `CADRUMO_BROWSER_LOCALE` | str | `es-ES` | Default browser locale passed to Playwright context (BCP-47 tag) |
| `CADRUMO_BROWSER_NAVIGATION_TIMEOUT_MS` | int | `30000` | Default Playwright navigation timeout (milliseconds) for AEAT sede pages |
| `CADRUMO_BROWSER_SELECTOR_PROBE_TIMEOUT_MS` | int | `2500` | Selector visibility probe timeout (ms) used by GROI/NIF-IVA check stages |
| `CADRUMO_BROWSER_TIMEZONE` | str | `Europe/Madrid` | Default IANA timezone string passed to Playwright context |
| `CADRUMO_BROWSER_VER_CLICK_TIMEOUT_MS` | int | `15000` | Timeout (ms) for the AEAT declarations 'Ver' button click and navigation |
| `CADRUMO_BROWSER_VIEWPORT_HEIGHT` | int | `900` | Default Playwright viewport height (px) for AEAT sede sessions |
| `CADRUMO_BROWSER_VIEWPORT_WIDTH` | int | `1366` | Default Playwright viewport width (px) for AEAT sede sessions |
| `CADRUMO_BUCKET_DEFAULT_IDLE_LOCK_MINUTES` | int | `15` | Fallback idle-lock window (minutes) when a bucket manifest omits the value |
| `CADRUMO_BUCKET_DEFAULT_SESSION_ABSOLUTE_MINUTES` | int | `240` | Fallback absolute session-lifetime cap (minutes) when a bucket manifest omits session_absolute_minutes; fixed at login and never refreshed, so a touched-forever session still seals at this cap (default 4 h, 12 h hard ceiling) |
| `CADRUMO_BUCKET_LOCK_POLL_INTERVAL_S` | float | `0.1` | Polling interval (seconds) for bucket lockfile acquisition retries |
| `CADRUMO_CERTIFICATE_FRIENDLY_NAME` | str | unset | Optional human-readable label for the certificate |
| `CADRUMO_CERTIFICATE_PASSWORD_SECRET` | SecretStr | (secret) | PKCS#12 passphrase (env only, never logged or persisted) |
| `CADRUMO_CERTIFICATE_PATH` | Path | unset | Filesystem path to the operator's PKCS#12 (.p12/.pfx) bundle |
| `CADRUMO_CERT_CRITICAL_DAYS` | int | `14` | Critical threshold (days) for the certificate pre-expiry gate: certificates with <= this many days remaining are CRITICAL and must be renewed before authenticated AEAT work continues |
| `CADRUMO_CERT_WARN_DAYS` | int | `60` | Warning threshold (days) for the certificate pre-expiry gate: certificates with <= this many days remaining are surfaced as WARN |
| `CADRUMO_CLAVE_MOVIL_DNI_FECHA` | str | unset | DNI validity / expiry date (YYYY-MM-DD) used by the default app-request Cl@ve Móvil form. Applies when the configured identity is a DNI. |
| `CADRUMO_CLAVE_MOVIL_DNI_NIE` | SecretStr | (secret) | Taxpayer DNI/NIE for `cadrumo-runtime config auth configure --provider clave_movil`. Used to stamp the persisted session with the operator's identity and to fill the default app-request form. AEAT-regulated personal identifier under Spanish tax law; typed as SecretStr to prevent leakage through repr / model_dump / ValidationError. |
| `CADRUMO_CLAVE_MOVIL_NIE_SOPORTE` | SecretStr | (secret) | NIE support number (número de soporte) used by the default app-request Cl@ve Móvil form. Applies when the configured identity is a NIE. AEAT-regulated personal identifier; typed as SecretStr to prevent leakage. |
| `CADRUMO_CLAVE_MOVIL_TIMEOUT_MS` | int | `300000` | Maximum time (milliseconds) the Cl@ve Móvil provider waits for the person to approve the request on their phone. AEAT keeps a request valid for at most five minutes, so the default waits that long: an approval AEAT still honours is never abandoned. The person can cancel the operation to stop waiting sooner. |
| `CADRUMO_CLAVE_PERMANENTE_DNI_NIE` | SecretStr | (secret) | Taxpayer DNI/NIE for `cadrumo-runtime config auth configure --provider clave_permanente`. Used as the Cl@ve IdP login username and to stamp the persisted session with the operator's identity. AEAT-regulated personal identifier under Spanish tax law; typed as SecretStr to prevent leakage through repr / model_dump / ValidationError. |
| `CADRUMO_CLAVE_PERMANENTE_PASSWORD` | SecretStr | (secret) | Cl@ve Permanente password for the DNI/NIE + password login form. Same treatment as the certificate passphrase: env var only, never stored in a committed env file, never logged. |
| `CADRUMO_CLAVE_PERMANENTE_TIMEOUT_MS` | int | `60000` | Maximum time (milliseconds) the Cl@ve Permanente provider waits for the AEAT/Cl@ve IdP login form round-trip to complete before aborting. Routine Cl@ve Permanente login is headless-automatable (DNI/NIE + password, no SMS), so this window is shorter than the human-in-the-loop Cl@ve Móvil timeout. |
| `CADRUMO_CLAVE_PREFER_NON_QR` | bool | `true` | Cl@ve Móvil route used when the active profile has not chosen one. True (the default) identifies with DNI/NIE + contraste and sends an approval request to the Cl@ve app, which works in a terminal and keeps the CADRUMO_BROWSER_HEADLESS setting. Set false to scan a QR code instead; the QR route always opens a visible browser because the code must be seen. |
| `CADRUMO_CLI_REVEAL_IDENTIFIERS` | bool | `false` | Reveal raw profile and bucket identifiers in CLI success output instead of the paste-safe ``<profile-id>`` / ``<bucket-id>`` placeholders. Default off keeps the centralised-output-redaction policy (profile/bucket UUIDs are redacted so diagnostics are safe to paste into shared notes). An operator with several profiles who must disambiguate which bucket a command addressed sets ``CADRUMO_CLI_REVEAL_IDENTIFIERS=1`` to opt out. This only un-redacts the opaque profile/bucket UUIDs; NIF/NIE/CIF tax identities, bearer tokens, URLs, and secure-object keys stay redacted unconditionally. |
| `CADRUMO_DATABASE_URL` | str | empty | SQLAlchemy URL for the primary persistence backend. When empty, the model validator resolves the URL through the active-profile precedence chain to ``sqlite:///<cadrumo_storage_root>/buckets/<bucket-id>/db/cadrumo.db``; with no active profile it derives a root-level fallback at ``sqlite:///<cadrumo_storage_root>/cadrumo.db`` so the URL is never empty when the storage root is set. Tests that need a deterministic location supply this field explicitly; production reads the computed value. |
| `CADRUMO_DEV_RUNTIME_SESSION_OVERRIDE` | str | empty | Development-only: exactly '1' disables native desktop/login-session admission for the manually started runtime. Native same-account transport identity, profile authentication, grants and connection binding remain required. |
| `CADRUMO_DEV_TEST_DATABASE_PASSWORD` | SecretStr | (secret) | Development/test-only password used by secure-storage subprocess tests. |
| `CADRUMO_EVIDENCE_CLOUD_UPLOAD_PERMITTED` | bool | `false` | Whether this deployment permits the agent to send a conversation attachment to an off-host model. Default off. An installation that bars off-host reads stays barred. |
| `CADRUMO_EVIDENCE_OFF_HOST_BARRED` | bool | `false` | Whether this installation bars off-host evidence reading outright. When True, an off-host evidence read is categorically refused regardless of cadrumo_evidence_cloud_upload_permitted or the lane the agent reads with. |
| `CADRUMO_FILE_LOCK_RETRY_BACKOFF_S` | float | `0.05` | Sleep interval (seconds) between non-blocking file-lock acquire attempts |
| `CADRUMO_FILE_LOCK_TIMEOUT_S` | float | `30.0` | Default exclusive file-lock acquisition timeout (seconds) |
| `CADRUMO_FORCE_COLOR` | bool | `false` | Force ANSI colour output even when stdout is not a TTY. Operators set this when piping Cadrumo output through a terminal renderer (less -R, gh actions, etc.). Defaults to False; the should_use_color() helper consults this and the standard NO_COLOR convention through Settings rather than reading os.environ directly. |
| `CADRUMO_FX_RATE_LOOKUP_TIMEOUT_S` | int | `15` | Timeout (seconds) for one ECB euro reference-rate request: the reference-rate history file, or one calendar year of a currency the file has no column for. It bounds a single such request rather than a whole ledger import. |
| `CADRUMO_GOOGLE_DRIVE_VAULT_FOLDER_NAME` | str | `cadrumo-vault` | Folder name created under the Google Drive root for the Cadrumo vault |
| `CADRUMO_JUSTIFICANTE_PARSER_BACKEND` | JustificanteParserBackendSetting | `pdfium` | Text reader for `cadrumo.adapters.inbound.justificante`: `pdfium` reads a receipt's text as the document states it, and a receipt it cannot read is read again with `pdfplumber`; `pdfplumber` rebuilds the text from character positions for every receipt, which is many times slower. |
| `CADRUMO_LIVE_FILED_REGISTER_CONCURRENT_DOWNLOADS` | int | `4` | How many filed returns have their documents downloaded at once while the register form goes on to the next return. `1` downloads each return's documents in place, before the form moves on. |
| `CADRUMO_LIVE_FILED_REGISTER_ENGINE_FORMS` | int | `3` | How many forms of the AEAT filed-declaration register one sweep asks on at once when it asks through the page's engine. Each form is its own page of the one signed-in browser session; `1` asks every question on the one form. |
| `CADRUMO_LIVE_FILED_REGISTER_QUESTIONS` | Literal['engine', 'on_screen'] | `engine` | How a sweep asks the AEAT filed-declaration register: `engine` has the page's own client engine send the form's events and falls back to the form on screen for whatever it cannot do; `on_screen` drives the form on screen throughout. |
| `CADRUMO_LIVE_FILED_REGISTER_SWEEP_WORKERS` | int | `1` | How many pages of the AEAT filed-declaration register one sweep asks on at once. Every page shares the one signed-in browser session. Asking through the page's engine takes its number of pages from `CADRUMO_LIVE_FILED_REGISTER_ENGINE_FORMS` instead. |
| `CADRUMO_LIVE_FILED_REGISTER_WALK_TIMEOUT_MS` | int | `30000` | Timeout (ms) for one AEAT filed-declaration register query for a single modelo/year. Bulk filed-history reads use this per-query budget so one slow modelo cannot block all later modelos from returning typed failures. |
| `CADRUMO_LIVE_IVA_CANCELLATION_DRAIN_MS` | int | `250` | Drain delay (ms) after a bounded live IVA read surface is cancelled, giving Playwright browser tasks time to report cancellation-only errors before the loop handler is restored. |
| `CADRUMO_LIVE_IVA_DECLARATION_CAPTURE_TIMEOUT_MS` | int | `120000` | Timeout (ms) for one Modelo 303 filed-declaration observation inside a combined live IVA filed-history read. Must be lower than the outer live IVA surface timeout so partial filed-history failures can return a structured report before the whole surface is cancelled. |
| `CADRUMO_LIVE_IVA_SURFACE_TIMEOUT_MS` | int | `180000` | Outer timeout (ms) for each live IVA read surface inside a combined remote-state acquisition. Individual browser stages have their own shorter timeouts; this bounds the whole filed-history or wallet/cartera surface. |
| `CADRUMO_LIVE_TESTS_ENABLED` | str | empty | Opt-in flag (set to '1') to run @pytest.mark.aeat_live tests against real external services |
| `CADRUMO_LIVE_TESTS_GOOGLE` | str | empty | Opt-in flag (set to '1') to run @pytest.mark.aeat_live Google (OAuth / Drive) tests against real Google services |
| `CADRUMO_LLM_CACHE_MAX_RECORDS` | int | `5000` | Maximum number of LLM response-cache entries retained; oldest excess entries are pruned |
| `CADRUMO_LLM_CACHE_RETENTION_DAYS` | int | `30` | Retention window in days for on-disk LLM response-cache entries; older entries are pruned |
| `CADRUMO_LLM_DEFAULT_TIMEOUT_S` | int | `60` | Default timeout for LLM provider calls in seconds |
| `CADRUMO_LLM_RUN_RECORD_MAX_RECORDS` | int | `5000` | Maximum number of local LLM run-record records retained; oldest excess records are pruned |
| `CADRUMO_LLM_RUN_RECORD_RETENTION_DAYS` | int | `30` | Retention window in days for local LLM run-record records; older records are pruned |
| `CADRUMO_LLM_USAGE_MAX_RECORDS` | int | `5000` | Maximum number of LLM usage records retained; oldest excess records are pruned |
| `CADRUMO_LLM_USAGE_RETENTION_DAYS` | int | `30` | Retention window in days for LLM usage records; older records are pruned |
| `CADRUMO_LLM_VISION_READ_TIMEOUT_S` | int | `300` | Deadline, in seconds, of one agent run that reads a document; larger than the general LLM timeout because a model on consumer hardware (CPU or a modest GPU) can take one to several minutes to read an invoice |
| `CADRUMO_LOG_FILE_BACKUP_COUNT` | int | `5` | Number of rotated cadrumo.log backups retained by the rotating file handler |
| `CADRUMO_LOG_FILE_LEVEL` | str | `INFO` | Log level for the file handler installed by ``cadrumo.core.logging`` |
| `CADRUMO_LOG_FILE_MAX_BYTES` | int | `10485760` | Size cap (bytes) for cadrumo.log before the rotating file handler rolls over; default 10 MiB |
| `CADRUMO_LOG_LEVEL` | str | empty | Log severity override: DEBUG, INFO, WARNING, ERROR, or CRITICAL. Log views default to INFO and use this as their initial minimum level. CLI verbosity names quiet, default, verbose, and debug remain supported. |
| `CADRUMO_LOG_ROOT_LEVEL` | str | `INFO` | Root logger level installed by ``cadrumo.core.logging`` |
| `CADRUMO_LOG_STDERR_LEVEL` | str | `ERROR` | Log level for the stderr handler installed by ``cadrumo.core.logging`` |
| `CADRUMO_OUTPUT_LANGUAGE` | OutputLanguage | `es` | Target ISO 639-1 language code for user-facing content. Invalid values coerce to None and fall back to the default. |
| `CADRUMO_PROFILE_KDF_MEASURE_CALIBRATION` | bool | `true` | Whether profile-custody KDF calibration MEASURES the parameter grid on this host. True (the default, and the only production posture) samples real supervised derivations to pick the strongest grid point that still lands inside the operator latency band. False skips the measurement loop and adopts the fixed fallback point the calibrator already falls back to when no point can be confirmed in time. Measuring can only strengthen a wrap: calibration never selects a point weaker than the fallback, so False leaves every new profile at the fallback's strength. The derivation itself is the same real Argon2id through the same supervised worker. |
| `CADRUMO_PROXY_BYPASS` | str | empty | Comma-separated list of domains to bypass the proxy |
| `CADRUMO_PROXY_PASSWORD_SECRET` | SecretStr | (secret) | Password for proxy authentication |
| `CADRUMO_PROXY_URL` | str | empty | Proxy URL (e.g., 'http://proxy.example.com:8080'); it may carry 'user:password@', and is then treated as a credential |
| `CADRUMO_PROXY_USERNAME` | str | empty | Username for proxy authentication |
| `CADRUMO_RUNS_MAX_TOTAL_BYTES` | int | `268435456` | Trace-store byte cap; after age pruning, remove oldest runs but always retain the newest |
| `CADRUMO_RUNS_RETENTION_DAYS` | int | `30` | Retention window in days for per-run trace directories; older run directories are pruned |
| `CADRUMO_SECRET_PASSPHRASE` | SecretStr | (secret) | Passphrase that derives the encrypted-secret-store master key. With the default of None, the master-key loader refuses operation on None or empty values to preserve fail-closed behaviour. The environment name CADRUMO_SECRET_PASSPHRASE belongs to the separately governed programmatic substrate; CLI secret input uses explicit stdin or descriptor channels and does not fall back to this setting. |
| `CADRUMO_STORAGE_PROVIDER_KIND` | str | `local_filesystem` | Backend for `cadrumo.adapters.outbound.storage`. Accepted values: local_filesystem (default), google_drive, in_memory. google_drive additionally requires a Google sign-in for the profile through `cadrumo-runtime config google login`. |
| `CADRUMO_STORAGE_ROOT` | Path | (derived) | The storage root: the one control over where Cadrumo stores anything. Every storage member sits at a fixed relative subpath beneath it, and the LocalFileSystemProvider backend keeps each namespace in a subdirectory of it. It must be an absolute directory; a relative value is refused. Unset, it is the per-user, per-channel application-data directory. |
| `CADRUMO_WALLET_DIAGNOSTIC_DUMP_DIR` | Path | unset | Opt-in diagnostic capture directory for the IVA compensation wallet (cartera) read. The ``None`` default disables capture and is the only production posture: with it unset the wallet read path is byte-for-byte unchanged. When set via ``CADRUMO_WALLET_DIAGNOSTIC_DUMP_DIR`` the read writes one redacted structural-shape summary per captured page and frame (URL without query, heading/table/form/input counts, form action paths, input identifiers, and a content hash) to this directory so AEAT DOM drift on the cartera surface can be diagnosed offline. It never writes raw HTML, frame HTML, screenshots, input values, or wallet amounts, so the capture carries no live taxpayer figures; it is written only to this operator-chosen directory and must never be committed or reused as a fixture without sanitisation. |
| `CADRUMO_WALLET_DIAGNOSTIC_RETENTION_DAYS` | int | `30` | Retention window in days for wallet diagnostic dump files; when the opt-in dump directory is configured, dump files older than this are pruned |
| `FINANCIAL_BASE_CURRENCY` | str | `EUR` | Fallback ISO 4217 currency used when a financial source omits a per-row currency |
| `FINANCIAL_DEFAULT_CSV_ENCODING` | str | `utf-8` | Preferred encoding attempted first when decoding financial CSV sources |
| `NO_COLOR` | bool | `false` | Disable ANSI colour output regardless of TTY state. Mirrors the widely-adopted no-color.org convention via the NO_COLOR environment variable; pydantic-settings reads NO_COLOR (uppercased field name) out of os.environ on Settings() instantiation, so the no-color convention is honoured without per-call-site os.environ reads. |
| `SITE_HEALTH_PROBE_URL` | str | (derived) | AEAT Sede URL the site-health probe navigates to |
| `SITE_HEALTH_RATE_LIMIT_RETRY_AFTER_DEFAULT` | int | `300` | Fallback Retry-After seconds when a 429/503 omits the header |

Secrets are never printed by the application and are marked `(secret)` above. Defaults marked `(derived)` are computed from the storage root or project location at runtime.

## Installed package

An installed Cadrumo package defines the process environment of each program it ships before Python starts, from the launch profile that program was built with. Unless its profile starts from its caller's whole environment, a program passes only the names its profile lists. Every other name in the environment you start it with is dropped, so setting a name that a program's profile does not list has no effect on that program. A run from a source checkout, `pip` or `uvx` uses no package: the table above applies to it and this section does not. The desktop application and the background manager define the environment of the programs they start from the same profiles.

### Name groups

A profile passes whole groups of names from its caller.

| Group | Names |
| --- | --- |
| `presentation` | `CADRUMO_LOG_LEVEL`, `CADRUMO_LOG_STDERR_LEVEL`, `CADRUMO_LOG_FILE_LEVEL`, `CADRUMO_LOG_ROOT_LEVEL`, `CADRUMO_OUTPUT_LANGUAGE`, `NO_COLOR`, `CADRUMO_FORCE_COLOR`, `CADRUMO_CERT_WARN_DAYS`, `CADRUMO_CERT_CRITICAL_DAYS` |
| `remote` | `CADRUMO_CLAVE_MOVIL_TIMEOUT_MS`, `CADRUMO_CLAVE_PERMANENTE_TIMEOUT_MS`, `CADRUMO_BROWSER_HEADLESS`, `CADRUMO_BROWSER_VIEWPORT_WIDTH`, `CADRUMO_BROWSER_VIEWPORT_HEIGHT`, `CADRUMO_BROWSER_NAVIGATION_TIMEOUT_MS`, `CADRUMO_BROWSER_FORM_INTERACTION_TIMEOUT_MS`, `CADRUMO_BROWSER_SELECTOR_PROBE_TIMEOUT_MS`, `CADRUMO_BROWSER_VER_CLICK_TIMEOUT_MS`, `CADRUMO_BROWSER_BUSCAR_SETTLE_MS`, `CADRUMO_BROWSER_CLOSE_TIMEOUT_MS`, `CADRUMO_LIVE_FILED_REGISTER_WALK_TIMEOUT_MS`, `CADRUMO_LIVE_FILED_REGISTER_SWEEP_WORKERS`, `CADRUMO_LIVE_FILED_REGISTER_QUESTIONS`, `CADRUMO_LIVE_IVA_SURFACE_TIMEOUT_MS`, `CADRUMO_LIVE_IVA_DECLARATION_CAPTURE_TIMEOUT_MS`, `CADRUMO_LIVE_IVA_CANCELLATION_DRAIN_MS`, `SITE_HEALTH_RATE_LIMIT_RETRY_AFTER_DEFAULT`, `CADRUMO_FX_RATE_LOOKUP_TIMEOUT_S`, `CADRUMO_LLM_DEFAULT_TIMEOUT_S`, `CADRUMO_LLM_VISION_READ_TIMEOUT_S` |
| `package` | `CADRUMO_CLI_REVEAL_IDENTIFIERS`, `CADRUMO_EXTERNAL_BIN_DIRS` |

### Operating-system names

A profile starts from the operating-system groups it lists, taken from its caller's environment. Windows compares names without regard to case.

| Group | Windows | Linux and macOS |
| --- | --- | --- |
| `system` | `SYSTEMROOT`, `SYSTEMDRIVE`, `WINDIR`, `PATHEXT`, `NUMBER_OF_PROCESSORS`, `PROCESSOR_ARCHITECTURE`, `OS`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH`, `LOCALAPPDATA`, `APPDATA`, `PROGRAMDATA`, `PROGRAMFILES`, `PROGRAMFILES(X86)`, `COMMONPROGRAMFILES`, `USERNAME`, `USERDOMAIN` | `HOME`, `USER`, `LOGNAME`, `LANG`, `LC_ALL`, `LC_CTYPE`, `TZ` |
| `session` | `COMSPEC`, `COMPUTERNAME`, `PUBLIC`, `ALLUSERSPROFILE`, `PROGRAMW6432`, `COMMONPROGRAMFILES(X86)`, `COMMONPROGRAMW6432`, `PROCESSOR_IDENTIFIER`, `PROCESSOR_LEVEL`, `PROCESSOR_REVISION`, `LOGONSERVER`, `SESSIONNAME`, `USERDOMAIN_ROAMINGPROFILE` | `SHELL`, `LC_COLLATE`, `LC_MESSAGES`, `LC_MONETARY`, `LC_NUMERIC`, `LC_TIME`, `XDG_RUNTIME_DIR`, `XDG_DATA_HOME`, `DBUS_SESSION_BUS_ADDRESS` |
| `terminal` | `TERM`, `COLORTERM`, `COLUMNS`, `LINES`, `WT_SESSION`, `WT_PROFILE_ID`, `TERM_PROGRAM`, `TERM_PROGRAM_VERSION` | `TERM`, `COLORTERM`, `COLUMNS`, `LINES`, `TERM_PROGRAM`, `TERM_PROGRAM_VERSION` |
| `display` | none | `DISPLAY`, `WAYLAND_DISPLAY`, `XAUTHORITY`, `XDG_SESSION_TYPE`, `XDG_CURRENT_DESKTOP` |
| `network` | `HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY`, `ALL_PROXY`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE` | `HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY`, `ALL_PROXY`, `http_proxy`, `https_proxy`, `no_proxy`, `all_proxy`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE` |

### Programs

Each profile belongs to one program. The host validates a launch parameter against its kind before Python starts: a `directory` is an existing absolute directory, a `port` is an integer from 0 to 65535, an `executable` is an existing absolute file that is not a batch file, and a `descriptor` is a positive integer. Any other kind must be non-empty. In an invocation, `<name:kind>` stands for a value the host checks by kind: a `handle` is a Windows handle number, a `descriptor` is a file descriptor number and a `revision` is opaque text of 1 to 128 ASCII letters, digits, underscores, dots and hyphens that starts with a letter, a digit or an underscore. `[--flag <name:kind>]` stands for an option that is either present with its value or absent. Options come last, in the order shown, each at most once; an unknown flag, a flag without a valid value, a reordered flag or a trailing argument leaves the invocation undeclared.

#### `python`

- **Program:** `python`
- **Started with:** any arguments
- **Starts from:** only the operating-system groups `system`, `session`, `terminal`, `display` and `network`
- **Passes from its caller:** the name groups `presentation`, `remote` and `package` and the names `CADRUMO_PROXY_URL`, `CADRUMO_PROXY_USERNAME`, `CADRUMO_PROXY_BYPASS`, `CADRUMO_EVIDENCE_CLOUD_UPLOAD_PERMITTED` and `CADRUMO_EVIDENCE_OFF_HOST_BARRED`
- **Accepts from its parent:** `CADRUMO_PROFILE_ROOT` (directory, optional)
- **Sets itself:** `CADRUMO_STORAGE_ROOT` to the storage root the package's rule resolves (an absolute value you set wins, otherwise the per-user, per-channel default), `TEMP`, `TMP` and `TMPDIR` to the temporary-files location beneath the storage root and `CADRUMO_AUTHORITY_ROOT` to the package's registry authority
- **Search path (`PATH`):** set by the package to the directory of the package's interpreter; the existing absolute directories `CADRUMO_EXTERNAL_BIN_DIRS` names; the package's native program directory; those of the usual installation directories that exist (`%USERPROFILE%\.local\bin` on Windows, `%USERPROFILE%\scoop\shims` on Windows, `%APPDATA%\npm` on Windows, `$HOME/.local/bin` on Linux and macOS, `/usr/local/bin` on Linux and macOS and `/opt/homebrew/bin` on macOS); the system directory (`%SYSTEMROOT%\System32` on Windows, `/usr/bin` and `/bin` elsewhere), in that order

#### `kdf-child`

- **Program:** `python`
- **Started with:** `-S -m cadrumo.adapters.persistence.storage.custody.kdf_worker --request-handle <request:handle> --result-handle <result:handle>` on Windows; `-m cadrumo.adapters.persistence.storage.custody.kdf_worker --request-fd <request:descriptor> --result-fd <result:descriptor> --descriptor-bound <bound:descriptor>` on Linux and macOS; `-S -m cadrumo.adapters.persistence.storage.custody.kdf_worker --request-fd <request:descriptor> --result-fd <result:descriptor> --descriptor-bound <bound:descriptor>` on Linux and macOS
- **Starts from:** its caller's whole environment, unchanged
- **Sets itself:** nothing
- **Search path (`PATH`):** left as its caller sets it

#### `aeat`

- **Program:** `aeat`
- **Started with:** any arguments
- **Starts from:** only the operating-system groups `system`, `session`, `terminal`, `display` and `network`
- **Passes from its caller:** the name groups `presentation`, `remote` and `package`
- **Accepts from its parent:** `CADRUMO_PROFILE_ROOT` (directory, optional)
- **Sets itself:** `CADRUMO_STORAGE_ROOT` to the storage root the package's rule resolves (an absolute value you set wins, otherwise the per-user, per-channel default), `TEMP`, `TMP` and `TMPDIR` to the temporary-files location beneath the storage root and `CADRUMO_AUTHORITY_ROOT` to the package's registry authority
- **Search path (`PATH`):** set by the package to the directory of the package's interpreter; the existing absolute directories `CADRUMO_EXTERNAL_BIN_DIRS` names; the package's native program directory; those of the usual installation directories that exist (`%USERPROFILE%\.local\bin` on Windows, `%USERPROFILE%\scoop\shims` on Windows, `%APPDATA%\npm` on Windows, `$HOME/.local/bin` on Linux and macOS, `/usr/local/bin` on Linux and macOS and `/opt/homebrew/bin` on macOS); the system directory (`%SYSTEMROOT%\System32` on Windows, `/usr/bin` and `/bin` elsewhere), in that order

#### `cadrumo-mcp`

- **Program:** `cadrumo-mcp`
- **Started with:** any arguments
- **Starts from:** only the operating-system groups `system`, `session`, `terminal`, `display` and `network`
- **Passes from its caller:** the name groups `presentation`, `remote` and `package`
- **Accepts from its parent:** `CADRUMO_PROFILE_ROOT` (directory, optional)
- **Sets itself:** `CADRUMO_STORAGE_ROOT` to the storage root the package's rule resolves (an absolute value you set wins, otherwise the per-user, per-channel default), `TEMP`, `TMP` and `TMPDIR` to the temporary-files location beneath the storage root and `CADRUMO_AUTHORITY_ROOT` to the package's registry authority
- **Search path (`PATH`):** set by the package to the directory of the package's interpreter; the existing absolute directories `CADRUMO_EXTERNAL_BIN_DIRS` names; the package's native program directory; those of the usual installation directories that exist (`%USERPROFILE%\.local\bin` on Windows, `%USERPROFILE%\scoop\shims` on Windows, `%APPDATA%\npm` on Windows, `$HOME/.local/bin` on Linux and macOS, `/usr/local/bin` on Linux and macOS and `/opt/homebrew/bin` on macOS); the system directory (`%SYSTEMROOT%\System32` on Windows, `/usr/bin` and `/bin` elsewhere), in that order

#### `cadrumo-mcp-door`

- **Program:** `cadrumo-mcp-door`
- **Started with:** any arguments
- **Starts from:** only the operating-system groups `system`, `session` and `network`
- **Passes from its caller:** the name groups `presentation` and `package`
- **Sets itself:** `CADRUMO_STORAGE_ROOT` to the storage root the package's rule resolves (an absolute value you set wins, otherwise the per-user, per-channel default), `TEMP`, `TMP` and `TMPDIR` to the temporary-files location beneath the storage root and `CADRUMO_AUTHORITY_ROOT` to the package's registry authority
- **Search path (`PATH`):** set by the package to the directory of the package's interpreter; the existing absolute directories `CADRUMO_EXTERNAL_BIN_DIRS` names; the package's native program directory; those of the usual installation directories that exist (`%USERPROFILE%\.local\bin` on Windows, `%USERPROFILE%\scoop\shims` on Windows, `%APPDATA%\npm` on Windows, `$HOME/.local/bin` on Linux and macOS, `/usr/local/bin` on Linux and macOS and `/opt/homebrew/bin` on macOS); the system directory (`%SYSTEMROOT%\System32` on Windows, `/usr/bin` and `/bin` elsewhere), in that order

#### `cadrumo-runtime`

- **Program:** `cadrumo-runtime`
- **Started with:** any arguments
- **Starts from:** only the operating-system groups `system`, `session`, `display` and `network`
- **Passes from its caller:** the names `CADRUMO_CLI_REVEAL_IDENTIFIERS`, `CADRUMO_LOG_FILE_LEVEL`, `CADRUMO_LOG_ROOT_LEVEL`, `CADRUMO_PROXY_URL`, `CADRUMO_PROXY_USERNAME`, `CADRUMO_PROXY_BYPASS`, `CADRUMO_EVIDENCE_CLOUD_UPLOAD_PERMITTED` and `CADRUMO_EVIDENCE_OFF_HOST_BARRED`
- **Sets itself:** `CADRUMO_STORAGE_ROOT` to the storage root the package's rule resolves (an absolute value you set wins, otherwise the per-user, per-channel default), `TEMP`, `TMP` and `TMPDIR` to the temporary-files location beneath the storage root and `CADRUMO_AUTHORITY_ROOT` to the package's registry authority
- **Search path (`PATH`):** set by the package to the directory of the package's interpreter; the package's native program directory; the system directory (`%SYSTEMROOT%\System32` on Windows, `/usr/bin` and `/bin` elsewhere), in that order

#### `cadrumo-agent-service`

- **Program:** `cadrumo-agent-service`
- **Started with:** any arguments
- **Starts from:** only the operating-system groups `system`, `session`, `display` and `network`
- **Passes from its caller:** the name groups `presentation` and `package` and the names `CADRUMO_EVIDENCE_CLOUD_UPLOAD_PERMITTED` and `CADRUMO_EVIDENCE_OFF_HOST_BARRED`
- **Accepts from its parent:** `CADRUMO_LOCAL_AI_DEMAND_PIPE` (text, optional) and `CADRUMO_LOCAL_AI_DEMAND_SERVERS` (text, optional)
- **Sets itself:** `CADRUMO_STORAGE_ROOT` to the storage root the package's rule resolves (an absolute value you set wins, otherwise the per-user, per-channel default), `TEMP`, `TMP` and `TMPDIR` to the temporary-files location beneath the storage root, `CADRUMO_AUTHORITY_ROOT` to the package's registry authority, `CADRUMO_PACKAGE_AGENT_EXECUTABLE` to the path of the `cadrumo-agent` program, `CADRUMO_PACKAGE_RELAY_EXECUTABLE` to the path of the `cadrumo-mcp` program, `CADRUMO_PACKAGE_AEAT_EXECUTABLE` to the path of the `aeat` program and `CADRUMO_PACKAGE_PYTHON_EXECUTABLE` to the path of the `python` program
- **Search path (`PATH`):** set by the package to the directory of the package's interpreter; the existing absolute directories `CADRUMO_EXTERNAL_BIN_DIRS` names; the package's native program directory; those of the usual installation directories that exist (`%USERPROFILE%\.local\bin` on Windows, `%USERPROFILE%\scoop\shims` on Windows, `%APPDATA%\npm` on Windows, `$HOME/.local/bin` on Linux and macOS, `/usr/local/bin` on Linux and macOS and `/opt/homebrew/bin` on macOS); the system directory (`%SYSTEMROOT%\System32` on Windows, `/usr/bin` and `/bin` elsewhere), in that order

#### `agent-gateway`

- **Program:** `cadrumo-agent`
- **Started with:** `-m cadrumo_agent.cli.main serve`; `-m cadrumo_agent.cli.main stores-state`; `-m cadrumo_agent.cli.main preflight`; `-m cadrumo_agent.cli.main setup`; `-m cadrumo_agent.cli.main migrate [--expect-from <expected_from:revision>] [--expect-head <expected_head:revision>]`; `-m cadrumo_agent.cli.main version --json`
- **Starts from:** only the operating-system group `system`
- **Passes from its caller:** the names `CADRUMO_EXTERNAL_BIN_DIRS` and every name that starts with `CADRUMO_AGENT_` except `CADRUMO_AGENT_ENV_FILE`, `CADRUMO_AGENT_HOSTED_CLI_EXECUTABLE` and `CADRUMO_AGENT_HOSTED_PYTHON_EXECUTABLE`
- **Accepts from its parent:** `CADRUMO_STORAGE_ROOT` (directory, optional), `CADRUMO_PROFILE_ROOT` (directory, optional), `CADRUMO_AGENT_HOSTED_ROOT` (directory, optional), `CADRUMO_AGENT_PORT` (port, optional) and `CADRUMO_AGENT_WORKER_PORT` (port, optional)
- **Sets itself:** `TEMP`, `TMP` and `TMPDIR` to the temporary-files location beneath the storage root and `CADRUMO_AUTHORITY_ROOT` to the package's registry authority
- **Search path (`PATH`):** set by the package to the directory of the package's interpreter; the existing absolute directories `CADRUMO_EXTERNAL_BIN_DIRS` names; the package's native program directory; those of the usual installation directories that exist (`%USERPROFILE%\.local\bin` on Windows, `%USERPROFILE%\scoop\shims` on Windows, `%APPDATA%\npm` on Windows, `$HOME/.local/bin` on Linux and macOS, `/usr/local/bin` on Linux and macOS and `/opt/homebrew/bin` on macOS); the system directory (`%SYSTEMROOT%\System32` on Windows, `/usr/bin` and `/bin` elsewhere), in that order

#### `agent-worker`

- **Program:** `cadrumo-agent`
- **Started with:** `-m cadrumo_agent.worker`; `-m cadrumo_agent.providers._tool_bridge_stdio <scope:revision>`
- **Starts from:** only the operating-system group `system`
- **Passes from its caller:** the names `CADRUMO_EXTERNAL_BIN_DIRS` and every name that starts with `CADRUMO_AGENT_` except `CADRUMO_AGENT_ENV_FILE`, `CADRUMO_AGENT_HOSTED_CLI_EXECUTABLE` and `CADRUMO_AGENT_HOSTED_PYTHON_EXECUTABLE`
- **Accepts from its parent:** `CADRUMO_STORAGE_ROOT` (directory, optional), `CADRUMO_PROFILE_ROOT` (directory, optional), `CADRUMO_AGENT_HOSTED_ROOT` (directory, optional), `CADRUMO_AGENT_PORT` (port, optional) and `CADRUMO_AGENT_WORKER_PORT` (port, optional)
- **Sets itself:** `TEMP`, `TMP` and `TMPDIR` to the temporary-files location beneath the storage root and `CADRUMO_AUTHORITY_ROOT` to the package's registry authority
- **Search path (`PATH`):** set by the package to the directory of the package's interpreter; the existing absolute directories `CADRUMO_EXTERNAL_BIN_DIRS` names; the package's native program directory; those of the usual installation directories that exist (`%USERPROFILE%\.local\bin` on Windows, `%USERPROFILE%\scoop\shims` on Windows, `%APPDATA%\npm` on Windows, `$HOME/.local/bin` on Linux and macOS, `/usr/local/bin` on Linux and macOS and `/opt/homebrew/bin` on macOS); the system directory (`%SYSTEMROOT%\System32` on Windows, `/usr/bin` and `/bin` elsewhere), in that order

#### `agent-providers`

- **Program:** `cadrumo-agent`
- **Started with:** `-m cadrumo_agent.cli.main providers --declared --json`; `-m cadrumo_agent.cli.main auth providers --json`; `-m cadrumo_agent.cli.main auth providers --interface gui --json`
- **Starts from:** only the operating-system group `system`
- **Passes from its caller:** nothing beyond its operating-system groups
- **Sets itself:** nothing
- **Search path (`PATH`):** set by the package to the directory of the package's interpreter; the package's native program directory; the system directory (`%SYSTEMROOT%\System32` on Windows, `/usr/bin` and `/bin` elsewhere), in that order

#### `agent-auth`

- **Program:** `cadrumo-agent`
- **Started with:** `-m cadrumo_agent.cli.main auth status --json --causes`; `-m cadrumo_agent.cli.main auth login --provider <provider:identifier>`; `-m cadrumo_agent.cli.main auth login --provider <provider:identifier> --device`; `-m cadrumo_agent.cli.main auth logout --provider <provider:identifier>`; `-m cadrumo_agent.cli.main auth connect --provider <provider:identifier> --method browser --timeout 300 --causes`; `-m cadrumo_agent.cli.main auth connect --provider <provider:identifier> --method device --timeout 300 --causes`; `-m cadrumo_agent.cli.main auth connect --provider <provider:identifier> --method browser-code --timeout 300 --causes`
- **Starts from:** only the operating-system groups `system`, `session`, `terminal`, `display` and `network`
- **Passes from its caller:** the names `CADRUMO_EXTERNAL_BIN_DIRS`
- **Accepts from its parent:** `CADRUMO_AGENT_HOSTED_ROOT` (directory, required) and `CADRUMO_AGENT_AUTH_BROWSER_EXECUTABLE` (executable, optional)
- **Sets itself:** `TEMP`, `TMP` and `TMPDIR` to the temporary-files location beneath the storage root
- **Search path (`PATH`):** set by the package to the directory of the package's interpreter; the existing absolute directories `CADRUMO_EXTERNAL_BIN_DIRS` names; the package's native program directory; those of the usual installation directories that exist (`%USERPROFILE%\.local\bin` on Windows, `%USERPROFILE%\scoop\shims` on Windows, `%APPDATA%\npm` on Windows, `$HOME/.local/bin` on Linux and macOS, `/usr/local/bin` on Linux and macOS and `/opt/homebrew/bin` on macOS); the system directory (`%SYSTEMROOT%\System32` on Windows, `/usr/bin` and `/bin` elsewhere), in that order

To sign in by hand when the desktop application's sign-in fails, run `cadrumo-agent-service provider-login --provider <provider>`; see [Sign in to an AI provider by hand](../how-to/sign-in-to-an-ai-provider-by-hand.md).

### Names only the package declares

The settings table above does not list these names.

| Name | Kind | What it is |
| --- | --- | --- |
| `CADRUMO_AGENT_AUTH_BROWSER_EXECUTABLE` | executable | a launch parameter its parent supplies |
| `CADRUMO_AGENT_HOSTED_ROOT` | directory | a launch parameter its parent supplies |
| `CADRUMO_AGENT_PORT` | port | a launch parameter its parent supplies |
| `CADRUMO_AGENT_WORKER_PORT` | port | a launch parameter its parent supplies |
| `CADRUMO_EXTERNAL_BIN_DIRS` | directory_list | a package-owned override |
| `CADRUMO_FIXED_CLOCK_INSTANT` | text | a launch parameter its parent supplies |
| `CADRUMO_FIXED_CLOCK_ROOT` | directory | a launch parameter its parent supplies |
| `CADRUMO_GOOGLE_OAUTH_CLIENT_JSON` | text | a package fact the host sets |
| `CADRUMO_LOCAL_AI_DEMAND_PIPE` | text | a launch parameter its parent supplies |
| `CADRUMO_LOCAL_AI_DEMAND_SERVERS` | text | a launch parameter its parent supplies |
| `CADRUMO_PACKAGE_AEAT_EXECUTABLE` | executable | a package fact the host sets |
| `CADRUMO_PACKAGE_AGENT_EXECUTABLE` | executable | a package fact the host sets |
| `CADRUMO_PACKAGE_PYTHON_EXECUTABLE` | executable | a package fact the host sets |
| `CADRUMO_PACKAGE_RELAY_EXECUTABLE` | executable | a package fact the host sets |
| `CADRUMO_PROFILE_ROOT` | directory | a launch parameter its parent supplies |
| `TEMP` | directory | set by the program's host from its resolution |
| `TMP` | directory | set by the program's host from its resolution |
| `TMPDIR` | directory | set by the program's host from its resolution |

### Refused launches

A program whose profile refuses a launch exits with status 125 before Python starts. Its last line on standard error is one JSON object, `{"native_refusal": "<code>", "subject": "<name>"}`, where the subject is a variable name or a program and never a value. The code is one of:

- `launch_value_missing`: a required launch parameter is absent.
- `launch_value_malformed`: a launch parameter fails the check its kind declares.
- `invocation_undeclared`: the program was started with arguments its table does not declare.

A program the installed package cannot start exits with status 119 before Python starts, with the same last line on standard error, where the subject names the program and the code is one of the following. Reinstalling Cadrumo repairs each:

- `installation_damaged`: a file the installed package needs to start the program is missing or unusable.
- `package_unavailable`: the installed package is being replaced or removed and cannot start programs.
- `runtime_incompatible`: the package's bundled Python does not match the one the package was built with.

`cadrumo-agent` accepts only the invocations its profiles list above and refuses every other, so it does not serve as a general interpreter.
