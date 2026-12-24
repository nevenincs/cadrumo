"""A filed listing answers from the register reading a sync keeps.

A pair the stored reading already answers is not asked of the AEAT again; a
pair it lacks is asked through the open register's question forms, the same way
a sync asks it. A listing keeps nothing of what it asked.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import cast, override

import pytest

from ....core.period import Period
from ....core.time.clock import now, today_madrid
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...calculations.observations_repository import ObservationEnvelopePayload, ObservationSourceKind
from ..expedientes_ports import ExpedientesDeclaration
from ..filed_capture_queries import list_filed_data, list_filed_data_bulk
from ..filed_data_ports import FiledDataRegisterPort
from ..filed_held_state import FiledHeldState
from ..filed_observation_ports import FiledObservationProtocol
from ..filed_register_ledger import FiledRegisterLedger, read_filed_register
from ..filed_register_sweep import FiledRegisterAnswerKind, FiledRegisterPairAnswer, filed_register_answer
from .filed_observation_test_support import UnavailableFiledDataCapturePort, nothing_held, nothing_stored
from .walked_register_questions import TEST_SIGN_IN_METHOD

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_MODELO = "303"


def _row(year: int) -> ExpedientesDeclaration:
    period = Period.from_year_and_code(year, "4T")
    return ExpedientesDeclaration(
        modelo=_MODELO,
        ejercicio=year,
        period=period,
        expediente_id=f"{year}30300000001A",
        estado="ALTA",
        presented_at=now(),
        justificante_link_text="Ver",
        archive_link_text="Ver",
    )


class _Questions:
    """One form of a synthetic register: it lists one return for every year asked and records each question."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, int]] = []

    async def offered_modelos(self) -> tuple[str, ...]:
        return ()

    async def answer(self, *, modelo: str, ejercicio: int) -> FiledRegisterPairAnswer:
        self.asked.append((modelo, ejercicio))
        return filed_register_answer(modelo, ejercicio, FiledRegisterAnswerKind.ROWS, rows=(_row(ejercicio),))


class _Register:
    """An open register that answers only through its question form; it has no on-screen walk."""

    walk_timeout_ms = 1000
    sign_in_method = TEST_SIGN_IN_METHOD

    def __init__(self, questions: _Questions) -> None:
        self.question_forms = (questions,)


class _RegisterPort(UnavailableFiledDataCapturePort):
    """Remote register stand-in that counts the sessions it opens."""

    def __init__(self) -> None:
        self.opened = 0
        self.questions = _Questions()

    @override
    @asynccontextmanager
    async def open_register(self, *, operation: str, **_kwargs: object) -> AsyncGenerator[FiledDataRegisterPort]:
        del operation
        self.opened += 1
        yield cast(FiledDataRegisterPort, _Register(self.questions))


class _StoredReading:
    """The register reading a sync stored; a listing may read it and must not replace it."""

    def __init__(self, ledger: FiledRegisterLedger) -> None:
        self._ledger = ledger

    def load(self) -> FiledRegisterLedger:
        return self._ledger

    def store(self, ledger: FiledRegisterLedger) -> None:
        raise AssertionError("a listing keeps nothing")


def _reading_of(years: tuple[int, ...]) -> _StoredReading:
    """Return the reading a sync that asked ``years`` would have stored."""
    port = _RegisterPort()
    reading = asyncio.run(
        read_filed_register(
            tuple((_MODELO, year) for year in years),
            ledger=FiledRegisterLedger(),
            register=_Register(port.questions),
            today=today_madrid(),
            moment=now(),
        )
    )
    return _StoredReading(reading.ledger)


def test_a_listing_the_stored_reading_answers_asks_the_aeat_nothing() -> None:
    envelope = filing_year_envelope()
    years = (envelope.floor - 1, envelope.floor)
    stored = _reading_of(years)
    single_port, bulk_port = _RegisterPort(), _RegisterPort()

    with bundled_indexed_authority().operation() as operation:
        single = asyncio.run(
            list_filed_data(
                filed_data_port=single_port,
                modelo=_MODELO,
                year_from=years[0],
                year_to=years[-1],
                authority_operation=operation,
                register_ledger=stored,
                held_observation=nothing_held,
                stored_figures=nothing_stored,
            )
        )
        bulk = asyncio.run(
            list_filed_data_bulk(
                filed_data_port=bulk_port,
                modelos=(_MODELO,),
                year_from=years[0],
                year_to=years[-1],
                operation=operation,
                register_ledger=stored,
                held_observation=nothing_held,
                stored_figures=nothing_stored,
            )
        )

    assert (single_port.opened, single_port.questions.asked) == (0, [])
    assert (bulk_port.opened, bulk_port.questions.asked) == (0, [])
    assert sorted(row.year for row in single.rows) == list(years)
    assert sorted(row.year for row in bulk.rows) == list(years)
    assert (single.failures, bulk.failures) == ((), ())


def test_a_listing_asks_only_the_pairs_the_stored_reading_lacks_through_the_question_form() -> None:
    envelope = filing_year_envelope()
    known, lacking = envelope.floor - 1, envelope.floor
    port = _RegisterPort()

    with bundled_indexed_authority().operation() as operation:
        report = asyncio.run(
            list_filed_data_bulk(
                filed_data_port=port,
                modelos=(_MODELO,),
                year_from=known,
                year_to=lacking,
                operation=operation,
                register_ledger=_reading_of((known,)),
                held_observation=nothing_held,
                stored_figures=nothing_stored,
            )
        )

    # One session, one question, asked of the form: the synthetic register has no on-screen walk to fall back on.
    assert (port.opened, port.questions.asked) == (1, [(_MODELO, lacking)])
    assert sorted(row.year for row in report.rows) == [known, lacking]


def _stored(
    row: ExpedientesDeclaration,
    *,
    figures: int,
    file_held: bool,
    design: RegistrySnapshotRef | None = None,
    **noted: str,
) -> FiledObservationProtocol:
    """Return what the profile stores of ``row``: so many figures, its file or not, and what was noted beside it."""
    return cast(
        FiledObservationProtocol,
        SimpleNamespace(
            casillas=(object(),) * figures,
            artefacts=(SimpleNamespace(kind="submitted_file"),) if file_held else (),
            metadata=noted,
            modelo=row.modelo,
            ejercicio=row.ejercicio,
            period=row.period,
            expediente_id=row.expediente_id,
            registry_snapshot_ref=design,
        ),
    )


def test_each_listed_row_says_what_the_profile_holds_of_its_return() -> None:
    envelope = filing_year_envelope()
    years = tuple(range(envelope.floor - 3, envelope.floor + 1))
    never_fetched, file_not_given, figures_unread, read = (_row(year) for year in years)
    in_history: dict[int, ObservationEnvelopePayload] = {}
    custody = {
        file_not_given.expediente_id: _stored(
            file_not_given, figures=1, file_held=False, submitted_file_capture_error="synthetic download failure"
        ),
        figures_unread.expediente_id: _stored(
            figures_unread, figures=0, file_held=True, submitted_file_extraction_error="synthetic layout refusal"
        ),
    }
    port = _RegisterPort()
    with bundled_indexed_authority().operation() as operation:
        design = operation.filed_document_ref(
            read.modelo, filing_year=read.ejercicio, period=read.period.registry_token
        )
        custody[read.expediente_id] = _stored(read, figures=1, file_held=True, design=design)
        in_history[read.ejercicio] = cast(
            ObservationEnvelopePayload,
            cast(
                object,
                SimpleNamespace(
                    source_kind=ObservationSourceKind.AEAT_SEDE_JUSTIFICANTE,
                    source_metadata={"aeat_expediente_id": read.expediente_id},
                    registry_snapshot_ref=design,
                ),
            ),
        )
        report = asyncio.run(
            list_filed_data(
                filed_data_port=port,
                modelo=_MODELO,
                year_from=years[0],
                year_to=years[-1],
                authority_operation=operation,
                register_ledger=_reading_of(years),
                held_observation=lambda key: custody.get(key[3]),
                stored_figures=lambda _modelo, period: in_history.get(period.filing_year),
            )
        )

    assert port.opened == 0
    assert {row.year: (row.held_state, row.held_reason) for row in report.rows} == {
        never_fetched.ejercicio: (FiledHeldState.NOT_HELD, None),
        file_not_given.ejercicio: (FiledHeldState.NOT_HELD, "synthetic download failure"),
        figures_unread.ejercicio: (FiledHeldState.HELD_FIGURES_UNREAD, "synthetic layout refusal"),
        read.ejercicio: (FiledHeldState.HELD_AND_READ, None),
    }
