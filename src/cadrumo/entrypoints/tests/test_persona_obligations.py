"""Each canonical persona owes, and does not owe, what its hand-grounded expectations state, per year and period.

The expectations (``dev/fixtures/personas/<persona>/expectations.toml``) are
derived from the ledger and the law, never from a run. Each case materialises
the persona through production operations, reads its obligations through the
registered overview operations (the explanation of a modelo and the calendar of
its filing windows) and calculates the periods whose casillas the expectations
state. A mismatch is a product or expectation defect to be re-derived, never
copied: nothing here edits an expected value to agree with a run.

An expectation grounded ``unverified`` is a known gap and is not asserted. A
value stated only as named concepts, or per counterparty, carries no registry
casilla and is not re-derived here. A value that states a ``refusal`` asserts
that the application refuses the period's calculation with that error code, or,
when its ``refusal_stage`` is verify or export, that the calculation completes
(the persona table asserts the later stage's refusal); a casilla stated
``not_sourced`` asserts that the application does not yet carry the figure the
law gives; an obligation that states a ``calendar_advice`` asserts that the
calendar advises it instead of showing a window row; a period values are
stated for whose verdict turns on a figure stated on its own work unit (one an
obligation states not applicable, or one whose prior figures are attested on it)
is left to the persona table, which reads the calendar after calculating it. A modelo whose obligations
of one year state different applicability for different periods has each
period's verdict read from the calendar, suppressed obligations shown, since the
explanation states one verdict per modelo.

The stated periods run in chain order, quarters before the annual returns, and
a quarter whose verification is granted is filed locally before the next one
calculates, so a later quarter reads its predecessors as filed (RIRPF art.
110.1.a: casilla 05 of a Modelo 130 deducts the earlier quarters' pagos).
Local filing records a PRESENTADO revision and submits nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import cache
from pathlib import Path

import pytest

from ...application.modelo.m303_attestation_operation import (
    MODELO_WORK_M303_ATTESTATION_OPERATION_DEFINITION_ID,
    ModeloWorkM303AttestationPublicResultV2,
    ModeloWorkM303AttestationRequest,
)
from ...application.modelo.m303_filing_answer_contracts import ModeloWorkCalculateOrdinaryM303EvidenceRequestV2
from ...application.modelo.operation_shared import (
    MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
    MODELO_WORK_FILE_OPERATION_DEFINITION_ID,
    MODELO_WORK_VERIFY_OPERATION_DEFINITION_ID,
)
from ...application.modelo.revision_selection_operation import (
    MODELO_WORK_REVISION_OPERATION_DEFINITION_ID,
    ModeloWorkRevisionProjection,
    ModeloWorkRevisionRequest,
)
from ...application.modelo.revision_snapshot_operation import (
    MODELO_WORK_REVISION_SNAPSHOT_OPERATION_DEFINITION_ID,
    ModeloWorkRevisionSnapshotProjection,
    ModeloWorkRevisionSnapshotRequest,
)
from ...application.modelo.work_calculation_contracts import (
    ModeloWorkCalculatePublicResultV3,
    ModeloWorkCalculateRequest,
)
from ...application.modelo.work_create_operation import (
    MODELO_WORK_CREATE_OPERATION_DEFINITION_ID,
    ModeloWorkCreateRequest,
    ModeloWorkCreateSuccess,
)
from ...application.modelo.work_filing_contracts import (
    ModeloWorkFileApproval,
    ModeloWorkFilePublicResultV2,
    ModeloWorkFileRequest,
)
from ...application.modelo.work_verification_contracts import (
    ModeloWorkVerifyPublicResultV2,
    ModeloWorkVerifyRequest,
)
from ...application.operations.public_period import PublicPeriod
from ...application.operations.public_scalar import PublicNamedScalar, restore_scalar
from ...application.overview.read_calendar_item_projection import OverviewCalendarEntrySnapshot
from ...application.overview.read_payload import OverviewCalendarRead, OverviewExplainRead
from ...application.overview.read_request import OVERVIEW_READ_DEFINITION_IDS, OverviewReadKind, OverviewReadRequest
from ...application.overview.read_result import OverviewReadProjection
from ...core.external_constants import OutputLanguage
from ...domain.attachments.m303_filing_evidence import M303Exonerado390ApplicabilityAssertion
from ...domain.calculations.registry.applicability_models import ApplicabilityVerdict
from ...domain.calculations.registry.authority import bundled_indexed_authority
from ...tests.persona_expectations import per_period_modelos, values_in_force
from ...tests.persona_types import ExpectedDeadline, ExpectedObligation, Persona, YearEnvelope
from ...tests.personas import persona_ids, read_persona
from .persona_history_replay import filing_key
from .persona_materialisation import materialised_persona
from .persona_operations import attest_before_first_calculation, run_operation, settle_operation
from .persona_prior_carries import attest_prior_carries
from .persona_world import (
    PERSONA_ACTOR,
    MaterialisedPersona,
    PersonaMaterialisationError,
    PersonaWorld,
    ReplayScope,
    year_envelope,
)

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


@dataclass(frozen=True, slots=True)
class _Case:
    persona_id: str
    year: int

    @property
    def id(self) -> str:
        return f"{self.persona_id}-{self.year}"


@cache
def _personas() -> dict[str, Persona]:
    """Every persona of the catalogue, read under the registry's year envelope."""
    return {persona_id: read_persona(persona_id, envelope=_envelope()) for persona_id in persona_ids()}


def _asserted_obligations(persona: Persona) -> list[tuple[int, ExpectedObligation]]:
    envelope = _envelope()
    return [
        (item.year.resolve(envelope), item)
        for item in persona.expectations.obligations
        if item.grounding != "unverified"
    ]


@cache
def _envelope() -> YearEnvelope:
    """The registry's supported filing-year envelope."""
    with bundled_indexed_authority().operation() as operation:
        return year_envelope(operation)


def _cases(select: Callable[[Persona], set[int]]) -> list[pytest.ParameterSet]:
    return [
        pytest.param(_Case(persona_id, year), id=_Case(persona_id, year).id)
        for persona_id, persona in _personas().items()
        for year in sorted(select(persona))
    ]


def _obligation_years(persona: Persona) -> set[int]:
    return {year for year, _item in _asserted_obligations(persona)}


def _value_years(persona: Persona) -> set[int]:
    envelope = _envelope()
    return {
        year
        for year, value in values_in_force(persona.expectations.values, envelope)
        if (value.casillas or value.not_sourced or value.refusal is not None) and value.grounding != "unverified"
    }


def _asserted_after_calculation(persona: Persona) -> set[tuple[str, int, str]]:
    """The returns ``(modelo, year, period)`` whose calendar verdict this pre-calculation read cannot assert.

    Those are the returns values are stated for whose verdict turns on a figure stated on the return's own work unit:
    one an obligation states not applicable, and one whose prior figures the persona attests on it while entering no
    work input there (a Modelo 202 instalment whose base is the cuota of a Modelo 200 the profile does not hold). The
    persona table calculates each of them with that figure stated and then reads the calendar, or files it.
    """
    envelope = _envelope()
    stated = {
        (value.modelo, year, value.period)
        for year, value in values_in_force(persona.expectations.values, envelope)
        if value.counterparty is None
        and (value.casillas or value.roles or value.not_sourced or value.refusal is not None)
    }
    not_applicable = {
        (item.modelo, item.year.resolve(envelope), period)
        for item in persona.expectations.obligations
        if item.applicable is False
        for period in item.periods
    }
    entered = {(item.modelo, item.year.resolve(envelope), item.period) for item in persona.work_inputs}
    attested_on_own_return = {
        (entry.modelo, entry.year.resolve(envelope), entry.period) for entry in persona.attested_prior_values
    } - entered
    return stated & (not_applicable | attested_on_own_return)


def _scope(persona: Persona) -> ReplayScope:
    """The history scope when the persona holds returns or observations of earlier years, else the full ledger."""
    return (
        ReplayScope.HISTORY
        if persona.filed_returns or persona.calculated_returns or persona.local_observations or persona.aeat_filings
        else ReplayScope.FULL
    )


def _read(world: PersonaWorld, request: OverviewReadRequest) -> OverviewReadProjection:
    return run_operation(world, OVERVIEW_READ_DEFINITION_IDS[request.kind], request, OverviewReadProjection)


def _next_business_day(day: date) -> date:
    following = day + timedelta(days=1)
    while following.weekday() >= 5:
        following += timedelta(days=1)
    return following


@dataclass(frozen=True, slots=True)
class _CalendarObservation:
    """What the calendar read of one case showed: its window rows, suppressed verdicts and advices."""

    entries: dict[tuple[str, str], OverviewCalendarEntrySnapshot] = field(default_factory=dict)
    suppressed: dict[tuple[str, str], ApplicabilityVerdict] = field(default_factory=dict)
    advised: set[tuple[str, str]] = field(default_factory=set)


def _observe_calendar(world: PersonaWorld, case: _Case, problems: list[str]) -> _CalendarObservation:
    """Read the calendar of the case's years, suppressed obligations shown; a refusal is a problem, not a raise."""
    try:
        calendar_read = _read(
            world,
            OverviewReadRequest(
                profile_id=world.profile_id,
                kind=OverviewReadKind.CALENDAR,
                output_language=OutputLanguage.ES,
                from_date=date(case.year, 1, 1),
                to_date=date(case.year + 1, 12, 31),
                show_suppressed=True,
            ),
        ).payload
    except PersonaMaterialisationError as error:
        problems.append(f"the calendar read was refused: {error}")
        return _CalendarObservation()
    assert isinstance(calendar_read, OverviewCalendarRead)
    assert calendar_read.calendar is not None
    entries = {
        (entry.modelo, entry.period.rsplit(" ", 1)[-1]): entry
        for entry in calendar_read.calendar.entries
        if entry.filing_year == case.year
    }
    suppressed = {
        (row.modelo, code): row.verdict
        for row in calendar_read.calendar.suppressed_entries
        for row_year, _, code in (row.period.rpartition(" "),)
        if row_year == str(case.year)
    }
    advised = {(item.modelo, item.reason.value) for item in calendar_read.calendar.coverage.advised}
    return _CalendarObservation(entries, suppressed, advised)


def _explained_verdicts(
    world: PersonaWorld, case: _Case, obligations: list[ExpectedObligation], problems: list[str]
) -> dict[str, tuple[ApplicabilityVerdict, bool]]:
    """The one verdict the explanation states per modelo, for the modelos whose periods share it."""
    verdicts: dict[str, tuple[ApplicabilityVerdict, bool]] = {}
    for item in obligations:
        try:
            explained = _read(
                world,
                OverviewReadRequest(
                    profile_id=world.profile_id,
                    kind=OverviewReadKind.EXPLAIN,
                    output_language=OutputLanguage.ES,
                    modelo=item.modelo,
                    year=case.year,
                ),
            ).payload
        except PersonaMaterialisationError as error:
            problems.append(f"Modelo {item.modelo}: the explanation was refused: {error}")
            continue
        assert isinstance(explained, OverviewExplainRead)
        verdicts[item.modelo] = (explained.explanation.verdict, explained.explanation.applicable)
    return verdicts


def _expected_verdict(item: ExpectedObligation) -> tuple[ApplicabilityVerdict, bool]:
    if item.applicable == "unknown":
        return (ApplicabilityVerdict.INCOMPLETE, False)
    if item.applicable:
        return (ApplicabilityVerdict.APPLICABLE, True)
    return (ApplicabilityVerdict.NOT_APPLICABLE, False)


def _check_period_verdicts(
    item: ExpectedObligation,
    case: _Case,
    expected_verdict: tuple[ApplicabilityVerdict, bool],
    calendar: _CalendarObservation,
    problems: list[str],
) -> None:
    for period in item.periods:
        shown = (
            ApplicabilityVerdict.APPLICABLE
            if (item.modelo, period) in calendar.entries
            else calendar.suppressed.get((item.modelo, period))
        )
        if shown != expected_verdict[0]:
            problems.append(
                f"Modelo {item.modelo} {case.year} {period}: calendar shows {shown or 'nothing'}, "
                f"expected {expected_verdict[0]} ({item.legal_ref})"
            )


def _check_calendar_rows(
    item: ExpectedObligation,
    case: _Case,
    calendar: _CalendarObservation,
    calendar_read_refused: bool,
    problems: list[str],
) -> None:
    """A modelo the persona must file has a window row for each period; one it lacks, or cannot decide, has none."""
    entries = calendar.entries
    if item.calendar_advice is not None:
        if (item.modelo, item.calendar_advice) not in calendar.advised:
            problems.append(
                f"Modelo {item.modelo} {case.year}: calendar does not advise {item.calendar_advice} ({item.legal_ref})"
            )
        problems.extend(
            f"Modelo {item.modelo} {case.year} {period}: calendar row present, expected the "
            f"{item.calendar_advice} advice instead ({item.legal_ref})"
            for period in item.periods
            if (item.modelo, period) in entries
        )
    elif entries or not calendar_read_refused:
        problems.extend(
            f"Modelo {item.modelo} {case.year} {period}: calendar row {'absent' if item.applicable is True else 'present'}, "
            f"expected {'present' if item.applicable is True else 'absent'} ({item.legal_ref})"
            for period in item.periods
            if ((item.modelo, period) in entries) != (item.applicable is True)
        )


def _check_obligation(
    item: ExpectedObligation,
    case: _Case,
    per_period: frozenset[str],
    calendar: _CalendarObservation,
    verdicts: dict[str, tuple[ApplicabilityVerdict, bool]],
    problems: list[str],
) -> None:
    expected_verdict = _expected_verdict(item)
    calendar_read_refused = any("calendar read was refused" in each for each in problems)
    if item.modelo in per_period and not calendar_read_refused:
        _check_period_verdicts(item, case, expected_verdict, calendar, problems)
    if item.modelo in verdicts and verdicts[item.modelo] != expected_verdict:
        problems.append(
            f"Modelo {item.modelo} {case.year}: explanation says {verdicts[item.modelo]}, "
            f"expected {expected_verdict} ({item.legal_ref})"
        )
    _check_calendar_rows(item, case, calendar, calendar_read_refused, problems)


def _check_deadlines(
    deadlines: list[ExpectedDeadline],
    case: _Case,
    envelope: YearEnvelope,
    calendar: _CalendarObservation,
    problems: list[str],
) -> None:
    for deadline in deadlines:
        entry = calendar.entries.get((deadline.modelo, deadline.period))
        statutory_end = deadline.statutory_end.resolve(envelope)
        if entry is None:
            problems.append(
                f"Modelo {deadline.modelo} {case.year} {deadline.period}: no window for the stated deadline"
            )
        elif entry.closes_on != statutory_end and entry.adjusted_closes_on != _next_business_day(statutory_end):
            problems.append(
                f"Modelo {deadline.modelo} {case.year} {deadline.period}: window closes {entry.closes_on} "
                f"(adjusted {entry.adjusted_closes_on}), statute gives {statutory_end} ({deadline.legal_ref})"
            )


@pytest.mark.parametrize("case", _cases(_obligation_years))
def test_the_overview_resolves_the_obligations_a_persona_has_and_lacks(tmp_path: Path, case: _Case) -> None:
    persona = _personas()[case.persona_id]
    envelope = _envelope()
    stated_obligations = [item for year, item in _asserted_obligations(persona) if year == case.year]
    # The persona table asserts these returns after it calculates them with their own stated figures.
    asserted_later = _asserted_after_calculation(persona)
    obligations = [
        replace(item, periods=periods)
        for item in stated_obligations
        if (periods := tuple(p for p in item.periods if (item.modelo, case.year, p) not in asserted_later))
    ]
    deadlines = [
        item
        for item in persona.expectations.deadlines
        if item.year.resolve(envelope) == case.year and item.grounding != "unverified"
    ]

    problems: list[str] = []
    per_period = per_period_modelos(stated_obligations)
    with materialised_persona(case.persona_id, tmp_path, _scope(persona), reuse=True) as materialised:
        world = materialised.world
        calendar = _observe_calendar(world, case, problems)
        verdicts = _explained_verdicts(
            world, case, [item for item in obligations if item.modelo not in per_period], problems
        )

    for item in obligations:
        _check_obligation(item, case, per_period, calendar, verdicts, problems)
    _check_deadlines(deadlines, case, envelope, calendar, problems)
    assert not problems, "\n".join(problems)


def _decimal(value: object) -> Decimal | None:
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _m303_evidence(
    world: PersonaWorld, *, work_unit_id: str, year: int, period: str
) -> ModeloWorkCalculateOrdinaryM303EvidenceRequestV2:
    """The ordinary Modelo 303 filing facts: no joint return, and the Modelo 390 attestation in the fourth quarter."""
    if period != "4T":
        return ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(joint_return_elected=False)
    attestation = ModeloWorkM303AttestationRequest(
        profile_id=world.profile_id,
        work_unit_id=work_unit_id,
        asserted_value=M303Exonerado390ApplicabilityAssertion.NOT_APPLICABLE,
        # Observed on the first day after the year closes, the first day the attestation admits.
        observed_at=datetime(year + 1, 1, 1, 12, tzinfo=UTC),
        actor=PERSONA_ACTOR,
    )
    attested = run_operation(
        world,
        MODELO_WORK_M303_ATTESTATION_OPERATION_DEFINITION_ID,
        attestation,
        ModeloWorkM303AttestationPublicResultV2,
        subject=attestation.subject_ref,
    )
    return ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(
        joint_return_elected=False,
        m303_exonerado_390_attachment_id=attested.attachment_id,
        m303_exonerado_390_sha256=attested.sha256,
    )


@dataclass(frozen=True, slots=True)
class _Calculated:
    """One return's casilla values, or ``{"refusal": reason}``, and its revision when it is not yet filed."""

    values: dict[str, object]
    unfiled: tuple[str, str] | None = None
    """The work unit and calculation revision of a return the history has not filed."""


def _calculated_casillas(materialised: MaterialisedPersona, modelo: str, year: int, period: str) -> _Calculated:
    """The casilla values the application holds for one return, or the operation's refusal as ``{"refusal": reason}``."""
    world = materialised.world
    key = filing_key(modelo, year, period)
    revision_id = materialised.filings.get(key) or materialised.calculations.get(key)
    unfiled: tuple[str, str] | None = None
    try:
        if revision_id is not None:
            selected = run_operation(
                world,
                MODELO_WORK_REVISION_OPERATION_DEFINITION_ID,
                ModeloWorkRevisionRequest(profile_id=world.profile_id, calculation_revision_id=revision_id),
                ModeloWorkRevisionProjection,
            )
            snapshot = run_operation(
                world,
                MODELO_WORK_REVISION_SNAPSHOT_OPERATION_DEFINITION_ID,
                ModeloWorkRevisionSnapshotRequest(profile_id=world.profile_id, calculation_revision_id=revision_id),
                ModeloWorkRevisionSnapshotProjection,
                subject=selected.unit.work_unit_id,
            )
            values: tuple[PublicNamedScalar, ...] = snapshot.calculation.casilla_values
            if key not in materialised.filings:
                unfiled = (selected.unit.work_unit_id, revision_id)
        else:
            created = settle_operation(
                world,
                MODELO_WORK_CREATE_OPERATION_DEFINITION_ID,
                ModeloWorkCreateRequest(
                    profile_id=world.profile_id,
                    modelo=modelo,
                    period=PublicPeriod(filing_year=year, code=period),
                    actor=PERSONA_ACTOR,
                ),
            )
            outcome = getattr(created, "outcome", None)
            if not isinstance(outcome, ModeloWorkCreateSuccess):
                return _Calculated({"refusal": f"work creation refused: {outcome}"})
            work_unit_id = outcome.unit.work_unit_id
            if modelo == "100":
                # A year whose earlier return the profile does not hold takes the
                # persona's statement of its pending carries before it calculates.
                attest_prior_carries(materialised.persona, world, work_unit_id, year)
            attest_before_first_calculation(world, modelo=modelo, year=year, period=period, work_unit_id=work_unit_id)
            calculated = run_operation(
                world,
                MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
                ModeloWorkCalculateRequest(
                    work_unit_id=work_unit_id,
                    actor=PERSONA_ACTOR,
                    ordinary_m303_filing_evidence=(
                        _m303_evidence(world, work_unit_id=work_unit_id, year=year, period=period)
                        if modelo == "303"
                        else None
                    ),
                ),
                ModeloWorkCalculatePublicResultV3,
                subject=work_unit_id,
            )
            values = calculated.calculation.casilla_values
            unfiled = (work_unit_id, calculated.calculation_revision_id)
    except PersonaMaterialisationError as error:
        return _Calculated({"refusal": str(error)})
    return _Calculated({item.key: restore_scalar(item.value) for item in values}, unfiled)


def _file_if_verified(world: PersonaWorld, work_unit_id: str, revision_id: str) -> str | None:
    """File a quarter locally when its verification is granted, so the next quarter builds on it.

    Returns why the quarter stayed unfiled, or ``None`` once it is filed. An
    unfiled quarter is no problem of its own: a later quarter that reads it
    refuses, and its problem carries this reason.
    """
    try:
        verified = run_operation(
            world,
            MODELO_WORK_VERIFY_OPERATION_DEFINITION_ID,
            ModeloWorkVerifyRequest(calculation_revision_id=revision_id, actor=PERSONA_ACTOR),
            ModeloWorkVerifyPublicResultV2,
            subject=work_unit_id,
        )
        if not verified.granted_verificado_completo:
            return f"verify {verified.completeness_status}, {verified.finding_count} findings"
        run_operation(
            world,
            MODELO_WORK_FILE_OPERATION_DEFINITION_ID,
            ModeloWorkFileRequest(
                approval=ModeloWorkFileApproval(
                    calculation_revision_id=revision_id,
                    verification_report_id=verified.verification_report_id,
                ),
                actor=PERSONA_ACTOR,
            ),
            ModeloWorkFilePublicResultV2,
            subject=work_unit_id,
        )
    except PersonaMaterialisationError as error:
        return str(error)
    return None


def _chain_order(key: tuple[str, str]) -> tuple[bool, str, str]:
    """Quarters before the annual returns, each in period order, then by modelo."""
    modelo, period = key
    return (not period.endswith("T"), period, modelo)


@dataclass(frozen=True, slots=True)
class _StatedValues:
    """The values a persona states for one year, keyed by modelo and period."""

    expected: dict[tuple[str, str], dict[str, Decimal | None]]
    legal_refs: dict[tuple[str, str], str | tuple[str, ...]]
    refusals: dict[tuple[str, str], str]
    refusal_stages: dict[tuple[str, str], str | None]
    not_sourced: dict[tuple[str, str], dict[str, Decimal | None]]


def _stated_values(persona: Persona, envelope: YearEnvelope, year: int) -> _StatedValues:
    stated = [
        value
        for value_year, value in values_in_force(persona.expectations.values, envelope)
        if (value.casillas or value.not_sourced or value.refusal is not None)
        and value.grounding != "unverified"
        and value_year == year
    ]
    return _StatedValues(
        expected={
            (value.modelo, value.period): {casilla: _decimal(amount) for casilla, amount in value.casillas}
            for value in stated
        },
        legal_refs={(value.modelo, value.period): value.legal_ref for value in stated},
        refusals={(value.modelo, value.period): value.refusal for value in stated if value.refusal is not None},
        refusal_stages={
            (value.modelo, value.period): value.refusal_stage for value in stated if value.refusal is not None
        },
        not_sourced={
            (value.modelo, value.period): {casilla: _decimal(amount) for casilla, amount in value.not_sourced}
            for value in stated
        },
    )


def _check_stated_refusal(
    where: str, refusal: str, stage: str | None, calculated: dict[str, object], problems: list[str]
) -> None:
    if stage != "calculate":
        # A later stage refuses a completed calculation; the persona
        # table asserts that stage's refusal against the written file.
        if "refusal" in calculated:
            problems.append(f"{where}: calculation refused: {calculated['refusal']}")
        return
    if refusal not in str(calculated.get("refusal", "")):
        problems.append(
            f"{where}: expected the stated refusal {refusal}, got {calculated.get('refusal', 'a calculation')}"
        )


def _check_stated_casillas(
    where: str,
    casillas: dict[str, Decimal | None],
    not_sourced: dict[str, Decimal | None],
    calculated: dict[str, object],
    problems: list[str],
) -> None:
    problems.extend(
        f"{where} casilla {casilla}: expected {amount}, got {actual}"
        for casilla, amount in casillas.items()
        if (actual := _decimal(calculated[casilla]) if casilla in calculated else None) != amount
    )
    problems.extend(
        f"{where} casilla {casilla}: now carries the law's {amount}; compare it instead of stating it not sourced"
        for casilla, amount in not_sourced.items()
        if casilla in calculated and _decimal(calculated[casilla]) == amount
    )


def _check_calculated_return(
    where: str,
    key: tuple[str, str],
    stated: _StatedValues,
    calculated: dict[str, object],
    left_unfiled: dict[str, str],
    problems: list[str],
) -> None:
    if (refusal := stated.refusals.get(key)) is not None:
        _check_stated_refusal(where, refusal, stated.refusal_stages[key], calculated, problems)
    elif "refusal" in calculated:
        earlier = f" ({left_unfiled[key[0]]})" if key[0] in left_unfiled else ""
        problems.append(f"{where}: calculation refused: {calculated['refusal']}{earlier}")
    else:
        _check_stated_casillas(where, stated.expected[key], stated.not_sourced[key], calculated, problems)


@pytest.mark.parametrize("case", _cases(_value_years))
def test_the_application_calculates_the_casillas_a_persona_expects(tmp_path: Path, case: _Case) -> None:
    persona = _personas()[case.persona_id]
    stated = _stated_values(persona, _envelope(), case.year)

    problems: list[str] = []
    left_unfiled: dict[str, str] = {}
    with materialised_persona(case.persona_id, tmp_path, _scope(persona), reuse=True) as materialised:
        for modelo, period in sorted(stated.expected, key=_chain_order):
            result = _calculated_casillas(materialised, modelo, case.year, period)
            if (
                result.unfiled is not None
                and period.endswith("T")
                and (unfiled := _file_if_verified(materialised.world, *result.unfiled)) is not None
            ):
                left_unfiled[modelo] = f"{period} left unfiled: {unfiled}"
            where = f"Modelo {modelo} {case.year} {period} ({stated.legal_refs[modelo, period]})"
            _check_calculated_return(where, (modelo, period), stated, result.values, left_unfiled, problems)
    assert not problems, "\n".join(problems)


#: The persona whose inventory book claims the ledger rows of its purchases.
_BOOK_CLAIMING_RETAILER = "minorista-recargo"
#: The Anexo D operations, the purchase and consumption casillas around them and the gastos total.
_INVENTORY_CASILLAS = ("0177", "0181", "0182", "0183", "0218")


def _supported_horizons() -> list[int]:
    """Every horizon of the envelope whose previous year is still supported, the registry's own included."""
    envelope = _envelope()
    return list(range(envelope.floor + 1, envelope.horizon + 1))


@pytest.mark.parametrize("horizon", _supported_horizons())
def test_a_book_claimed_purchase_reaches_0181_and_leaves_0183_in_every_supported_year(
    tmp_path: Path, horizon: int
) -> None:
    """The retailer's purchases reach 0181 through its book, out of 0183, whichever edition the year reads.

    The persona's own year is read one below each horizon, so every supported
    year from the floor up calculates the same book against its own edition.
    """
    envelope = replace(_envelope(), horizon=horizon)
    persona = read_persona(_BOOK_CLAIMING_RETAILER, envelope=envelope, omit_below_floor=horizon != _envelope().horizon)
    year = horizon - 1
    expected = {
        casilla: _decimal(amount)
        for stated_year, value in values_in_force(persona.expectations.values, envelope)
        if stated_year == year and value.modelo == "100" and value.period == "0A"
        for casilla, amount in value.casillas
        if casilla in _INVENTORY_CASILLAS
    }
    assert set(expected) == set(_INVENTORY_CASILLAS), f"{_BOOK_CLAIMING_RETAILER} states {sorted(expected)} for {year}"

    with materialised_persona(
        _BOOK_CLAIMING_RETAILER, tmp_path, _scope(persona), horizon=horizon, reuse=True
    ) as materialised:
        world = materialised.world
        created = settle_operation(
            world,
            MODELO_WORK_CREATE_OPERATION_DEFINITION_ID,
            ModeloWorkCreateRequest(
                profile_id=world.profile_id,
                modelo="100",
                period=PublicPeriod(filing_year=year, code="0A"),
                actor=PERSONA_ACTOR,
            ),
        )
        outcome = getattr(created, "outcome", None)
        assert isinstance(outcome, ModeloWorkCreateSuccess), outcome
        work_unit_id = outcome.unit.work_unit_id
        # At the floor no earlier return supplies the carries of negative bases, so
        # the persona states them as the refusal asks before the return calculates.
        attest_prior_carries(materialised.persona, world, work_unit_id, year)
        calculated = run_operation(
            world,
            MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
            ModeloWorkCalculateRequest(work_unit_id=work_unit_id, actor=PERSONA_ACTOR),
            ModeloWorkCalculatePublicResultV3,
            subject=work_unit_id,
        )

    values = {str(item.key): restore_scalar(item.value) for item in calculated.calculation.casilla_values}
    assert {casilla: _decimal(values.get(casilla)) for casilla in _INVENTORY_CASILLAS} == expected
