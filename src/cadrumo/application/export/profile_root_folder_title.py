"""The plain-words title of a profile's managed Drive folder, from its committed label."""

from __future__ import annotations

from ..user_profile.profile_summary import require_summaries
from .managed_artifact_ports import profile_root_folder_name


def profile_root_folder_title(profile_id: str) -> str:
    """Name the profile's Drive folder after the label the person gave the profile.

    A profile with no committed summary keeps the bare product name rather than
    any identifier; an unreadable summary store refuses instead of guessing.
    """
    summary = next((item for item in require_summaries() if item.profile_id == profile_id), None)
    return profile_root_folder_name(summary.label if summary is not None else None)


__all__ = ["profile_root_folder_title"]
