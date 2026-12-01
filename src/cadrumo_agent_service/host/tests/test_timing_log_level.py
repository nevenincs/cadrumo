"""The agent start's timing record is diagnostic detail: DEBUG, never INFO or above."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

from cadrumo.tests.log_records import delivered_records
from cadrumo.tests.process_support import fixture_arguments, fixture_environment, native_python
from cadrumo_client.contracts.deadline_budget import TimeoutDeadline

from ...adapters.agent_process import WindowsAgentProcessLauncher
from ..controller import AgentGenerations, AgentHostController, AgentLaunch, ResolvedAgentCredentials

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_application,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows Job containment"),
]

_FIXTURE = "cadrumo_agent_service.adapters.tests.agent_host_fixture"


class _Credentials:
    def __init__(self) -> None:
        self.generations = AgentGenerations(sign_in="login-1", provider_settings="settings-1")

    def resolve_for_agent(self, *, deadline: TimeoutDeadline | None = None) -> ResolvedAgentCredentials:
        return ResolvedAgentCredentials(generations=self.generations, credentials={})

    def current_generations(self, *, deadline: TimeoutDeadline | None = None) -> AgentGenerations | None:
        return self.generations


def test_the_gateway_start_timing_is_logged_at_debug(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    record = tmp_path / "tree"
    record.mkdir()
    controller = AgentHostController(
        launcher=WindowsAgentProcessLauncher(),
        credentials=_Credentials(),
        launch=AgentLaunch(
            executable=native_python(),
            arguments=fixture_arguments(_FIXTURE, "ready", str(record)),
            directory=record,
            environment=fixture_environment(),
        ),
    )
    with caplog.at_level(logging.DEBUG, logger="cadrumo_agent_service.host.controller"):
        controller.start()
    try:
        records = delivered_records(caplog)
        timing = [item for item in records if item.getMessage().startswith("agent gateway timing")]
        assert len(timing) == 1
        assert timing[0].levelno == logging.DEBUG
    finally:
        controller.stop()
