"""Request one legacy agent key as an outside client does; run by a package's interpreter, by path.

Arguments: the profile id, the control file the request's receipt is
published to, and the path of the proposal builder. The receipt is written
whole once submitted, so the person can approve that exact request; the
credential reference is printed once delivery completes. Nothing here holds or
prints the key itself.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from uuid import UUID

from cadrumo.adapters.persistence.storage.custody.automation_store_composition import installed_automation_secret_store
from cadrumo.application.user_profile.automation_enrollment import EnrollmentStage
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.core.time.clock import now
from cadrumo.entrypoints.operation_composition import build_manifest_operation_registry
from cadrumo_client.transport.automation_requester import AutomationRequesterJourney
from cadrumo_client.transport.installed_client import open_installed_client


async def request(profile_id: UUID, control: Path, builder_path: Path) -> None:
    """Submit the proposal, publish its receipt, and print the delivered credential reference."""
    spec = importlib.util.spec_from_file_location("door_ladder_key_proposal", builder_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("the proposal builder cannot be loaded")
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    client = await open_installed_client(profile_id=profile_id, frontend=OperationFrontendProjection.CLI)
    try:
        enrollment = client.prepare_enrollment(installed_automation_secret_store())
        proposal = builder.agent_key_proposal(
            build_manifest_operation_registry().public_contract_set,
            destination_id=enrollment.prepared.destination_id,
            now=now(),
        )
        journey = AutomationRequesterJourney(enrollment, timeout=120)
        submitted = journey.submit(proposal)
        partial = control.with_suffix(".partial")
        partial.write_text(
            json.dumps({"profile_id": str(client.profile_id), "receipt": submitted.model_dump(mode="json")}),
            encoding="utf-8",
        )
        partial.replace(control)
        completion = journey.wait_for_terminal()
        if completion.terminal.stage is not EnrollmentStage.COMPLETE or completion.credential is None:
            raise RuntimeError("the protected enrollment did not complete")
        print(json.dumps({"credential_reference": str(completion.credential.credential_reference)}))
    finally:
        client.close()


if __name__ == "__main__":
    asyncio.run(request(UUID(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])))
