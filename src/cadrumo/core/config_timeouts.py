"""Browser-automation, live-IVA, and exchange-rate timeout settings.

Split from :mod:`core.config` to keep that module within the line budget.
:class:`~core.config.Settings` inherits these fields, so every timeout
still reads the same ``CADRUMO_*`` environment variable by field name and is
unchanged at runtime.

The browser cleanup and Cl@ve approval budgets are consumed by
:class:`~adapters.outbound.aeat.auth.clave_movil.ClaveMovilAuthProvider`.
The live IVA surface, filed-register, and cancellation-drain budgets are
consumed by :mod:`application.live.iva_remote_state` and
:mod:`application.live.filed_data_capture`. The exchange-rate lookup budget is
consumed by :class:`~adapters.outbound.fx.ecb_provider.EcbReferenceRateProvider`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings


class CadrumoTimeoutSettings(BaseSettings):
    """Playwright browser-stage and live-IVA surface timeout fields.

    :class:`~core.config.Settings` mixes in this base class so these fields
    remain part of the central environment authority while the timeout catalogue
    stays separated from the rest of the settings facade.
    """

    cadrumo_browser_navigation_timeout_ms: int = Field(
        default=30_000,
        gt=0,
        description="Default Playwright navigation timeout (milliseconds) for AEAT sede pages",
    )
    cadrumo_browser_form_interaction_timeout_ms: int = Field(
        default=10_000,
        gt=0,
        description="Timeout for individual form interactions (fill/click/wait) in milliseconds",
    )
    cadrumo_browser_ver_click_timeout_ms: int = Field(
        default=15_000,
        gt=0,
        description="Timeout (ms) for the AEAT declarations 'Ver' button click and navigation",
    )
    cadrumo_browser_buscar_settle_ms: int = Field(
        default=3_000,
        gt=0,
        description="Settle delay (ms) after the AEAT 'Buscar' button before reading the results table",
    )
    cadrumo_browser_selector_probe_timeout_ms: int = Field(
        default=2_500,
        gt=0,
        description="Selector visibility probe timeout (ms) used by GROI/NIF-IVA check stages",
    )
    cadrumo_browser_close_timeout_ms: int = Field(
        default=5_000,
        gt=0,
        description=(
            "Best-effort timeout (ms) for Playwright browser context/session cleanup during AEAT live "
            "auth and read flows. Cleanup must not leave a command hanging after the primary operation "
            "has already failed or timed out."
        ),
    )
    cadrumo_live_iva_surface_timeout_ms: int = Field(
        default=180_000,
        gt=0,
        description=(
            "Outer timeout (ms) for each live IVA read surface inside a combined remote-state "
            "acquisition. Individual browser stages have their own shorter timeouts; this bounds "
            "the whole filed-history or wallet/cartera surface."
        ),
    )
    cadrumo_live_iva_declaration_capture_timeout_ms: int = Field(
        default=120_000,
        gt=0,
        description=(
            "Timeout (ms) for one Modelo 303 filed-declaration observation inside a combined "
            "live IVA filed-history read. Must be lower than the outer live IVA surface timeout "
            "so partial filed-history failures can return a structured report before the whole "
            "surface is cancelled."
        ),
    )
    cadrumo_live_filed_register_walk_timeout_ms: int = Field(
        default=30_000,
        gt=0,
        description=(
            "Timeout (ms) for one AEAT filed-declaration register query for a single modelo/year. "
            "Bulk filed-history reads use this per-query budget so one slow modelo cannot block "
            "all later modelos from returning typed failures."
        ),
    )
    cadrumo_live_filed_register_sweep_workers: int = Field(
        default=1,
        ge=1,
        le=8,
        description=(
            "How many pages of the AEAT filed-declaration register one sweep asks on at once. "
            "Every page shares the one signed-in browser session. Asking through the page's "
            "engine takes its number of pages from `CADRUMO_LIVE_FILED_REGISTER_ENGINE_FORMS` instead."
        ),
    )
    cadrumo_live_filed_register_questions: Literal["engine", "on_screen"] = Field(
        default="engine",
        description=(
            "How a sweep asks the AEAT filed-declaration register: `engine` has the page's own "
            "client engine send the form's events and falls back to the form on screen for "
            "whatever it cannot do; `on_screen` drives the form on screen throughout."
        ),
    )
    cadrumo_live_filed_register_engine_forms: int = Field(
        default=3,
        ge=1,
        le=8,
        description=(
            "How many forms of the AEAT filed-declaration register one sweep asks on at once when it asks "
            "through the page's engine. Each form is its own page of the one signed-in browser session; "
            "`1` asks every question on the one form."
        ),
    )
    cadrumo_live_filed_register_concurrent_downloads: int = Field(
        default=4,
        ge=1,
        le=8,
        description=(
            "How many filed returns have their documents downloaded at once while the register form goes on "
            "to the next return. `1` downloads each return's documents in place, before the form moves on."
        ),
    )
    cadrumo_live_iva_cancellation_drain_ms: int = Field(
        default=250,
        ge=0,
        description=(
            "Drain delay (ms) after a bounded live IVA read surface is cancelled, giving Playwright "
            "browser tasks time to report cancellation-only errors before the loop handler is restored."
        ),
    )
    cadrumo_fx_rate_lookup_timeout_s: int = Field(
        default=15,
        gt=0,
        description=(
            "Timeout (seconds) for one ECB euro reference-rate request: the reference-rate history "
            "file, or one calendar year of a currency the file has no column for. It bounds a single "
            "such request rather than a whole ledger import."
        ),
    )
