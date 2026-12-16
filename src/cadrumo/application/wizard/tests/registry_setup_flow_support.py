from __future__ import annotations

from collections.abc import Iterator

import pytest
from pydantic import BaseModel, ConfigDict

from cadrumo.application.wizard.catalogue import build_setup_flow
from cadrumo.application.wizard.models import WizardFlow
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority


class EmptyAnswersBase(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


@pytest.fixture
def registry_setup_flow() -> Iterator[WizardFlow]:
    """Keep the authority lease open for the complete consuming test."""
    with bundled_indexed_authority().operation() as operation:
        yield build_setup_flow(operation)
