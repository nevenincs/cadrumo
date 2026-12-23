"""Filed capture query planning and register reads.

Core types:
:class:`~cadrumo.domain.calculations.registry.schema.ModeloRevision`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Sequence
from typing import TYPE_CHECKING, Final

from cadrumo_client.contracts.automation_codes import AutomationCustodyError
from cadrumo_client.contracts.contracts import RefusalError

from ...core.async_cleanup import has_async_cleanup_failure
from ...core.time.clock import now, today_madrid
from ...domain.calculations.registry.authority_store import GenerationAnswerMemo
from ...domain.calculations.registry.capture_scope import (
    declares_filed_declarations_read_surface,
    filed_register_read_modelos,
    published_capture_scope,
)
from ...domain.calculations.registry.errors import RegistrySnapshotError
from ...domain.calculations.registry.schema import (
    ModeloRevision,
)
from ..user_profile.access_errors import ProfileAccessRefusedError
from .errors import (
    LiveAeatSessionEndedError,
    LiveApplicationInputError,
    LiveIvaSurfaceTimeoutError,
    raise_if_aeat_session_ended,
)
from .filed_data import (
    BulkFiledDataListingReport,
    FiledDataListingReport,
    FiledDataListingRow,
    filed_data_listing_row,
)
from .filed_data_ports import (
    FiledDataCapturePort,
    FiledEffectGuard,
    FiledRegisterDeclarationProtocol,
)
from .filed_register_ledger import (
    FiledRegisterLedger,
    FiledRegisterLedgerPort,
    FiledRegisterReading,
    filed_register_sweep_needed,
    read_filed_register,
)
from .filed_register_sweep import FiledRegisterAnswerKind, FiledRegisterPairAnswer, filed_register_failure_text
from .remote_state_models import (
    FiledDataCaptureFailureRow,
)
from .remote_state_outcomes import bounded_context_text
from .session import SessionWriteReporter

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation


def filed_data_capture_failure_row(
    *,
    modelo: str,
    year: int,
    error: BaseException,
    declaration: FiledRegisterDeclarationProtocol | None = None,
) -> FiledDataCaptureFailureRow:
    """Map one failed capture into a :class:`FiledDataCaptureFailureRow`."""
    failed_period = declaration.period if declaration is not None else None
    return FiledDataCaptureFailureRow(
        modelo=declaration.modelo if declaration is not None else modelo,
        year=declaration.ejercicio if declaration is not None else year,
        period=failed_period,
        expediente_id=declaration.expediente_id if declaration is not None else None,
        error_type=error.__class__.__name__,
        message=bounded_context_text(error),
    )


def _unsupported_filed_capture_failure_row(
    *,
    modelo: str,
    year: int,
    reason: str,
) -> FiledDataCaptureFailureRow:
    return FiledDataCaptureFailureRow(
        modelo=modelo,
        year=year,
        error_type="LiveApplicationInputError",
        message=reason,
    )


def _covering_filed_capture_revisions(
    modelo: str,
    *,
    year: int,
    operation: PinnedAuthorityOperation,
) -> tuple[ModeloRevision, ...] | None:
    """Load this modelo's revisions that cover the filing year; ``None`` for a modelo the registry does not hold.

    The modelo's directory says which revisions cover the year, keyed into the
    declared span, so only those are hydrated.
    """
    keyed_year = operation.supported_filing_years().projection_coordinate(year)
    try:
        directory = operation.modelo_directory(modelo)
        if not directory.revisions:
            return None
        return tuple(
            operation.revision(modelo, metadata.id)
            for metadata in directory.revisions
            if metadata.period_selector.includes_year(keyed_year)
        )
    except (RegistrySnapshotError, ValueError):
        return None


def filed_capture_unsupported_reason(
    *,
    modelo: str,
    year: int,
    operation: PinnedAuthorityOperation,
) -> str | None:
    """Explain why the registry does not authorize this register query."""
    revisions = _covering_filed_capture_revisions(modelo, year=year, operation=operation)
    if revisions is None:
        return f"registry has no modelo definition for {modelo!r}"
    if not revisions:
        return f"registry has no revision for modelo {modelo!r} filing year {year}"
    if declares_filed_declarations_read_surface(revisions):
        return None
    # States only what is knowable here. Whether AEAT serves a modelo at the
    # consulta view is not derivable from our own registry's silence, and the
    # previous wording asserted it was, so an operator read a claim about AEAT's
    # coverage that nothing in this tree supports. The register's own modelo
    # combobox is the authority, and the discovery verb reads it.
    return (
        f"modelo {modelo!r} declares no authenticated filed-declarations read surface in this "
        "deployment's registry, so the declarations register was not queried for it. Whether AEAT "
        "serves this modelo at the consulta view is not recorded here. Run "
        "`aeat app live filed discover` to read the register's own modelo list and settle it"
    )


_FILED_CAPTURE_MODELOS: Final = GenerationAnswerMemo[tuple[int, ...], tuple[str, ...]]()


def filed_capture_modelos(years: Sequence[int], *, operation: PinnedAuthorityOperation) -> tuple[str, ...]:
    """Name, in registry order, each modelo a bulk capture queries for at least one of ``years``.

    The test is the one :func:`filed_capture_unsupported_reason` applies to a
    pair: a covering registry revision declares the declarations-register
    read. A modelo that test refuses for every year is left out, since a
    capture asked for it would only report it unsupported. The answer is the
    registry's alone: it is read from the capture scope the generation
    publishes, and derived once per generation only where none is usable.
    """
    covered = tuple(sorted(set(years)))
    published = published_capture_scope(operation)
    if published is not None and published.covers_years(covered):
        return published.filed_register_modelos_for(covered, registry_order=operation.modelo_ids())
    return _FILED_CAPTURE_MODELOS.answer(
        operation.reader,
        operation.generation,
        covered,
        lambda: filed_register_read_modelos(operation, covered),
    )


def plan_filed_capture_queries(
    resolved_modelos: Sequence[str],
    *,
    year_from: int,
    year_to: int,
    operation: PinnedAuthorityOperation,
) -> tuple[list[tuple[str, int]], list[FiledDataCaptureFailureRow]]:
    """Plan the ``(modelo, year)`` pairs a bulk filed-data walk should query.

    Shared by :func:`list_filed_data_bulk` and :func:`capture_filed_data_bulk`:
    walks each requested modelo across the year range newest-first and diverts
    any pair the declarations register cannot serve into a typed unsupported
    failure row instead of querying it, so an unserviceable modelo/year is
    reported rather than silently dropped.

    Returns:
        The queryable ``(modelo, year)`` pairs and the unsupported failure rows,
        each in walk order.
    """
    return plan_filed_capture_pair_queries(
        tuple((code, year) for code in resolved_modelos for year in range(year_to, year_from - 1, -1)),
        operation=operation,
    )


def plan_filed_capture_pair_queries(
    pairs: Sequence[tuple[str, int]],
    *,
    operation: PinnedAuthorityOperation,
) -> tuple[list[tuple[str, int]], list[FiledDataCaptureFailureRow]]:
    """Split exact ``(modelo, year)`` pairs into queryable pairs and unsupported failure rows.

    Keeps the given order and plans nothing beyond the given pairs, so a caller
    holding a ragged grid is not widened to its bounding rectangle.
    """
    support = operation.supported_filing_years()
    # Which modelos the register is read for is the registry's answer for a year, asked once for each
    # year of the plan; a year outside the authored span has the answer of the bound it is read from.
    read_in = {
        year: frozenset(filed_capture_modelos((support.projection_coordinate(year),), operation=operation))
        for year in {year for _code, year in pairs}
    }
    query_pairs: list[tuple[str, int]] = []
    failures: list[FiledDataCaptureFailureRow] = []
    for code, year in pairs:
        if code in read_in[year]:
            query_pairs.append((code, year))
            continue
        # Only a pair that is not planned hydrates anything, to say why.
        unsupported_reason = filed_capture_unsupported_reason(modelo=code, year=year, operation=operation)
        if unsupported_reason is None:
            query_pairs.append((code, year))
            continue
        failures.append(_unsupported_filed_capture_failure_row(modelo=code, year=year, reason=unsupported_reason))
    return query_pairs, failures


async def await_filed_register_walk(
    awaitable: Awaitable[tuple[FiledRegisterDeclarationProtocol, ...]],
    *,
    modelo: str,
    year: int,
    timeout_ms: int,
) -> tuple[FiledRegisterDeclarationProtocol, ...]:
    """Bound one AEAT filed-register modelo/year query."""
    try:
        return await asyncio.wait_for(awaitable, timeout=timeout_ms / 1000)
    except TimeoutError as exc:
        raise LiveIvaSurfaceTimeoutError(
            f"live filed declaration register query for modelo {modelo} year {year} did not complete "
            f"within {timeout_ms} ms",
            surface="filed_declarations_register_walk",
            timeout_ms=timeout_ms,
            progress_context={"modelo": modelo, "year": year},
        ) from exc


async def walk_or_failure_row(
    awaitable: Awaitable[tuple[FiledRegisterDeclarationProtocol, ...]],
    *,
    modelo: str,
    year: int,
    timeout_ms: int,
    failures: list[FiledDataCaptureFailureRow],
) -> tuple[FiledRegisterDeclarationProtocol, ...] | None:
    """Absorb one modelo/year register query's failure into a row, or return its rows.

    Takes the walk awaitable rather than the register that produces it: the
    register was only ever used to build this one coroutine, so the narrower
    parameter drops a dependency the helper never needed and lets the absorption
    arm be exercised with a real coroutine, the way the sibling
    :func:`await_filed_register_walk` already is.

    Shared bulk-path arm behind :func:`list_filed_data_bulk` and
    :func:`capture_filed_data_bulk`: on a remote walk failure the exception is folded
    into ``failures`` as a :class:`FiledDataCaptureFailureRow` and ``None`` is
    returned so the caller can skip the pair.

    A register page whose grid declares more records than it rendered is refused
    by the walker rather than returned short, and that refusal arrives here like
    any other walk failure — one pair reported as failed while the sweep
    continues. Truncation deliberately gets no bulk-level mechanism of its own:
    a second reporting channel would let a partial capture be counted as a
    success on one path and a failure on the other.
    """
    try:
        return await await_filed_register_walk(
            awaitable,
            modelo=modelo,
            year=year,
            timeout_ms=timeout_ms,
        )
    except (ProfileAccessRefusedError, AutomationCustodyError, RefusalError):
        raise
    except Exception as exc:
        if has_async_cleanup_failure(exc):
            raise
        raise_if_aeat_session_ended(exc)
        failures.append(filed_data_capture_failure_row(modelo=modelo, year=year, error=exc))
        return None


def register_failure_row(answer: FiledRegisterPairAnswer) -> FiledDataCaptureFailureRow:
    """Report a pair the register gave no listing for as exactly that, never as nothing filed."""
    error_type, message = filed_register_failure_text(answer)
    return FiledDataCaptureFailureRow(
        modelo=answer.modelo, year=answer.ejercicio, error_type=error_type, message=message
    )


async def _listed_by_the_register(
    query_pairs: Sequence[tuple[str, int]],
    *,
    filed_data_port: FiledDataCapturePort,
    register_ledger: FiledRegisterLedgerPort | None,
    authority_operation: PinnedAuthorityOperation,
    effect_guard: FiledEffectGuard | None,
    on_session_write: SessionWriteReporter | None,
) -> tuple[list[FiledDataListingRow], list[FiledDataCaptureFailureRow]]:
    """Answer a listing from the reading a sync keeps, asking the AEAT only what that reading lacks.

    The questions go through the open register's own question forms, the way a
    sync asks them. A listing keeps nothing: what it had to ask is asked again
    by the next listing, until a sync stores the reading.
    """
    ledger = register_ledger.load() if register_ledger is not None else FiledRegisterLedger()
    reading = FiledRegisterReading(ledger=ledger)
    moment, today = now(), today_madrid()
    if filed_register_sweep_needed(query_pairs, ledger, today=today, moment=moment):
        async with filed_data_port.open_register(
            operation="live-expedientes-read",
            authority_operation=authority_operation,
            effect_guard=effect_guard,
            on_session_write=on_session_write,
        ) as register:
            reading = await read_filed_register(
                query_pairs, ledger=ledger, register=register, today=today, moment=moment, answered_at=now
            )
    rows: list[FiledDataListingRow] = []
    failures: list[FiledDataCaptureFailureRow] = []
    for code, year in query_pairs:
        answer = reading.answer(code, year)
        if answer.kind in {FiledRegisterAnswerKind.ROWS, FiledRegisterAnswerKind.NOT_OFFERED}:
            rows.extend(filed_data_listing_row(declaration) for declaration in answer.rows)
        else:
            failures.append(register_failure_row(answer))
    if reading.session_ended:
        raise LiveAeatSessionEndedError()
    return rows, failures


async def list_filed_data(
    *,
    filed_data_port: FiledDataCapturePort,
    modelo: str,
    year_from: int,
    year_to: int,
    authority_operation: PinnedAuthorityOperation,
    register_ledger: FiledRegisterLedgerPort | None = None,
    effect_guard: FiledEffectGuard | None = None,
    on_session_write: SessionWriteReporter | None = None,
) -> FiledDataListingReport:
    """List one modelo's declarations from the register reading and return a :class:`FiledDataListingReport`."""
    if year_from > year_to:
        raise LiveApplicationInputError(
            translated_message="live.errors.year_range_invalid",
        )
    rows, failures = await _listed_by_the_register(
        tuple((modelo, year) for year in range(year_to, year_from - 1, -1)),
        filed_data_port=filed_data_port,
        register_ledger=register_ledger,
        authority_operation=authority_operation,
        effect_guard=effect_guard,
        on_session_write=on_session_write,
    )
    return FiledDataListingReport(
        modelo=modelo,
        year_from=year_from,
        year_to=year_to,
        row_count=len(rows),
        rows=tuple(rows),
        failures=tuple(failures),
    )


async def list_filed_data_bulk(
    *,
    filed_data_port: FiledDataCapturePort,
    year_from: int,
    year_to: int,
    modelos: tuple[str, ...] | None = None,
    operation: PinnedAuthorityOperation,
    register_ledger: FiledRegisterLedgerPort | None = None,
    effect_guard: FiledEffectGuard | None = None,
    on_session_write: SessionWriteReporter | None = None,
) -> BulkFiledDataListingReport:
    """List filed declarations across modelos from the register reading, with at most one register session.

    Args:
        year_from: First filing year to query.
        year_to: Last filing year to query.
        modelos: Modelo codes to walk; every registry modelo when omitted.
        operation: Generation-pinned authority operation.
        filed_data_port: Composed register acquisition capability. Its outer
            implementation owns session and browser lifecycles.
        register_ledger: The stored register reading; a pair it answers is not asked again.
        effect_guard: Commit guard for encrypted session writes during authentication.
        on_session_write: Effect receipt callback for a published session write.

    Returns:
        A :class:`BulkFiledDataListingReport` of the per-modelo rows and failures.
    """
    if year_from > year_to:
        raise LiveApplicationInputError(
            translated_message="live.errors.year_range_invalid",
        )
    resolved_modelos = modelos if modelos is not None else operation.modelo_ids()
    query_pairs, failures = plan_filed_capture_queries(
        resolved_modelos,
        year_from=year_from,
        year_to=year_to,
        operation=operation,
    )

    if not query_pairs:
        return BulkFiledDataListingReport(
            modelos=tuple(resolved_modelos),
            year_from=year_from,
            year_to=year_to,
            row_count=0,
            failed_count=len(failures),
            rows=(),
            failures=tuple(failures),
        )

    rows, unlisted = await _listed_by_the_register(
        query_pairs,
        filed_data_port=filed_data_port,
        register_ledger=register_ledger,
        authority_operation=operation,
        effect_guard=effect_guard,
        on_session_write=on_session_write,
    )
    failures.extend(unlisted)

    return BulkFiledDataListingReport(
        modelos=tuple(resolved_modelos),
        year_from=year_from,
        year_to=year_to,
        row_count=len(rows),
        failed_count=len(failures),
        rows=tuple(rows),
        failures=tuple(failures),
    )
