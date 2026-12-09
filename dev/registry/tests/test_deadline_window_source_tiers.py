"""Deadline-window evidence-tier validation."""

from __future__ import annotations

import re

import pytest

from cadrumo.domain.calculations.registry.errors import RegistryValidationError

from ..conformance.registry_schema_support import (
    committed_registry,
    with_revision,
)
from ..conformance.registry_schema_support import (
    revision as committed_revision,
)
from .profile_schema_support import committed_registry_validator

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("governed_fact_scope")]


def test_validator_rejects_deadline_window_legal_ref_without_legal_authority() -> None:
    modelo, catalogues = committed_registry()
    revision = committed_revision(modelo)
    window = revision.deadline_windows[0]
    legal = dict(catalogues.legal)
    legal_ref = window.legal_refs[0]
    legal[legal_ref] = legal[legal_ref].model_copy(update={"evidence_tier": "official_source_guidance"})
    mutated_catalogues = catalogues.model_copy(update={"legal": legal})

    with pytest.raises(
        RegistryValidationError,
        match=rf"deadline window {re.escape(window.id)} legal ref .* is not legal authority",
    ):
        committed_registry_validator(mutated_catalogues).validate_modelo(modelo)


def test_validator_rejects_deadline_window_without_official_guidance_source() -> None:
    modelo, catalogues = committed_registry()
    revision = committed_revision(modelo)
    window = revision.deadline_windows[0]
    mutated_window = window.model_copy(update={"source_refs": ("aeat-dr-130-2019-v12",)})
    mutated_revision = revision.model_copy(
        update={"deadline_windows": (mutated_window, *revision.deadline_windows[1:])},
    )

    with pytest.raises(
        RegistryValidationError,
        match=rf"deadline window {re.escape(window.id)} requires official_source_guidance source evidence",
    ):
        committed_registry_validator(catalogues).validate_modelo(
            with_revision(modelo, mutated_revision),
        )


def test_validator_rejects_deadline_condition_legal_ref_without_legal_authority() -> None:
    modelo, catalogues = committed_registry()
    revision = committed_revision(modelo)
    window = revision.deadline_windows[0]
    condition = window.applicability_conditions[0]
    legal = dict(catalogues.legal)
    legal_ref = condition.legal_refs[0]
    legal[legal_ref] = legal[legal_ref].model_copy(update={"evidence_tier": "official_source_guidance"})
    mutated_catalogues = catalogues.model_copy(update={"legal": legal})

    with pytest.raises(
        RegistryValidationError,
        match=rf"deadline condition for {re.escape(window.id)} legal ref .* is not legal authority",
    ):
        committed_registry_validator(mutated_catalogues).validate_modelo(modelo)


def test_validator_rejects_deadline_condition_without_official_guidance_source() -> None:
    modelo, catalogues = committed_registry()
    revision = committed_revision(modelo)
    window = revision.deadline_windows[0]
    condition = window.applicability_conditions[0]
    mutated_condition = condition.model_copy(update={"source_refs": ("aeat-dr-130-2019-v12",)})
    mutated_window = window.model_copy(update={"applicability_conditions": (mutated_condition,)})
    mutated_revision = revision.model_copy(
        update={"deadline_windows": (mutated_window, *revision.deadline_windows[1:])},
    )

    with pytest.raises(
        RegistryValidationError,
        match=rf"deadline condition for {re.escape(window.id)} requires official_source_guidance source evidence",
    ):
        committed_registry_validator(catalogues).validate_modelo(
            with_revision(modelo, mutated_revision),
        )
