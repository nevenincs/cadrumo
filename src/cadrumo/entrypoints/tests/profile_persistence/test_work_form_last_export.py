"""A declaration's form states the latest file exported for it, and whether it still matches.

Driven over real encrypted storage: a revision is seeded, exported through the
real export service, which appends the durable export event with the digest of
every value the file cites, and the form is read back through the real form
loader with the profile's event history and the export's own resolution of
those values now. A declaration never exported states no export. A file is
current exactly when every value it cites, the taxpayer's identity included, is
unchanged: a recalculation that states them all again keeps it current, a
changed figure or name makes it stale, and an event that recorded no digest
leaves nothing saying it matches.

The event is recorded only for a file that reached the operator's path: a
publication refused because the path became occupied states no export, and a
file whose event could not be recorded is withdrawn rather than left unstated.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import BaseModel

from cadrumo.adapters.persistence.profile.bucket_event_segments import BucketEventHistorySegment
from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.modelos_verification_reports import VerificationReportCatalogueRepository
from cadrumo.adapters.persistence.profile.tests.event_history_adoption import adopt_event_history
from cadrumo.adapters.persistence.profile.tests.modelo_export_ports_support import modelo_export_ports_for_test
from cadrumo.adapters.persistence.profile.tests.modelo_export_support import (
    export_taxpayer_profile,
    isolated_backend,
    seed_profile,
    seed_revision,
)
from cadrumo.adapters.persistence.storage.sql.secure_object_records import SecureObjectRecord
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import set_active_test_profile_facts
from cadrumo.application.modelo.export import export_modelo_revision
from cadrumo.application.modelo.export_cited_values import ExportCitedValuesReader, current_export_cited_values_digest
from cadrumo.application.modelo.export_contracts import ModeloExportCommand
from cadrumo.application.modelo.export_ports import ModeloExportPorts
from cadrumo.application.modelo.export_sink import ModeloExportOutputPathError
from cadrumo.application.modelo.modelo_bucket_events import build_modelo_bucket_event, emit_modelo_bucket_event
from cadrumo.application.modelo.work_form_declaration_facts import ModeloFormExportMatch
from cadrumo.application.modelo.work_form_models import ModeloWorkForm
from cadrumo.application.modelo.work_form_service import load_modelo_work_form
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.period import Period
from cadrumo.domain.buckets.event import (
    BucketEvent,
    BucketEventHistoryCatalogue,
    BucketEventObjectType,
    BucketEventType,
)
from cadrumo.domain.buckets.event_repository import append_bucket_event, build_bucket_event
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.ids import BindingId
from cadrumo.domain.calculations.registry.tests.authored_editions import newest_filing_grade_exercise
from cadrumo.domain.deadlines.models import TaxpayerProfile
from cadrumo.domain.modelos.calculation_revision import CalculationRevision, CalculationRevisionState
from cadrumo.domain.modelos.codes import ModeloCode
from cadrumo.domain.modelos.repository import upsert_work_unit
from cadrumo.domain.modelos.work_unit import WorkUnitCatalogue
from cadrumo.domain.user_profile.values import UserProfileFact

__all__ = ["isolated_backend"]

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]
_M130_RESULT_CASILLA = validated_casilla_id("19", surface="m130 last export test")

# The exported quarters need an edition that reaches filing grade.
_FILING_YEAR = newest_filing_grade_exercise("130", "4T")
_PERIOD_CODE = "4T"
_PERIOD = Period.from_year_and_code(_FILING_YEAR, _PERIOD_CODE)
_MODELO = ModeloCode("130")
# The profile's activity starts in the quarter, so no earlier quarter is owed
# and the cross-period gate has nothing to demand before the export.
_ACTIVITY_START = date(_FILING_YEAR, 10, 1)
_INGRESOS_CASILLA = validated_casilla_id("01", surface="work form last export test")
_GASTOS_CASILLA = validated_casilla_id("gastos-deducibles-previos", surface="work form last export test")
_FIRST_INPUTS = {_INGRESOS_CASILLA: "250.00", _GASTOS_CASILLA: "0.00"}
# The first inputs written at another scale: a new revision identity, the same amounts in every cited box.
_SAME_INPUTS_RESTATED = {_INGRESOS_CASILLA: "250", _GASTOS_CASILLA: "0"}
_LATER_INPUTS = {_INGRESOS_CASILLA: "300.00", _GASTOS_CASILLA: "0.00"}
_ZERO_PRIOR_BINDINGS: dict[BindingId, str] = {
    "modelo-130-estimacion-directa-modalidad": "directa_normal",
    "modelo-130-pagos-fraccionados-anteriores": "0",
    "modelo-130-resultados-negativos-anteriores": "0",
    "irpf.previous_year_economic_activity_net_income": "0",
}
_RESULT = Decimal("-50.00")
_LATER_RESULT = Decimal("125.50")
_EXPORTED_AT = datetime(_FILING_YEAR + 1, 1, 20, 12, 0, tzinfo=UTC)
_REFERENCE_DAY = date(_FILING_YEAR + 1, 1, 20)


def _seed(
    bucket_id: str, inputs: dict[CasillaId, str], result: Decimal = _RESULT, *, operation: PinnedAuthorityOperation
) -> tuple[str, str]:
    return seed_revision(
        bucket_id=bucket_id,
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        modelo=str(_MODELO),
        filing_year=_FILING_YEAR,
        period=_PERIOD_CODE,
        input_values_by_casilla_id=dict(inputs),
        binding_overrides=dict(_ZERO_PRIOR_BINDINGS),
        casilla_values={_M130_RESULT_CASILLA: result},
        operation=operation,
    )


def _make_current(ports: ModeloExportPorts, work_unit_id: str, calculation_revision_id: str) -> None:
    """Advance the work unit's current-calculation pointer, as a new calculation commits it.

    Seeding persists the calculation record only; the pointer the declaration
    reads its current calculation through is this one catalogue write.
    """

    def advance(catalogue: WorkUnitCatalogue) -> WorkUnitCatalogue:
        unit = catalogue.get(work_unit_id)
        assert unit is not None
        return upsert_work_unit(
            catalogue, unit.model_copy(update={"current_calculation_revision_id": calculation_revision_id})
        )

    ports.work_unit.mutate(advance)
    unit = ports.work_unit.load().get(work_unit_id)
    assert unit is not None
    assert unit.current_calculation_revision_id == calculation_revision_id


def _profile() -> TaxpayerProfile:
    return export_taxpayer_profile().model_copy(update={"activity_start_date": _ACTIVITY_START})


def _cited_values(ports: ModeloExportPorts, operation: PinnedAuthorityOperation) -> ExportCitedValuesReader:
    """The values a recorded export's file would cite now, resolved as the composition root resolves them."""

    def read(
        revision: CalculationRevision, exported: Mapping[str, str], exported_at: datetime, actor: str
    ) -> str | None:
        return current_export_cited_values_digest(
            revision,
            exported,
            exported_at,
            actor,
            workflow_profile=_profile(),
            export_ports=ports,
            operation=operation,
        )

    return read


def _export(
    tmp_path: Path, ports: ModeloExportPorts, calculation_revision_id: str, operation: PinnedAuthorityOperation
) -> None:
    result = export_modelo_revision(
        ModeloExportCommand(
            calculation_revision_id=calculation_revision_id,
            output_path=tmp_path / f"modelo-{_MODELO}-{_FILING_YEAR}-{_PERIOD_CODE}.txt",
            actor="operator",
        ),
        workflow_profile=_profile(),
        export_ports=ports,
        clock=_EXPORTED_AT,
        operation=operation,
    )
    assert result.modelo == str(_MODELO)


def _form(
    bucket_id: str, ports: ModeloExportPorts, operation: PinnedAuthorityOperation, *, with_events: bool = True
) -> ModeloWorkForm:
    return load_modelo_work_form(
        bucket_id,
        _MODELO,
        _FILING_YEAR,
        _PERIOD,
        operation=operation,
        work_unit_repository=ports.work_unit,
        calculation_repository=ports.calculation,
        verification_repository=VerificationReportCatalogueRepository(bucket_id=bucket_id),
        admission=None,
        language=OutputLanguage.ES,
        reference_on=_REFERENCE_DAY,
        bucket_events=ports.bucket_event if with_events else None,
        export_cited_values=_cited_values(ports, operation),
    ).form


def _opened_profile() -> str:
    """Seed the profile and give its store the layout a worker gives it when the profile is opened."""
    bucket_id = seed_profile()
    adopt_event_history(bucket_id)
    return bucket_id


def test_a_declaration_never_exported_states_no_export(isolated_backend: None) -> None:
    with bundled_indexed_authority().operation() as operation:
        bucket_id = _opened_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, revision_id = _seed(bucket_id, _FIRST_INPUTS, operation=operation)
        _make_current(ports, work_unit_id, revision_id)
        form = _form(bucket_id, ports, operation)

    assert form.calculation_revision_id == revision_id
    assert form.last_export is None


def test_an_export_of_the_current_calculation_reads_back_as_current(isolated_backend: None, tmp_path: Path) -> None:
    with bundled_indexed_authority().operation() as operation:
        bucket_id = _opened_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, revision_id = _seed(bucket_id, _FIRST_INPUTS, operation=operation)
        _make_current(ports, work_unit_id, revision_id)
        _export(tmp_path, ports, revision_id, operation)
        form = _form(bucket_id, ports, operation)
        without_events = _form(bucket_id, ports, operation, with_events=False)

    assert form.last_export is not None
    assert form.last_export.calculation_revision_id == revision_id
    assert form.last_export.current is True
    assert form.last_export.match is ModeloFormExportMatch.CURRENT
    assert form.last_export.exported_at == _EXPORTED_AT
    # The event history is what states the export; without it the loader claims none.
    assert without_events.last_export is None


def test_an_export_of_an_earlier_calculation_reads_back_as_no_longer_current(
    isolated_backend: None, tmp_path: Path
) -> None:
    with bundled_indexed_authority().operation() as operation:
        bucket_id = _opened_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, exported_revision_id = _seed(bucket_id, _FIRST_INPUTS, operation=operation)
        _make_current(ports, work_unit_id, exported_revision_id)
        _export(tmp_path, ports, exported_revision_id, operation)
        later_work_unit_id, later_revision_id = _seed(bucket_id, _LATER_INPUTS, _LATER_RESULT, operation=operation)
        assert later_work_unit_id == work_unit_id
        assert later_revision_id != exported_revision_id
        _make_current(ports, work_unit_id, later_revision_id)
        form = _form(bucket_id, ports, operation)

    assert form.calculation_revision_id == later_revision_id
    assert form.last_export is not None
    assert form.last_export.calculation_revision_id == exported_revision_id
    assert form.last_export.current is False
    assert form.last_export.match is ModeloFormExportMatch.EARLIER
    assert form.last_export.exported_at == _EXPORTED_AT


def test_a_recalculation_that_states_every_cited_value_again_keeps_the_file_current(
    isolated_backend: None, tmp_path: Path
) -> None:
    # The same figures under another revision identity: the export's own resolution cites the same values,
    # the taxpayer's account and identity included, so the file the operator holds is still the one to file.
    with bundled_indexed_authority().operation() as operation:
        bucket_id = _opened_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, exported_revision_id = _seed(bucket_id, _FIRST_INPUTS, operation=operation)
        _make_current(ports, work_unit_id, exported_revision_id)
        _export(tmp_path, ports, exported_revision_id, operation)
        _, recalculated_id = seed_revision(
            bucket_id=bucket_id,
            state=CalculationRevisionState.BORRADOR,
            modelo=str(_MODELO),
            filing_year=_FILING_YEAR,
            period=_PERIOD_CODE,
            input_values_by_casilla_id=dict(_SAME_INPUTS_RESTATED),
            binding_overrides=dict(_ZERO_PRIOR_BINDINGS),
            casilla_values={_M130_RESULT_CASILLA: _RESULT},
            operation=operation,
        )
        assert recalculated_id != exported_revision_id
        _make_current(ports, work_unit_id, recalculated_id)
        form = _form(bucket_id, ports, operation)

    assert form.calculation_revision_id == recalculated_id
    assert form.last_export is not None
    assert form.last_export.calculation_revision_id == exported_revision_id
    assert form.last_export.current is True
    assert form.last_export.match is ModeloFormExportMatch.CURRENT


def test_an_identity_edit_after_the_export_makes_the_file_stale_under_the_same_calculation(
    isolated_backend: None, tmp_path: Path
) -> None:
    with bundled_indexed_authority().operation() as operation:
        bucket_id = _opened_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, revision_id = _seed(bucket_id, _FIRST_INPUTS, operation=operation)
        _make_current(ports, work_unit_id, revision_id)
        _export(tmp_path, ports, revision_id, operation)
        before = _form(bucket_id, ports, operation)
        set_active_test_profile_facts((UserProfileFact(path="identity.surnames", value="Othername"),))
        after = _form(bucket_id, ports, operation)

    assert before.last_export is not None and before.last_export.current is True
    assert after.calculation_revision_id == revision_id
    assert after.last_export is not None
    assert after.last_export.current is False
    assert after.last_export.match is ModeloFormExportMatch.EARLIER


def _record_export_event(
    ports: ModeloExportPorts, bucket_id: str, work_unit_id: str, revision_id: str, extra: dict[str, str]
) -> None:
    """Append an export event of the shape the export writes, with the given further facts."""
    emit_modelo_bucket_event(
        repository=ports.bucket_event,
        bucket_id=bucket_id,
        event_type=BucketEventType.MODELO_EXPORTED,
        occurred_at=_EXPORTED_AT,
        actor="operator",
        object_type=BucketEventObjectType.CALCULATION_REVISION,
        object_id=revision_id,
        payload=_export_payload(work_unit_id, revision_id, extra),
    )


def _export_payload(work_unit_id: str, revision_id: str, extra: Mapping[str, str]) -> dict[str, str]:
    """The facts every export event records: the calculation, the declaration and its modelo."""
    return {"calculation_revision_id": revision_id, "work_unit_id": work_unit_id, "modelo": str(_MODELO), **extra}


def _export_event(
    bucket_id: str, work_unit_id: str, revision_id: str, extra: Mapping[str, str], occurred_at: datetime
) -> BucketEvent:
    """An export event of the shape the export writes: anchored on the calculation, naming the declaration."""
    return build_modelo_bucket_event(
        bucket_id=bucket_id,
        event_type=BucketEventType.MODELO_EXPORTED,
        occurred_at=occurred_at,
        actor="operator",
        object_type=BucketEventObjectType.CALCULATION_REVISION,
        object_id=revision_id,
        payload=_export_payload(work_unit_id, revision_id, extra),
    )


def test_an_export_recorded_without_a_digest_cannot_be_compared_and_is_neither_current_nor_stale(
    isolated_backend: None,
) -> None:
    with bundled_indexed_authority().operation() as operation:
        bucket_id = _opened_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, exported_revision_id = _seed(bucket_id, _FIRST_INPUTS, operation=operation)
        _make_current(ports, work_unit_id, exported_revision_id)
        _record_export_event(ports, bucket_id, work_unit_id, exported_revision_id, {})
        same_revision = _form(bucket_id, ports, operation)

    assert same_revision.last_export is not None
    assert same_revision.last_export.calculation_revision_id == exported_revision_id
    assert same_revision.last_export.current is False
    assert same_revision.last_export.match is ModeloFormExportMatch.UNKNOWN


_OTHER_WORK_UNIT_ID = "e" * 64


def _history(ports: ModeloExportPorts) -> BucketEventHistoryRepository:
    history = ports.bucket_event
    assert isinstance(history, BucketEventHistoryRepository)
    return history


def _exported_after(bucket_id: str, work_unit_id: str, revision_id: str, minutes: int) -> BucketEvent:
    return _export_event(bucket_id, work_unit_id, revision_id, {}, _EXPORTED_AT + timedelta(minutes=minutes))


@pytest.mark.parametrize("unrouted_minutes", [20, 40])
def test_the_latest_export_is_the_latest_to_occur_whatever_order_the_history_recorded_it_in(
    isolated_backend: None, unrouted_minutes: int
) -> None:
    with bundled_indexed_authority().operation() as operation:
        bucket_id = _opened_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, revision_id = _seed(bucket_id, _FIRST_INPUTS, operation=operation)
        _make_current(ports, work_unit_id, revision_id)
        history = _history(ports)
        # The export recorded last occurred first, and another declaration's export occurred after both.
        history.append_events((_exported_after(bucket_id, work_unit_id, revision_id, 30),))
        history.append_events((_exported_after(bucket_id, work_unit_id, revision_id, 10),))
        history.append_events((_exported_after(bucket_id, _OTHER_WORK_UNIT_ID, revision_id, 50),))
        # A writer of the whole history stores every event it loaded with one more, which has no route.
        history.save(
            append_bucket_event(history.load(), _exported_after(bucket_id, work_unit_id, revision_id, unrouted_minutes))
        )
        form = _form(bucket_id, ports, operation)
        recorded = [
            event
            for event in history.load().for_bucket(bucket_id, event_types=(BucketEventType.MODELO_EXPORTED,))
            if event.payload.get("work_unit_id") == work_unit_id
        ]

    assert form.last_export is not None
    assert form.last_export.exported_at == _EXPORTED_AT + timedelta(minutes=max(30, unrouted_minutes))
    assert form.last_export.exported_at == recorded[-1].occurred_at


def test_a_form_reads_none_of_the_history_beyond_its_modelo_to_find_its_latest_export(
    isolated_backend: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    with bundled_indexed_authority().operation() as operation:
        bucket_id = _opened_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, revision_id = _seed(bucket_id, _FIRST_INPUTS, operation=operation)
        _make_current(ports, work_unit_id, revision_id)
        history = _history(ports)
        unrelated = tuple(
            build_bucket_event(
                bucket_id=bucket_id,
                event_type=BucketEventType.LEDGER_TRANSACTION_ARCHIVED,
                occurred_at=_EXPORTED_AT + timedelta(minutes=index),
                actor="operator",
                object_type=BucketEventObjectType.LEDGER_TRANSACTION,
                object_id=f"{index:064x}",
                payload={"step": str(index)},
                payload_version=1,
            )
            for index in range(400)
        )
        for start in range(0, len(unrelated), 8):
            history.append_events(unrelated[start : start + 8])
        history.append_events((_exported_after(bucket_id, work_unit_id, revision_id, 10),))
        history.append_events((_exported_after(bucket_id, _OTHER_WORK_UNIT_ID, revision_id, 20),))
        decoded: list[str] = []
        decode = BucketEventHistoryRepository._decode

        def counted[PayloadT: BaseModel](record: SecureObjectRecord, payload_type: type[PayloadT]) -> PayloadT:
            payload = decode(record, payload_type)
            assert isinstance(payload, BucketEventHistoryCatalogue | BucketEventHistorySegment)
            decoded.extend(payload.events)
            return payload

        monkeypatch.setattr(BucketEventHistoryRepository, "_decode", staticmethod(counted))
        form = _form(bucket_id, ports, operation)

    assert form.last_export is not None
    assert form.last_export.exported_at == _EXPORTED_AT + timedelta(minutes=10)
    assert decoded
    assert {event.event_id for event in unrelated}.isdisjoint(decoded)


def _export_to(
    output_path: Path,
    ports: ModeloExportPorts,
    calculation_revision_id: str,
    operation: PinnedAuthorityOperation,
    *,
    mutation_writer: Callable[[Callable[[], None]], None] | None = None,
) -> None:
    export_modelo_revision(
        ModeloExportCommand(calculation_revision_id=calculation_revision_id, output_path=output_path, actor="operator"),
        workflow_profile=export_taxpayer_profile().model_copy(update={"activity_start_date": _ACTIVITY_START}),
        export_ports=ports,
        clock=_EXPORTED_AT,
        operation=operation,
        mutation_writer=mutation_writer,
    )


def _export_events(bucket_id: str, ports: ModeloExportPorts) -> list[object]:
    return list(ports.bucket_event.load().for_bucket(bucket_id, event_types=(BucketEventType.MODELO_EXPORTED,)))


def test_a_file_another_writer_put_on_the_path_during_export_states_no_export(
    isolated_backend: None, tmp_path: Path
) -> None:
    output_path = tmp_path / "declaration.txt"
    other_bytes = b"written by another program"
    writes: list[str] = []

    def occupy_the_path_before_publication(write: Callable[[], None]) -> None:
        # The first admitted write fills the staging file; the second publishes it.
        writes.append("write")
        if len(writes) == 2:
            output_path.write_bytes(other_bytes)
        write()

    with bundled_indexed_authority().operation() as operation:
        bucket_id = _opened_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, revision_id = _seed(bucket_id, _FIRST_INPUTS, operation=operation)
        _make_current(ports, work_unit_id, revision_id)
        with pytest.raises(ModeloExportOutputPathError):
            _export_to(output_path, ports, revision_id, operation, mutation_writer=occupy_the_path_before_publication)
        events = _export_events(bucket_id, ports)
        form = _form(bucket_id, ports, operation)

    assert len(writes) == 2
    assert events == []
    assert form.last_export is None
    assert output_path.read_bytes() == other_bytes


def test_a_published_file_whose_export_could_not_be_recorded_is_withdrawn(
    isolated_backend: None, tmp_path: Path
) -> None:
    output_path = tmp_path / "declaration.txt"

    class EventStoreUnavailableError(OSError):
        pass

    def refuse_the_event_write(_write: Callable[[], None]) -> None:
        raise EventStoreUnavailableError("event history could not be written")

    with bundled_indexed_authority().operation() as operation:
        bucket_id = _opened_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, revision_id = _seed(bucket_id, _FIRST_INPUTS, operation=operation)
        _make_current(ports, work_unit_id, revision_id)
        failing_ports = modelo_export_ports_for_test(
            bucket_id=bucket_id,
            bucket_event=BucketEventHistoryRepository(mutation_writer=refuse_the_event_write),
        )
        with pytest.raises(EventStoreUnavailableError):
            _export_to(output_path, failing_ports, revision_id, operation)
        events = _export_events(bucket_id, ports)
        form = _form(bucket_id, ports, operation)

    assert not output_path.exists()
    assert events == []
    assert form.last_export is None
