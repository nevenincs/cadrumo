"""The supply-nature proposer runs on its own role's selection.

The proposer names no model and no provider. It asks the agent service for the
supply-nature role. The production client and agent adapter run
for real against a recording stand-in for the service.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from .....core.model_roles import ModelRole
from .....domain.iva.supply_nature import SupplyNature
from .....tests.fixtures.settings import EnvFileFreeSettings
from ..client import LLMClient
from ..supply_nature_proposal import SupplyNatureProposer
from .model_run_support import ON_HOST_LANE, serving_agent

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]

_DESCRIPTIONS = ("Licencia anual de software", "Soporte remoto")
_REPLY = '{"supply_nature": "services", "reason": "software licence"}'


def _proposer(tmp_path: Path) -> SupplyNatureProposer:
    settings = EnvFileFreeSettings(cadrumo_storage_root=tmp_path)
    return SupplyNatureProposer(client=LLMClient(settings=settings), settings=settings)


def test_the_proposer_asks_the_service_for_its_own_role(tmp_path: Path) -> None:
    with serving_agent(replies=(_REPLY,), lane=ON_HOST_LANE) as service:
        proposer = _proposer(tmp_path)
        proposal = proposer.propose(_DESCRIPTIONS)

    assert proposal.nature is SupplyNature.SERVICES
    assert service.lookups == [ModelRole.SUPPLY_NATURE_PROPOSAL]
    header, body = service.runs[0]
    assert header.role == ModelRole.SUPPLY_NATURE_PROPOSAL.value
    assert body.temperature == 0.0
    assert proposer.decided_by == "llm:agent-supply-nature-proposal:configured"


def test_an_off_host_lane_runs_the_proposal(tmp_path: Path) -> None:
    with serving_agent(replies=(_REPLY,)) as service:
        proposal = _proposer(tmp_path).propose(_DESCRIPTIONS)

    assert proposal.nature is SupplyNature.SERVICES
    assert len(service.runs) == 1
