"""An overview read refuses the fields of the other reads by name, each with the reads that take it."""

from __future__ import annotations

import json
from uuid import UUID

import pytest
from pydantic import ValidationError

from ....core.request_faults import FIELD_OF_ANOTHER_OPERATION, request_faults
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..read_request import OVERVIEW_READ_DEFINITION_IDS, OverviewReadKind, OverviewReadRequest

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_PERIOD = {"filing_year": _YEAR, "code": "1T"}
_WINDOW = {"from_date": f"{_YEAR}-01-01", "to_date": f"{_YEAR}-03-31"}

#: Written out here, not read from the model: a value of each query field and the reads that take it.
_FIELDS: dict[str, tuple[object, tuple[str, ...]]] = {
    "period": (_PERIOD, ("overview.status", "overview.prepare")),
    "from_date": (_WINDOW["from_date"], ("overview.calendar", "overview.backlog")),
    "to_date": (_WINDOW["to_date"], ("overview.calendar", "overview.backlog")),
    "as_of": (_WINDOW["from_date"], ("overview.agenda",)),
    "horizon_days": (30, ("overview.agenda",)),
    "modelo": ("303", ("overview.explain", "overview.prepare")),
    "year": (_YEAR, ("overview.explain",)),
    "verbose": (False, ("overview.status",)),
    "show_suppressed": (False, ("overview.calendar",)),
    "all_profiles": (False, ("overview.calendar",)),
}

#: What each read needs to be accepted.
_NEEDED: dict[OverviewReadKind, dict[str, object]] = {
    OverviewReadKind.STATUS: {},
    OverviewReadKind.CALENDAR: dict(_WINDOW),
    OverviewReadKind.AGENDA: {},
    OverviewReadKind.BACKLOG: {},
    OverviewReadKind.EXPLAIN: {"modelo": "303"},
    OverviewReadKind.PREPARE: {"modelo": "303", "period": _PERIOD},
}


def _request(kind: OverviewReadKind, **fields: object) -> OverviewReadRequest:
    document = {"profile_id": str(UUID(int=1)), "kind": kind.value, "output_language": "en", **_NEEDED[kind], **fields}
    return OverviewReadRequest.model_validate_json(json.dumps(document))


@pytest.mark.parametrize("kind", list(OverviewReadKind))
def test_each_read_takes_its_own_fields_and_names_every_other_with_its_reads(kind: OverviewReadKind) -> None:
    operation = OVERVIEW_READ_DEFINITION_IDS[kind]
    own = {field: value for field, (value, owners) in _FIELDS.items() if operation in owners}
    foreign = {field: item for field, item in _FIELDS.items() if operation not in item[1]}

    accepted = _request(kind, **own)
    with pytest.raises(ValidationError) as refused:
        _request(kind, **own, **{field: value for field, (value, _owners) in foreign.items()})

    assert accepted.kind is kind
    faults = {fault.location: fault for fault in request_faults(refused.value)}
    assert set(faults) == {(field,) for field in foreign}
    for field, (_value, owners) in foreign.items():
        fault = faults[(field,)]
        assert fault.type == FIELD_OF_ANOTHER_OPERATION
        assert field in fault.message and operation in fault.message and ", ".join(owners) in fault.message


def test_a_field_of_another_read_left_empty_is_no_fault() -> None:
    assert _request(OverviewReadKind.CALENDAR, modelo=None, year=None).modelo is None


def test_every_field_of_the_shared_request_is_common_or_taken_by_a_read() -> None:
    assert set(OverviewReadRequest.model_fields) == {"profile_id", "kind", "output_language", *_FIELDS}
