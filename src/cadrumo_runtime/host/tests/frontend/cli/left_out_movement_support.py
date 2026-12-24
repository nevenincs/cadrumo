"""Read which ledger movements a calculated declaration names as left out, and why."""

from __future__ import annotations

from cadrumo.tests.cli_envelope import unwrap_envelope_notices

_LEFT_OUT = "ledger movement left out as incomplete: "


def left_out_movements(output: str) -> dict[str, str]:
    """Map each left-out movement's id to the gap that keeps it out, from the calculation's notices.

    A movement left out asks for a check and holds back no other figure, so a
    notice of any other level is a failure here.
    """
    left_out: dict[str, str] = {}
    for notice in unwrap_envelope_notices(output):
        context = notice["context"]
        if not isinstance(context, dict) or not str(context.get("detail", "")).startswith(_LEFT_OUT):
            continue
        assert notice["code"] == "modelo.work.calculate.source_advisory", notice
        assert context["level"] == "check", notice
        left_out[str(context["source_ref"]).removeprefix("transaction:")] = str(context["detail"]).removeprefix(
            _LEFT_OUT
        )
    return left_out


__all__ = ["left_out_movements"]
