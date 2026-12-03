"""A task kind is set to a model the picker offers on the local engine's lane, through the service's administration.

The local engine's lane declares no model, as cadrumo-agent declares it: its server presents the models at
run time, and the running agent's served catalogue recommends them. The window offers a lane on this computer
the models of that recommendation, so the service takes them as the lane's list; and every refusal of a task
setting, or of the reading model, names its reason rather than ``unknown``.

The service's own ``admin`` answers are read, as the window reads them. The profile's store is in memory, the
declared catalogue is synthetic, and the live catalogue is a served document read by the real adapter.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest

from cadrumo.core.secure_object_write import ABSENT_SECURE_OBJECT_REVISION_ID
from cadrumo_client.transport.service_client import InstalledServiceClient

from ...adapters.served_catalog_models import ServedCatalogModels
from ...providers.application.local_model_list import LocalModelListService
from ...providers.application.tests.memory_store import MemoryLocalModelListStore
from ...providers.application.tests.served_catalog_documents import served_catalog
from ...providers.application.tests.synthetic_catalog import (
    HOSTED_TEXT_MODELS,
    KEY_LANE,
    ProvidedProviderCatalogSource,
    engine_document,
)
from ...providers.domain.catalog import parse_provider_catalog
from ...providers.domain.record import LocalEngine
from ...service import AgentService

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_ENGINE_LANE = f"{LocalEngine.LLAMACPP.value}_api"
_OTHER_ENGINE_LANE = f"{LocalEngine.OLLAMA.value}_api"
_SERVED_MODEL = "synthetic-llamacpp-model"
"""The one model the served document's engine lane lists, installed, and recommends for text."""
_HOSTED_LANE = KEY_LANE
_HOSTED_MODEL = HOSTED_TEXT_MODELS[0]
_EXTRACTION = "extraction"
_ABSENT = ABSENT_SECURE_OBJECT_REVISION_ID


def _declared_without_engine_models() -> str:
    """The synthetic declaration whose local engine lanes declare no model and recommend none, as the agent's do."""
    document = json.loads(engine_document())
    for lane in document["providers"]:
        if lane["id"] in {_ENGINE_LANE, _OTHER_ENGINE_LANE}:
            lane["models"] = []
            lane["recommended"] = {}
    return json.dumps(document)


def _service(
    tmp_path: Path, *, served: Mapping[str, object] | None, store: MemoryLocalModelListStore | None = None
) -> AgentService:
    """The service over an in-memory list store, its running agent serving ``served``, or none when ``None``."""
    service = AgentService(
        local_engine_default=LocalEngine.LLAMACPP,
        client=cast(
            InstalledServiceClient,
            SimpleNamespace(
                lease=SimpleNamespace(lease_id=uuid4(), profile_id=uuid4()),
                connection=SimpleNamespace(close=lambda: None),
            ),
        ),
        storage_root=tmp_path,
        gateway_bearer=bytearray(b"synthetic-gateway-bearer"),
        emit=lambda _event: None,
    )
    service._local_models = LocalModelListService(
        store=MemoryLocalModelListStore() if store is None else store,
        catalog_source=ProvidedProviderCatalogSource(parse_provider_catalog(_declared_without_engine_models())),
        live_models=ServedCatalogModels(lambda: served),
        default_engine=LocalEngine.LLAMACPP,
    )
    return service


def _choose(service: AgentService, **fields: Any) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "task_kind": _EXTRACTION,
        "provider": _ENGINE_LANE,
        "model": _SERVED_MODEL,
        "effort": None,
        "expected_revision": _ABSENT,
    } | fields
    answer = service.admin("task_model_choose", **arguments)
    assert isinstance(answer, dict)
    return answer


def test_a_model_the_running_agent_recommends_on_the_engine_lane_is_set_for_a_task(tmp_path: Path) -> None:
    service = _service(tmp_path, served=served_catalog())

    answer = _choose(service)

    assert answer["tasks"] == [{"task_kind": _EXTRACTION, "lane": _ENGINE_LANE, "model": _SERVED_MODEL, "effort": None}]
    assert service.admin("local_models")["tasks"] == answer["tasks"]


def test_the_installed_recommended_model_stands_in_for_reading_while_none_is_picked(tmp_path: Path) -> None:
    answer = _service(tmp_path, served=served_catalog()).admin("local_models")

    assert answer["reading"] == {"lane": _ENGINE_LANE, "model": _SERVED_MODEL}
    assert answer["reading_source"] == "default"


def test_without_a_running_agent_the_engine_lane_lists_nothing_to_set(tmp_path: Path) -> None:
    service = _service(tmp_path, served=None)

    assert _choose(service) == {"code": "model_not_listed"}
    assert service.admin("local_models")["reading_source"] == "none"


def test_a_model_the_person_added_to_the_engine_lane_is_set_without_a_running_agent(tmp_path: Path) -> None:
    service = _service(tmp_path, served=None)
    added = service.admin("local_model_add", provider=_ENGINE_LANE, model="added:1", expected_revision=_ABSENT)

    answer = _choose(service, model="added:1", expected_revision=added["revision"])

    assert answer["tasks"] == [{"task_kind": _EXTRACTION, "lane": _ENGINE_LANE, "model": "added:1", "effort": None}]


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        pytest.param({"task_kind": "summary"}, "task_kind_not_served", id="kind-not-served"),
        pytest.param({"task_kind": "Extraction"}, "task_kind_not_served", id="malformed-kind"),
        pytest.param({"provider": "no_such_lane"}, "lane_not_served", id="lane-not-reported"),
        pytest.param({"provider": _OTHER_ENGINE_LANE}, "lane_not_served", id="other-engine-lane"),
        pytest.param({"model": "not-listed:1"}, "model_not_listed", id="model-not-on-the-list"),
        pytest.param({"effort": "high"}, "effort_not_offered", id="effort-the-lane-does-not-honour"),
        pytest.param({"effort": "High"}, "effort_not_offered", id="malformed-effort"),
        pytest.param({"expected_revision": "d" * 64}, "revision_conflict", id="stale-revision"),
    ],
)
def test_each_refused_task_setting_names_its_reason_and_writes_nothing(
    tmp_path: Path, fields: dict[str, Any], code: str
) -> None:
    store = MemoryLocalModelListStore()
    service = _service(tmp_path, served=served_catalog(), store=store)

    assert _choose(service, **fields) == {"code": code}
    assert store.stored is None


def test_an_effort_without_a_model_is_refused_with_its_reason(tmp_path: Path) -> None:
    service = _service(tmp_path, served=served_catalog())

    answer = service.admin("task_model_choose", task_kind=_EXTRACTION, effort="low", expected_revision=_ABSENT)

    # The ingress keeps a lane and a model together; a lone effort reaches the list, which offers none.
    assert answer == {"code": "effort_not_offered"}


def test_an_unreadable_list_refuses_a_task_setting_and_the_reading_model_with_its_reason(tmp_path: Path) -> None:
    store = MemoryLocalModelListStore()
    store.unreadable = "d" * 64
    service = _service(tmp_path, served=served_catalog(), store=store)

    assert _choose(service, provider=_HOSTED_LANE, model=_HOSTED_MODEL, expected_revision="d" * 64) == {
        "code": "list_unreadable"
    }
    # An unreadable record names no engine, so the reading model is asked of a hosted lane, which any engine serves.
    chosen = service.admin(
        "reading_model_choose", provider=_HOSTED_LANE, model=_HOSTED_MODEL, expected_revision="d" * 64
    )
    assert chosen == {"code": "list_unreadable"}


@pytest.mark.parametrize(
    ("lane", "model", "code"),
    [
        pytest.param("no_such_lane", _SERVED_MODEL, "lane_not_served", id="lane-not-reported"),
        pytest.param(_OTHER_ENGINE_LANE, _SERVED_MODEL, "lane_not_served", id="other-engine-lane"),
        pytest.param(_ENGINE_LANE, "has" + chr(9) + "tab", "model_name_invalid", id="malformed-model"),
    ],
)
def test_each_refused_reading_model_names_its_reason(tmp_path: Path, lane: str, model: str, code: str) -> None:
    service = _service(tmp_path, served=served_catalog())

    answer = service.admin("reading_model_choose", provider=lane, model=model, expected_revision=_ABSENT)

    assert answer == {"code": code}
