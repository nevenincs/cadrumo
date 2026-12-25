"""When and why a person's sign-in ends by time, as the runtime announces it before and says it after.

Nothing here is authority. The runtime ends a session by its own clock whether
or not anyone received or answered a signal.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from cadrumo.core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from cadrumo.core.time.utc import UtcInstant

SIGN_OUT_LEAD_SECONDS: Final = 120
"""How long before a sign-out by time the runtime announces it, to the person and to the agent alike."""


class SignOutReason(StrEnum):
    """Which limit ends the sign-in."""

    IDLE = "idle"
    """The person gave no input, and no run held the sign-in, for the idle limit."""
    ABSOLUTE_LIMIT = "absolute_limit"
    """The sign-in reached its longest duration, which a run cannot move."""


class SignOutSignal(BaseModel):
    """A sign-out by time is approaching, or the one announced under this id is withdrawn.

    It names no profile, person or session and carries no secret. A withdrawal
    repeats the reason and the deadline it withdraws. ``seconds_left`` counts
    from the moment the signal was made to ``deadline``.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    signal_id: UUID
    kind: Literal["approaching", "withdrawn"]
    reason: SignOutReason
    deadline: UtcInstant
    seconds_left: int = Field(ge=0)


class SignInExpiry(BaseModel):
    """The limit that ended the last sign-in, and how long that limit is."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    reason: SignOutReason
    limit_minutes: int = Field(ge=1)
