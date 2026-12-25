"""Announce a person's sign-out by time before it happens, and withdraw it when it no longer will.

An announcement moves no deadline and is no authority: the lease ends by its
own expiry whether or not anyone heard. The announced instant is part of the
owner's revalidation schedule, so nothing polls for it.
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from cadrumo_client.contracts.sign_out_signal import SignOutReason, SignOutSignal

from .session_authority_core import SessionAuthorityCore


class SessionAuthoritySignOut(SessionAuthorityCore):
    """Keep at most one announced sign-out, for the person's lease that ends first."""

    def _review_sign_out(self, now: datetime) -> None:
        """Announce, replace or withdraw the sign-out the current leases call for; the caller holds the guard."""
        lease = min(self._human_roots(), key=lambda root: root.expires_at, default=None)
        due: tuple[datetime, SignOutReason] | None = None
        if lease is not None and now < lease.expires_at <= now + self._sign_out_lead():
            limit = self._human_limits.get(lease.session_id)
            absolute = limit is not None and limit.ends_session
            due = lease.expires_at, SignOutReason.ABSOLUTE_LIMIT if absolute else SignOutReason.IDLE
        announced = self.sign_out_signal
        if announced is not None:
            if due == (announced.deadline, announced.reason):
                return
            self.sign_out_signal = None
            if now < announced.deadline:
                self._signal_sign_out(
                    announced.model_copy(
                        update={"kind": "withdrawn", "seconds_left": int((announced.deadline - now).total_seconds())}
                    )
                )
        if due is not None:
            deadline, reason = due
            self.sign_out_signal = SignOutSignal(
                signal_id=uuid4(),
                kind="approaching",
                reason=reason,
                deadline=deadline,
                seconds_left=int((deadline - now).total_seconds()),
            )
            self._signal_sign_out(self.sign_out_signal)

    def _signal_sign_out(self, signal: SignOutSignal) -> None:
        if self._sign_out_notice is not None:
            self._sign_out_notice(signal, self._human_roots())
