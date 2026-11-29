"""Secret-free, exact-profile instructions for the person's AEAT setup.

The handoff names the one next step from backend facts: the protected access
editor while a sign-in requirement is missing, AEAT session acquisition once
access is complete but the profile holds no valid AEAT session, and nothing
once a valid session exists. The session fact is read locally and never
contacts AEAT.
"""

from __future__ import annotations

from typing import Final, Literal

from pydantic import BaseModel, model_validator

from cadrumo_client.contracts.navigation import view_link

from ...core.auth_provider import AuthProviderKind
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from .sync_readiness import AuthSyncReadiness
from .sync_requirement_text import sync_requirement_reason


class AuthSetupRequirement(BaseModel):
    """One missing prerequisite, explained without disclosing its value."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    field: str
    explanation: str
    secret: bool


type AuthSetupNextStep = Literal["configure_access", "sign_in", "none"]
"""What the person, or the agent inside their profile, does next for AEAT access.

``configure_access`` opens the person's access editor; ``sign_in`` starts
``auth.session.acquire`` with the configured method; ``none`` needs nothing.
"""

AUTH_SESSION_ACQUIRE_DEFINITION: Final = "auth.session.acquire"
_ACCESS_EDITOR_VIEW: Final = "profile/aeat-access"


class AuthSetupHandoff(BaseModel):
    """A navigation offer, never permission to configure credentials."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["aeat_authentication"] = "aeat_authentication"
    next_step: AuthSetupNextStep
    url: str | None
    """The access editor's view link, served only while access must be configured."""
    next_definition: Literal["auth.session.acquire"] | None
    """The operation the sign-in step starts; served only for ``sign_in``."""
    documentation_path: Literal["how-to/authenticate-with-aeat"] = "how-to/authenticate-with-aeat"
    supported_methods: tuple[AuthProviderKind, ...]
    missing: tuple[AuthSetupRequirement, ...]
    resume_definition: Literal["auth.local-read"] = "auth.local-read"
    resume_kind: Literal["setup"] = "setup"

    @model_validator(mode="after")
    def _one_consistent_step(self) -> AuthSetupHandoff:
        """Refuse a step whose editor link, operation or missing list says another step."""
        configure = self.next_step == "configure_access"
        if (
            (bool(self.missing) and not configure)
            or (self.url is not None) != configure
            or (self.next_definition is not None) != (self.next_step == "sign_in")
        ):
            raise ValueError("setup handoff step disagrees with its facts")
        return self


def auth_setup_next_step(readiness: AuthSyncReadiness, *, aeat_session_valid: bool) -> AuthSetupNextStep:
    """Name the next step: configure while a requirement is missing, then sign in, then nothing."""
    if not readiness.ready:
        return "configure_access"
    return "none" if aeat_session_valid else "sign_in"


def auth_setup_handoff(readiness: AuthSyncReadiness, *, aeat_session_valid: bool) -> AuthSetupHandoff:
    """Build a bounded handoff from the saved method's actual requirements and the local session fact."""
    missing = tuple(
        AuthSetupRequirement(field=item.field, explanation=sync_requirement_reason(item.reason), secret=item.secret)
        for item in readiness.requirements
        if not item.satisfied
    )
    step = auth_setup_next_step(readiness, aeat_session_valid=aeat_session_valid)
    return AuthSetupHandoff(
        next_step=step,
        url=view_link(_ACCESS_EDITOR_VIEW) if step == "configure_access" else None,
        next_definition=AUTH_SESSION_ACQUIRE_DEFINITION if step == "sign_in" else None,
        supported_methods=tuple(AuthProviderKind),
        missing=missing,
    )
