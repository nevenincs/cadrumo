"""Structural contracts for the remaining release and CI workflows."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any, Final

import pytest
import yaml

from cadrumo.core.directory_scan import scan_directory
from dev.paths import REPO_ROOT

from ..workflow_run_text import executed_text

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_WORKFLOWS_DIR: Final = REPO_ROOT / ".github" / "workflows"
_RELEASE: Final = _WORKFLOWS_DIR / "release.yml"
_RELEASE_PLEASE: Final = _WORKFLOWS_DIR / "release-please.yml"
_DEFAULT_BRANCH: Final = "dev"
#: Releases are proposed and cut from main only; dev never starts one.
_RELEASE_BRANCH: Final = "main"

#: The workflow a push may start: the release proposal on main.
_PUSH_WORKFLOWS: Final = frozenset({_RELEASE_PLEASE.name})
#: The artifact the release build job seals and every verifier downloads.
_COHORT_ARTIFACT: Final = "cadrumo-release-cohort"
_COHORT_BUILD_JOB: Final = "build-cohort"
#: The command that builds the cohort; exactly one job may run it.
_COHORT_BUILD_COMMAND: Final = "dev.packaging.release_cohort build"

#: Below this the walk has stopped covering the workflow directory. Live: seven
#: workflows (the native lane, the two release workflows and dispatch-only reports).
_MINIMUM_WORKFLOWS: Final = 7


def _document(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _triggers(document: dict[str, Any]) -> dict[str, Any]:
    trigger = document.get("on", document.get(True))
    if isinstance(trigger, str):
        return {trigger: None}
    if isinstance(trigger, list):
        return dict.fromkeys(trigger)
    return dict(trigger or {})


def _workflow_paths() -> list[Path]:
    """Every workflow GitHub reads, with the walk itself floored."""
    assert _WORKFLOWS_DIR.is_dir(), f"no workflow directory at {_WORKFLOWS_DIR}"
    found = sorted(
        {*scan_directory(_WORKFLOWS_DIR, pattern="*.yml"), *scan_directory(_WORKFLOWS_DIR, pattern="*.yaml")}
    )
    assert len(found) >= _MINIMUM_WORKFLOWS, (
        f"only {len(found)} workflow(s) were walked; below this an empty finding list says "
        "nothing about what the lanes actually do"
    )
    return found


def _steps_run(job: dict[str, Any]) -> str:
    return executed_text(step.get("run") for step in job.get("steps") or [])


# --- naming -------------------------------------------------------------------


def _naming_violations(path: Path, document: dict[str, Any]) -> list[str]:
    violations: list[str] = []
    if not str(document.get("name", "")).startswith("Cadrumo "):
        violations.append(f"{path.name}: workflow name does not start with 'Cadrumo '")
    if path.stem != path.stem.lower() or " " in path.stem or "_" in path.stem:
        violations.append(f"{path.name}: filename is not kebab-case")
    return violations


def test_every_workflow_follows_the_naming_pattern() -> None:
    """Kebab-case filenames, and a `name:` that leads with the product identity."""
    violations = [entry for path in _workflow_paths() for entry in _naming_violations(path, _document(path))]
    assert violations == []


def test_the_naming_gate_refuses_a_misnamed_workflow() -> None:
    """Teeth: a snake_case file with an unbranded name is refused on both counts."""
    assert _naming_violations(Path("Nightly_Build.yml"), {"name": "Nightly"}) == [
        "Nightly_Build.yml: workflow name does not start with 'Cadrumo '",
        "Nightly_Build.yml: filename is not kebab-case",
    ]


# --- push triggers ------------------------------------------------------------


def _push_workflows(documents: list[tuple[Path, dict[str, Any]]]) -> set[str]:
    return {path.name for path, document in documents if "push" in _triggers(document)}


def test_a_push_starts_only_the_release_proposal_on_main() -> None:
    """A push to main proposes a release; a push to dev starts no workflow."""
    documents = [(path, _document(path)) for path in _workflow_paths()]
    assert _push_workflows(documents) == set(_PUSH_WORKFLOWS)
    release_please = _triggers(_document(_RELEASE_PLEASE))["push"]
    assert release_please["branches"] == [_RELEASE_BRANCH]


def test_release_does_not_call_the_removed_merge_gate() -> None:
    assert not (_WORKFLOWS_DIR / "merge-gate.yml").exists()
    jobs = _document(_RELEASE)["jobs"]
    assert "merge-gate" not in jobs
    for job in jobs.values():
        assert job.get("uses") != "./.github/workflows/merge-gate.yml"
        needs = job.get("needs", [])
        assert "merge-gate" not in ([needs] if isinstance(needs, str) else needs)


def test_the_push_gate_refuses_a_second_push_workflow() -> None:
    """Teeth: a lane re-acquiring a push trigger is reported."""
    rogue = yaml.safe_load("name: Cadrumo Rogue\non:\n  push:\n    branches: [main]\njobs: {}\n")
    documents = [(_RELEASE_PLEASE, _document(_RELEASE_PLEASE)), (Path("rogue.yml"), rogue)]
    assert _push_workflows(documents) == {_RELEASE_PLEASE.name, "rogue.yml"}


def _no_schedule_violations(documents: list[tuple[Path, dict[str, Any]]]) -> list[str]:
    return [path.name for path, document in documents if "schedule" in _triggers(document)]


def test_no_workflow_carries_standing_compute() -> None:
    """The reports beside the lanes run on dispatch only; nothing is scheduled."""
    assert _no_schedule_violations([(path, _document(path)) for path in _workflow_paths()]) == []


def test_the_schedule_gate_refuses_a_cron() -> None:
    """Teeth: a scheduled workflow is reported."""
    cron = yaml.safe_load("name: Cadrumo Cron\non:\n  schedule:\n    - cron: '0 3 * * 1'\njobs: {}\n")
    assert _no_schedule_violations([(Path("cron.yml"), cron)]) == ["cron.yml"]


# --- release cohort -----------------------------------------------------------


def _needs(job: dict[str, Any]) -> set[str]:
    needs = job.get("needs")
    return {needs} if isinstance(needs, str) else set(needs or [])


def _downloads_cohort(job: dict[str, Any]) -> bool:
    return any(
        "download-artifact" in str(step.get("uses", "")) and (step.get("with") or {}).get("name") == _COHORT_ARTIFACT
        for step in job.get("steps") or []
    )


def _cohort_violations(document: dict[str, Any]) -> list[str]:
    """Why the release proof might not verify the one cohort it built."""
    jobs = document.get("jobs") or {}
    violations: list[str] = []
    builders = sorted(name for name, job in jobs.items() if _COHORT_BUILD_COMMAND in _steps_run(job))
    if builders != [_COHORT_BUILD_JOB]:
        violations.append(f"the cohort is built by {builders}, not by {_COHORT_BUILD_JOB} alone")
    uploaders = sorted(
        name
        for name, job in jobs.items()
        for step in job.get("steps") or []
        if "upload-artifact" in str(step.get("uses", "")) and (step.get("with") or {}).get("name") == _COHORT_ARTIFACT
    )
    if uploaders != [_COHORT_BUILD_JOB]:
        violations.append(f"the cohort artifact is uploaded by {uploaders}")
    consumers = [name for name, job in jobs.items() if _COHORT_BUILD_JOB in _needs(job)]
    verifiers = [name for name in consumers if name.startswith("test-")]
    if not verifiers:
        violations.append(f"no verify job consumes {_COHORT_BUILD_JOB}")
    violations.extend(
        f"{name} needs {_COHORT_BUILD_JOB} but does not download {_COHORT_ARTIFACT}"
        for name in verifiers
        if not _downloads_cohort(jobs[name])
    )
    return violations


def test_the_release_builds_the_cohort_once_and_every_verifier_consumes_it() -> None:
    """One sealed cohort, built in one job, is what every verify job installs."""
    assert _cohort_violations(_document(_RELEASE)) == []


def test_the_cohort_check_refuses_a_verifier_that_rebuilds() -> None:
    """Teeth: a verify job that builds its own cohort instead of downloading it is reported."""
    document = deepcopy(_document(_RELEASE))
    verifier = next(
        name for name, job in document["jobs"].items() if name.startswith("test-") and _downloads_cohort(job)
    )
    steps = document["jobs"][verifier]["steps"]
    document["jobs"][verifier]["steps"] = [
        {"name": "Rebuild", "run": f"uv run --no-sync python -m {_COHORT_BUILD_COMMAND} --output dist"},
        *(step for step in steps if "download-artifact" not in str(step.get("uses", ""))),
    ]
    assert _cohort_violations(document) == [
        f"the cohort is built by {sorted([_COHORT_BUILD_JOB, verifier])}, not by {_COHORT_BUILD_JOB} alone",
        f"{verifier} needs {_COHORT_BUILD_JOB} but does not download {_COHORT_ARTIFACT}",
    ]


# --- dependency installation and dispatch-only reports ------------------------


def _unfrozen_syncs(documents: list[tuple[Path, dict[str, Any]]]) -> list[str]:
    offending: list[str] = []
    for path, document in documents:
        for job_name, job in (document.get("jobs") or {}).items():
            for line in _steps_run(job).splitlines():
                stripped = line.strip()
                if stripped.startswith("uv sync") and "--frozen" not in stripped and "--locked" not in stripped:
                    offending.append(f"{path.name}:{job_name}: {stripped}")
    return offending


def test_no_workflow_installs_python_dependencies_unfrozen() -> None:
    """Every lane installs from the committed lock, never a live resolve."""
    assert _unfrozen_syncs([(path, _document(path)) for path in _workflow_paths()]) == []


def test_the_frozen_install_gate_refuses_a_bare_sync() -> None:
    """Teeth: a bare `uv sync` is reported."""
    document = yaml.safe_load(
        "name: Cadrumo Resolve\non: workflow_dispatch\njobs:\n  setup:\n    steps:\n      - run: uv sync\n"
    )
    assert _unfrozen_syncs([(Path("resolve.yml"), document)]) == ["resolve.yml:setup: uv sync"]


def test_no_lane_verifies_a_website_this_repository_does_not_contain() -> None:
    """Refuse external-site source or CI ownership in the product repository."""
    assert not (REPO_ROOT / "frontend" / "package.json").exists(), (
        "external-site source does not belong in the product repository"
    )
    assert not (_WORKFLOWS_DIR / "frontend.yml").exists(), "an external-site lane entered the product repository"


def test_drift_detector_targets_exist_on_disk() -> None:
    """Every drift-detector pytest target must exist on disk.

    A dispatch-only workflow whose pytest targets moved leaves a red run nobody
    attributes.
    """
    document = _document(_WORKFLOWS_DIR / "aeat-drift-detector.yml")
    commands = executed_text(step.get("run") for job in document["jobs"].values() for step in job["steps"])
    targets = [token for token in commands.replace("\\", " ").split() if token.startswith("src/")]
    assert targets, "drift detector runs no src-tree pytest targets"
    for target in targets:
        assert (REPO_ROOT / target).exists(), f"drift-detector target moved or deleted: {target}"
