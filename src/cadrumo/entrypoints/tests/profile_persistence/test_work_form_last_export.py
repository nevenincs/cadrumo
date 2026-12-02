"""A declaration's form states the latest file exported for it, and whether it still matches.

Driven over real encrypted storage: a revision is seeded, exported through the
real export service, which appends the durable export event, and the form is
read back through the real form loader with the profile's event history. A
declaration never exported states no export; one exported from its current
calculation states that file as current; once a newer calculation becomes the
declaration's current one, the same file is still stated, naming the older
calculation, and no longer current.

The event is recorded only for a file that reached the operator's path: a
publication refused because the path became occupied states no export, and a
file whose event could not be recorded is withdrawn rather than left unstated.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.modelos_verification_reports import VerificationReportCatalogueRepository
from cadrumo.adapters.persistence.profile.tests.modelo_export_ports_support import modelo_export_ports_for_test
from cadrumo.adapters.persistence.profile.tests.modelo_export_support import (
    export_taxpayer_profile,
    isolated_backend,
    seed_profile,
    seed_revision,
)
from cadrumo.application.filing.runtime import build_runtime_schema_provider
from cadrumo.application.modelo.export import export_modelo_revision
from cadrumo.application.modelo.export_contracts import ModeloExportCommand
from cadrumo.application.modelo.export_input_scope import export_file_depends_on_revision_alone
from cadrumo.application.modelo.export_ports import ModeloExportPorts
from cadrumo.application.modelo.export_sink import ModeloExportOutputPathError
from cadrumo.application.modelo.modelo_bucket_events import emit_modelo_bucket_event
from cadrumo.application.modelo.work_form_models import ModeloWorkForm
from cadrumo.application.modelo.work_form_service import load_modelo_work_form
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.period import Period
from cadrumo.domain.buckets.event import BucketEventObjectType, BucketEventType
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.ids import BindingId
from cadrumo.domain.modelos.calculation_revision import (
    CalculationRevisionState,
    derive_export_input_digest_from_revision,
)
from cadrumo.domain.modelos.codes import ModeloCode
from cadrumo.domain.modelos.repository import upsert_work_unit
from cadrumo.domain.modelos.work_unit import WorkUnitCatalogue

__all__ = ["isolated_backend"]

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]
_M130_RESULT_CASILLA = validated_casilla_id("19", surface="m130 last export test")

_FILING_YEAR = 2026
_PERIOD_CODE = "4T"
_PERIOD = Period.from_year_and_code(_FILING_YEAR, _PERIOD_CODE)
_MODELO = ModeloCode("130")
# The profile's activity starts in the quarter, so no earlier quarter is owed
# and the cross-period gate has nothing to demand before the export.
_ACTIVITY_START = date(_FILING_YEAR, 10, 1)
_INGRESOS_CASILLA = validated_casilla_id("01", surface="work form last export test")
_GASTOS_CASILLA = validated_casilla_id("gastos-deducibles-previos", surface="work form last export test")
_FIRST_INPUTS = {_INGRESOS_CASILLA: "250.00", _GASTOS_CASILLA: "0.00"}
_LATER_INPUTS = {_INGRESOS_CASILLA: "300.00", _GASTOS_CASILLA: "0.00"}
_ZERO_PRIOR_BINDINGS: dict[BindingId, str] = {
    "modelo-130-estimacion-directa-modalidad": "directa_normal",
    "modelo-130-pagos-fraccionados-anteriores": "0",
    "modelo-130-resultados-negativos-anteriores": "0",
    "irpf.previous_year_economic_activity_net_income": "0",
}
_RESULT = Decimal("-50.00")
_M720_INPUT_CASILLA = validated_casilla_id("decl.ejercicio", surface="work form last export test")
_M720_VALUATION_CASILLA = validated_casilla_id("cuentas.valoracion", surface="work form last export test")
# Edition layouts of the filing year: what each cites decides whether a recalculation can show the file unchanged.
_SCOPE_EXPECTED = {
    ("130", "4T"): False,
    ("303", "4T"): False,
    ("111", "4T"): False,
    ("349", "4T"): False,
    ("720", "0A"): True,
    ("190", "0A"): True,
    ("193", "0A"): True,
    ("308", "4T"): True,
    ("309", "4T"): True,
    ("369", "4T"): True,
}
_SCOPE_SAMPLE = tuple(_SCOPE_EXPECTED)
_LATER_RESULT = Decimal("125.50")
_EXPORTED_AT = datetime(_FILING_YEAR + 1, 1, 20, 12, 0, tzinfo=UTC)
_REFERENCE_DAY = date(_FILING_YEAR + 1, 1, 20)


def _seed(bucket_id: str, inputs: dict[CasillaId, str], result: Decimal = _RESULT) -> tuple[str, str]:
    return seed_revision(
        bucket_id=bucket_id,
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        modelo=str(_MODELO),
        filing_year=_FILING_YEAR,
        period=_PERIOD_CODE,
        input_values_by_casilla_id=dict(inputs),
        binding_overrides=dict(_ZERO_PRIOR_BINDINGS),
        casilla_values={_M130_RESULT_CASILLA: result},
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


def _export(
    tmp_path: Path, ports: ModeloExportPorts, calculation_revision_id: str, operation: PinnedAuthorityOperation
) -> None:
    result = export_modelo_revision(
        ModeloExportCommand(
            calculation_revision_id=calculation_revision_id,
            output_path=tmp_path / f"modelo-{_MODELO}-{_FILING_YEAR}-{_PERIOD_CODE}.txt",
            actor="operator",
        ),
        workflow_profile=export_taxpayer_profile().model_copy(update={"activity_start_date": _ACTIVITY_START}),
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
    ).form


def test_a_declaration_never_exported_states_no_export(isolated_backend: None) -> None:
    with bundled_indexed_authority().operation() as operation:
        bucket_id = seed_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, revision_id = _seed(bucket_id, _FIRST_INPUTS)
        _make_current(ports, work_unit_id, revision_id)
        form = _form(bucket_id, ports, operation)

    assert form.calculation_revision_id == revision_id
    assert form.last_export is None


def test_an_export_of_the_current_calculation_reads_back_as_current(isolated_backend: None, tmp_path: Path) -> None:
    with bundled_indexed_authority().operation() as operation:
        bucket_id = seed_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, revision_id = _seed(bucket_id, _FIRST_INPUTS)
        _make_current(ports, work_unit_id, revision_id)
        _export(tmp_path, ports, revision_id, operation)
        form = _form(bucket_id, ports, operation)
        without_events = _form(bucket_id, ports, operation, with_events=False)

    assert form.last_export is not None
    assert form.last_export.calculation_revision_id == revision_id
    assert form.last_export.current is True
    assert form.last_export.exported_at == _EXPORTED_AT
    # The event history is what states the export; without it the loader claims none.
    assert without_events.last_export is None


def test_an_export_of_an_earlier_calculation_reads_back_as_no_longer_current(
    isolated_backend: None, tmp_path: Path
) -> None:
    with bundled_indexed_authority().operation() as operation:
        bucket_id = seed_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, exported_revision_id = _seed(bucket_id, _FIRST_INPUTS)
        _make_current(ports, work_unit_id, exported_revision_id)
        _export(tmp_path, ports, exported_revision_id, operation)
        later_work_unit_id, later_revision_id = _seed(bucket_id, _LATER_INPUTS, _LATER_RESULT)
        assert later_work_unit_id == work_unit_id
        assert later_revision_id != exported_revision_id
        _make_current(ports, work_unit_id, later_revision_id)
        form = _form(bucket_id, ports, operation)

    assert form.calculation_revision_id == later_revision_id
    assert form.last_export is not None
    assert form.last_export.calculation_revision_id == exported_revision_id
    assert form.last_export.current is False
    assert form.last_export.exported_at == _EXPORTED_AT


def test_a_store_reading_modelo_stays_stale_after_a_recalculation_to_the_same_figures(
    isolated_backend: None, tmp_path: Path
) -> None:
    # Modelo 130 writes the selected account, which the revision does not pin, so only its own revision is current.
    with bundled_indexed_authority().operation() as operation:
        bucket_id = seed_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, exported_revision_id = _seed(bucket_id, _FIRST_INPUTS)
        _make_current(ports, work_unit_id, exported_revision_id)
        _export(tmp_path, ports, exported_revision_id, operation)
        _, later_revision_id = _seed(bucket_id, _LATER_INPUTS)
        assert later_revision_id != exported_revision_id
        _make_current(ports, work_unit_id, later_revision_id)
        form = _form(bucket_id, ports, operation)

    assert form.last_export is not None
    assert form.last_export.calculation_revision_id == exported_revision_id
    assert form.last_export.current is False


def test_the_export_scope_splits_the_registry_by_what_each_layout_cites(isolated_backend: None) -> None:
    with bundled_indexed_authority().operation() as operation:
        scope = {
            (modelo, period): export_file_depends_on_revision_alone(
                build_runtime_schema_provider(
                    filing_year=_FILING_YEAR,
                    period=Period.from_year_and_code(_FILING_YEAR, period),
                    modelos=(modelo,),
                    operation=operation,
                ).get_subview(modelo)
            )
            for modelo, period in _SCOPE_SAMPLE
        }

    assert scope == _SCOPE_EXPECTED


def _seed_720(bucket_id: str, inputs: dict[CasillaId, str], valuation: Decimal) -> tuple[str, str]:
    return seed_revision(
        bucket_id=bucket_id,
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        modelo="720",
        filing_year=_FILING_YEAR,
        period="0A",
        input_values_by_casilla_id=dict(inputs),
        binding_overrides={},
        casilla_values={_M720_VALUATION_CASILLA: valuation},
    )


def _form_720(bucket_id: str, ports: ModeloExportPorts, operation: PinnedAuthorityOperation) -> ModeloWorkForm:
    return load_modelo_work_form(
        bucket_id,
        ModeloCode("720"),
        _FILING_YEAR,
        Period.from_year_and_code(_FILING_YEAR, "0A"),
        operation=operation,
        work_unit_repository=ports.work_unit,
        calculation_repository=ports.calculation,
        verification_repository=VerificationReportCatalogueRepository(bucket_id=bucket_id),
        admission=None,
        language=OutputLanguage.ES,
        reference_on=_REFERENCE_DAY,
        bucket_events=ports.bucket_event,
    ).form


def test_a_revision_only_modelo_stays_current_for_the_same_figures_and_stale_for_a_changed_one(
    isolated_backend: None,
) -> None:
    # Modelo 720 cites the taxpayer's identity only. The export event is written as the export writes it, with the
    # digest of the revision it rendered; the export of a modelo 720 itself needs a full informative return.
    with bundled_indexed_authority().operation() as operation:
        bucket_id = seed_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, exported_revision_id = _seed_720(bucket_id, {_M720_INPUT_CASILLA: "1"}, Decimal("1000.00"))
        _make_current(ports, work_unit_id, exported_revision_id)
        exported = ports.calculation.load(operation=operation).get(exported_revision_id)
        assert exported is not None
        _record_export_event(
            ports,
            bucket_id,
            work_unit_id,
            exported_revision_id,
            {"export_input_digest": derive_export_input_digest_from_revision(exported)},
        )
        _, same_figures_id = _seed_720(bucket_id, {_M720_INPUT_CASILLA: "2"}, Decimal("1000.00"))
        assert same_figures_id != exported_revision_id
        _make_current(ports, work_unit_id, same_figures_id)
        same = _form_720(bucket_id, ports, operation)
        _, changed_id = _seed_720(bucket_id, {_M720_INPUT_CASILLA: "2"}, Decimal("1000.01"))
        _make_current(ports, work_unit_id, changed_id)
        changed = _form_720(bucket_id, ports, operation)

    assert same.last_export is not None
    assert same.last_export.current is True
    assert changed.last_export is not None
    assert changed.last_export.current is False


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
        payload={"calculation_revision_id": revision_id, "work_unit_id": work_unit_id, **extra},
    )


def test_an_export_event_without_a_digest_is_judged_by_its_revision_alone(isolated_backend: None) -> None:
    with bundled_indexed_authority().operation() as operation:
        bucket_id = seed_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, exported_revision_id = _seed(bucket_id, _FIRST_INPUTS)
        _make_current(ports, work_unit_id, exported_revision_id)
        _record_export_event(ports, bucket_id, work_unit_id, exported_revision_id, {})
        same_revision = _form(bucket_id, ports, operation)
        # The same figures under another revision identity: with no digest recorded, nothing says the file still matches.
        _, later_revision_id = _seed(bucket_id, _LATER_INPUTS)
        _make_current(ports, work_unit_id, later_revision_id)
        other_revision = _form(bucket_id, ports, operation)

    assert same_revision.last_export is not None
    assert same_revision.last_export.current is True
    assert other_revision.last_export is not None
    assert other_revision.last_export.current is False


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
        bucket_id = seed_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, revision_id = _seed(bucket_id, _FIRST_INPUTS)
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
        bucket_id = seed_profile()
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, revision_id = _seed(bucket_id, _FIRST_INPUTS)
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
