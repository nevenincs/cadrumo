"""Render where an overview calendar range sits against the served filing-year envelope.

The read serves the envelope and the range's state; this surface only prints
them. Every year is answered: a range reaching outside the declared span is
projected from the nearest edition, and that projection carries a notice.
"""

from __future__ import annotations

from ...application.overview.calendar_envelope import OverviewCalendarSupport, OverviewCalendarSupportState
from ...core.i18n.render import tr
from ...core.json_contract import Notice, NoticeSeverity

_SUPPORT_NOTICE_CODE_PREFIX = "overview.calendar.support"
_OPEN_CEILING_TEXT = "-"


def _ceiling_text(support: OverviewCalendarSupport) -> str:
    return _OPEN_CEILING_TEXT if support.hard_ceiling is None else str(support.hard_ceiling)


def calendar_support_line(support: OverviewCalendarSupport) -> str:
    """Return the stable text line stating the envelope and the range's state."""
    return f"support\t{support.state.value}\t{support.floor}\t{support.horizon}\t{_ceiling_text(support)}"


def calendar_support_notices(support: OverviewCalendarSupport) -> list[Notice]:
    """Project the range's support state onto the envelope notice channel.

    ``supported`` yields nothing. ``projected`` is informational: the entries
    are real deadlines, answered from the nearest edition.
    """
    if support.state is OverviewCalendarSupportState.SUPPORTED:
        return []
    return [
        Notice(
            severity=NoticeSeverity.INFO,
            code=f"{_SUPPORT_NOTICE_CODE_PREFIX}.{support.state.value}",
            message=tr("cli.overview.calendar.support.projected", horizon=support.horizon),
            context={
                "state": support.state.value,
                "floor": str(support.floor),
                "horizon": str(support.horizon),
                "hard_ceiling": _ceiling_text(support),
            },
        )
    ]


__all__ = ["calendar_support_line", "calendar_support_notices"]
