"""The scenario forms ask for the profile facts their declaration still needs, as the window's read does.

The envelope producer reads every form through the workbench read; a form whose
declaration the readiness gate would refuse for an unanswered profile fact names
that fact among its profile requirements, so the to-do rail the scenarios show
is the one an operator sees.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from cadrumo.core.i18n.render import tr
from cadrumo.domain.user_profile.labels import profile_field_label_key

from ...paths import REPO_ROOT

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

_PRODUCER = REPO_ROOT / "native" / "desktop" / "frontend" / "scripts" / "modelo_fixtures.py"
#: The schedule condition a quarterly Modelo 303 cannot be calculated without (LIVA art. 121, RIVA art. 71).
_SCHEDULE_FACT = "censo.large_company"


@pytest.fixture
def producer() -> ModuleType:
    """A fresh load of the producer, so no name minted by one test reaches another."""
    spec = importlib.util.spec_from_file_location("modelo_fixtures_under_test", _PRODUCER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[spec.name]
    return module


def _recorded_profile_requirements(producer: ModuleType, tmp_path: Path, *, unanswered: bool) -> list[dict[str, Any]]:
    """Record the persona's first-quarter Modelo 303 form, its schedule fact taken back first where asked.

    The completion door now owes the schedule fact, so no operator door takes it
    back from a completed profile. The unanswered case is the profile completed
    before the fact was owed: the record is republished without it through the
    record repository, beneath the doors that judge completeness.
    """
    from cadrumo.application.user_profile.profile_record_repository import ProfileRecordRepository
    from cadrumo.core.time.clock import frozen_clock
    from cadrumo.domain.buckets.event import BucketEventType
    from cadrumo.domain.user_profile.values import ProfileSetupState

    directory = tmp_path / "envelopes"
    directory.mkdir(parents=True)
    with (
        frozen_clock(producer.scenario_as_of()),
        producer._persona_profile(tmp_path / "profile", producer.ACTIVITY_PERSONA) as persona,
    ):
        # Created while the profile still answers the schedule, which the creation itself requires.
        work = producer._declaration(persona, "303", producer.declarations_year(), "1T")
        if unanswered:
            world = persona.world
            repository = ProfileRecordRepository.for_current_session(
                world.profile_id, profile_decode_context=world.operation.profile_decode_context()
            )
            current = repository.load(world.profile_id)
            assert current.setup_state is ProfileSetupState.COMPLETE
            assert any(fact.path == _SCHEDULE_FACT for fact in current.facts), "the persona answers the schedule"
            repository.apply_fact_changes(
                world.profile_id,
                facts=tuple(fact for fact in current.facts if fact.path != _SCHEDULE_FACT),
                expected_revision=current.record_revision,
                expected_content_digest=current.content_digest,
                event_type=BucketEventType.PROFILE_VALUES_UPDATED,
                event_payload={},
            )
        producer._write_form(directory, work, "modelo-303-1T")
    form = json.loads((directory / "modelo-303-1T-en.json").read_text("utf-8"))
    return list(form["profile_requirements"])


def test_a_form_whose_schedule_fact_is_unanswered_asks_for_it(producer: ModuleType, tmp_path: Path) -> None:
    answered = _recorded_profile_requirements(producer, tmp_path / "answered", unanswered=False)
    unanswered = _recorded_profile_requirements(producer, tmp_path / "unanswered", unanswered=True)

    # ANTI-VACUITY: the persona answers the schedule, so its own form asks for nothing more.
    assert answered == []
    # Taking the answer back leaves exactly one more requirement: the schedule condition, by its catalogue label,
    # with the door that opens that same profile field.
    section, field = _SCHEDULE_FACT.split(".")
    (requirement,) = unanswered
    assert requirement["label"] == tr(profile_field_label_key(section, field), locale="en")
    assert requirement["next_step"]["kind"] == "open_profile_field"
    assert requirement["next_step"]["path"] == _SCHEDULE_FACT
