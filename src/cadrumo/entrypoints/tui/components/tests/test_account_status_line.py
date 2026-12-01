"""The account bar says when the session ends on the operator's own clock."""

from __future__ import annotations

import time
from datetime import UTC, datetime

import pytest

from .....application.overview.home import HomeAccountSession, HomeSessionPosture
from .....core.config import override_settings
from .....core.i18n.render import tr
from ..account_chrome import account_status_line

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def test_the_session_expiry_is_shown_in_local_time_not_utc() -> None:
    expires_at = datetime.now(UTC).replace(hour=8, minute=34, second=0, microsecond=0)
    session = HomeAccountSession(
        posture=HomeSessionPosture.ACTIVE, profile_label="Synthetic profile", expires_at=expires_at
    )
    # The C library's own conversion, not the one the bar uses.
    local_clock = time.strftime("%H:%M", time.localtime(expires_at.timestamp()))

    with override_settings(cadrumo_output_language="es"):
        line = account_status_line(session)
        expected = tr(
            "tui.root.account_bar.line_with_expiry",
            label="Synthetic profile",
            status=tr("tui.home.session.active"),
            expires_at=local_clock,
        )

    assert line == expected
    assert "UTC" not in line
