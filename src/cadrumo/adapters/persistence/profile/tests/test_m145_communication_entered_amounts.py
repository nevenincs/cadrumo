"""An amount is stated one way when a communication is created, and what was stored before stays usable.

``84.500`` reads as eighty-four euros and fifty cents or as eighty-four
thousand five hundred. Creating a communication refuses it, as every other
amount a person or an agent states is refused. A record that already holds one
validates, exports the bytes it always exported and can be delivered; it says
which amount it is read as.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from .....application.modelo.m145_communication_records import (
    M145CommunicationAdvisoryKind,
    M145CommunicationCreateCommand,
    M145CommunicationRecord,
    M145CommunicationRecordState,
    M145CommunicationRecordValidationError,
    create_m145_communication_record,
    export_m145_communication_record,
    m145_communication_record_advisories,
    mark_m145_communication_record_delivered_to_payer,
    validate_m145_communication_record,
)
from .....core.i18n.render import tr
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....outbound.aeat.export.registry_record_renderer import RegistryFixedWidthRecordRenderer
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..m145_communication_records import build_m145_communication_records_ports
from .m145_communication_support import store_unchecked_record, valid_field_values

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_YEAR = filing_year_envelope().horizon
_COMPENSATORY_PENSION = "pension-compensatoria.importe-anual"
_CHILD_SUPPORT = "anualidades-alimentos.importe-anual"


def _create(bucket_id: str, values: dict[str, str], operation: PinnedAuthorityOperation) -> M145CommunicationRecord:
    return create_m145_communication_record(
        M145CommunicationCreateCommand(communication_year=_YEAR, field_values=values),
        bucket_id=bucket_id,
        ports=build_m145_communication_records_ports(bucket_id=bucket_id),
        operation=operation,
    )


@pytest.mark.parametrize("casilla_id", (_COMPENSATORY_PENSION, _CHILD_SUPPORT))
@pytest.mark.parametrize("amount", ("84.500", "1.234", "84,50", "1.234,56", "84.505", "-84.50", " 84.50", "not-money"))
def test_creating_a_communication_refuses_an_amount_that_does_not_read_one_way(
    tmp_path: Path, operation: PinnedAuthorityOperation, casilla_id: str, amount: str
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as runtime:
        values = valid_field_values(**{casilla_id: amount})
        events = build_m145_communication_records_ports(bucket_id=runtime.bucket_id).bucket_event_repository
        before = events.load()
        with pytest.raises(M145CommunicationRecordValidationError) as refused:
            _create(runtime.bucket_id, values, operation)
        # A creation commits its record and its event together, so no new event means nothing was stored.
        assert events.load() == before

    context = refused.value.context or {}
    assert context["casilla_ids"] == casilla_id
    assert str(refused.value) == tr("application.modelo.errors.m145_amount_not_canonical", boxes=context["boxes"])
    assert casilla_id not in str(refused.value)


@pytest.mark.parametrize("amount", ("84.50", "84500", "84.5", "0", ""))
def test_creating_a_communication_takes_an_amount_that_reads_one_way(
    tmp_path: Path, operation: PinnedAuthorityOperation, amount: str
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as runtime:
        record = _create(runtime.bucket_id, valid_field_values(**{_COMPENSATORY_PENSION: amount}), operation)

    assert record.field_values[_COMPENSATORY_PENSION] == amount
    assert m145_communication_record_advisories(record, operation=operation) == ()


def test_a_stored_amount_that_reads_two_ways_still_validates_exports_and_is_delivered(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as runtime:
        bucket_id = runtime.bucket_id
        ports = build_m145_communication_records_ports(bucket_id=bucket_id)
        stored = store_unchecked_record(
            _create(bucket_id, valid_field_values(), operation), {_COMPENSATORY_PENSION: "84.500"}
        )
        stated = _create(bucket_id, valid_field_values(**{_COMPENSATORY_PENSION: "84.50"}), operation)
        validation = validate_m145_communication_record(
            stored.communication_record_id, bucket_id=bucket_id, ports=ports, operation=operation
        )
        exported, expected = (
            export_m145_communication_record(
                record_id,
                bucket_id=bucket_id,
                renderer=RegistryFixedWidthRecordRenderer(),
                ports=ports,
                operation=operation,
            )
            for record_id in (stored.communication_record_id, stated.communication_record_id)
        )
        delivered = mark_m145_communication_record_delivered_to_payer(
            stored.communication_record_id, bucket_id=bucket_id, ports=ports, operation=operation
        )
        delivered_advisories = m145_communication_record_advisories(delivered, operation=operation)

    assert (validation.valid, validation.issue_count) == (True, 0)
    # The bytes are those of the reading the stored amount always had.
    assert exported.payload == expected.payload
    assert delivered.state is M145CommunicationRecordState.DELIVERED_TO_PAYER
    assert delivered.field_values == stored.field_values
    (advisory,) = validation.advisories
    assert advisory.kind is M145CommunicationAdvisoryKind.AMBIGUOUS_AMOUNT
    assert (advisory.casilla_id, advisory.read_as) == (_COMPENSATORY_PENSION, "84.50")
    assert "84.50" in advisory.message
    assert _COMPENSATORY_PENSION not in advisory.message
    assert exported.advisories == delivered_advisories == validation.advisories
    assert expected.advisories == ()


def test_a_stored_amount_with_three_decimals_is_flagged_and_still_exports(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as runtime:
        bucket_id = runtime.bucket_id
        ports = build_m145_communication_records_ports(bucket_id=bucket_id)
        stored = store_unchecked_record(
            _create(bucket_id, valid_field_values(), operation), {_COMPENSATORY_PENSION: "1.234"}
        )
        exported = export_m145_communication_record(
            stored.communication_record_id,
            bucket_id=bucket_id,
            renderer=RegistryFixedWidthRecordRenderer(),
            ports=ports,
            operation=operation,
        )

    assert [advisory.read_as for advisory in exported.advisories] == ["1.2340"]
